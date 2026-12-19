"""Outils communs aux envois d'un capteur (appel de capture, page poussée).

Authentification par le jeton du capteur, lecture bornée du corps et CORS : écrits
une fois, pour que les deux routes que l'extension appelle se comportent pareil.
"""

from __future__ import annotations

from typing import Any

from fastapi import Request

from atelier.capturers.service import db_authenticate_capturer

# En-tête dédié plutôt qu'« Authorization: Bearer » : le portail qui relaie
# l'atelier retire l'en-tête Authorization du visiteur avant de le transmettre,
# le jeton n'arriverait jamais. Jamais en paramètre d'URL non plus : il finirait
# dans les journaux du proxy et l'historique du navigateur.
CAPTURE_TOKEN_HEADER = "X-Capture-Token"  # noqa: S105 — nom d'en-tête, pas un secret

# CORS ouvert, sur les seules routes de l'extension : elle les appelle depuis sa
# propre origine (chrome-extension://…) sans aucune permission d'hôte. Sans risque :
# l'authentification passe par un en-tête que seul le détenteur du jeton peut poser,
# jamais par un cookie ; une page tierce n'obtient rien de plus qu'en appel direct.
CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "POST",
    "Access-Control-Allow-Headers": f"{CAPTURE_TOKEN_HEADER}, Content-Type",
    "Access-Control-Max-Age": "600",
}


class BodyTooLargeError(Exception):
    pass


def limit_label(limit: int) -> str:
    mb = limit // (1024 * 1024)
    return f"{mb} Mo" if mb else f"{limit} octets"


async def resolve_authenticated_capturer(request: Request, presented: str | None) -> int | None:
    # Seule la table des capteurs est consultée : un jeton de capteur n'ouvre que
    # ces routes, jamais l'interface ni la surface MCP (qui ont leurs propres jetons).
    if not presented:
        return None
    async with request.app.state.pool.acquire() as conn:
        return await db_authenticate_capturer(conn, presented)


async def read_bounded_body(request: Request, limit: int) -> bytes:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise BodyTooLargeError
    # Compté aussi en lisant : un envoi par morceaux n'a pas de longueur annoncée,
    # et rien en amont (uvicorn) ne borne la taille d'un corps.
    chunks, total = [], 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            raise BodyTooLargeError
        chunks.append(chunk)
    return b"".join(chunks)


def replay(request: Request, body: bytes) -> Request:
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


# Version d'extension en dessous de laquelle un envoi est refusé avec une demande de
# mise à jour : 0.3.0 est la première qui pousse la page complète (clic droit).
MIN_EXTENSION_VERSION = "0.3.0"
UPDATE_STATUS = 426  # « Upgrade Required » : l'envoi est refusé, la cause est la version


def _version_tuple(version: str) -> tuple[int, ...] | None:
    parts = version.strip().split(".")
    return tuple(int(p) for p in parts) if all(p.isdigit() for p in parts) else None


def extension_too_old(version: str | None) -> bool:
    """Vrai si la version est absente, illisible ou antérieure au minimum."""
    current = _version_tuple(version or "")
    minimum = _version_tuple(MIN_EXTENSION_VERSION)
    return current is None or minimum is None or current < minimum


def update_message(version: str | None) -> str:
    return (
        f"Extension trop ancienne ({version or 'version inconnue'}) : installez la version"
        f" {MIN_EXTENSION_VERSION} ou plus récente, depuis la page Extension de l'atelier."
    )
