"""Réception d'une page poussée par l'extension (clic droit → « Pousser sur le site »).

Stocke la page et ses images, rien d'autre : aucune candidate n'est créée ici.
"""

from __future__ import annotations

import json
from typing import Annotated, Any

import structlog
from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse, Response
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException

from atelier.api.capturer_upload import (
    CAPTURE_TOKEN_HEADER,
    CORS_HEADERS,
    UPDATE_STATUS,
    BodyTooLargeError,
    extension_too_old,
    limit_label,
    read_bounded_body,
    replay,
    resolve_authenticated_capturer,
    update_message,
)
from atelier.pages.service import (
    MAX_PAGE_BYTES,
    MAX_PAGE_IMAGES,
    IncomingImage,
    PushRefusedError,
    resolve_store_pushed_page,
)

log = structlog.get_logger(__name__)

router = APIRouter(prefix="/api", tags=["api"])

# Page (10 Mo au plus) + toutes ses images : 100 Mo bornent un envoi sans gêner
# une page produit ordinaire (quelques Mo d'images).
MAX_PUSH_BYTES = 100 * 1024 * 1024
META_FIELD, HTML_FIELD, IMAGES_FIELD = "page", "html", "images"


class _BadPush(ValueError):
    pass


def _json(body: dict[str, Any], status: int) -> JSONResponse:
    # Sur TOUTES les réponses, refus compris : sinon le navigateur masquerait un 401
    # à l'extension, qui ne pourrait pas afficher « jeton refusé ».
    return JSONResponse(body, status_code=status, headers={"Access-Control-Allow-Origin": "*"})


def _text(meta: dict[str, Any], key: str, max_len: int) -> str | None:
    value = meta.get(key)
    return value[:max_len] if isinstance(value, str) and value.strip() else None


async def _parse(
    request: Request, body: bytes
) -> tuple[dict[str, Any], bytes, list[IncomingImage]]:
    async with replay(request, body).form(
        max_files=MAX_PAGE_IMAGES + 50, max_part_size=1024 * 1024
    ) as form:
        raw_meta, html = form.get(META_FIELD), form.get(HTML_FIELD)
        if not isinstance(raw_meta, str) or not isinstance(html, UploadFile):
            raise _BadPush(
                f"parties « {META_FIELD} » (JSON) et « {HTML_FIELD} » (fichier) attendues"
            )
        meta = json.loads(raw_meta)
        if not isinstance(meta, dict) or not isinstance(meta.get("url"), str):
            raise _BadPush("« url » de la page attendue")
        sources = meta.get("images") or []
        files = [f for f in form.getlist(IMAGES_FIELD) if isinstance(f, UploadFile)]
        if not isinstance(sources, list) or len(sources) != len(files):
            raise _BadPush("une adresse d'origine par image attendue (« images » du JSON)")
        images = [
            IncomingImage(i, str(src)[:2000], await f.read())
            for i, (src, f) in enumerate(zip(sources, files, strict=True))
        ]
        return meta, await html.read(), images


@router.options("/pages")
async def pages_preflight() -> Response:
    return Response(status_code=204, headers=CORS_HEADERS)


@router.post("/pages")
async def push_page(
    request: Request,
    x_capture_token: Annotated[str | None, Header(alias=CAPTURE_TOKEN_HEADER)] = None,
) -> JSONResponse:
    # Jeton vérifié AVANT de lire le corps ; absent, inconnu ou désactivé : même réponse.
    capturer_id = await resolve_authenticated_capturer(request, x_capture_token)
    if capturer_id is None:
        log.info("page_refusee", raison="jeton absent, inconnu ou désactivé")
        return _json({"error": "jeton de capture absent ou invalide"}, 401)
    try:
        body = await read_bounded_body(request, MAX_PUSH_BYTES)
        meta, html, images = await _parse(request, body)
    except BodyTooLargeError:
        return _json(
            {"error": f"envoi trop volumineux : {limit_label(MAX_PUSH_BYTES)} au plus"}, 413
        )
    except (json.JSONDecodeError, UnicodeDecodeError, MultiPartException, _BadPush) as exc:
        return _json({"error": str(exc) or "envoi illisible"}, 422)
    version = _text(meta, "extension_version", 50)
    if extension_too_old(version):
        # Refus explicite plutôt qu'un stockage silencieux : une vieille extension
        # n'envoie pas ce que l'analyse attend, et la personne doit le savoir.
        return _json({"error": update_message(version)}, UPDATE_STATUS)
    try:
        result = await resolve_store_pushed_page(
            request.app.state.pool, request.app.state.image_store, capturer_id, meta["url"],
            _text(meta, "title", 500), _text(meta, "extension_version", 50), html, images,
        )  # fmt: skip
    except PushRefusedError as exc:
        status = 413 if len(html) > MAX_PAGE_BYTES else 422
        return _json({"error": str(exc)}, status)
    if result.created:
        request.app.state.analysis_wakeup.set()
    message = (
        f"Page reçue, {len(result.accepted)} image(s)"
        if result.created
        else "Page déjà reçue : rien n'a été stocké une seconde fois"
    )
    return _json(
        {
            "page_id": result.page_id,
            "created": result.created,
            "message": message,
            "images": {
                "accepted": result.accepted,
                "rejected": result.rejected,
                "duplicates": result.duplicates,
            },
        },
        201 if result.created else 200,
    )
