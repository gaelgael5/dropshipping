"""Outils MCP de gestion de l'arbre des catégories (demande de Gael du 20 décembre 2026).

Mêmes fonctions que l'écran Catégories : mêmes bornes, même contrôle de boucle. La
suppression est permise (décision du même jour) mais seulement d'une catégorie vide.
"""

from __future__ import annotations

from typing import Any

from atelier.candidates import categories as cats
from atelier.candidates import category_admin as admin
from atelier.candidates.fields import FieldValueError
from atelier.mcp.tools import Tool, ToolContext, ToolInputError, _int, _schema

_WRITE = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True}
_CREATE = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False}
_DELETE = {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False}
_CAT_ID = {"type": "integer", "minimum": 1, "description": "Identifiant de la catégorie."}
_PLATFORM = {"type": "string", "description": "Identifiant de la plateforme (ex. vinted)."}


def _id(args: dict[str, Any], name: str = "category_id") -> int:
    value = _int(args, name, None, 1, 2**62)
    if value is None:
        raise ToolInputError(f"« {name} » est obligatoire")
    return value


def _str(args: dict[str, Any], name: str, required: bool = True) -> str:
    value = args.get(name)
    if value is None and not required:
        return ""
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if not isinstance(value, str):
        raise ToolInputError(f"« {name} » doit être une chaîne")
    return value


async def _list(ctx: ToolContext, _args: dict[str, Any]) -> Any:
    async with ctx.pool.acquire() as conn:
        rows = await admin.db_list_category_rows(conn)
        positions = {r["id"]: r["position"] for r in await cats.db_list_categories(conn)}
        effective = {r.id: await cats.db_effective_defaults(conn, r.id) for r in rows}
    return {"categories": [
        {"id": r.id, "parent_id": r.parent_id, "label": r.label, "depth": r.depth,
         "position": positions[r.id], "own_defaults": r.own_defaults,
         # Défauts effectifs : la valeur vide d'une catégorie est héritée de son
         # plus proche ancêtre ; c'est elle qui préremplit une candidate classée ici.
         "effective_defaults": effective[r.id], "candidate_count": r.candidate_count,
         "child_count": r.child_count, "platform_mappings": r.mappings}
        for r in rows
    ]}  # fmt: skip


async def _create(ctx: ToolContext, args: dict[str, Any]) -> Any:
    parent = _int(args, "parent_id", None, 1, 2**62)
    form = {name: _str(args, name, required=name == "label") for name in admin.FORM_FIELDS}
    try:
        new_id = await admin.resolve_create_category(ctx.pool, parent, form)
    except FieldValueError as exc:
        raise ToolInputError(str(exc)) from None
    except cats.CategoryNotFoundError:
        raise ToolInputError(f"catégorie parente n° {parent} introuvable") from None
    return {"category_id": new_id, "parent_id": parent}


async def _update_field(ctx: ToolContext, args: dict[str, Any]) -> Any:
    category_id, field = _id(args), _str(args, "field")
    try:
        stored = await admin.resolve_update_category_field(
            ctx.pool, category_id, field, _str(args, "value")
        )
    except FieldValueError as exc:
        raise ToolInputError(f"« {field} » : {exc}") from None
    except cats.CategoryNotFoundError:
        raise ToolInputError(f"catégorie n° {category_id} introuvable") from None
    return {"category_id": category_id, "field": field, "stored": stored}


async def _move(ctx: ToolContext, args: dict[str, Any]) -> Any:
    category_id = _id(args)
    if "parent_id" not in args:
        raise ToolInputError("« parent_id » est obligatoire (null pour la racine)")
    parent = _int(args, "parent_id", None, 1, 2**62)
    try:
        await cats.resolve_move_category(ctx.pool, category_id, parent)
    except cats.CategoryNotFoundError as exc:
        raise ToolInputError(f"catégorie n° {exc.args[0]} introuvable") from None
    except cats.CategoryCycleError as exc:
        raise ToolInputError(str(exc)) from None
    return {"category_id": category_id, "parent_id": parent}


