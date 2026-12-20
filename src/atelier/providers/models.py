"""Catalogue des modèles d'IA par type de fournisseur et par usage (texte, image)."""

from __future__ import annotations

from dataclasses import dataclass

import asyncpg
import structlog

from atelier.candidates.repository import _Conn
from atelier.providers.registry import KINDS, MODEL_RE, TEXT_ONLY_KINDS, ProviderInputError

log = structlog.get_logger(__name__)

USAGES = ("texte", "image")


@dataclass(frozen=True)
class ModelInfo:
    id: int
    kind: str
    usage: str
    model: str
    label: str | None
    reads_images: bool
    used_by: int  # nombre de fournisseurs qui l'utilisent

    @property
    def display(self) -> str:
        return self.label or self.model


async def db_list_models(conn: _Conn) -> list[ModelInfo]:
    rows = await conn.fetch(
        "SELECT m.id, m.kind, m.usage, m.model, m.label, m.reads_images,"
        " (SELECT count(*) FROM ai_providers p WHERE p.kind = m.kind AND"
        "   ((m.usage = 'texte' AND p.text_model = m.model)"
        "    OR (m.usage = 'image' AND p.image_model = m.model))) AS used_by"
        " FROM ai_models m ORDER BY m.kind, m.usage DESC, m.position, m.model"
    )
    return [ModelInfo(**dict(r)) for r in rows]


async def db_model_exists(conn: _Conn, kind: str, usage: str, model: str) -> bool:
    found = await conn.fetchval(
        "SELECT 1 FROM ai_models WHERE kind = $1 AND usage = $2 AND model = $3",
        kind, usage, model,
    )  # fmt: skip
    return found is not None


async def resolve_add_model(
    pool: asyncpg.Pool, kind: str, usage: str, model: str, label: str, reads_images: bool
) -> None:
    clean = model.strip()
    if kind not in KINDS:
        raise ProviderInputError(f"type de fournisseur inconnu : {kind}")
    if usage not in USAGES:
        raise ProviderInputError("usage : texte ou image")
    if usage == "image" and kind in TEXT_ONLY_KINDS:
        raise ProviderInputError(f"{KINDS[kind]} ne génère pas d'images")
    if not MODEL_RE.fullmatch(clean):
        raise ProviderInputError("nom de modèle invalide (lettres, chiffres, . _ - uniquement)")
    try:
        await pool.execute(
            "INSERT INTO ai_models (kind, usage, model, label, reads_images, position)"
            " VALUES ($1, $2, $3, $4, $5,"
            " (SELECT coalesce(max(position), 0) + 10 FROM ai_models WHERE kind = $1))",
            kind, usage, clean, label.strip() or None, reads_images and usage == "texte",
        )  # fmt: skip
    except asyncpg.UniqueViolationError:
        raise ProviderInputError(f"le modèle « {clean} » est déjà au catalogue") from None
    log.info("modele_ajoute", type=kind, usage=usage, modele=clean)


async def resolve_delete_model(pool: asyncpg.Pool, model_id: int) -> None:
    async with pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            "SELECT kind, usage, model FROM ai_models WHERE id = $1 FOR UPDATE", model_id
        )
        if row is None:
            raise ProviderInputError("modèle introuvable")
        column = "text_model" if row["usage"] == "texte" else "image_model"
        # Colonne choisie parmi deux noms fixes : sûre à interpoler.
        users = await conn.fetch(
            f"SELECT name FROM ai_providers WHERE kind = $1 AND {column} = $2",  # noqa: S608
            row["kind"], row["model"],
        )  # fmt: skip
        if users:
            names = ", ".join(r["name"] for r in users)
            raise ProviderInputError(
                f"« {row['model']} » est utilisé par {names} : changez d'abord leur modèle"
            )
        await conn.execute("DELETE FROM ai_models WHERE id = $1", model_id)
    log.info("modele_supprime", modele=row["model"])
