"""Paramétrages de lecture : envoi (validé, versionné), activation, consultation, test."""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import asyncpg
import structlog
from pydantic import ValidationError

from atelier.candidates.repository import _Conn
from atelier.images.store import ImageStore
from atelier.pages.reading import db_page_image_list
from atelier.pages.service import db_get_page
from atelier.reading.engine import ReadingResult, apply_config
from atelier.reading.schema import ReadingConfig

log = structlog.get_logger(__name__)

_HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")


class ReadingConfigError(ValueError):
    """Refus montrable tel quel (paramétrage invalide, version ou page inconnue)."""


@dataclass(frozen=True)
class StoredConfig:
    host: str
    version: int
    config: dict[str, Any]
    note: str | None
    is_active: bool
    created_by: str | None
    created_at: datetime
    activated_at: datetime | None

    def summary(self) -> dict[str, Any]:
        return {
            "host": self.host, "version": self.version, "active": self.is_active,
            "note": self.note, "created_by": self.created_by,
            "created_at": self.created_at.isoformat(),
            "activated_at": self.activated_at.isoformat() if self.activated_at else None,
        }  # fmt: skip


def clean_host(raw: object) -> str:
    host = str(raw or "").strip().lower()
    if not _HOST_RE.fullmatch(host):
        raise ReadingConfigError(
            f"hôte invalide « {raw} » : nom de domaine attendu (ex. fr.shein.com)"
        )
    return host


def validate_config(raw: object) -> ReadingConfig:
    try:
        return ReadingConfig.model_validate(raw)
    except ValidationError as exc:
        # Chaque erreur nommée par son emplacement : l'agent corrige sans deviner.
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'paramétrage'} : {e['msg']}"
            for e in exc.errors()
        )
        raise ReadingConfigError(f"paramétrage refusé — {problems}") from None


def _stored(row: asyncpg.Record | None) -> StoredConfig:
    if row is None:  # INSERT/UPDATE ... RETURNING sur une ligne vérifiée juste avant
        raise RuntimeError("paramétrage de lecture introuvable après écriture")
    values = dict(row)
    values["config"] = json.loads(values["config"])
    return StoredConfig(**values)


_FIELDS = "host, version, config, note, is_active, created_by, created_at, activated_at"
_COLUMNS = f"SELECT {_FIELDS} FROM reading_configs"  # noqa: S608 — colonnes constantes du module, aucune donnée reçue


async def resolve_submit_config(
    pool: asyncpg.Pool, raw_host: object, raw_config: object, note: str | None, by: str
) -> StoredConfig:
    host = clean_host(raw_host)
    config = validate_config(raw_config)
    async with pool.acquire() as conn, conn.transaction():
        # Verrou par hôte : deux envois simultanés ne prennent pas le même numéro.
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", host)
        version = await conn.fetchval(
            "SELECT coalesce(max(version), 0) + 1 FROM reading_configs WHERE host = $1", host
        )
        row = await conn.fetchrow(
            "INSERT INTO reading_configs (host, version, config, note, created_by)"  # noqa: S608 — colonnes constantes du module, aucune donnée reçue
            f" VALUES ($1, $2, $3::jsonb, $4, $5) RETURNING {_FIELDS}",
            host, version, config.model_dump_json(exclude_none=True), note, by,
        )  # fmt: skip
    log.info("parametrage_lecture_envoye", hote=host, version=version, par=by)
    return _stored(row)


async def resolve_activate(pool: asyncpg.Pool, raw_host: object, version: int) -> StoredConfig:
    host = clean_host(raw_host)
    async with pool.acquire() as conn, conn.transaction():
        # Une seule transaction : retirer l'ancienne version active et poser la nouvelle
        # (l'index d'unicité partiel refuserait deux versions actives à la fois).
        if not await conn.fetchval(
            "SELECT 1 FROM reading_configs WHERE host = $1 AND version = $2", host, version
        ):
            raise ReadingConfigError(f"version {version} inconnue pour {host}")
        await conn.execute(
            "UPDATE reading_configs SET is_active = false WHERE host = $1 AND is_active", host
        )
        row = await conn.fetchrow(
            "UPDATE reading_configs SET is_active = true, activated_at = now()"  # noqa: S608 — colonnes constantes du module, aucune donnée reçue
            f" WHERE host = $1 AND version = $2 RETURNING {_FIELDS}",
            host, version,
        )  # fmt: skip
    log.info("parametrage_lecture_active", hote=host, version=version)
    return _stored(row)


async def db_list_configs(conn: _Conn, host: str | None) -> list[StoredConfig]:
    rows = await conn.fetch(
        f"{_COLUMNS} WHERE ($1::text IS NULL OR host = $1) ORDER BY host, version DESC", host
    )
    return [_stored(r) for r in rows]


async def db_get_config(conn: _Conn, host: str, version: int | None) -> StoredConfig | None:
    if version is None:
        row = await conn.fetchrow(f"{_COLUMNS} WHERE host = $1 AND is_active", host)
    else:
        row = await conn.fetchrow(f"{_COLUMNS} WHERE host = $1 AND version = $2", host, version)
    return _stored(row) if row else None


async def resolve_read_page(
    pool: asyncpg.Pool, store: ImageStore, page_id: int, config: ReadingConfig
) -> ReadingResult:
    """Applique un paramétrage à une page poussée, SANS rien écrire."""
    async with pool.acquire() as conn:
        page = await db_get_page(conn, page_id)
        images = await db_page_image_list(conn, page_id) if page else []
    if page is None:
        raise ReadingConfigError(f"page poussée n° {page_id} introuvable")
    raw = await asyncio.to_thread(store.resolve(page.html_path).read_bytes)
    html = raw.decode("utf-8", errors="replace")
    # Analyse HTML hors de la boucle d'événements : une page de plusieurs Mo coûte.
    return await asyncio.to_thread(apply_config, config, html, page.url, images)
