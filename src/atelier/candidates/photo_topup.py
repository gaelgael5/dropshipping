"""Complément de photos d'un article déjà connu, quand sa page est poussée de nouveau.

Décision de Gael (22 décembre 2026) : une page repoussée pour un article déjà capturé
AJOUTE à la fiche les visuels qui lui manquent, et rien d'autre. Motif : une poussée
faite avec une ancienne extension n'avait rapporté qu'une grande photo ; repousser la
page avec l'extension à jour doit suffire à compléter la fiche, sans la supprimer.

Rien n'est retiré ni modifié : titre, prix, attributs et photos en place restent tels
quels, et l'article reste au capteur qui l'a capturé en premier. La capture par l'API
(`resolve_capture`) garde sa règle « déjà connue = rien n'est modifié » : son contrat
est publié, ce complément ne concerne que l'analyse des pages poussées.
"""

from __future__ import annotations

import asyncio
import hashlib

import asyncpg
import structlog

from atelier.candidates.capture_photos import MAX_PHOTOS, IncomingPhoto, resolve_triage_photos
from atelier.images.normalize import OUTPUT_SUFFIX
from atelier.images.photos import candidate_dir
from atelier.images.repository import db_insert_candidate_photo, db_list_candidate_photos
from atelier.images.store import ImageStore

log = structlog.get_logger(__name__)


def _file_digest(store: ImageStore, relative: str) -> str | None:
    if not store.file_exists(relative):
        return None
    return hashlib.sha256(store.resolve(relative).read_bytes()).hexdigest()


async def resolve_add_missing_photos(
    pool: asyncpg.Pool, store: ImageStore, candidate_id: int, photos: list[IncomingPhoto]
) -> int:
    """Ajoute à la candidate les visuels absents de sa fiche ; rend le nombre ajouté."""
    # Normalisation AVANT de prendre une connexion (même motif que la capture).
    triage = await resolve_triage_photos(photos)
    if not triage.prepared:
        return 0
    written: list[str] = []
    try:
        async with pool.acquire() as conn, conn.transaction():
            # Verrou sur la candidate : deux poussées simultanées de la même page
            # ajouteraient sinon chacune les mêmes photos manquantes.
            if not await conn.fetchval(
                "SELECT 1 FROM candidates WHERE id = $1 FOR UPDATE", candidate_id
            ):
                return 0
            visuals = [
                p for p in await db_list_candidate_photos(conn, candidate_id) if p.kind == "visuel"
            ]
            # Comparaison sur les octets normalisés : la normalisation est déterministe,
            # le même visuel source redonne exactement le même fichier. Une photo
            # supprimée à la main de la fiche revient donc si la page la porte encore.
            known = {
                d
                for p in visuals
                if (d := await asyncio.to_thread(_file_digest, store, p.file_path))
            }
            room = MAX_PHOTOS - len(visuals)
            for photo in triage.prepared:  # ordre de la page, après les photos en place
                digest = hashlib.sha256(photo.image.data).hexdigest()
                if digest in known or room <= 0:
                    continue
                relative = await asyncio.to_thread(
                    store.file_save, candidate_dir(candidate_id), photo.image.data, OUTPUT_SUFFIX
                )
                written.append(relative)
                await db_insert_candidate_photo(
                    conn, candidate_id, "visuel", relative, photo.image.width, photo.image.height
                )
                known.add(digest)
                room -= 1
    except BaseException:
        # Transaction annulée : les fichiers écrits ne sont référencés nulle part.
        for relative in written:
            await asyncio.to_thread(store.file_delete, relative)
        raise
    log.info("photos_completees", candidate_id=candidate_id, ajoutees=len(written))
    return len(written)
