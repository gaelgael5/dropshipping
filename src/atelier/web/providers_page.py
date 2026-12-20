"""Page Fournisseurs d'IA : liste en lignes, ajout et modification en fenêtre, test.

Même modèle que la page Secrets : la liste se recharge après chaque écriture
(HX-Redirect), les formulaires vivent dans une fenêtre modale.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from atelier.generation import order
from atelier.providers import models as catalog
from atelier.providers import registry
from atelier.vault import service as vault
from atelier.web.templating import templates

router = APIRouter(tags=["providers"], default_response_class=HTMLResponse)

FormStr = Annotated[str, Form()]
# Réponse qui suit la saisie d'une clef : aucun cache ne doit la garder.
_NO_STORE = {"Cache-Control": "no-store"}


async def _secret_refs(request: Request) -> list[str]:
    async with request.app.state.pool.acquire() as conn:
        return [s.ref for s in await vault.db_list_secrets(conn)]


async def _secrets(request: Request) -> list[vault.SecretInfo]:
    async with request.app.state.pool.acquire() as conn:
        return await vault.db_list_secrets(conn)


async def _ref_block(
    request: Request, cur_ref: str = "", error: str | None = None,
    values: dict[str, str] | None = None, kind: str = "",
) -> HTMLResponse:  # fmt: skip
    context = {
        "secrets": await _secrets(request), "cur_ref": cur_ref, "kind": kind,
        "secret_open": error is not None, "secret_error": error,
        # La valeur de la clef n'est JAMAIS renvoyée dans la page, même en erreur.
        "secret_values": {k: v for k, v in (values or {}).items() if k != "s_value"},
    }  # fmt: skip
    return templates.TemplateResponse(request, "_provider_ref.html", context, headers=_NO_STORE)


@router.post("/providers/secret")
async def add_secret_from_provider_form(
    request: Request, s_name: FormStr = "", s_value: FormStr = "", kind: FormStr = ""
) -> HTMLResponse:  # fmt: skip
    """Crée une clef dans la catégorie du fournisseur choisi, et la sélectionne."""
    pool, cipher = request.app.state.pool, request.app.state.secret_cipher
    values = {"s_name": s_name}
    if kind not in registry.KINDS:
        return await _ref_block(request, error="Choisissez d'abord le type de fournisseur.",
                                values=values, kind=kind)  # fmt: skip
    try:
        async with pool.acquire() as conn:
            category = await vault.db_category_for_kind(conn, kind)
        if category is None:
            # Première clef de ce type : sa catégorie est créée et associée au type.
            category_id = await vault.resolve_create_category(pool, kind, registry.KINDS[kind])
            await vault.resolve_set_category_provider(pool, category_id, kind)
            slug = kind
        else:
            category_id, slug = category.id, category.slug
        await vault.resolve_add_secret(pool, cipher, category_id, s_name, s_value)
    except vault.VaultError as exc:
        return await _ref_block(request, error=_sentence(exc), values=values, kind=kind)
    return await _ref_block(request, cur_ref=f"{slug}/{s_name.strip()}", kind=kind)


async def _models(request: Request) -> list[catalog.ModelInfo]:
    async with request.app.state.pool.acquire() as conn:
        return await catalog.db_list_models(conn)


async def _models_page(request: Request, error: str | None = None) -> HTMLResponse:
    context = {"models": await _models(request), "kinds": registry.KINDS, "error": error}
    return templates.TemplateResponse(
        request, "models.html", context, status_code=422 if error else 200
    )


@router.get("/providers/models")
async def models_page(request: Request) -> HTMLResponse:
    return await _models_page(request)


@router.post("/providers/models", response_model=None)
async def add_model(
    request: Request, kind: FormStr = "", usage: FormStr = "", model: FormStr = "",
    label: FormStr = "", reads_images: FormStr = "",
) -> Response:  # fmt: skip
    try:
        await catalog.resolve_add_model(
            request.app.state.pool, kind, usage, model, label, reads_images == "1"
        )
    except registry.ProviderInputError as exc:
        return await _models_page(request, _sentence(exc))
    return RedirectResponse("/providers/models", status_code=303)


@router.post("/providers/models/{model_id:int}/delete", response_model=None)
async def delete_model(request: Request, model_id: int) -> Response:
    try:
        await catalog.resolve_delete_model(request.app.state.pool, model_id)
    except registry.ProviderInputError as exc:
        return await _models_page(request, _sentence(exc))
    return RedirectResponse("/providers/models", status_code=303)


async def _get_or_404(request: Request, name: str) -> registry.ProviderSettings:
    async with request.app.state.pool.acquire() as conn:
        provider = await registry.db_get_provider(conn, name)
    if provider is None:
        raise HTTPException(status_code=404)
    return provider


async def _form(
    request: Request, provider: registry.ProviderSettings | None,
    error: str | None = None, values: dict[str, Any] | None = None,
) -> HTMLResponse:  # fmt: skip
    context = {
        "provider": provider, "error": error, "values": values or {},
        "kinds": registry.KINDS, "models": await _models(request),
        "key_pages": registry.KEY_PAGES, "secrets": await _secrets(request),
        "secret_values": {}, "secret_open": False, "secret_error": None,
    }  # fmt: skip
    # 200 même en erreur : HTMX n'insère pas une 4xx, la fenêtre doit garder son message.
    return templates.TemplateResponse(request, "_provider_form.html", context)


def _done() -> Response:
    return Response(status_code=204, headers={"HX-Redirect": "/providers"})


def _sentence(exc: Exception) -> str:
    msg = str(exc)
    return f"{msg[:1].upper()}{msg[1:]}."


@router.get("/providers")
async def show_providers(request: Request) -> HTMLResponse:
    async with request.app.state.pool.acquire() as conn:
        providers = await registry.db_list_providers(conn)
        orders = {usage: await order.db_get_order(conn, usage) for usage in order.USAGES}
    refs = set(await _secret_refs(request))
    return templates.TemplateResponse(
        request, "providers.html",
        {"providers": providers, "present_refs": refs, "kinds": registry.KINDS,
         "key_pages": registry.KEY_PAGES,
         "orders": orders, "usage_labels": USAGE_LABELS},
    )  # fmt: skip


USAGE_LABELS = {"image": "Génération des photos portées", "texte": "Rédaction des annonces"}


@router.post("/providers/order/{usage}", response_model=None)
async def set_order(
    request: Request, usage: str, principal: FormStr = "", fallback: FormStr = ""
) -> Response:
    # Le principal est choisi ici par Gael, jamais par défaut dans le code (tickets).
    try:
        async with request.app.state.pool.acquire() as conn:
            await order.db_set_order(conn, usage, principal, fallback or None)
    except order.OrderError as exc:
        return HTMLResponse(f'<p class="msg msg-error" role="alert">{_sentence(exc)}</p>')
    return _done()


@router.get("/providers/new")
async def new_provider_form(request: Request) -> HTMLResponse:
    return await _form(request, None)


@router.get("/providers/{name}/edit")
async def edit_provider_form(request: Request, name: str) -> HTMLResponse:
    return await _form(request, await _get_or_404(request, name))


@router.post("/providers", response_model=None)
async def add_provider(
    request: Request, name: FormStr = "", kind: FormStr = "", label: FormStr = "",
    secret_ref: FormStr = "", text_model: FormStr = "", image_model: FormStr = "",
) -> Response:  # fmt: skip
    try:
        await registry.resolve_create_provider(
            request.app.state.pool, name, kind, label, secret_ref, text_model, image_model
        )
    except registry.ProviderInputError as exc:
        values = {"name": name, "kind": kind, "label": label, "secret_ref": secret_ref,
                  "text_model": text_model, "image_model": image_model}  # fmt: skip
        return await _form(request, None, _sentence(exc), values)
    return _done()


@router.post("/providers/{name}", response_model=None)
async def update_provider(
    request: Request, name: str, kind: FormStr = "", label: FormStr = "",
    secret_ref: FormStr = "", text_model: FormStr = "", image_model: FormStr = "",
) -> Response:  # fmt: skip
    provider = await _get_or_404(request, name)
    try:
        await registry.resolve_update_provider(
            request.app.state.pool, name, kind, label, secret_ref, text_model, image_model
        )
    except registry.ProviderInputError as exc:
        values = {"kind": kind, "label": label, "secret_ref": secret_ref,
                  "text_model": text_model, "image_model": image_model}  # fmt: skip
        return await _form(request, provider, _sentence(exc), values)
    return _done()


@router.post("/providers/{name}/delete", response_model=None)
async def delete_provider(request: Request, name: str) -> Response:
    if not await registry.resolve_delete_provider(request.app.state.pool, name):
        raise HTTPException(status_code=404)
    return _done()


@router.post("/providers/{name}/check")
async def check_provider(request: Request, name: str) -> HTMLResponse:
    state = request.app.state
    provider = await _get_or_404(request, name)
    # Transport injectable (doublure en test) ; None = réseau réel.
    transport = getattr(state, "provider_transport", None)
    result = await registry.resolve_check_connection(
        state.pool, state.secret_cipher, provider, transport
    )
    return templates.TemplateResponse(
        request, "_provider_check.html", {"provider": provider, "result": result}
    )
