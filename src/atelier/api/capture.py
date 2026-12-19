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
from atelier.candidates.capture import CaptureResult, resolve_capture
from atelier.candidates.capture_payload import CaptureRequestError, parse_capture_details
from atelier.candidates.capture_photos import MAX_PHOTOS, IncomingPhoto
from atelier.candidates.url_normalizer import InvalidUrlError

log = structlog.get_logger(__name__)

router = APIRouter(prefix="/api", tags=["api"])

# 30 photos de quelques centaines de Ko suffisent largement ; 64 Mo laissent de la
# marge pour des visuels lourds sans laisser un appel occuper la mémoire du serveur.
MAX_BODY_BYTES = 64 * 1024 * 1024
# Au-delà de MAX_PHOTOS, les photos sont refusées une à une ; ce plafond-ci ne sert
# qu'à borner le travail du lecteur de formulaire.
_MAX_FORM_FILES = 200
CAPTURE_FIELD = "capture"
PHOTOS_FIELD = "photos"


_BodyTooLarge = BodyTooLargeError


def _limit_label() -> str:
    return limit_label(MAX_BODY_BYTES)


async def _read_bounded_body(request: Request) -> bytes:
    # MAX_BODY_BYTES lu à l'appel (et non figé à l'import) : les tests le réduisent.
    return await read_bounded_body(request, MAX_BODY_BYTES)


async def _parse_multipart(request: Request, body: bytes) -> tuple[Any, list[IncomingPhoto]]:
    # max_part_size explicite : le défaut de Starlette (1 Mo par champ texte) ferait
    # échouer les captures dont les données brutes de la page sont volumineuses.
    async with replay(request, body).form(
        max_files=_MAX_FORM_FILES, max_part_size=MAX_BODY_BYTES
    ) as form:
        meta = form.get(CAPTURE_FIELD)
        if not isinstance(meta, str):
            raise CaptureRequestError(f"partie « {CAPTURE_FIELD} » (JSON) absente")
        photos = [
            IncomingPhoto(item.filename or f"photo-{i}", await item.read())
            for i, item in enumerate(form.getlist(PHOTOS_FIELD))
            if isinstance(item, UploadFile)
        ]
    return json.loads(meta), photos


def _response(result: CaptureResult) -> JSONResponse:
    # Les quatre premières clés sont celles du raccourci du téléphone : elles ne
    # changent ni de nom ni de sens (contrat publié).
    if result.created:
        message = "Candidate créée"
    else:
        by = f" par {result.first_capturer}" if result.first_capturer else ""
        message = f"Déjà capturée{by} : rien n'a été modifié, les photos n'ont pas été traitées"
    body = {
        "candidate_id": result.candidate_id,
        "title": result.title,
        "created": result.created,
        "message": message,
        "first_captured_by": None if result.created else result.first_capturer,
        "saved_fields": result.saved_fields,
        "ignored_fields": [{"field": i.field, "reason": i.reason} for i in result.ignored_fields],
        "photos": {
            "processed": result.created,
            "accepted": [
                {"index": p.index, "photo_id": p.photo_id} for p in result.accepted_photos
            ],
            "rejected": [r.as_json() for r in result.rejected_photos],
            "duplicates": [d.as_json() for d in result.duplicate_photos],
        },
    }
    return JSONResponse(body, status_code=201 if result.created else 200)


_CORS = CORS_HEADERS


@router.options("/capture")
async def capture_preflight() -> Response:
    return Response(status_code=204, headers=_CORS)


@router.post("/capture")
async def create_capture(
    request: Request,
    x_capture_token: Annotated[str | None, Header(alias=CAPTURE_TOKEN_HEADER)] = None,
) -> JSONResponse:
    response = await _create_capture(request, x_capture_token)
    # Sur TOUTES les réponses, refus compris : sans cet en-tête, le navigateur
    # masquerait un 401 à l'extension, qui ne pourrait pas dire « jeton refusé ».
    response.headers["Access-Control-Allow-Origin"] = "*"
    return response


async def _create_capture(request: Request, x_capture_token: str | None) -> JSONResponse:
    # Le jeton est vérifié AVANT de lire le corps : un appel non authentifié reçoit
    # la même réponse quelle que soit l'URL, sans rien révéler de ce qui est connu.
    # Absent, inconnu ou désactivé : même réponse, pour ne pas dire à un tiers qu'un
    # jeton volé a existé ni qu'il vient d'être coupé.
    capturer_id = await resolve_authenticated_capturer(request, x_capture_token)
    if capturer_id is None:
        log.info("capture_refusee", raison="jeton absent, inconnu ou désactivé")
        return JSONResponse({"error": "jeton de capture absent ou invalide"}, status_code=401)
    try:
        body = await _read_bounded_body(request)
        if request.headers.get("content-type", "").startswith("multipart/form-data"):
            raw, photos = await _parse_multipart(request, body)
        else:
            raw, photos = json.loads(body), []
        details = parse_capture_details(raw)
    except _BodyTooLarge:
        log.info("capture_refusee", raison="corps trop volumineux", capteur_id=capturer_id)
        return JSONResponse(
            {"error": f"capture trop volumineuse : {_limit_label()} au plus par envoi"},
            status_code=413,
        )
    except (json.JSONDecodeError, UnicodeDecodeError, MultiPartException, CaptureRequestError):
        return JSONResponse(
            {"error": 'corps attendu : {"url": "https://..."}, en JSON ou dans la partie'
             f' « {CAPTURE_FIELD} » d\'un envoi multipart (photos : « {PHOTOS_FIELD} »,'
             f" {MAX_PHOTOS} au plus)"},
            status_code=422,
        )  # fmt: skip
    # Seules les extensions déclarent une version (le raccourci du téléphone n'en
    # envoie pas) : une extension trop ancienne est invitée à se mettre à jour.
    if details.extension_version is not None and extension_too_old(details.extension_version):
        return JSONResponse({"error": update_message(details.extension_version)}, UPDATE_STATUS)
    try:
        result = await resolve_capture(
            request.app.state.pool, request.app.state.image_store, capturer_id, details, photos
        )
    except InvalidUrlError as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    return _response(result)
