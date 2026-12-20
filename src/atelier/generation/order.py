"""Ordre des fournisseurs par usage : principal (rang 1), repli (rang 2)."""

from __future__ import annotations

from atelier.candidates.repository import _Conn

USAGES = ("image", "texte")


class OrderError(ValueError):
    """Réglage refusé, au message montrable tel quel."""


async def db_get_order(conn: _Conn, usage: str) -> list[str]:
    rows = await conn.fetch(
        "SELECT provider_name FROM ai_provider_order WHERE usage = $1 ORDER BY rank", usage
    )
    return [r["provider_name"] for r in rows]


async def db_set_order(conn: _Conn, usage: str, principal: str, fallback: str | None) -> None:
    if usage not in USAGES:
        raise OrderError(f"usage inconnu : {usage}")
    if not principal:
        raise OrderError("choisissez le fournisseur principal")
    if fallback == principal:
        raise OrderError("le repli doit être un autre fournisseur que le principal")
    rows = await conn.fetch("SELECT name, image_model FROM ai_providers")
    known = {r["name"]: r["image_model"] for r in rows}
    if principal not in known or (fallback and fallback not in known):
        raise OrderError("fournisseur inconnu")
    if usage == "image":
        # Un fournisseur sans modèle image (DeepSeek) ferait échouer chaque génération.
        for name in (principal, fallback):
            if name and not known[name]:
                raise OrderError(f"« {name} » ne génère pas d'images : choisissez-en un autre")
    # Remplacement complet dans une transaction : l'index (usage, provider_name)
    # refuserait un échange principal/repli fait ligne à ligne.
    async with conn.transaction():
        await conn.execute("DELETE FROM ai_provider_order WHERE usage = $1", usage)
        await conn.execute(
            "INSERT INTO ai_provider_order (usage, rank, provider_name) VALUES ($1, 1, $2)",
            usage, principal,
        )  # fmt: skip
        if fallback:
            await conn.execute(
                "INSERT INTO ai_provider_order (usage, rank, provider_name) VALUES ($1, 2, $2)",
                usage, fallback,
            )  # fmt: skip
