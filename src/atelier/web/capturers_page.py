"""Écran des capteurs : liste, création et régénération (jeton affiché une fois), désactivation."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from atelier.capturers import service
from atelier.web.templating import templates

router = APIRouter(tags=["capturers"], default_response_class=HTMLResponse)

# Un jeton fraîchement créé n'est affiché que dans cette réponse : aucun cache
# (navigateur, relais) ne doit en garder une copie rejouable.
_NO_STORE = {"Cache-Control": "no-store"}


def _sentence(exc: Exception) -> str:
    msg = str(exc)
    return f"{msg[:1].upper()}{msg[1:]}."


def _token_shown(request: Request, name: str, token: str, regenerated: bool) -> HTMLResponse:
    # Rendu direct, sans redirection : le jeton en clair ne passe jamais par une URL
    # ni par la base, il n'existe que dans cette réponse.
    context = {"name": name, "token": token, "regenerated": regenerated}
    return templates.TemplateResponse(request, "_capturer_token.html", context, headers=_NO_STORE)


@router.get("/capturers")
async def show_capturers(request: Request) -> HTMLResponse:
    async with request.app.state.pool.acquire() as conn:
        capturers = await service.db_list_capturers(conn)
    return templates.TemplateResponse(
        request, "capturers.html", {"capturers": capturers}, headers=_NO_STORE
    )


@router.get("/capturers/new")
async def new_capturer_form(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "_capturer_form.html", {"name": ""})


@router.post("/capturers")
async def add_capturer(request: Request, name: Annotated[str, Form()] = "") -> HTMLResponse:
    try:
        _, token = await service.resolve_create_capturer(request.app.state.pool, name)
    except service.CapturerError as exc:
        # Erreur rendue en 200 : HTMX n'insère pas une réponse 4xx par défaut, et le
        # formulaire doit rester ouvert avec son message.
        return templates.TemplateResponse(
            request, "_capturer_form.html", {"name": name, "error": _sentence(exc)}
        )
    return _token_shown(request, name.strip(), token, regenerated=False)


@router.post("/capturers/{capturer_id:int}/token")
async def regenerate_token(request: Request, capturer_id: int) -> HTMLResponse:
    pool = request.app.state.pool
    try:
        token = await service.resolve_regenerate_token(pool, capturer_id)
    except service.CapturerNotFoundError:
        raise HTTPException(status_code=404) from None
    async with pool.acquire() as conn:
        capturer = await service.db_get_capturer(conn, capturer_id)
    if capturer is None:  # supprimé entre les deux lectures : rien à afficher
        raise HTTPException(status_code=404)
    return _token_shown(request, capturer.name, token, regenerated=True)


@router.post("/capturers/{capturer_id:int}/disable", response_model=None)
async def disable_capturer(request: Request, capturer_id: int) -> Response:
    async with request.app.state.pool.acquire() as conn:
        if not await service.db_disable_capturer(conn, capturer_id):
            raise HTTPException(status_code=404)
    # Envoyé par HTMX : HX-Redirect recharge la liste.
    return Response(status_code=204, headers={"HX-Redirect": "/capturers"})
