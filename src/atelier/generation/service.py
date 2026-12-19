"""Demander, relancer et rejouer une génération de photo portée."""

from __future__ import annotations

from dataclasses import dataclass

import asyncpg
import structlog

from atelier.candidates.repository import _Conn
from atelier.generation import repository as repo
from atelier.generation.order import db_get_order

log = structlog.get_logger(__name__)


class GenerationRequestError(ValueError):
    """Demande refusée, au message montrable tel quel (ce qui manque)."""


@dataclass(frozen=True)
class GenerationForm:
    """Ce que le formulaire propose : visuels, références et valeurs préremplies."""

    visuals: list[tuple[int, str]]  # (id, chemin)
    references: list[tuple[int, str]]  # (id, libellé)
    source_photo_id: int | None
    reference_id: int | None
    prompt: str


async def db_generation_form(
    conn: _Conn, candidate_id: int, from_photo_id: int | None = None
) -> GenerationForm:
    visuals = [
        (r["id"], r["file_path"])
        for r in await conn.fetch(
            "SELECT id, file_path FROM candidate_photos WHERE candidate_id = $1"
            " AND kind = 'visuel' ORDER BY id",
            candidate_id,
        )
    ]
    references = [
        (r["id"], r["label"] + (" (par défaut)" if r["is_default"] else ""))
        for r in await conn.fetch(
            "SELECT id, label, is_default FROM reference_photos ORDER BY id DESC"
        )
    ]
    default_ref = await conn.fetchval("SELECT id FROM reference_photos WHERE is_default")
    prompt = await conn.fetchval("SELECT photo_prompt FROM candidates WHERE id = $1", candidate_id)
    source = visuals[0][0] if visuals else None
    if from_photo_id is not None:
        # Rejeu : on repart des entrées EXACTES de la photo, chacune modifiable ensuite.
        row = await conn.fetchrow(
            "SELECT reference_id, source_photo_id, prompt FROM candidate_photos"
            " WHERE id = $1 AND candidate_id = $2 AND kind = 'generee'",
            from_photo_id, candidate_id,
        )  # fmt: skip
        if row is not None:
            default_ref, prompt = row["reference_id"], row["prompt"]
            source = row["source_photo_id"] or source
    return GenerationForm(visuals, references, source, default_ref, prompt or "")


async def resolve_request_generation(
    pool: asyncpg.Pool, candidate_id: int, source_photo_id: int | None,
    reference_id: int | None, prompt: str,
) -> int:  # fmt: skip
    """Vérifie tout ce qui manquerait, puis met le traitement en file ; rend son id."""
    clean_prompt = prompt.strip()
    async with pool.acquire() as conn:
        if not await conn.fetchval(
            "SELECT 1 FROM candidate_photos WHERE candidate_id = $1 AND kind = 'visuel'",
            candidate_id,
        ):
            raise GenerationRequestError(
                "aucun visuel source : déposez d'abord un visuel de l'article"
            )
        if source_photo_id is None or not await conn.fetchval(
            "SELECT 1 FROM candidate_photos"
            " WHERE id = $1 AND candidate_id = $2 AND kind = 'visuel'",
            source_photo_id, candidate_id,
        ):  # fmt: skip
            raise GenerationRequestError("choisissez un visuel source de cette candidate")
        if reference_id is None or not await conn.fetchval(
            "SELECT 1 FROM reference_photos WHERE id = $1", reference_id
        ):
            raise GenerationRequestError(
                "aucune photo de référence : déposez-en une (page Références)"
            )
        if not clean_prompt:
            raise GenerationRequestError(
                "prompt vide : renseignez « Prompt de génération de photo »"
                " (ou celui de la catégorie)"
            )
        if not await db_get_order(conn, "image"):
            raise GenerationRequestError(
                "fournisseur principal non choisi : réglez l'ordre sur la page Fournisseurs"
            )
        job_id = await repo.db_enqueue(
            conn, candidate_id, reference_id, source_photo_id, clean_prompt
        )
    log.info("generation_demandee", job_id=job_id, candidate_id=candidate_id)
    return job_id
