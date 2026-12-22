"""Écran « Articles » : liste à gauche, détail à droite (fusion de Candidates, Travaux et
Captures, demande de Gael du 22 décembre 2026).

Les anciennes adresses /pages et /captures redirigent ici au lieu de disparaître : elles
sont dans les favoris, les tests et les messages déjà envoyés.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from atelier.articles import repository as repo
from atelier.capturers.service import db_list_capturers
from atelier.capturers.tracking import PERIOD_TZ, period_bounds
from atelier.images.store import ImageStore
from atelier.pages.service import db_get_page, db_page_images
from atelier.web.candidate_page import candidate_context
from atelier.web.templating import templates

router = APIRouter(tags=["articles"], default_response_class=HTMLResponse)

PAGE_SIZE = 50
_CAPTURE_MESSAGES = {
    "created": "Candidate créée.",
    "existing": "Cet article était déjà capturé : voici sa candidate.",
}


@dataclass(frozen=True)
class ListFilters:
    """Filtres saisis (gardés tels quels pour l'URL) et leur traduction en requête."""

    start: str = ""
    end: str = ""
    capturer: str = ""
    query: repo.ArticleFilters = field(default_factory=repo.ArticleFilters)
    error: str | None = None

    def qs(self, **extra: object) -> str:
        params = {k: v for k, v in (("start", self.start), ("end", self.end),
                                    ("capturer", self.capturer)) if v}  # fmt: skip
        params.update({k: str(v) for k, v in extra.items() if v is not None})
        return urlencode(params)


def parse_filters(start: str, end: str, capturer: str) -> ListFilters:
    # Sans période, TOUT l'historique : l'ancien défaut « mois en cours » de Captures
    # ferait disparaître de la liste les articles plus anciens.
    try:
        start_d = date.fromisoformat(start) if start else None
        end_d = date.fromisoformat(end) if end else None
        capturer_id = int(capturer) if capturer else None
    except ValueError:
        return ListFilters(error="Filtre invalide : tous les articles sont affichés.")
    swapped = bool(start_d and end_d and start_d > end_d)
    if swapped:
        start_d, end_d, start, end = end_d, start_d, end, start
    low = period_bounds(start_d, start_d)[0] if start_d else None
    high = period_bounds(end_d, end_d)[1] if end_d else None
    error = "Dates inversées : période remise dans l'ordre." if swapped else None
    return ListFilters(start, end, capturer, repo.ArticleFilters(capturer_id, low, high), error)


async def _rows(request: Request, filters: ListFilters, before: int | None) -> dict[str, object]:
    # Une ligne de plus que la page : sa présence dit s'il reste une suite.
    async with request.app.state.pool.acquire() as conn:
        rows = await repo.db_list_articles(conn, filters.query, before, PAGE_SIZE + 1)
    page = rows[:PAGE_SIZE]
    next_before = page[-1].id if len(rows) > PAGE_SIZE else None
    return {"rows": page, "next_before": next_before, "filters": filters}


async def page_detail_context(request: Request, page_id: int) -> dict[str, object]:
    async with request.app.state.pool.acquire() as conn:
        page = await db_get_page(conn, page_id)
        images = await db_page_images(conn, page_id) if page else []
    if page is None:
        raise HTTPException(status_code=404)
    return {"page": page, "images": [ImageStore.url_for(p) for _, p in images]}


async def render_articles(
    request: Request, filters: ListFilters, selection: tuple[str, int] | None = None,
    extra: dict[str, object] | None = None, status_code: int = 200,
) -> HTMLResponse:  # fmt: skip
    context: dict[str, object] = await _rows(request, filters, None)
    async with request.app.state.pool.acquire() as conn:
        context["orphans"] = await repo.db_list_orphan_pages(conn, filters.query)
        context["counts"] = await repo.db_count_by_capturer(conn, filters.query)
        context["capturers"] = await db_list_capturers(conn)
    today = datetime.now(PERIOD_TZ).date()
    context["month"] = {"start": today.replace(day=1).isoformat(), "end": today.isoformat()}
    context["selected"] = selection
    if selection is not None:
        kind, ident = selection
        try:
            context.update(
                await candidate_context(request, ident) if kind == "c"
                else await page_detail_context(request, ident)
            )  # fmt: skip
        except HTTPException:
            # Article supprimé entre-temps (lien ancien) : la liste reste utilisable.
            context["selected"] = None
            context["detail_missing"] = True
    context.update(extra or {})
    return templates.TemplateResponse(request, "articles.html", context, status_code=status_code)


@router.get("/")
async def show_articles(
    request: Request,
    start: Annotated[str, Query()] = "",
    end: Annotated[str, Query()] = "",
    capturer: Annotated[str, Query()] = "",
    c: Annotated[int | None, Query(gt=0)] = None,
    p: Annotated[int | None, Query(gt=0)] = None,
    capture: Annotated[str | None, Query()] = None,
    highlight: Annotated[int | None, Query()] = None,
) -> HTMLResponse:
    # « highlight » : redirection après une capture par URL, qui ouvre la candidate.
    c = c or highlight
    selection = ("c", c) if c else (("p", p) if p else None)
    return await render_articles(
        request, parse_filters(start, end, capturer), selection,
        {"flash": _CAPTURE_MESSAGES.get(capture or "")},
    )  # fmt: skip


@router.get("/articles/rows")
async def show_more_rows(
    request: Request,
    before: Annotated[int, Query(gt=0)],
    start: Annotated[str, Query()] = "",
    end: Annotated[str, Query()] = "",
    capturer: Annotated[str, Query()] = "",
) -> HTMLResponse:
    context = await _rows(request, parse_filters(start, end, capturer), before)
    return templates.TemplateResponse(request, "_article_rows.html", context)


@router.get("/articles/c/{candidate_id}")
async def candidate_panel(request: Request, candidate_id: int) -> HTMLResponse:
    context = await candidate_context(request, candidate_id)
    return templates.TemplateResponse(request, "_candidate_detail.html", context)


@router.get("/articles/p/{page_id}")
async def page_panel(request: Request, page_id: int) -> HTMLResponse:
    context = await page_detail_context(request, page_id)
    return templates.TemplateResponse(request, "_page_detail.html", context)


@router.get("/pages", response_model=None)
async def old_pages_list() -> Response:
    return RedirectResponse("/", status_code=303)


@router.get("/captures", response_model=None)
async def old_captures(
    start: Annotated[str, Query()] = "",
    end: Annotated[str, Query()] = "",
    capturer: Annotated[str, Query()] = "",
) -> Response:
    # L'ancien écran s'ouvrait sur le mois en cours (période de rémunération) : la
    # redirection le garde, pour qu'un favori « Captures » montre toujours ce mois-là.
    today = datetime.now(PERIOD_TZ).date()
    filters = ListFilters(start or today.replace(day=1).isoformat(), end or today.isoformat(),
                          capturer)  # fmt: skip
    return RedirectResponse(f"/?{filters.qs()}", status_code=303)


async def article_location(request: Request, page_id: int) -> str:
    """Où revenir après une relance sur une page : sa fiche si elle en a une."""
    async with request.app.state.pool.acquire() as conn:
        page = await db_get_page(conn, page_id)
    if page is None:
        return "/"
    return f"/?c={page.candidate_id}" if page.candidate_id else f"/?p={page.id}"
