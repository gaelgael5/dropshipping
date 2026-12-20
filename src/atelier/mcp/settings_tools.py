"""Outils MCP de gestion des règles de validation et des plateformes de vente.

Demande de Gael du 20 décembre 2026. Une règle ne se supprime pas, elle se désactive ;
une plateforme se supprime seulement si aucun texte d'annonce ne l'utilise.
"""

from __future__ import annotations

from typing import Any

from atelier.candidates import validation as rules
from atelier.listings import platforms
from atelier.mcp.category_tools import _CREATE, _DELETE, _WRITE, _id, _str
from atelier.mcp.tools import Tool, ToolContext, ToolInputError, _schema

_RULE_ID = {"type": "integer", "minimum": 1, "description": "Identifiant de la règle."}
_SLUG = {"type": "string", "description": "Identifiant de la plateforme (ex. vinted)."}


def _rule(row: dict[str, Any]) -> dict[str, Any]:
    keys = ("id", "code", "kind", "params", "message", "enabled", "position")
    return {k: row[k] for k in keys}


async def _list_rules(ctx: ToolContext, _args: dict[str, Any]) -> Any:
    async with ctx.pool.acquire() as conn:
        found = await rules.db_list_rules(conn)
    # Le catalogue des types accompagne la liste : l'agent sait quels paramètres chaque
    # type accepte sans les deviner.
    return {"rules": [_rule(r) for r in found], "kinds": rules.RULE_PARAMS}


async def _create_rule(ctx: ToolContext, args: dict[str, Any]) -> Any:
    try:
        row = await rules.resolve_create_rule(
            ctx.pool, args.get("code"), _str(args, "kind"), args.get("params", {}),
            args.get("message"), args.get("position"),
        )  # fmt: skip
    except rules.RuleConfigError as exc:
        raise ToolInputError(str(exc)) from None
    return _rule(row)


async def _update_rule(ctx: ToolContext, args: dict[str, Any]) -> Any:
    rule_id, field = _id(args, "rule_id"), _str(args, "field")
    if "value" not in args:
        raise ToolInputError("« value » est obligatoire")
    try:
        row = await rules.resolve_update_rule(ctx.pool, rule_id, field, args["value"])
    except rules.RuleConfigError as exc:
        raise ToolInputError(f"« {field} » : {exc}") from None
    if row is None:
        raise ToolInputError(f"règle n° {rule_id} introuvable")
    return _rule(row)


async def _set_enabled(ctx: ToolContext, args: dict[str, Any]) -> Any:
    rule_id, enabled = _id(args, "rule_id"), args.get("enabled")
    if not isinstance(enabled, bool):
        raise ToolInputError("« enabled » doit être true ou false")
    async with ctx.pool.acquire() as conn:
        if not await rules.db_set_rule_enabled(conn, rule_id, enabled):
            raise ToolInputError(f"règle n° {rule_id} introuvable")
    return {"rule_id": rule_id, "enabled": enabled}


def _platform(p: platforms.Platform) -> dict[str, Any]:
    return {"slug": p.slug, "label": p.label, "title_max": p.title_max,
            "description_max": p.description_max}  # fmt: skip


async def _list_platforms(ctx: ToolContext, _args: dict[str, Any]) -> Any:
    async with ctx.pool.acquire() as conn:
        return {"platforms": [_platform(p) for p in await platforms.db_list_platforms(conn)]}


async def _create_platform(ctx: ToolContext, args: dict[str, Any]) -> Any:
    slug = _str(args, "slug")
    try:
        await platforms.resolve_add_platform(
            ctx.pool, slug, _str(args, "label"), _str(args, "title_max"),
            _str(args, "description_max"),
        )  # fmt: skip
    except platforms.PlatformError as exc:
        raise ToolInputError(str(exc)) from None
    async with ctx.pool.acquire() as conn:
        created = await platforms.db_get_platform(conn, slug.strip().lower())
    if created is None:  # écrite juste avant : son absence serait une base abîmée
        raise RuntimeError("plateforme introuvable après création")
    return _platform(created)


