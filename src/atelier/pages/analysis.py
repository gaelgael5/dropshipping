"""Service d'analyse des pages poussées (décision de Gael, 19 décembre 2026).

Pour chaque page poussée, dans cet ordre :
1. aucun paramétrage actif pour l'hôte → « site non paramétré », on s'arrête ;
2. repères absents → « page modifiée », on s'arrête ;
3. sinon, création de l'annonce candidate avec les informations lues.

Motif repris de la génération de photo portée : prise en charge gardée par un numéro
d'essai, aucune connexion tenue pendant le travail, reprise au démarrage.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

import asyncpg
import structlog

from atelier.candidates.capture import resolve_capture
from atelier.candidates.capture_photos import IncomingPhoto
from atelier.candidates.photo_topup import resolve_add_missing_photos
from atelier.candidates.url_normalizer import InvalidUrlError
from atelier.images.store import ImageStore
from atelier.pages.reading import db_page_image_list
from atelier.reading.engine import apply_config
from atelier.reading.schema import ReadingConfig
from atelier.reading.service import db_get_config

log = structlog.get_logger(__name__)

MAX_ATTEMPTS = 3
STALE_AFTER_S = 600  # une analyse dure quelques secondes : 10 min = tâche perdue
IDLE_POLL_S = 5.0
SWEEP_EVERY_S = 60.0
# Statuts que l'outil MCP de relance reprend par défaut : ceux qu'un paramétrage
# nouveau ou corrigé peut faire aboutir.
RELAUNCHABLE = ("site_non_parametre", "page_modifiee", "erreur")


@dataclass(frozen=True)
class _Claim:
    page_id: int
    attempt: int
    capturer_id: int
    url: str
    host: str
    html_path: str
    extension_version: str | None


async def _db_claim(conn: asyncpg.pool.PoolConnectionProxy) -> _Claim | None:
    row = await conn.fetchrow(
        "UPDATE pushed_pages SET analysis_status = 'en_cours',"
        " analysis_attempt = analysis_attempt + 1, analysis_started_at = now(),"
        " analysis_detail = NULL"
        " WHERE id = (SELECT id FROM pushed_pages WHERE analysis_status = 'en_attente'"
        "             ORDER BY id FOR UPDATE SKIP LOCKED LIMIT 1)"
        " RETURNING id, analysis_attempt, capturer_id, url, host, html_path, extension_version"
    )
    return _Claim(*row) if row else None


async def _db_finish(
    pool: asyncpg.Pool, claim: _Claim, status: str, detail: str | None,
    version: int | None = None, candidate_id: int | None = None,
) -> bool:  # fmt: skip
    # Garde (essai, en_cours) : le résultat d'une analyse reprise ou expirée entre-temps
    # n'écrase pas celui de la tentative qui l'a remplacée.
    async with pool.acquire() as conn:
        done = await conn.fetchval(
            "UPDATE pushed_pages SET analysis_status = $3, analysis_detail = $4,"
            " reading_version = $5, candidate_id = coalesce($6, candidate_id), analyzed_at = now()"
            " WHERE id = $1 AND analysis_attempt = $2 AND analysis_status = 'en_cours'"
            " RETURNING 1",
            claim.page_id, claim.attempt, status, detail, version, candidate_id,
        )  # fmt: skip
    log.info("analyse_page", page_id=claim.page_id, hote=claim.host, statut=status, detail=detail)
    return done is not None


def _read(store: ImageStore, relative: str) -> bytes:
    return store.resolve(relative).read_bytes()


async def _analyse(pool: asyncpg.Pool, store: ImageStore, claim: _Claim) -> None:
    async with pool.acquire() as conn:
        stored = await db_get_config(conn, claim.host, None)
        images = await db_page_image_list(conn, claim.page_id)
    if stored is None:
        await _db_finish(
            pool, claim, "site_non_parametre", f"aucun paramétrage actif pour {claim.host}"
        )
        return
    config = ReadingConfig.model_validate(stored.config)
    html = (await asyncio.to_thread(_read, store, claim.html_path)).decode(
        "utf-8", errors="replace"
    )
    result = await asyncio.to_thread(apply_config, config, html, claim.url, images)
    if not result.landmarks_ok:
        detail = "repères manquants : " + ", ".join(result.missing_landmarks)
        await _db_finish(pool, claim, "page_modifiee", detail, stored.version)
        return
    details = result.details
    if details is None:  # repères bons : le moteur rend toujours des détails
        raise RuntimeError("lecture sans détails")
    details.missing_fields = result.missing_fields
    details.extension_version = claim.extension_version
    details.adapter_name = f"lecture:{claim.host}"
    details.adapter_version = str(stored.version)
    details.raw = {"page_id": claim.page_id, "reading": result.as_dict()}
    by_position = {i.position: i for i in images}
    photos = [
        IncomingPhoto(f"image-{p}", await asyncio.to_thread(_read, store, by_position[p].file_path))
        for p in result.photo_positions
    ]
    # Même chemin que la capture enrichie : attribution au capteur qui a poussé la page,
    # normalisation d'URL, et « une URL déjà connue ne crée ni ne modifie rien »
    # (sauf le complément de photos ci-dessous).
    capture = await resolve_capture(pool, store, claim.capturer_id, details, photos)
    if capture.created:
        await _db_keep_source(pool, capture.candidate_id, details.title, result.source_text)
        await _db_finish(pool, claim, "annonce_creee", None, stored.version, capture.candidate_id)
        await _db_queue_completion(pool, claim)
    else:
        # Article déjà connu : rien n'est modifié, mais les visuels qui manquent à la
        # fiche sont ajoutés (décision de Gael, voir candidates/photo_topup.py).
        added = await resolve_add_missing_photos(pool, store, capture.candidate_id, photos)
        by = f" par {capture.first_capturer}" if capture.first_capturer else ""
        more = f" ; {added} photo{'s' if added > 1 else ''} ajoutée{'s' if added > 1 else ''}"
        await _db_finish(
            pool, claim, "deja_connue", f"article déjà capturé{by}{more if added else ''}",
            stored.version, capture.candidate_id,
        )  # fmt: skip


async def _db_keep_source(
    pool: asyncpg.Pool, candidate_id: int, title: str | None, source_text: str | None
) -> None:
    # Le titre lu est mémorisé : tant que la fiche le garde tel quel, il n'a pas été
    # retouché à la main et la complétion peut le remplacer par sa version française.
    await pool.execute(
        "UPDATE candidates SET source_title = $2, source_text = $3 WHERE id = $1",
        candidate_id, title, source_text,
    )  # fmt: skip


async def _db_queue_completion(pool: asyncpg.Pool, claim: _Claim) -> None:
    # Mise en file seulement si le site a un prompt associé : sans prompt, la fiche
    # reste telle que la lecture l'a produite (la complétion est un complément).
    # Et seulement si la complétion est en mode automatique (case de la page Prompts) ;
    # en pas à pas, Gael la lance lui-même depuis l'article.
    queued = await pool.fetchval(
        "UPDATE pushed_pages SET completion_status = 'en_attente', completion_detail = NULL"
        " WHERE id = $1 AND EXISTS (SELECT 1 FROM site_prompts WHERE host = $2)"
        " AND (SELECT auto_completion FROM automation_settings WHERE id = 1)"
        " RETURNING 1",
        claim.page_id, claim.host,
    )  # fmt: skip
    if queued:
        log.info("completion_en_file", page_id=claim.page_id, hote=claim.host)


async def resolve_analyse_next(pool: asyncpg.Pool, store: ImageStore) -> int | None:
    """Prend et analyse une page en attente ; rend son id, ou None s'il n'y en avait pas."""
    async with pool.acquire() as conn:
        claim = await _db_claim(conn)
    if claim is None:
        return None
    try:
        await _analyse(pool, store, claim)
    except InvalidUrlError as exc:
        await _db_finish(pool, claim, "erreur", f"adresse de page invalide : {exc}")
    except Exception as exc:  # une page malformée ne doit pas arrêter le service
        log.exception("analyse_page_panne", page_id=claim.page_id)
        await _db_finish(pool, claim, "erreur", f"analyse impossible : {type(exc).__name__}: {exc}")
    return claim.page_id


async def db_requeue_page(conn: asyncpg.pool.PoolConnectionProxy, page_id: int) -> str | None:
    """Remet une page en attente (sauf si elle est en cours) ; rend son état d'avant."""
    async with conn.transaction():
        status = await conn.fetchval(
            "SELECT analysis_status FROM pushed_pages WHERE id = $1 FOR UPDATE", page_id
        )
        if status is not None and status != "en_cours":
            await conn.execute(
                "UPDATE pushed_pages SET analysis_status = 'en_attente', analysis_detail = NULL"
                " WHERE id = $1",
                page_id,
            )
    return status  # type: ignore[no-any-return]


