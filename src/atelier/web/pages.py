from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from atelier.candidates.capture import resolve_capture_url
from atelier.candidates.url_normalizer import InvalidUrlError
from atelier.capturers.service import db_get_owner_id
from atelier.web.articles_page import parse_filters, render_articles

router = APIRouter(tags=["pages"], default_response_class=HTMLResponse)


@router.post("/capture", response_model=None)
async def submit_capture(request: Request, url: Annotated[str, Form()] = "") -> Response:
    pool = request.app.state.pool
    # L'interface n'est ouverte qu'au propriétaire (les jetons de capteur n'y donnent
    # pas accès) : une capture saisie ici est donc la sienne.
    async with pool.acquire() as conn:
        owner_id = await db_get_owner_id(conn)
    try:
        result = await resolve_capture_url(pool, owner_id, url)
    except InvalidUrlError as exc:
        return await render_articles(
            request, parse_filters("", "", ""), None,
            {"error": str(exc), "submitted": url}, status_code=422,
        )  # fmt: skip
    # Redirection après POST : recharger la page ne renvoie pas le formulaire.
    outcome = "created" if result.created else "existing"
    return RedirectResponse(f"/?capture={outcome}&c={result.candidate_id}", status_code=303)
