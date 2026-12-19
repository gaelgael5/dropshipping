"""Annonce par plateforme sur la fiche, et page des plateformes de vente."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response

from atelier.listings import drafting, platforms
from atelier.providers.base import ProviderClient
from atelier.providers.registry import ProviderSettings, resolve_client
from atelier.web.templating import templates

router = APIRouter(tags=["listings"], default_response_class=HTMLResponse)


def _sentence(exc: Exception) -> str:
    msg = str(exc)
    return f"{msg[:1].upper()}{msg[1:]}."


async def listing_context(
    request: Request, candidate_id: int, slug: str | None = None, **extra: Any
) -> dict[str, Any]:
    async with request.app.state.pool.acquire() as conn:
        all_platforms = await platforms.db_list_platforms(conn)
        current = next((p for p in all_platforms if p.slug == slug), None)
        current = current or (all_platforms[0] if all_platforms else None)
        listing = (
            await drafting.db_get_listing(conn, candidate_id, current.slug) if current else None
        )
    return {
        "candidate_id": candidate_id, "platforms": all_platforms, "platform": current,
        "listing": listing or {}, "listing_error": None, "listing_ok": None,
        "needs_confirmation": False, **extra,
    }  # fmt: skip


async def _fragment(request: Request, candidate_id: int, slug: str, **extra: Any) -> HTMLResponse:
    context = await listing_context(request, candidate_id, slug, **extra)
    return templates.TemplateResponse(request, "_listing.html", context)


@router.get("/candidates/{candidate_id}/listing")
async def show_listing(
    request: Request, candidate_id: int, platform: Annotated[str, Query()] = ""
) -> HTMLResponse:
    return await _fragment(request, candidate_id, platform)


async def _platform_or_404(request: Request, slug: str) -> platforms.Platform:
    async with request.app.state.pool.acquire() as conn:
        found = await platforms.db_get_platform(conn, slug)
    if found is None:
        raise HTTPException(status_code=404)
    return found


@router.post("/candidates/{candidate_id}/listing/{slug}")
async def save_listing(
    request: Request, candidate_id: int, slug: str,
    title: Annotated[str, Form()] = "", description: Annotated[str, Form()] = "",
) -> HTMLResponse:  # fmt: skip
    platform = await _platform_or_404(request, slug)
    try:
        await drafting.resolve_save_listing(
            request.app.state.pool, candidate_id, platform, title, description
        )
    except drafting.DraftRefusedError as exc:
        return await _fragment(request, candidate_id, slug, listing_error=_sentence(exc))
    return await _fragment(request, candidate_id, slug, listing_ok="Texte enregistré.")


@router.post("/candidates/{candidate_id}/listing/{slug}/draft")
async def draft_listing(
    request: Request, candidate_id: int, slug: str, confirm: Annotated[str, Form()] = ""
) -> HTMLResponse:
    await _platform_or_404(request, slug)
    pool, cipher = request.app.state.pool, request.app.state.secret_cipher

    async def client_for(settings: ProviderSettings) -> ProviderClient:
        return await resolve_client(pool, cipher, settings)

    try:
        await drafting.resolve_draft(pool, client_for, candidate_id, slug, confirm == "1")
    except drafting.NeedsConfirmationError:
        return await _fragment(request, candidate_id, slug, needs_confirmation=True)
    except drafting.DraftRefusedError as exc:
        # Échec : la candidate est inchangée (rien n'est écrit avant une sortie conforme).
        return await _fragment(request, candidate_id, slug, listing_error=_sentence(exc))
    return await _fragment(
        request,
        candidate_id,
        slug,
        listing_ok="Proposition rédigée : relisez et modifiez à votre guise.",
    )


@router.get("/platforms")
async def show_platforms(request: Request, error: str | None = None) -> HTMLResponse:
    async with request.app.state.pool.acquire() as conn:
        items = await platforms.db_list_platforms(conn)
    return templates.TemplateResponse(
        request, "platforms.html", {"platforms": items, "error": error}
    )


@router.post("/platforms", response_model=None)
async def add_platform(
    request: Request,
    slug: Annotated[str, Form()] = "", label: Annotated[str, Form()] = "",
    title_max: Annotated[str, Form()] = "", description_max: Annotated[str, Form()] = "",
) -> Response:  # fmt: skip
    try:
        await platforms.resolve_add_platform(
            request.app.state.pool, slug, label, title_max, description_max
        )
    except platforms.PlatformError as exc:
        return await show_platforms(request, error=_sentence(exc))
    return Response(status_code=303, headers={"Location": "/platforms"})


@router.post("/platforms/{slug}/delete", response_model=None)
async def delete_platform(request: Request, slug: str) -> Response:
    try:
        if not await platforms.resolve_delete_platform(request.app.state.pool, slug):
            raise HTTPException(status_code=404)
    except platforms.PlatformError as exc:
        return await show_platforms(request, error=_sentence(exc))
    return Response(status_code=303, headers={"Location": "/platforms"})
