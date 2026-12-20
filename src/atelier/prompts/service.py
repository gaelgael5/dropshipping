"""Prompts IA : création, versions, activation, association à un site."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import asyncpg
import structlog

from atelier.candidates.repository import _Conn
from atelier.reading.service import clean_host

log = structlog.get_logger(__name__)

MAX_INSTRUCTIONS = 20000


class PromptError(ValueError):
    """Refus montrable tel quel (saisie invalide, prompt ou version inconnus)."""


@dataclass(frozen=True)
class PromptVersion:
    prompt_id: int
    name: str
    version: int
    instructions: str
    note: str | None
    is_active: bool
    created_by: str | None
    created_at: datetime
    activated_at: datetime | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "prompt_id": self.prompt_id, "name": self.name, "version": self.version,
            "instructions": self.instructions, "note": self.note, "active": self.is_active,
            "created_by": self.created_by, "created_at": self.created_at.isoformat(),
            "activated_at": self.activated_at.isoformat() if self.activated_at else None,
        }  # fmt: skip


_SELECT = (
    "SELECT v.prompt_id, p.name, v.version, v.instructions, v.note, v.is_active,"
    " v.created_by, v.created_at, v.activated_at"
    " FROM prompt_versions v JOIN prompts p ON p.id = v.prompt_id"
)


def _name(raw: object) -> str:
    name = raw.strip() if isinstance(raw, str) else ""
    if not 1 <= len(name) <= 100:
        raise PromptError("le nom doit faire de 1 à 100 caractères")
    return name


def _instructions(raw: object) -> str:
    text = raw.strip() if isinstance(raw, str) else ""
    if not 1 <= len(text) <= MAX_INSTRUCTIONS:
        raise PromptError(f"les consignes doivent faire de 1 à {MAX_INSTRUCTIONS} caractères")
    return text


async def _version_row(conn: _Conn, prompt_id: int, version: int) -> PromptVersion:
    row = await conn.fetchrow(
        f"{_SELECT} WHERE v.prompt_id = $1 AND v.version = $2", prompt_id, version
    )
    if row is None:  # écrite juste avant, dans la même transaction
        raise RuntimeError("version de prompt introuvable après écriture")
    return PromptVersion(**dict(row))


async def resolve_create_prompt(
    pool: asyncpg.Pool, name: object, instructions: object, note: str | None, by: str | None
) -> PromptVersion:
    clean_name, text = _name(name), _instructions(instructions)
    async with pool.acquire() as conn, conn.transaction():
        try:
            prompt_id = await conn.fetchval(
                "INSERT INTO prompts (name) VALUES ($1) RETURNING id", clean_name
            )
        except asyncpg.UniqueViolationError:
            raise PromptError(f"le nom « {clean_name} » est déjà pris") from None
        await conn.execute(
            "INSERT INTO prompt_versions (prompt_id, version, instructions, note, created_by)"
            " VALUES ($1, 1, $2, $3, $4)",
            prompt_id, text, note, by,
        )  # fmt: skip
        created = await _version_row(conn, prompt_id, 1)
    log.info("prompt_cree", prompt=prompt_id, par=by)
    return created


async def resolve_add_version(
    pool: asyncpg.Pool, prompt_id: int, instructions: object, note: str | None, by: str | None
) -> PromptVersion:
    """Nouvelle version, INACTIVE : on la teste avant de l'activer."""
    text = _instructions(instructions)
    async with pool.acquire() as conn, conn.transaction():
        # Verrou sur le prompt : deux envois simultanés ne prennent pas le même numéro.
        if not await conn.fetchval("SELECT 1 FROM prompts WHERE id = $1 FOR UPDATE", prompt_id):
            raise PromptError(f"prompt n° {prompt_id} introuvable")
        version = await conn.fetchval(
            "SELECT coalesce(max(version), 0) + 1 FROM prompt_versions WHERE prompt_id = $1",
            prompt_id,
        )
        await conn.execute(
            "INSERT INTO prompt_versions (prompt_id, version, instructions, note, created_by)"
            " VALUES ($1, $2, $3, $4, $5)",
            prompt_id, version, text, note, by,
        )  # fmt: skip
        created = await _version_row(conn, prompt_id, version)
    log.info("prompt_version", prompt=prompt_id, version=version, par=by)
    return created


async def resolve_activate(pool: asyncpg.Pool, prompt_id: int, version: int) -> PromptVersion:
    async with pool.acquire() as conn, conn.transaction():
        if not await conn.fetchval(
            "SELECT 1 FROM prompt_versions WHERE prompt_id = $1 AND version = $2",
            prompt_id, version,
        ):  # fmt: skip
            raise PromptError(f"version {version} du prompt n° {prompt_id} inconnue")
        # Même transaction : l'index partiel refuserait deux versions actives.
        await conn.execute(
            "UPDATE prompt_versions SET is_active = false WHERE prompt_id = $1 AND is_active",
            prompt_id,
        )
        await conn.execute(
            "UPDATE prompt_versions SET is_active = true, activated_at = now()"
            " WHERE prompt_id = $1 AND version = $2",
            prompt_id, version,
        )  # fmt: skip
        active = await _version_row(conn, prompt_id, version)
    log.info("prompt_active", prompt=prompt_id, version=version)
    return active


