"""Exécution des traitements de génération, dans le processus de l'application.

Trois temps, sans jamais tenir une connexion pendant l'appel au fournisseur (jusqu'à
deux minutes par appel, pour un pool de cinq connexions) : prise en main dans une
transaction courte, appel aux fournisseurs, écriture du résultat dans une autre.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import asyncpg
import structlog

from atelier.candidates.repository import _Conn
from atelier.generation import repository as repo
from atelier.generation.order import db_get_order
from atelier.images.normalize import (
    OUTPUT_SUFFIX,
    InvalidImageError,
    NormalizedImage,
    normalize_image,
)
from atelier.images.photos import candidate_dir
from atelier.images.store import ImageStore
from atelier.providers.base import ImageInput, ProviderClient
from atelier.providers.errors import ProviderError
from atelier.providers.registry import ProviderSettings, db_get_provider

log = structlog.get_logger(__name__)

# Un appel fournisseur dure au plus ~130 s (lecture 120 s + connexion 10 s). Le délai
# d'un traitement couvre le principal PUIS le repli, avec une marge : plus court, une
# génération lente mais réussie du repli serait déclarée expirée.
PROVIDER_CALL_MAX_S = 130
JOB_TIMEOUT_S = 2 * PROVIDER_CALL_MAX_S + 40
# Filet pour une tâche perdue (bloquée hors de wait_for) : au-delà, expirée par le balayage.
STALE_AFTER_S = JOB_TIMEOUT_S + 60
MAX_ATTEMPTS = 3
CONCURRENCY = 2  # pool de 5 : deux générations simultanées laissent de quoi servir l'écran
IDLE_POLL_S = 5.0
SWEEP_EVERY_S = 30.0

ClientFactory = Callable[[ProviderSettings], Awaitable[ProviderClient]]


@dataclass(frozen=True)
class _Inputs:
    providers: list[ProviderSettings]
    source_path: str | None
    reference_path: str


class _JobFailed(Exception):
    def __init__(self, reason: str, tries: list[dict[str, str]] | None = None) -> None:
        super().__init__(reason)
        self.reason, self.tries = reason, tries or []


async def _db_load_inputs(conn: _Conn, job: repo.Job) -> _Inputs:
    source = await conn.fetchval(
        "SELECT file_path FROM candidate_photos WHERE id = $1", job.source_photo_id
    )
    reference = await conn.fetchval(
        "SELECT file_path FROM reference_photos WHERE id = $1", job.reference_id
    )
    providers = []
    for name in await db_get_order(conn, "image"):
        settings = await db_get_provider(conn, name)
        if settings is not None:
            providers.append(settings)
    return _Inputs(providers, source, reference)


def _read(store: ImageStore, relative: str) -> bytes:
    return store.resolve(relative).read_bytes()


async def _generate(
    store: ImageStore, inputs: _Inputs, prompt: str, client_factory: ClientFactory
) -> tuple[NormalizedImage, ProviderSettings, list[dict[str, str]]]:
    if inputs.source_path is None:
        raise _JobFailed("le visuel source a été supprimé : relancez avec un autre visuel")
    if not inputs.providers:
        raise _JobFailed("ordre des fournisseurs non réglé (page Fournisseurs)")
    # La référence part telle qu'elle est stockée : la retoucher ou la redimensionner
    # est interdit (ticket), elle ne passe donc jamais par normalize_image.
    images = [
        ImageInput(await asyncio.to_thread(_read, store, inputs.source_path)),
        ImageInput(await asyncio.to_thread(_read, store, inputs.reference_path)),
    ]
    tries: list[dict[str, str]] = []
    for settings in inputs.providers:
        # Bascule sur TOUTE erreur du fournisseur : même une clef refusée chez l'un
        # laisse sa chance à l'autre, et chaque essai est gardé pour le motif final.
        try:
            client = await client_factory(settings)
            raw = await client.edit_image(prompt, images)
            image = await asyncio.to_thread(normalize_image, raw)
        except ProviderError as exc:
            tries.append({"provider": settings.name, "kind": exc.kind.value, "detail": exc.detail})
            continue
        except InvalidImageError as exc:
            tries.append({"provider": settings.name, "kind": "image_illisible", "detail": str(exc)})
            continue
        tries.append(
            {"provider": settings.name, "kind": "ok", "detail": settings.image_model or ""}
        )
        return image, settings, tries
    reason = " ; ".join(f"{t['provider']} : {t['kind']} — {t['detail']}" for t in tries)
    raise _JobFailed(f"aucun fournisseur n'a produit l'image ({reason})", tries)


async def resolve_run_one_job(
    pool: asyncpg.Pool, store: ImageStore, client_factory: ClientFactory,
    job_timeout_s: float = JOB_TIMEOUT_S,
) -> int | None:  # fmt: skip
    """Prend et mène un traitement ; rend son id, ou None s'il n'y en avait aucun."""
    async with pool.acquire() as conn:
        job = await repo.db_claim_next(conn)
        if job is None:
            return None
        inputs = await _db_load_inputs(conn, job)
    log.info("generation_demarree", job_id=job.id, candidate_id=job.candidate_id, essai=job.attempt)
    try:
        image, settings, tries = await asyncio.wait_for(
            _generate(store, inputs, job.prompt, client_factory), job_timeout_s
        )
    except TimeoutError:
        await _finish_failed(
            pool, job, "expire", "délai dépassé : aucun résultat dans le temps imparti", []
        )
        return job.id
    except _JobFailed as exc:
        await _finish_failed(pool, job, "erreur", exc.reason, exc.tries)
        return job.id
    await _store_result(pool, store, job, image, settings, tries)
    return job.id


async def _finish_failed(
    pool: asyncpg.Pool, job: repo.Job, status: str, reason: str, tries: list[dict[str, str]]
) -> None:
    async with pool.acquire() as conn:
        await repo.db_mark_failed(conn, job, status, reason, tries)
    log.info("generation_echouee", job_id=job.id, statut=status, motif=reason)


async def _store_result(
    pool: asyncpg.Pool, store: ImageStore, job: repo.Job, image: NormalizedImage,
    settings: ProviderSettings, tries: list[dict[str, str]],
) -> None:  # fmt: skip
    relative = await asyncio.to_thread(
        store.file_save, candidate_dir(job.candidate_id), image.data, OUTPUT_SUFFIX
    )
    try:
        async with pool.acquire() as conn:
            written = await repo.db_write_success(
                conn,
                job,
                relative,
                image.width,
                image.height,
                settings.name,
                settings.image_model or "",
                tries,
            )
    except BaseException:
        await asyncio.to_thread(store.file_delete, relative)
        raise
    if not written:
        # Résultat tardif (traitement expiré ou repris entre-temps) : écarté, sans fichier orphelin.
        await asyncio.to_thread(store.file_delete, relative)
        log.info("generation_resultat_ecarte", job_id=job.id, essai=job.attempt)
        return
    log.info("generation_reussie", job_id=job.id, fournisseur=settings.name)


class GenerationWorker:
    """Boucles de traitement et de balayage, lancées à côté du serveur HTTP."""

    def __init__(
        self, pool: asyncpg.Pool, store: ImageStore, client_factory: ClientFactory,
        wakeup: asyncio.Event,
    ) -> None:  # fmt: skip
        self._pool, self._store, self._factory, self._wakeup = pool, store, client_factory, wakeup

    async def recover(self) -> None:
        # Appelé au démarrage, AVANT les boucles : l'application tourne en un seul
        # processus, donc un traitement « en cours » à cet instant a été interrompu.
        # Repris tant qu'il reste des essais, en erreur sinon (pas de boucle infinie
        # sur un traitement qui ferait tomber l'application).
        async with self._pool.acquire() as conn:
            requeued, failed = await repo.db_recover_after_restart(conn, MAX_ATTEMPTS)
        log.info("generation_reprise_demarrage", reprises=requeued, abandonnees=failed)

    async def run_loops(self) -> None:
        loops = [self._work() for _ in range(CONCURRENCY)]
        await asyncio.gather(*loops, self._sweep())

    async def _work(self) -> None:
        while True:
            try:
                done = await resolve_run_one_job(self._pool, self._store, self._factory)
            except Exception:  # une panne ne doit pas arrêter la file pour de bon
                log.exception("generation_panne_worker")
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
                async with self._pool.acquire() as conn:
                    expired = await repo.db_expire_stale(conn, STALE_AFTER_S)
                if expired:
                    log.info("generation_expiree", job_ids=expired)
            except Exception:
                log.exception("generation_panne_balayage")
