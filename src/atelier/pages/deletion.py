"""Suppression d'une page poussée qui n'a pas donné d'article (demande de Gael, 22/12/2026).

Seules les pages « à traiter » (sans article) se suppriment : une page liée à un
article est sa provenance (pages source de la fiche, complétion IA), la retirer
effacerait la trace d'où viennent les informations. Une page en cours d'analyse
ou de complétion est refusée aussi : le travailleur la relirait après coup.
"""

from __future__ import annotations

import asyncio

import asyncpg
import structlog

from atelier.images.store import ImageStore

log = structlog.get_logger(__name__)


class PageNotFoundError(LookupError):
    pass


class PageNotDeletableError(ValueError):
    """Message montrable tel quel."""


async def resolve_delete_page(pool: asyncpg.Pool, store: ImageStore, page_id: int) -> None:
    async with pool.acquire() as conn, conn.transaction():
        page = await conn.fetchrow(
            "SELECT html_path, candidate_id, analysis_status, completion_status"
            " FROM pushed_pages WHERE id = $1 FOR UPDATE",
            page_id,
        )
        if page is None:
            raise PageNotFoundError(page_id)
        if page["candidate_id"] is not None:
            raise PageNotDeletableError("Cette page a donné un article : elle reste sa source.")
        if "en_cours" in (page["analysis_status"], page["completion_status"]):
            raise PageNotDeletableError("Analyse en cours : réessayez dans un instant.")
        images = await conn.fetch(
            "DELETE FROM pushed_page_images WHERE page_id = $1 RETURNING file_path", page_id
        )
        await conn.execute("DELETE FROM pushed_pages WHERE id = $1", page_id)
    # Fichiers supprimés APRÈS la validation : si la transaction avait échoué, les
    # lignes resteraient et pointeraient vers des fichiers disparus.
    paths = [page["html_path"], *(r["file_path"] for r in images)]
    await asyncio.to_thread(_delete_files, store, paths)
    log.info("page_supprimee", page_id=page_id, fichiers=len(paths))


def _delete_files(store: ImageStore, paths: list[str]) -> None:
    for path in paths:
        store.file_delete(path)
    # Le répertoire (empreinte du document) peut être partagé avec la même page
    # poussée par un autre capteur : on ne le retire que s'il est vide.
    try:
        store.resolve(paths[0]).parent.rmdir()
    except OSError:
        pass
