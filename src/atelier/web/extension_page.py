"""Page « Extension » : télécharger le paquet, et la procédure à transmettre au freelance.

Ouverte au gérant et aux freelances connectés (décision du 20 décembre 2026) : un
freelance y installe l'extension, puis crée son jeton depuis « Mon espace ».
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from atelier.api.capturer_upload import MIN_EXTENSION_VERSION
from atelier.api.public_url import resolve_public_base
from atelier.extension_package import (
    ExtensionMissingError,
    extension_dir,
    file_build_zip,
    file_read_version,
    package_name,
)
from atelier.web.templating import templates

router = APIRouter(tags=["extension"], default_response_class=HTMLResponse)


@router.get("/extension")
async def show_extension(request: Request) -> HTMLResponse:
    try:
        version: str | None = await asyncio.to_thread(file_read_version, extension_dir())
    except ExtensionMissingError:
        version = None
    context = {
        "version": version,
        "minimum": MIN_EXTENSION_VERSION,
        # L'adresse que l'extension doit appeler : la publique si elle est réglée,
        # sinon celle par laquelle Gael consulte la page.
        "address": resolve_public_base(request),
    }
    return templates.TemplateResponse(request, "extension.html", context)


@router.get("/extension/download", response_model=None)
async def download_extension() -> Response:
    root = extension_dir()
    try:
        version = await asyncio.to_thread(file_read_version, root)
        data = await asyncio.to_thread(file_build_zip, root)
    except ExtensionMissingError:
        raise HTTPException(status_code=404) from None
    return Response(
        data,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{package_name(version)}"'},
    )
