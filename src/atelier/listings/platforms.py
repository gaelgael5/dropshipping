"""Plateformes de vente : identifiant, libellé, longueurs maximales."""

from __future__ import annotations

import re
from dataclasses import dataclass

import asyncpg
import structlog

from atelier.candidates.repository import _Conn

log = structlog.get_logger(__name__)

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")


class PlatformError(ValueError):
    """Saisie refusée, au message montrable tel quel."""


@dataclass(frozen=True)
class Platform:
    slug: str
    label: str
    title_max: int
    description_max: int


async def db_list_platforms(conn: _Conn) -> list[Platform]:
    rows = await conn.fetch(
        "SELECT slug, label, title_max, description_max FROM sale_platforms ORDER BY label"
    )
    return [Platform(**dict(r)) for r in rows]


async def db_get_platform(conn: _Conn, slug: str) -> Platform | None:
    row = await conn.fetchrow(
        "SELECT slug, label, title_max, description_max FROM sale_platforms WHERE slug = $1", slug
    )
    return Platform(**dict(row)) if row else None


def _bounded(raw: str, low: int, high: int, what: str) -> int:
    if not raw.strip().isdigit() or not low <= int(raw) <= high:
        raise PlatformError(f"{what} : un nombre entre {low} et {high} est attendu")
    return int(raw)


async def resolve_add_platform(
    pool: asyncpg.Pool, slug: str, label: str, title_max: str, description_max: str
) -> None:
    clean_slug, clean_label = slug.strip().lower(), label.strip()
    if not SLUG_RE.fullmatch(clean_slug):
        raise PlatformError("identifiant : minuscules, chiffres, - et _, 40 caractères au plus")
    if not 1 <= len(clean_label) <= 100:
        raise PlatformError("le nom doit faire de 1 à 100 caractères")
    t_max = _bounded(title_max, 10, 1000, "longueur maximale du titre")
    d_max = _bounded(description_max, 50, 50000, "longueur maximale de la description")
    try:
        await pool.execute(
            "INSERT INTO sale_platforms (slug, label, title_max, description_max)"
            " VALUES ($1, $2, $3, $4)",
            clean_slug, clean_label, t_max, d_max,
        )  # fmt: skip
    except asyncpg.UniqueViolationError:
        raise PlatformError(f"l'identifiant « {clean_slug} » est déjà pris") from None
    log.info("plateforme_ajoutee", plateforme=clean_slug)


async def resolve_delete_platform(pool: asyncpg.Pool, slug: str) -> bool:
    try:
        done = await pool.fetchval("DELETE FROM sale_platforms WHERE slug = $1 RETURNING 1", slug)
    # ON DELETE RESTRICT lève RestrictViolationError (et non ForeignKeyViolationError).
    except (asyncpg.RestrictViolationError, asyncpg.ForeignKeyViolationError):
        raise PlatformError(
            "des textes d'annonce existent pour cette plateforme : elle ne peut pas être retirée"
        ) from None
    return done is not None


PLATFORM_EDITABLE = ("label", "title_max", "description_max")


async def resolve_update_platform_field(
    pool: asyncpg.Pool, slug: str, field: str, raw: str
) -> Platform | None:
    """Modifie UN champ d'une plateforme, avec les bornes de la création."""
    if field not in PLATFORM_EDITABLE:
        raise PlatformError(f"champ inconnu ; champs possibles : {', '.join(PLATFORM_EDITABLE)}")
    if field == "label":
        value: object = raw.strip()
        if not 1 <= len(raw.strip()) <= 100:
            raise PlatformError("le nom doit faire de 1 à 100 caractères")
    elif field == "title_max":
        value = _bounded(raw, 10, 1000, "longueur maximale du titre")
    else:
        value = _bounded(raw, 50, 50000, "longueur maximale de la description")
    # Nom de colonne issu de PLATFORM_EDITABLE (liste blanche), jamais de la requête.
    row = await pool.fetchrow(
        f"UPDATE sale_platforms SET {field} = $2 WHERE slug = $1"  # noqa: S608
        " RETURNING slug, label, title_max, description_max",
        slug, value,
    )  # fmt: skip
    if row is None:
        return None
    log.info("plateforme_modifiee", plateforme=slug, champ=field)
    return Platform(**dict(row))
