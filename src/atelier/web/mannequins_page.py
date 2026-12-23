"""Page « Mannequins » : modèles de génération (prompts) avec les photos qu'ils ont
produites, photos déposées à la main, et mannequin par défaut PAR GENRE."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from atelier.completion.service import db_category_paths
from atelier.images import mannequin_choice as choice
from atelier.images import mannequin_templates as tpl
from atelier.images import repository as repo
from atelier.images.mannequins import MannequinError
from atelier.images.normalize import InvalidImageError
from atelier.images.photos import (
    GENDERS,
    ReferenceInUseError,
    resolve_add_reference,
    resolve_delete_reference,
)
from atelier.providers.base import ProviderClient
from atelier.providers.registry import ProviderSettings, resolve_client
from atelier.web.photos import _exists, _read_capped, _store
from atelier.web.templating import templates

router = APIRouter(tags=["mannequins"], default_response_class=HTMLResponse)
FormStr = Annotated[str, Form()]


def _sentence(exc: Exception) -> str:
    msg = str(exc)
    return f"{msg[:1].upper()}{msg[1:]}" + ("" if msg.endswith(".") else ".")


async def _page(request: Request, error: str | None = None, status: int = 200) -> HTMLResponse:
    store = _store(request)
    async with request.app.state.pool.acquire() as conn:
        references = await repo.db_list_references(conn)
        templates_list = await tpl.db_list_templates(conn)
        category_paths = await db_category_paths(conn)
        linked = await choice.db_template_categories(conn)

    def card(r: repo.ReferenceRow) -> dict[str, Any]:
        return {"ref": r, "url": store.url_for(r.file_path),
                "missing": not _exists(store, r.file_path)}  # fmt: skip

    by_template: dict[int, list[dict[str, Any]]] = {}
    manual: list[dict[str, Any]] = []
    for r in references:
        (by_template.setdefault(r.template_id, []) if r.template_id else manual).append(card(r))
    defaults = {r.gender: r.label for r in references if r.is_default and r.gender}
    context = {
        "templates_list": templates_list, "by_template": by_template, "manual": manual,
        "defaults": defaults, "genders": GENDERS, "error": error,
        "category_paths": category_paths, "linked": linked,
        # Qui détient chaque catégorie : une case prise par un autre profil est grisée.
        "owner": {c: t.name for t in templates_list for c in linked.get(t.id, [])},
    }  # fmt: skip
    return templates.TemplateResponse(request, "references.html", context, status_code=status)


def _done() -> Response:
    return RedirectResponse("/references", status_code=303)


@router.get("/references")
async def show_mannequins(request: Request) -> HTMLResponse:
    return await _page(request)


# --- Modèles de génération (prompts) ----------------------------------------------


@router.post("/references/templates", response_model=None)
async def create_template(
    request: Request, name: FormStr = "", gender: FormStr = "", description: FormStr = ""
) -> Response:
    try:
        await tpl.resolve_create_template(request.app.state.pool, name, gender, description)
    except MannequinError as exc:
        return await _page(request, _sentence(exc), 422)
    return _done()


@router.post("/references/templates/{template_id:int}", response_model=None)
async def update_template(
    request: Request, template_id: int, name: FormStr = "", gender: FormStr = "",
    description: FormStr = "",
) -> Response:  # fmt: skip
    try:
        await tpl.resolve_update_template(
            request.app.state.pool, template_id, name, gender, description
        )
    except MannequinError as exc:
        return await _page(request, _sentence(exc), 422)
    return _done()


@router.post("/references/templates/{template_id:int}/categories", response_model=None)
async def set_template_categories(
    request: Request, template_id: int, category_id: Annotated[list[int] | None, Form()] = None
) -> Response:
    try:
        async with request.app.state.pool.acquire() as conn:
            await choice.db_set_template_categories(conn, template_id, category_id or [])
    except MannequinError as exc:
        return await _page(request, _sentence(exc), 422)
    return _done()


@router.post("/references/templates/{template_id:int}/delete", response_model=None)
async def delete_template(request: Request, template_id: int) -> Response:
    try:
        await tpl.resolve_delete_template(request.app.state.pool, template_id)
    except MannequinError as exc:
        return await _page(request, _sentence(exc), 409)
    return _done()


@router.post("/references/templates/{template_id:int}/generate", response_model=None)
async def generate_from_template(request: Request, template_id: int) -> Response:
    pool, cipher = request.app.state.pool, request.app.state.secret_cipher

    async def client_for(settings: ProviderSettings) -> ProviderClient:
        return await resolve_client(pool, cipher, settings)

    try:
        await tpl.resolve_generate_from_template(pool, _store(request), client_for, template_id)
    except (MannequinError, InvalidImageError) as exc:
        return await _page(request, _sentence(exc), 422)
    return _done()


@router.post("/references/templates/{template_id:int}/upload", response_model=None)
async def upload_to_template(
    request: Request, template_id: int, file: Annotated[UploadFile, File()]
) -> Response:
    """Dépose une photo pour un mannequin existant (demande de Gael du 21 décembre) :
    elle rejoint les photos du modèle et en prend le genre, sans rien ressaisir."""
    pool = request.app.state.pool
    async with pool.acquire() as conn:
        template = await tpl.db_get_template(conn, template_id)
    if template is None:
        raise HTTPException(status_code=404)
    label = f"{template.name} — n° {template.photo_count + 1}"
    try:
        await resolve_add_reference(
            pool, _store(request), label, await _read_capped(file), template.gender, template_id
        )
    except InvalidImageError as exc:
        return await _page(request, str(exc), 422)
    return _done()


# --- Photos de mannequin -----------------------------------------------------------


@router.post("/references", response_model=None)
async def upload_reference(
    request: Request, file: Annotated[UploadFile, File()], label: FormStr = "",
    gender: FormStr = "",
) -> Response:  # fmt: skip
    if gender not in GENDERS:
        return await _page(request, "Genre : femme ou homme.", 422)
    try:
        await resolve_add_reference(
            request.app.state.pool, _store(request), label, await _read_capped(file), gender
        )
    except InvalidImageError as exc:
        return await _page(request, str(exc), 422)
    return _done()


@router.post("/references/{reference_id:int}/label", response_model=None)
async def rename_reference(request: Request, reference_id: int, label: FormStr = "") -> Response:
    clean = label.strip()[:120]
    if not clean:
        return await _page(request, "Le nom ne peut pas être vide.", 422)
    async with request.app.state.pool.acquire() as conn:
        if not await repo.db_rename_reference(conn, reference_id, clean):
            raise HTTPException(status_code=404)
    return _done()


@router.post("/references/{reference_id:int}/gender", response_model=None)
async def set_reference_gender(
    request: Request, reference_id: int, gender: FormStr = ""
) -> Response:
    if gender not in GENDERS:
        return await _page(request, "Genre : femme ou homme.", 422)
    async with request.app.state.pool.acquire() as conn:
        if not await repo.db_set_reference_gender(conn, reference_id, gender):
            raise HTTPException(status_code=404)
    return _done()


@router.post("/references/{reference_id:int}/default", response_model=None)
async def set_default_reference(request: Request, reference_id: int) -> Response:
    async with request.app.state.pool.acquire() as conn:
        if not await repo.db_set_default_reference(conn, reference_id):
            raise HTTPException(status_code=404)
    return _done()


@router.post("/references/{reference_id:int}/delete", response_model=None)
async def delete_reference(request: Request, reference_id: int) -> Response:
    try:
        found = await resolve_delete_reference(
            request.app.state.pool, _store(request), reference_id
        )
    except ReferenceInUseError as exc:
        return await _page(request, str(exc), 409)
    if not found:
        raise HTTPException(status_code=404)
    return _done()
