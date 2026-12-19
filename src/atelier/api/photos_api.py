"""Dépôt d'un visuel par l'API, pour un agent connecté à la surface MCP.

Les images ne passent jamais par un appel d'outil (ticket Surface MCP) : l'outil
get_photo_upload_url rend l'adresse de cette route, que l'agent appelle avec la
MÊME accréditation que /mcp (clef d'API ou jeton OAuth). La route de l'interface
(/candidates/{id}/photos) n'en vérifie aucune : elle ne doit pas servir aux agents.
"""

from __future__ import annotations

from typing import Annotated

import structlog
from fastapi import APIRouter, File, Header, Request, UploadFile
from fastapi.responses import JSONResponse

from atelier.api.mcp_route import API_KEY_HEADER
from atelier.connectors.auth import resolve_authenticate
from atelier.images.normalize import MAX_UPLOAD_BYTES, InvalidImageError
from atelier.images.photos import CandidateNotFoundError, resolve_add_candidate_photo

log = structlog.get_logger(__name__)

router = APIRouter(prefix="/api", tags=["api"])


@router.post("/candidates/{candidate_id}/photos")
async def upload_photo(
    request: Request,
    candidate_id: int,
    file: Annotated[UploadFile, File()],
    authorization: Annotated[str | None, Header()] = None,
    x_api_key: Annotated[str | None, Header(alias=API_KEY_HEADER)] = None,
) -> JSONResponse:
    scheme, _, bearer = (authorization or "").partition(" ")
    raw = bearer.strip() if scheme.lower() == "bearer" else (x_api_key or "").strip()
    who = await resolve_authenticate(request.app.state.pool, raw) if raw else None
    if who is None:
        return JSONResponse({"error": "authentification requise"}, status_code=401)
    # Lecture plafonnée : un fichier trop gros est refusé sans être chargé en entier.
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    try:
        photo = await resolve_add_candidate_photo(
            request.app.state.pool, request.app.state.image_store, candidate_id, data
        )
    except InvalidImageError as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    except CandidateNotFoundError:
        return JSONResponse({"error": f"candidate n° {candidate_id} introuvable"}, status_code=404)
    log.info("photo_deposee_par_api", candidate_id=candidate_id, appelant=who.label)
    return JSONResponse(
        {"photo_id": photo.id, "candidate_id": candidate_id, "kind": photo.kind},
        status_code=201,
    )