async def _update_platform(ctx: ToolContext, args: dict[str, Any]) -> Any:
    slug, field = _str(args, "slug"), _str(args, "field")
    try:
        updated = await platforms.resolve_update_platform_field(
            ctx.pool, slug, field, _str(args, "value")
        )
    except platforms.PlatformError as exc:
        raise ToolInputError(f"« {field} » : {exc}") from None
    if updated is None:
        raise ToolInputError(f"plateforme « {slug} » introuvable")
    return _platform(updated)


async def _delete_platform(ctx: ToolContext, args: dict[str, Any]) -> Any:
    slug = _str(args, "slug")
    try:
        # Garde-fou porté par la base (ON DELETE RESTRICT) : refusée tant qu'un texte
        # d'annonce l'utilise, ces textes ne sont jamais supprimés en cascade.
        done = await platforms.resolve_delete_platform(ctx.pool, slug)
    except platforms.PlatformError as exc:
        raise ToolInputError(str(exc)) from None
    if not done:
        raise ToolInputError(f"plateforme « {slug} » introuvable")
    return {"slug": slug, "deleted": True}


_ANY = {
    "type": ["string", "object", "integer"],
    "description": "Nouvelle valeur : texte (message), objet (params), entier (position).",
}
SETTINGS_TOOLS = (
    Tool("list_validation_rules",
         "Liste les règles de validation (actives ou non) et le catalogue des types de règle"
         " avec les paramètres que chacun accepte.",
         _schema({}, []), _list_rules),
    Tool("create_validation_rule",
         "Crée une règle de validation d'un type existant (voir list_validation_rules). Les"
         " paramètres sont vérifiés : une règle mal paramétrée est refusée.",
         _schema({"code": {"type": "string", "pattern": "^[a-z0-9_]{1,60}$"},
                  "kind": {"type": "string", "enum": list(rules.RULE_KINDS)},
                  "params": {"type": "object"}, "message": {"type": "string"},
                  "position": {"type": "integer", "minimum": 0}},
                 ["code", "kind", "message"]),
         _create_rule, _CREATE),
    Tool("update_validation_rule",
         "Modifie UN champ d'une règle : message, params (vérifiés selon son type) ou position.",
         _schema({"rule_id": _RULE_ID,
                  "field": {"type": "string", "enum": list(rules.RULE_EDITABLE)},
                  "value": _ANY}, ["rule_id", "field", "value"]),
         _update_rule, _WRITE),
    Tool("set_validation_rule_enabled",
         "Active ou désactive une règle. Une règle ne se supprime pas : elle se désactive.",
         _schema({"rule_id": _RULE_ID, "enabled": {"type": "boolean"}},
                 ["rule_id", "enabled"]),
         _set_enabled, _WRITE),
    Tool("list_platforms",
         "Liste les plateformes de vente et leurs longueurs maximales de titre et de"
         " description.",
         _schema({}, []), _list_platforms),
    Tool("create_platform",
         "Ajoute une plateforme de vente : identifiant (minuscules, chiffres, - et _), nom,"
         " longueur maximale du titre (10 à 1000) et de la description (50 à 50000).",
         _schema({"slug": _SLUG, "label": {"type": "string"},
                  "title_max": {"type": "integer", "minimum": 10, "maximum": 1000},
                  "description_max": {"type": "integer", "minimum": 50, "maximum": 50000}},
                 ["slug", "label", "title_max", "description_max"]),
         _create_platform, _CREATE),
    Tool("update_platform_field",
         "Modifie UN champ d'une plateforme : label, title_max ou description_max (mêmes"
         " bornes qu'à la création).",
         _schema({"slug": _SLUG,
                  "field": {"type": "string", "enum": list(platforms.PLATFORM_EDITABLE)},
                  "value": {"type": ["string", "integer"]}}, ["slug", "field", "value"]),
         _update_platform, _WRITE),
    Tool("delete_platform",
         "Supprime une plateforme. Refusé si des textes d'annonce l'utilisent.",
         _schema({"slug": _SLUG}, ["slug"]),
         _delete_platform, _DELETE),
)  # fmt: skip