async def db_requeue_host(
    conn: asyncpg.pool.PoolConnectionProxy, host: str, statuses: tuple[str, ...]
) -> list[int]:
    rows = await conn.fetch(
        "UPDATE pushed_pages SET analysis_status = 'en_attente', analysis_detail = NULL"
        " WHERE host = $1 AND analysis_status = ANY($2::text[]) RETURNING id",
        host, list(statuses),
    )  # fmt: skip
    return sorted(r["id"] for r in rows)


class AnalysisWorker:
    """Boucle d'analyse lancée à côté du serveur HTTP, dans le même processus."""

    def __init__(self, pool: asyncpg.Pool, store: ImageStore, wakeup: asyncio.Event) -> None:
        self._pool, self._store, self._wakeup = pool, store, wakeup

    async def recover(self) -> None:
        # Au démarrage, l'application est seule : une page « en cours » a été interrompue.
        # Reprise tant qu'il reste des essais, en erreur sinon (pas de boucle sans fin
        # sur une page qui ferait tomber l'application).
        async with self._pool.acquire() as conn:
            requeued = await conn.fetch(
                "UPDATE pushed_pages SET analysis_status = 'en_attente'"
                " WHERE analysis_status = 'en_cours' AND analysis_attempt < $1 RETURNING id",
                MAX_ATTEMPTS,
            )
            failed = await conn.fetch(
                "UPDATE pushed_pages SET analysis_status = 'erreur', analyzed_at = now(),"
                " analysis_detail = 'analyse interrompue par des redémarrages successifs'"
                " WHERE analysis_status = 'en_cours' RETURNING id"
            )
        log.info("analyse_reprise_demarrage", reprises=len(requeued), abandonnees=len(failed))

    async def run_loops(self) -> None:
        await asyncio.gather(self._work(), self._sweep())

    async def _work(self) -> None:
        while True:
            try:
                done = await resolve_analyse_next(self._pool, self._store)
            except Exception:
                log.exception("analyse_panne_worker")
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
                    await conn.execute(
                        "UPDATE pushed_pages SET analysis_status = 'erreur', analyzed_at = now(),"
                        " analysis_detail = 'analyse restée en cours trop longtemps'"
                        " WHERE analysis_status = 'en_cours'"
                        " AND analysis_started_at < now() - make_interval(secs => $1)",
                        STALE_AFTER_S,
                    )
            except Exception:
                log.exception("analyse_panne_balayage")
