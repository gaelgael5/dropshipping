"""Routes de connexion : départ vers le fournisseur d'identité, retour, déconnexion."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from atelier.api.public_url import resolve_public_base
from atelier.auth import accounts
from atelier.auth.access import SESSION_COOKIE, WAITING_PATH, safe_return_to
from atelier.auth.oidc import OidcClient, OidcError, new_secret
from atelier.web.templating import templates

router = APIRouter(tags=["auth"], default_response_class=HTMLResponse)

_NO_STORE = {"Cache-Control": "no-store"}


def _message(request: Request, title: str, text: str, status: int = 200) -> HTMLResponse:
    context = {"title": title, "text": text}
    return templates.TemplateResponse(
        request, "auth.html", context, status_code=status, headers=_NO_STORE
    )


def _callback_uri(request: Request) -> str:
    # Doit être EXACTEMENT l'URI de retour déclarée chez le fournisseur : on la dérive
    # de l'adresse publique, pas de l'hôte interne vu derrière le relais.
    return f"{resolve_public_base(request)}/auth/callback"


def _oidc(request: Request) -> OidcClient | None:
    client: OidcClient | None = request.app.state.oidc
    return client


@router.get("/auth/login", response_model=None)
async def login(request: Request) -> Response:
    client = _oidc(request)
    if client is None:
        # Fermé, jamais ouvert : sans fournisseur configuré, personne n'entre.
        return _message(request, "Connexion indisponible",
                        "La connexion de l'atelier n'est pas configurée.", 503)  # fmt: skip
    state, nonce, verifier = new_secret(), new_secret(), new_secret()
    return_to = safe_return_to(request.query_params.get("next"))
    async with request.app.state.pool.acquire() as conn:
        await accounts.db_save_login_request(conn, state, nonce, verifier, return_to)
    try:
        url = await client.authorize_url(_callback_uri(request), state, nonce, verifier)
    except OidcError as exc:
        return _message(request, "Connexion indisponible", str(exc), 503)
    return RedirectResponse(url, status_code=303, headers=_NO_STORE)


@router.get("/auth/callback", response_model=None)
async def callback(request: Request) -> Response:
    client = _oidc(request)
    params = request.query_params
    pool = request.app.state.pool
    async with pool.acquire() as conn:
        pending = await accounts.db_take_login_request(conn, params.get("state", ""))
    # Un « state » inconnu, déjà servi ou expiré : retour qui n'est pas parti d'ici
    # (falsification de requête) ou connexion trop ancienne. Jamais accepté.
    if client is None or pending is None:
        return _message(request, "Connexion expirée",
                        "Cette connexion a expiré ou n'a pas été demandée ici. Recommencez.",
                        400)  # fmt: skip
    if params.get("error") or not params.get("code"):
        return _message(request, "Connexion annulée",
                        "Le fournisseur d'identité n'a pas validé la connexion.", 400)  # fmt: skip
    nonce, verifier, return_to = pending
    try:
        who = await client.exchange(params["code"], _callback_uri(request), verifier, nonce)
    except OidcError as exc:
        return _message(request, "Connexion refusée", str(exc), 400)
    account = await accounts.resolve_login(pool, who, request.app.state.settings.admin_email)
    async with pool.acquire() as conn:
        token = await accounts.db_create_session(conn, account.id)
    target = return_to if account.role in ("gerant", "freelance") else WAITING_PATH
    if account.role == "freelance" and return_to == "/":
        target = "/moi"
    response = RedirectResponse(target, status_code=303, headers=_NO_STORE)
    response.set_cookie(
        SESSION_COOKIE, token, max_age=accounts.SESSION_DAYS * 86400, path="/",
        # HttpOnly : aucun script ne lit la session. SameSite=Lax : le cookie ne part
        # pas avec un formulaire envoyé depuis un autre site (falsification de requête).
        httponly=True, samesite="lax",
        secure=resolve_public_base(request).startswith("https://"),
    )  # fmt: skip
    return response


@router.get(WAITING_PATH)
async def waiting(request: Request) -> HTMLResponse:
    account = request.state.account
    if account.role == "refuse":
        return _message(request, "Accès refusé", "Ce compte n'a pas accès à l'atelier.", 403)
    return _message(request, "Compte en attente",
                    f"Bonjour {account.label}. Gael doit valider votre compte avant que vous"
                    " puissiez utiliser l'atelier.")  # fmt: skip


@router.post("/auth/logout", response_model=None)
async def logout(request: Request) -> Response:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        async with request.app.state.pool.acquire() as conn:
            await accounts.db_delete_session(conn, token)
    request.state.account = None  # la page rendue ne montre plus le menu
    response = _message(request, "Déconnecté", "Vous êtes déconnecté de l'atelier.")
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response
