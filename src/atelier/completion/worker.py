"""Service de fond de la complétion : une page dont l'analyse a créé une candidate, et
dont le site a un prompt associé, voit sa fiche complétée par l'IA.

Motif repris de l'analyse des pages : prise en charge gardée par un numéro d'essai,
aucune connexion tenue pendant l'appel au modèle, reprise au démarrage.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Any

import asyncpg
import structlog

from atelier.completion.next_step import resolve_after_completion
from atelier.completion.service import (
    ClientFactory,
    CompletionRefusedError,
    resolve_apply,
    resolve_inputs,
    resolve_propose,
)
from atelier.images.store import ImageStore
from atelier.prompts.service import db_site_active_prompt

log = structlog.get_logger(__name__)

MAX_ATTEMPTS = 3
STALE_AFTER_S = 900  # deux appels de modèle au plus (principal, repli) : 15 min = perdue
IDLE_POLL_S = 5.0
SWEEP_EVERY_S = 60.0


@dataclass(frozen=True)
class _Claim:
    page_id: int
    attempt: int
    host: str


async def _db_claim(pool: asyncpg.Pool) -> _Claim | None:
    row = await pool.fetchrow(
        "UPDATE pushed_pages SET completion_status = 'en_cours',"
        " completion_attempt = completion_attempt + 1, completion_started_at = now(),"
        " completion_detail = NULL"
        " WHERE id = (SELECT id FROM pushed_pages WHERE completion_status = 'en_attente'"
        "             ORDER BY id FOR UPDATE SKIP LOCKED LIMIT 1)"
        " RETURNING id, completion_attempt, host"
    )
    return _Claim(*row) if row else None


async def _db_finish(
    pool: asyncpg.Pool, claim: _Claim, status: str, detail: str | None,
    result: dict[str, Any] | None = None,
) -> None:  # fmt: skip
    # Garde (essai, en_cours) : le résultat d'une tentative remplacée n'écrase rien.
    await pool.execute(
        "UPDATE pushed_pages SET completion_status = $3, completion_detail = $4,"
        " completion_result = $5::jsonb, completed_at = now()"
        " WHERE id = $1 AND completion_attempt = $2 AND completion_status = 'en_cours'",
        claim.page_id, claim.attempt, status, detail,
        json.dumps(result, ensure_ascii=False, default=str) if result else None,
    )  # fmt: skip
    log.info("completion_page", page_id=claim.page_id, statut=status, detail=detail)


async def _complete(
    pool: asyncpg.Pool, store: ImageStore, client_factory: ClientFactory, claim: _Claim
) -> None:
    async with pool.acquire() as conn:
        prompt = await db_site_active_prompt(conn, claim.host)
    if prompt is None:
        await _db_finish(pool, claim, "erreur",
                         f"aucun prompt actif associé à {claim.host}")  # fmt: skip
        return
    inputs = await resolve_inputs(pool, store, claim.page_id)
    outcome = await resolve_propose(pool, store, client_factory, prompt.instructions, inputs)
    written = await resolve_apply(pool, inputs, outcome.values) if outcome.values else []
    detail = ("champs remplis : " + ", ".join(written)) if written else "aucun champ rempli"
    if outcome.notes:
        detail += " — " + " ; ".join(outcome.notes)
    if inputs.candidate_id is not None:
        detail += " — " + await resolve_after_completion(pool, inputs.candidate_id)
    result = {**outcome.as_dict(), "written": written, "prompt_id": prompt.prompt_id,
              "prompt_version": prompt.version}  # fmt: skip
    await _db_finish(pool, claim, "faite", detail[:1000], result)


async def resolve_complete_next(
    pool: asyncpg.Pool, store: ImageStore, client_factory: ClientFactory
) -> int | None:
    claim = await _db_claim(pool)
    if claim is None:
        return None
    try:
        await _complete(pool, store, client_factory, claim)
    except CompletionRefusedError as exc:
        await _db_finish(pool, claim, "erreur", str(exc)[:1000])
    except Exception as exc:  # une fiche malformée ne doit pas arrêter le service
        log.exception("completion_panne", page_id=claim.page_id)
        await _db_finish(pool, claim, "erreur", f"complétion impossible : {type(exc).__name__}")
    return claim.page_id


async def db_requeue_completion(conn: asyncpg.pool.PoolConnectionProxy, page_id: int) -> bool:
    """Relance : seulement une page qui a une candidate et n'est pas en cours."""
    done = await conn.fetchval(
        "UPDATE pushed_pages SET completion_status = 'en_attente', completion_detail = NULL"
        " WHERE id = $1 AND candidate_id IS NOT NULL"
        " AND completion_status IS DISTINCT FROM 'en_cours' RETURNING 1",
        page_id,
    )
    return done is not None


class CompletionWorker:
    def __init__(
        self, pool: asyncpg.Pool, store: ImageStore, client_factory: ClientFactory,
        wakeup: asyncio.Event,
    ) -> None:  # fmt: skip
        self._pool, self._store, self._factory, self._wakeup = pool, store, client_factory, wakeup

    async def recover(self) -> None:
        # Au démarrage, seul processus : une complétion « en cours » a été interrompue.
        await self._pool.execute(
            "UPDATE pushed_pages SET completion_status = 'en_attente'"
            " WHERE completion_status = 'en_cours' AND completion_attempt < $1",
            MAX_ATTEMPTS,
        )
        await self._pool.execute(
            "UPDATE pushed_pages SET completion_status = 'erreur', completed_at = now(),"
            " completion_detail = 'complétion interrompue par des redémarrages successifs'"
            " WHERE completion_status = 'en_cours'"
        )

    async def run_loops(self) -> None:
        await asyncio.gather(self._work(), self._sweep())

    async def _work(self) -> None:
        while True:
            try:
                done = await resolve_complete_next(self._pool, self._store, self._factory)
            except Exception:
                log.exception("completion_panne_worker")
                done = None
            if done is None:
                try:
                    await asyncio.wait_for(self._wakeup.wait(), IDLE_POLL_S)
                except TimeoutError:
                    pass
                self._wakeup.clear()

    async def _sweep(self) -> None:
        while True:
            await asyncio.sleep(SWEEP_EVERY_S)
            try:
                await self._pool.execute(
                    "UPDATE pushed_pages SET completion_status = 'erreur', completed_at = now(),"
                    " completion_detail = 'complétion restée en cours trop longtemps'"
                    " WHERE completion_status = 'en_cours'"
                    " AND completion_started_at < now() - make_interval(secs => $1)",
                    STALE_AFTER_S,
                )
            except Exception:
                log.exception("completion_panne_balayage")
