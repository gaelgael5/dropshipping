"""Travaux (pages poussées et état de leur analyse), et affichage SANS DANGER d'une page
venue d'un site tiers."""

from __future__ import annotations

import asyncio
import html as html_lib

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from atelier.capturers.tracking import PERIOD_TZ
from atelier.images.store import ImageStore
from atelier.pages.analysis import db_requeue_page
from atelier.pages.service import db_get_page, db_list_pages, db_page_images
from atelier.web.templating import templates

router = APIRouter(tags=["pages"], default_response_class=HTMLResponse)

# Règle de sécurité de l'affichage. La page vient d'un site tiers et contient ses
# scripts : servie sur l'adresse de l'atelier, elle pourrait lire ses cookies et
# appeler ses routes. D'où :
# - « sandbox » sans allow-scripts ni allow-same-origin : aucun script, origine
#   opaque (ni cookie ni stockage de l'atelier accessibles) ;
# - default-src 'none' : rien n'est chargé depuis le site d'achat (ni le contacter,
#   ni révéler qui consulte) ; seules les copies stockées des images ('self').
# Ces en-têtes valent même si l'adresse du document est ouverte hors de l'iframe.
DOCUMENT_HEADERS = {
    "Content-Security-Policy": (
        "sandbox; default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline';"
        " frame-ancestors 'self'; base-uri 'none'; form-action 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def rewrite_images(document: str, images: list[tuple[str, str]]) -> str:
    """Remplace l'adresse d'origine de chaque image par sa copie stockée."""
    for source, path in images:
        local = ImageStore.url_for(path)
        # L'adresse figure brute ou échappée (&amp;) dans les attributs HTML.
        for variant in {source, html_lib.escape(source, quote=False)}:
            document = document.replace(variant, local)
    return document


STATUS_LABELS = {
    "en_attente": "en attente", "en_cours": "en cours",
    "site_non_parametre": "site non paramétré", "page_modifiee": "page modifiée",
    "annonce_creee": "annonce créée", "deja_connue": "déjà connue", "erreur": "erreur",
}  # fmt: skip


@router.get("/pages")
async def list_pages(request: Request) -> HTMLResponse:
    async with request.app.state.pool.acquire() as conn:
        pages = await db_list_pages(conn)
    context = {"pages": pages, "labels": STATUS_LABELS, "tz": PERIOD_TZ}
    return templates.TemplateResponse(request, "pushed_pages.html", context)


@router.post("/pages/{page_id:int}/analyse", response_model=None)
async def relaunch_analysis(request: Request, page_id: int) -> Response:
    async with request.app.state.pool.acquire() as conn:
        previous = await db_requeue_page(conn, page_id)
    if previous is None:
        raise HTTPException(status_code=404)
    # Une page déjà « annonce créée » relancée ne crée pas de doublon : l'URL est
    # connue, l'analyse aboutit à « déjà connue » sans rien modifier.
    request.app.state.analysis_wakeup.set()
    return Response(status_code=303, headers={"Location": "/pages"})


@router.get("/pages/{page_id:int}")
async def show_page(request: Request, page_id: int) -> HTMLResponse:
    async with request.app.state.pool.acquire() as conn:
        page = await db_get_page(conn, page_id)
        images = await db_page_images(conn, page_id) if page else []
    if page is None:
        raise HTTPException(status_code=404)
    context = {
        "page": page, "images": [ImageStore.url_for(p) for _, p in images], "tz": PERIOD_TZ,
    }  # fmt: skip
    return templates.TemplateResponse(request, "pushed_page.html", context)


@router.get("/pages/{page_id:int}/document")
async def page_document(request: Request, page_id: int) -> Response:
    async with request.app.state.pool.acquire() as conn:
        page = await db_get_page(conn, page_id)
        images = await db_page_images(conn, page_id) if page else []
    if page is None:
        raise HTTPException(status_code=404)
    store: ImageStore = request.app.state.image_store
    raw = await asyncio.to_thread(store.resolve(page.html_path).read_bytes)
    document = rewrite_images(raw.decode("utf-8", errors="replace"), images)
    return HTMLResponse(document, headers=DOCUMENT_HEADERS)
