"""Demander, relancer et rejouer une génération de photo portée."""

from __future__ import annotations

from dataclasses import dataclass

import asyncpg
import structlog

from atelier.candidates.repository import _Conn
from atelier.generation import repository as repo
from atelier.generation.order import db_get_order
from atelier.images.mannequin_choice import db_pick_for_candidate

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
    # Pourquoi ce mannequin est proposé, ou pourquoi aucun ne l'est (montré tel quel).
    reference_note: str = ""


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
        (
            r["id"],
            r["label"]
            + (f" · {r['gender']}" if r["gender"] else "")
            + (f" (défaut {r['gender']})" if r["is_default"] else ""),
        )
        for r in await conn.fetch(
            "SELECT id, label, gender, is_default FROM reference_photos ORDER BY id DESC"
        )
    ]
    # Mannequin proposé : déduit de la catégorie de l'article (décision du 23 décembre
    # 2026, remplace le défaut du genre). Aucun repli : sans profil pour la catégorie,
    # rien n'est présélectionné et la raison est montrée. Même choix pour l'écran et
    # pour l'outil MCP (formulaire commun).
    pick = await db_pick_for_candidate(conn, candidate_id)
    default_ref = pick.reference.id if pick.reference else None
    prompt = await conn.fetchval("SELECT photo_prompt FROM candidates WHERE id = $1", candidate_id)
    # Visuel proposé par défaut : le plus grand (une vignette de 220 px donne au modèle
    # trop peu de détails pour reproduire fidèlement le vêtement).
    largest = await conn.fetchval(
        "SELECT id FROM candidate_photos WHERE candidate_id = $1 AND kind = 'visuel'"
        " ORDER BY width * height DESC, id LIMIT 1",
        candidate_id,
    )
    source = largest if visuals else None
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
    return GenerationForm(visuals, references, source, default_ref, prompt or "", pick.reason)


@dataclass(frozen=True)
class GenerationRequest:
    job_id: int
    reused: bool  # True : un traitement identique existait déjà, aucun nouveau créé


async def resolve_request_generation(
    pool: asyncpg.Pool, candidate_id: int, source_photo_id: int | None,
    reference_id: int | None, prompt: str,
) -> int:  # fmt: skip
    """Vérifie tout ce qui manquerait, puis met le traitement en file ; rend son id."""
    request = await resolve_request_generation_once(
        pool, candidate_id, source_photo_id, reference_id, prompt, reuse_identical=False
    )
    return request.job_id


async def resolve_request_generation_once(
    pool: asyncpg.Pool, candidate_id: int, source_photo_id: int | None,
    reference_id: int | None, prompt: str, reuse_identical: bool = True,
    no_reference_reason: str = "",
) -> GenerationRequest:  # fmt: skip
    """Avec reuse_identical, un appel répété aux mêmes entrées rend le traitement
    existant (en file, en cours ou réussi) au lieu d'en créer un second. L'écran
    passe False : on peut y vouloir une nouvelle image aux mêmes entrées. Un
    traitement en erreur ou expiré n'est pas repris ici : c'est le rôle de la relance."""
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
                f"aucun mannequin : {no_reference_reason}" if no_reference_reason else
                "choisissez un mannequin (page Mannequins : associez un profil à la"
                " catégorie de l'article pour qu'il soit proposé)"
            )  # fmt: skip
        if not clean_prompt:
            raise GenerationRequestError(
                "prompt vide : renseignez « Prompt de génération de photo »"
                " (ou celui de la catégorie)"
            )
        if not await db_get_order(conn, "image"):
            raise GenerationRequestError(
                "fournisseur principal non choisi : réglez l'ordre sur la page Fournisseurs"
            )
        # Verrou par candidate le temps de la transaction : deux appels identiques
        # simultanés ne passent pas tous deux le contrôle « existe déjà ».
        async with conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock($1)", candidate_id)
            if reuse_identical:
                existing = await conn.fetchval(
                    "SELECT id FROM generation_jobs WHERE candidate_id = $1"
                    " AND source_photo_id = $2 AND reference_id = $3 AND prompt = $4"
                    " AND status IN ('en_attente', 'en_cours', 'reussi')"
                    " ORDER BY id DESC LIMIT 1",
                    candidate_id, source_photo_id, reference_id, clean_prompt,
                )  # fmt: skip
                if existing is not None:
                    return GenerationRequest(existing, reused=True)
            job_id = await repo.db_enqueue(
                conn, candidate_id, reference_id, source_photo_id, clean_prompt
            )
    log.info("generation_demandee", job_id=job_id, candidate_id=candidate_id)
    return GenerationRequest(job_id, reused=False)
