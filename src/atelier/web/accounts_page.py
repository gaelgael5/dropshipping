"""Page « Comptes » (gérant) et « Mon espace » (freelance)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from atelier.api.public_url import resolve_public_base
from atelier.auth import accounts
from atelier.capturers import service as capturers
from atelier.capturers.tracking import PERIOD_TZ
from atelier.pages.service import db_list_pages
from atelier.web.pushed_pages_page import STATUS_LABELS
from atelier.web.templating import templates

router = APIRouter(tags=["accounts"], default_response_class=HTMLResponse)

# Un jeton fraîchement créé n'est affiché que dans sa réponse : aucun cache ne doit en
# garder une copie rejouable.
_NO_STORE = {"Cache-Control": "no-store"}


async def _accounts_page(request: Request, error: str | None = None) -> HTMLResponse:
    async with request.app.state.pool.acquire() as conn:
        rows = await accounts.db_list_accounts(conn)
        all_capturers = await capturers.db_list_capturers(conn)
    linked = {r.capturer_id for r in rows if r.capturer_id}
    free = [c for c in all_capturers
            if not c.is_owner and c.disabled_at is None and c.id not in linked]  # fmt: skip
    context = {"accounts": rows, "free_capturers": free, "error": error}
    return templates.TemplateResponse(
        request, "accounts.html", context, status_code=400 if error else 200
    )


@router.get("/comptes")
async def show_accounts(request: Request) -> HTMLResponse:
    return await _accounts_page(request)


@router.post("/comptes/{account_id:int}/accepter", response_model=None)
async def accept(
    request: Request, account_id: int,
    capturer_id: Annotated[str, Form()] = "", new_name: Annotated[str, Form()] = "",
) -> Response:  # fmt: skip
    pool = request.app.state.pool
    try:
        if new_name.strip():
            # Nouveau capteur créé pour ce freelance. Le jeton rendu à la création n'est
            # montré à personne : le freelance crée le sien depuis son espace.
            target, _ = await capturers.resolve_create_capturer(pool, new_name)
        elif capturer_id.isdigit():
            target = int(capturer_id)
        else:
            raise accounts.AccountError("choisir un capteur, ou en nommer un nouveau")
        await accounts.resolve_accept_freelance(pool, account_id, target)
    except (accounts.AccountError, capturers.CapturerError) as exc:
        return await _accounts_page(request, str(exc))
    return RedirectResponse("/comptes", status_code=303)


@router.post("/comptes/{account_id:int}/refuser", response_model=None)
async def refuse(request: Request, account_id: int) -> Response:
    try:
        await accounts.resolve_refuse(request.app.state.pool, account_id)
    except accounts.AccountError as exc:
        return await _accounts_page(request, str(exc))
    return RedirectResponse("/comptes", status_code=303)


def _own_capturer(request: Request) -> int:
    # L'espace se borne au capteur du COMPTE CONNECTÉ, lu en base à chaque requête :
    # aucun identifiant de capteur n'est accepté de la requête, donc aucun moyen de
    # viser celui d'un autre freelance en changeant l'adresse.
    capturer_id: int | None = request.state.account.capturer_id
    if capturer_id is None:
        raise HTTPException(status_code=403)
    return capturer_id


async def _my_space(request: Request, token: str | None = None) -> HTMLResponse:
    capturer_id = _own_capturer(request)
    async with request.app.state.pool.acquire() as conn:
        capturer = await capturers.db_get_capturer(conn, capturer_id)
        pages = await db_list_pages(conn, capturer_id=capturer_id)
    context = {
        "capturer": capturer, "pages": pages, "labels": STATUS_LABELS, "tz": PERIOD_TZ,
        "token": token, "address": resolve_public_base(request),
    }  # fmt: skip
    return templates.TemplateResponse(request, "my_space.html", context, headers=_NO_STORE)


@router.get("/moi")
async def my_space(request: Request) -> HTMLResponse:
    return await _my_space(request)


@router.post("/moi/jeton")
async def my_token(request: Request) -> HTMLResponse:
    capturer_id = _own_capturer(request)
    try:
        token = await capturers.resolve_regenerate_token(request.app.state.pool, capturer_id)
    except capturers.CapturerNotFoundError:
        raise HTTPException(status_code=403) from None  # capteur désactivé par le gérant
    # Rendu direct, sans redirection : le jeton en clair n'existe que dans cette réponse.
    return await _my_space(request, token)
