"""Après la complétion : choix du mannequin, puis photo portée si l'étape est automatique.

Décision de Gael (23 décembre 2026) : la catégorie trouvée par l'IA désigne le profil de
mannequin et le mode (porté / posé). Si aucun profil ne correspond, on s'arrête et on
le journalise ; la fiche reste complétée, et Gael peut choisir un mannequin à la main.
"""

from __future__ import annotations

import asyncpg
import structlog

from atelier.automation import db_get_automation
from atelier.generation.service import (
    GenerationRequestError,
    db_generation_form,
    resolve_request_generation_once,
)
from atelier.images.mannequin_choice import db_pick_for_candidate

log = structlog.get_logger(__name__)


async def resolve_after_completion(pool: asyncpg.Pool, candidate_id: int) -> str:
    """Rend la remarque à ajouter au compte rendu de la complétion."""
    async with pool.acquire() as conn:
        pick = await db_pick_for_candidate(conn, candidate_id)
        automation = await db_get_automation(conn)
        form = await db_generation_form(conn, candidate_id)
    if pick.reference is None:
        log.warning("mannequin_introuvable", candidate_id=candidate_id, raison=pick.reason)
        return f"arrêt : {pick.reason}"
    log.info("mannequin_choisi", candidate_id=candidate_id, reference_id=pick.reference.id,
             mode=pick.mode)  # fmt: skip
    note = f"mannequin : {pick.reason}"
    if not automation.auto_photo:
        return note + " — photo portée à lancer (mode pas à pas)"
    try:
        # reuse_identical : une complétion relancée ne redemande pas la même photo.
        request = await resolve_request_generation_once(
            pool, candidate_id, form.source_photo_id, pick.reference.id, form.prompt
        )
    except GenerationRequestError as exc:
        log.warning("photo_auto_refusee", candidate_id=candidate_id, raison=str(exc))
        return f"{note} — photo portée non lancée : {exc}"
    log.info("photo_auto_demandee", candidate_id=candidate_id, job_id=request.job_id)
    return f"{note} — photo portée lancée (traitement n° {request.job_id})"
