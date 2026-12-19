"""Écritures et lectures des traitements de génération (table generation_jobs)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime

import asyncpg

from atelier.candidates.repository import _Conn

FINISHED = ("reussi", "erreur", "expire")


@dataclass(frozen=True)
class Job:
    id: int
    candidate_id: int
    status: str
    reference_id: int
    source_photo_id: int | None
    prompt: str
    attempt: int
    error: str | None
    tries: list[dict[str, str]]
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    photo_id: int | None = None
    photo_path: str | None = None
    provider: str | None = None

    @property
    def finished(self) -> bool:
        return self.status in FINISHED


_SELECT = """
SELECT j.*, p.id AS photo_id, p.file_path AS photo_path, p.provider
  FROM generation_jobs j
  LEFT JOIN candidate_photos p ON p.generation_job_id = j.id
"""


def _job(r: asyncpg.Record) -> Job:
    values = dict(r)
    values["tries"] = json.loads(values["tries"])
    return Job(**values)


async def db_enqueue(
    conn: _Conn, candidate_id: int, reference_id: int, source_photo_id: int, prompt: str
) -> int:
    return await conn.fetchval(  # type: ignore[no-any-return]
        "INSERT INTO generation_jobs (candidate_id, reference_id, source_photo_id, prompt)"
        " VALUES ($1, $2, $3, $4) RETURNING id",
        candidate_id, reference_id, source_photo_id, prompt,
    )  # fmt: skip


async def db_get_job(conn: _Conn, job_id: int) -> Job | None:
    row = await conn.fetchrow(f"{_SELECT} WHERE j.id = $1", job_id)
    return _job(row) if row else None


async def db_list_jobs(conn: _Conn, candidate_id: int, limit: int = 20) -> list[Job]:
    rows = await conn.fetch(
        f"{_SELECT} WHERE j.candidate_id = $1 ORDER BY j.id DESC LIMIT $2", candidate_id, limit
    )
    return [_job(r) for r in rows]


async def db_claim_next(conn: _Conn) -> Job | None:
    # SKIP LOCKED : deux workers ne prennent jamais le même traitement. La prise en
    # main incrémente attempt, qui sert ensuite de jeton pour écrire le résultat.
    row = await conn.fetchrow(
        "UPDATE generation_jobs SET status = 'en_cours', attempt = attempt + 1,"
        " started_at = now(), error = NULL"
        " WHERE id = (SELECT id FROM generation_jobs WHERE status = 'en_attente'"
        "             ORDER BY id FOR UPDATE SKIP LOCKED LIMIT 1)"
        " RETURNING id"
    )
    return await db_get_job(conn, row["id"]) if row else None


async def db_mark_failed(
    conn: _Conn, job: Job, status: str, error: str, tries: list[dict[str, str]]
) -> bool:
    done = await conn.fetchval(
        "UPDATE generation_jobs SET status = $3, error = $4, tries = $5::jsonb,"
        " finished_at = now() WHERE id = $1 AND attempt = $2 AND status = 'en_cours'"
        " RETURNING 1",
        job.id, job.attempt, status, error, json.dumps(tries),
    )  # fmt: skip
    return done is not None


async def db_expire_stale(conn: _Conn, older_than_s: float) -> list[int]:
    """Traitements « en cours » depuis trop longtemps : tâche perdue ou bloquée."""
    rows = await conn.fetch(
        "UPDATE generation_jobs SET status = 'expire', finished_at = now(),"
        " error = 'délai dépassé : aucun résultat dans le temps imparti'"
        " WHERE status = 'en_cours' AND started_at < now() - make_interval(secs => $1)"
        " RETURNING id",
        older_than_s,
    )
    return [r["id"] for r in rows]


async def db_recover_after_restart(conn: _Conn, max_attempts: int) -> tuple[int, int]:
    """Au démarrage : rien ne peut être réellement en cours, l'application est seule."""
    requeued = await conn.fetch(
        "UPDATE generation_jobs SET status = 'en_attente'"
        " WHERE status = 'en_cours' AND attempt < $1 RETURNING id",
        max_attempts,
    )
    failed = await conn.fetch(
        "UPDATE generation_jobs SET status = 'erreur', finished_at = now(),"
        " error = 'interrompu par des redémarrages successifs'"
        " WHERE status = 'en_cours' RETURNING id"
    )
    return len(requeued), len(failed)


async def db_requeue(conn: _Conn, job_id: int) -> str | None:
    """Relance un traitement en erreur ou expiré ; rend son statut AVANT, ou None."""
    async with conn.transaction():
        status = await conn.fetchval(
            "SELECT status FROM generation_jobs WHERE id = $1 FOR UPDATE", job_id
        )
        if status in ("erreur", "expire"):
            await conn.execute(
                "UPDATE generation_jobs SET status = 'en_attente', error = NULL,"
                " finished_at = NULL WHERE id = $1",
                job_id,
            )
    return status  # type: ignore[no-any-return]


async def db_write_success(
    conn: _Conn, job: Job, relative: str, width: int, height: int, provider: str, model: str,
    tries: list[dict[str, str]],
) -> bool:  # fmt: skip
    """Photo et succès du traitement dans UNE transaction, gardée par (attempt, en_cours).

    La garde écarte un résultat arrivé après l'expiration ou après une reprise : il
    ne crée ni doublon ni photo rattachée au mauvais traitement. Rend False dans ce cas.
    """
    async with conn.transaction():
        claimed = await conn.fetchval(
            "UPDATE generation_jobs SET status = 'reussi', finished_at = now(), error = NULL,"
            " tries = $3::jsonb WHERE id = $1 AND attempt = $2 AND status = 'en_cours'"
            " RETURNING 1",
            job.id, job.attempt, json.dumps(tries),
        )  # fmt: skip
        if claimed is None:
            return False
        await conn.execute(
            "INSERT INTO candidate_photos (candidate_id, kind, file_path, width, height,"
            " generation_job_id, reference_id, source_photo_id, prompt, provider, provider_model)"
            " VALUES ($1, 'generee', $2, $3, $4, $5, $6, $7, $8, $9, $10)",
            job.candidate_id, relative, width, height, job.id, job.reference_id,
            job.source_photo_id, job.prompt, provider, model,
        )  # fmt: skip
    return True
