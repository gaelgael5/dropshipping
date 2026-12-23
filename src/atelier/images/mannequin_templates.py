"""Modèles de génération de mannequins (prompts) et les photos qu'ils ont produites.

Demande de Gael du 21 décembre 2026 : gérer les mannequins par prompt, en liste et en
CRUD, avec les photos déjà générées rattachées à leur prompt.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

import asyncpg
import structlog

from atelier.candidates.repository import _Conn
from atelier.images import repository as repo
from atelier.images.mannequins import (
    MAX_DESCRIPTION,
    ClientFactory,
    MannequinError,
    resolve_create_mannequin,
)
from atelier.images.photos import GENDERS
from atelier.images.store import ImageStore

log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class TemplateInfo:
    id: int
    name: str
    gender: str
    description: str
    photo_count: int


def _clean(name: object, gender: object, description: object) -> tuple[str, str, str]:
    clean_name = name.strip() if isinstance(name, str) else ""
    text = description.strip() if isinstance(description, str) else ""
    if not 1 <= len(clean_name) <= 120:
        raise MannequinError("le nom doit faire de 1 à 120 caractères")
    if gender not in GENDERS:
        raise MannequinError("genre : femme, homme ou neutre")
    if not 3 <= len(text) <= MAX_DESCRIPTION:
        raise MannequinError(f"la description doit faire de 3 à {MAX_DESCRIPTION} caractères")
    return clean_name, str(gender), text


async def db_list_templates(conn: _Conn) -> list[TemplateInfo]:
    rows = await conn.fetch(
        "SELECT t.id, t.name, t.gender, t.description,"
        " (SELECT count(*) FROM reference_photos r WHERE r.template_id = t.id) AS photo_count"
        " FROM mannequin_templates t ORDER BY t.gender, lower(t.name)"
    )
    return [TemplateInfo(**dict(r)) for r in rows]


async def db_get_template(conn: _Conn, template_id: int) -> TemplateInfo | None:
    rows = [t for t in await db_list_templates(conn) if t.id == template_id]
    return rows[0] if rows else None


async def resolve_create_template(
    pool: asyncpg.Pool, name: object, gender: object, description: object
) -> int:
    clean_name, clean_gender, text = _clean(name, gender, description)
    try:
        template_id = await pool.fetchval(
            "INSERT INTO mannequin_templates (name, gender, description) VALUES ($1, $2, $3)"
            " RETURNING id",
            clean_name, clean_gender, text,
        )  # fmt: skip
    except asyncpg.UniqueViolationError:
        raise MannequinError(f"le nom « {clean_name} » est déjà pris") from None
    log.info("modele_mannequin_cree", modele=template_id)
    return int(template_id)


async def resolve_update_template(
    pool: asyncpg.Pool, template_id: int, name: object, gender: object, description: object
) -> None:
    """Modifie le prompt ; les photos DÉJÀ générées ne changent pas (elles restent)."""
    clean_name, clean_gender, text = _clean(name, gender, description)
    try:
        done = await pool.fetchval(
            "UPDATE mannequin_templates SET name = $2, gender = $3, description = $4,"
            " updated_at = now() WHERE id = $1 RETURNING 1",
            template_id, clean_name, clean_gender, text,
        )  # fmt: skip
    except asyncpg.UniqueViolationError:
        raise MannequinError(f"le nom « {clean_name} » est déjà pris") from None
    if done is None:
        raise MannequinError(f"modèle n° {template_id} introuvable")


async def resolve_delete_template(pool: asyncpg.Pool, template_id: int) -> None:
    async with pool.acquire() as conn:
        count = await conn.fetchval(
            "SELECT count(*) FROM reference_photos WHERE template_id = $1", template_id
        )
        if count:
            raise MannequinError(f"ce modèle a encore {count} photo(s) : supprimez-les d'abord")
        done = await conn.fetchval(
            "DELETE FROM mannequin_templates WHERE id = $1 RETURNING 1", template_id
        )
    if done is None:
        raise MannequinError(f"modèle n° {template_id} introuvable")
    log.info("modele_mannequin_supprime", modele=template_id)


async def resolve_generate_from_template(
    pool: asyncpg.Pool, store: ImageStore, client_factory: ClientFactory, template_id: int
) -> repo.ReferenceRow:
    """Génère une nouvelle photo de mannequin d'après le prompt, rattachée au modèle."""
    async with pool.acquire() as conn:
        template = await db_get_template(conn, template_id)
    if template is None:
        raise MannequinError(f"modèle n° {template_id} introuvable")
    label = f"{template.name} — n° {template.photo_count + 1}"
    return await resolve_create_mannequin(
        pool, store, client_factory, label, template.description, template.gender, template_id,
        await _anchor(pool, store, template_id),
    )  # fmt: skip


async def _anchor(pool: asyncpg.Pool, store: ImageStore, template_id: int) -> bytes | None:
    # La photo par défaut du profil s'il en a une (celle que Gael a retenue), sinon la plus
    # ancienne : c'est elle qui fixe le visage et le lieu des suivantes.
    path = await pool.fetchval(
        "SELECT file_path FROM reference_photos WHERE template_id = $1"
        " ORDER BY is_default DESC, id LIMIT 1",
        template_id,
    )
    if path is None:
        return None
    return await asyncio.to_thread(store.resolve(path).read_bytes)