async def _set_mapping(ctx: ToolContext, args: dict[str, Any]) -> Any:
    category_id = _id(args)
    platform, external = _str(args, "platform"), _str(args, "platform_category_id")
    try:
        await cats.resolve_set_mapping(ctx.pool, category_id, platform, external)
    except cats.CategoryNotFoundError:
        raise ToolInputError(f"catégorie n° {category_id} introuvable") from None
    except ValueError as exc:
        raise ToolInputError(str(exc)) from None
    return {"category_id": category_id, "platform": platform.strip().lower(),
            "platform_category_id": external.strip()}  # fmt: skip


async def _remove_mapping(ctx: ToolContext, args: dict[str, Any]) -> Any:
    category_id, platform = _id(args), _str(args, "platform").strip().lower()
    async with ctx.pool.acquire() as conn:
        if not await cats.db_delete_mapping(conn, category_id, platform):
            raise ToolInputError(
                f"aucune correspondance de la catégorie n° {category_id} vers « {platform} »"
            )
    return {"category_id": category_id, "platform": platform, "removed": True}


async def _delete(ctx: ToolContext, args: dict[str, Any]) -> Any:
    category_id = _id(args)
    try:
        # Garde-fou : refusée tant que la catégorie porte une sous-catégorie ou une
        # candidate (aucune suppression en cascade, aucune candidate déclassée en silence).
        await cats.resolve_delete_category(ctx.pool, category_id)
    except cats.CategoryNotFoundError:
        raise ToolInputError(f"catégorie n° {category_id} introuvable") from None
    except cats.CategoryInUseError as exc:
        raise ToolInputError(str(exc)) from None
    return {"category_id": category_id, "deleted": True}


_TEXT = {"type": "string"}
CATEGORY_TOOLS = (
    Tool("list_categories",
         "Liste l'arbre des catégories, en profondeur d'abord : parent, profondeur, défauts"
         " propres et effectifs (hérités du plus proche ancêtre), correspondances vers les"
         " plateformes et nombre de candidates classées.",
         _schema({}, []), _list),
    Tool("create_category",
         "Crée une catégorie, à la racine ou sous parent_id. Les gabarits laissés vides sont"
         " hérités du parent.",
         _schema({"label": _TEXT, "parent_id": {"type": "integer", "minimum": 1},
                  "position": {"type": "integer", "minimum": 0},
                  "photo_prompt_template": _TEXT, "description_template": _TEXT,
                  "parcel_size": _TEXT}, ["label"]),
         _create, _CREATE),
    Tool("update_category_field",
         "Modifie UN champ d'une catégorie. Une valeur vide efface un gabarit, qui redevient"
         " hérité du parent.",
         _schema({"category_id": _CAT_ID,
                  "field": {"type": "string", "enum": list(admin.FORM_FIELDS)},
                  "value": _TEXT}, ["category_id", "field", "value"]),
         _update_field, _WRITE),
    Tool("move_category",
         "Déplace une catégorie sous parent_id (null = racine). Refusé s'il créerait une"
         " boucle (parent descendant de la catégorie).",
         _schema({"category_id": _CAT_ID,
                  "parent_id": {"type": ["integer", "null"], "minimum": 1}},
                 ["category_id", "parent_id"]),
         _move, _WRITE),
    Tool("set_category_platform_mapping",
         "Pose ou remplace la correspondance d'une catégorie vers la catégorie d'UNE"
         " plateforme de vente.",
         _schema({"category_id": _CAT_ID, "platform": _PLATFORM,
                  "platform_category_id": _TEXT},
                 ["category_id", "platform", "platform_category_id"]),
         _set_mapping, _WRITE),
    Tool("remove_category_platform_mapping",
         "Retire la correspondance d'une catégorie vers une plateforme.",
         _schema({"category_id": _CAT_ID, "platform": _PLATFORM}, ["category_id", "platform"]),
         _remove_mapping, _DELETE),
    Tool("delete_category",
         "Supprime une catégorie VIDE. Refusé tant qu'elle porte une sous-catégorie ou une"
         " candidate : les déplacer ou reclasser d'abord.",
         _schema({"category_id": _CAT_ID}, ["category_id"]),
         _delete, _DELETE),
)  # fmt: skip
