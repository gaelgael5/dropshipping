from __future__ import annotations

import json
from typing import Annotated, Any

import structlog
from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse, Response
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException

from atelier.candidates.capture import CaptureResult, resolve_capture
from atelier.candidates.capture_payload import CaptureRequestError, parse_capture_details
from atelier.candidates.capture_photos import MAX_PHOTOS, IncomingPhoto
from atelier.candidates.url_normalizer import InvalidUrlError
from atelier.capturers.service import db_authenticate_capturer

log = structlog.get_logger(__name__)

router = APIRouter(prefix="/api", tags=["api"])

# En-tête dédié plutôt qu'« Authorization: Bearer » : le portail qui relaie
# l'atelier retire l'en-tête Authorization du visiteur avant de le transmettre,
# le jeton n'arriverait jamais. Jamais en paramètre d'URL non plus : il finirait
# dans les journaux du proxy et l'historique du navigateur (interdit du ticket).
CAPTURE_TOKEN_HEADER = "X-Capture-Token"  # noqa: S105 — nom d'en-tête, pas un secret

# 30 photos de quelques centaines de Ko suffisent largement ; 64 Mo laissent de la
# marge pour des visuels lourds sans laisser un appel occuper la mémoire du serveur.
MAX_BODY_BYTES = 64 * 1024 * 1024
# Au-delà de MAX_PHOTOS, les photos sont refusées une à une ; ce plafond-ci ne sert
# qu'à borner le travail du lecteur de formulaire.
_MAX_FORM_FILES = 200
CAPTURE_FIELD = "capture"
PHOTOS_FIELD = "photos"


class _BodyTooLarge(Exception):
    pass


def _limit_label() -> str:
    mb = MAX_BODY_BYTES // (1024 * 1024)
    return f"{mb} Mo" if mb else f"{MAX_BODY_BYTES} octets"


async def _authenticated_capturer(request: Request, presented: str | None) -> int | None:
    # Seule la table des capteurs est consultée : un jeton de capteur n'ouvre que
    # cet appel, jamais l'interface ni la surface MCP (qui ont leurs propres jetons).
    if not presented:
        return None
    async with request.app.state.pool.acquire() as conn:
        return await db_authenticate_capturer(conn, presented)


async def _read_bounded_body(request: Request) -> bytes:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        raise _BodyTooLarge
    # Compté aussi en lisant : un envoi par morceaux n'a pas de longueur annoncée,
    # et rien en amont (uvicorn) ne borne la taille d'un corps.
    chunks, total = [], 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > MAX_BODY_BYTES:
            raise _BodyTooLarge
        chunks.append(chunk)
    return b"".join(chunks)


def _replay(request: Request, body: bytes) -> Request:
    # Le corps déjà lu est rejoué à une requête neuve pour le lecteur de formulaire
    # de Starlette, plutôt que d'écrire dans ses attributs privés.
    sent = False

    async def receive() -> dict[str, Any]:
        nonlocal sent
        if sent:
            return {"type": "http.disconnect"}
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    return Request(request.scope, receive)


async def _parse_multipart(request: Request, body: bytes) -> tuple[Any, list[IncomingPhoto]]:
    # max_part_size explicite : le défaut de Starlette (1 Mo par champ texte) ferait
    # échouer les captures dont les données brutes de la page sont volumineuses.
    async with _replay(request, body).form(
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


# CORS ouvert, sur CET appel seulement : l'extension l'appelle depuis sa propre
# origine (chrome-extension://…) sans aucune permission d'hôte, ce qui lui évite
# de demander l'accès à des sites. Sans risque ici : l'authentification passe par
# un en-tête que seul le détenteur du jeton peut poser, jamais par un cookie, donc
# une page tierce n'obtient rien de plus qu'avec un appel direct.
_CORS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "POST",
    "Access-Control-Allow-Headers": f"{CAPTURE_TOKEN_HEADER}, Content-Type",
    "Access-Control-Max-Age": "600",
}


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
    capturer_id = await _authenticated_capturer(request, x_capture_token)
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
    try:
        result = await resolve_capture(
            request.app.state.pool, request.app.state.image_store, capturer_id, details, photos
        )
    except InvalidUrlError as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    return _response(result)