async def db_list_versions(conn: _Conn, prompt_id: int | None = None) -> list[PromptVersion]:
    rows = await conn.fetch(
        f"{_SELECT} WHERE ($1::bigint IS NULL OR v.prompt_id = $1)"
        " ORDER BY lower(p.name), v.version DESC",
        prompt_id,
    )
    return [PromptVersion(**dict(r)) for r in rows]


async def db_get_version(conn: _Conn, prompt_id: int, version: int | None) -> PromptVersion | None:
    if version is None:
        row = await conn.fetchrow(f"{_SELECT} WHERE v.prompt_id = $1 AND v.is_active", prompt_id)
    else:
        row = await conn.fetchrow(
            f"{_SELECT} WHERE v.prompt_id = $1 AND v.version = $2", prompt_id, version
        )
    return PromptVersion(**dict(row)) if row else None


async def resolve_set_site_prompt(
    pool: asyncpg.Pool, raw_host: object, prompt_id: int | None
) -> str:
    """Associe (ou retire, prompt_id None) le prompt de complétion d'un site."""
    host = clean_host(raw_host)
    async with pool.acquire() as conn:
        if prompt_id is None:
            await conn.execute("DELETE FROM site_prompts WHERE host = $1", host)
        else:
            try:
                await conn.execute(
                    "INSERT INTO site_prompts (host, prompt_id) VALUES ($1, $2)"
                    " ON CONFLICT (host) DO UPDATE SET prompt_id = $2, updated_at = now()",
                    host, prompt_id,
                )  # fmt: skip
            except asyncpg.ForeignKeyViolationError:
                raise PromptError(f"prompt n° {prompt_id} introuvable") from None
    log.info("prompt_site", hote=host, prompt=prompt_id)
    return host


async def db_site_prompts(conn: _Conn) -> dict[str, tuple[int, str]]:
    """hôte -> (prompt, nom) pour les sites qui ont un prompt associé."""
    rows = await conn.fetch(
        "SELECT s.host, s.prompt_id, p.name FROM site_prompts s"
        " JOIN prompts p ON p.id = s.prompt_id ORDER BY s.host"
    )
    return {r["host"]: (r["prompt_id"], r["name"]) for r in rows}


async def db_site_active_prompt(conn: _Conn, host: str) -> PromptVersion | None:
    """Version ACTIVE du prompt associé au site ; None si pas de prompt ou aucune active."""
    row = await conn.fetchrow(
        f"{_SELECT} JOIN site_prompts s ON s.prompt_id = v.prompt_id"
        " WHERE s.host = $1 AND v.is_active",
        host,
    )
    return PromptVersion(**dict(row)) if row else None


async def resolve_rename_prompt(pool: asyncpg.Pool, prompt_id: int, raw_name: object) -> str:
    name = _name(raw_name)
    try:
        done = await pool.fetchval(
            "UPDATE prompts SET name = $2 WHERE id = $1 RETURNING 1", prompt_id, name
        )
    except asyncpg.UniqueViolationError:
        raise PromptError(f"le nom « {name} » est déjà pris") from None
    if done is None:
        raise PromptError(f"prompt n° {prompt_id} introuvable")
    log.info("prompt_renomme", prompt=prompt_id)
    return name


async def resolve_delete_prompt(pool: asyncpg.Pool, prompt_id: int) -> None:
    """Supprime un prompt et ses versions ; REFUSÉ s'il est associé à un site.

    Décision de Gael (20 décembre 2026) : la suppression doit échouer sur un prompt
    utilisé, pour qu'un site ne perde jamais sa complétion en silence. La contrainte
    RESTRICT de site_prompts le garantit aussi en base ; on nomme ici les sites.
    """
    async with pool.acquire() as conn, conn.transaction():
        if not await conn.fetchval("SELECT 1 FROM prompts WHERE id = $1 FOR UPDATE", prompt_id):
            raise PromptError(f"prompt n° {prompt_id} introuvable")
        hosts = await conn.fetch(
            "SELECT host FROM site_prompts WHERE prompt_id = $1 ORDER BY host", prompt_id
        )
        if hosts:
            used = ", ".join(r["host"] for r in hosts)
            raise PromptError(f"prompt utilisé par {used} : retirez d'abord l'association du site")
        await conn.execute("DELETE FROM prompts WHERE id = $1", prompt_id)
    log.info("prompt_supprime", prompt=prompt_id)
