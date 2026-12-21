"""Outils MCP des mannequins virtuels (photos de référence de la photo portée)."""

from __future__ import annotations

from typing import Any

from atelier.images import mannequin_templates as tpl
from atelier.images import repository as repo
from atelier.images.mannequins import MannequinError, resolve_create_mannequin
from atelier.images.normalize import InvalidImageError
from atelier.images.photos import GENDERS, ReferenceInUseError, resolve_delete_reference
from atelier.mcp.category_tools import _CREATE, _DELETE, _WRITE, _id, _str
from atelier.mcp.tools import Tool, ToolContext, ToolInputError, _schema


def _row(r: repo.ReferenceRow, ctx: ToolContext) -> dict[str, Any]:
    return {
        "reference_id": r.id, "label": r.label, "gender": r.gender, "default": r.is_default,
        "template_id": r.template_id,
        "width": r.width, "height": r.height, "url": ctx.store.url_for(r.file_path),
    }  # fmt: skip


async def _list(ctx: ToolContext, _args: dict[str, Any]) -> Any:
    async with ctx.pool.acquire() as conn:
        rows = await repo.db_list_references(conn)
    return {"mannequins": [_row(r, ctx) for r in rows]}


async def _create(ctx: ToolContext, args: dict[str, Any]) -> Any:
    if ctx.client_factory is None:
        raise ToolInputError("aucun fournisseur IA joignable depuis ce contexte")
    try:
        created = await resolve_create_mannequin(
            ctx.pool, ctx.store, ctx.client_factory, _str(args, "label"),
            _str(args, "description"), _str(args, "gender"),
        )  # fmt: skip
    except (MannequinError, InvalidImageError) as exc:
        raise ToolInputError(str(exc)) from None
    return _row(created, ctx)


async def _set_gender(ctx: ToolContext, args: dict[str, Any]) -> Any:
    reference_id, gender = _id(args, "reference_id"), _str(args, "gender")
    if gender not in GENDERS:
        raise ToolInputError("« gender » : femme ou homme")
    async with ctx.pool.acquire() as conn:
        if not await repo.db_set_reference_gender(conn, reference_id, gender):
            raise ToolInputError(f"mannequin n° {reference_id} introuvable")
    return {"reference_id": reference_id, "gender": gender}


async def _set_default(ctx: ToolContext, args: dict[str, Any]) -> Any:
    reference_id = _id(args, "reference_id")
    async with ctx.pool.acquire() as conn:
        if not await repo.db_set_default_reference(conn, reference_id):
            raise ToolInputError(f"mannequin n° {reference_id} introuvable")
    return {"reference_id": reference_id, "default": True}


def _template(t: tpl.TemplateInfo) -> dict[str, Any]:
    return {"template_id": t.id, "name": t.name, "gender": t.gender,
            "description": t.description, "photo_count": t.photo_count}  # fmt: skip


async def _list_templates(ctx: ToolContext, _args: dict[str, Any]) -> Any:
    async with ctx.pool.acquire() as conn:
        return {"templates": [_template(t) for t in await tpl.db_list_templates(conn)]}


async def _create_template(ctx: ToolContext, args: dict[str, Any]) -> Any:
    try:
        template_id = await tpl.resolve_create_template(
            ctx.pool, args.get("name"), args.get("gender"), args.get("description")
        )
    except MannequinError as exc:
        raise ToolInputError(str(exc)) from None
    async with ctx.pool.acquire() as conn:
        created = await tpl.db_get_template(conn, template_id)
    if created is None:  # écrit juste avant : son absence serait une base abîmée
        raise RuntimeError("modèle introuvable après création")
    return _template(created)


async def _update_template(ctx: ToolContext, args: dict[str, Any]) -> Any:
    template_id = _id(args, "template_id")
    try:
        await tpl.resolve_update_template(
            ctx.pool, template_id, args.get("name"), args.get("gender"), args.get("description")
        )
    except MannequinError as exc:
        raise ToolInputError(str(exc)) from None
    async with ctx.pool.acquire() as conn:
        updated = await tpl.db_get_template(conn, template_id)
    if updated is None:
        raise RuntimeError("modèle introuvable après modification")
    return _template(updated)


async def _delete_template(ctx: ToolContext, args: dict[str, Any]) -> Any:
    template_id = _id(args, "template_id")
    try:
        await tpl.resolve_delete_template(ctx.pool, template_id)
    except MannequinError as exc:
        raise ToolInputError(str(exc)) from None
    return {"template_id": template_id, "deleted": True}


async def _generate(ctx: ToolContext, args: dict[str, Any]) -> Any:
    if ctx.client_factory is None:
        raise ToolInputError("aucun fournisseur IA joignable depuis ce contexte")
    try:
        created = await tpl.resolve_generate_from_template(
            ctx.pool, ctx.store, ctx.client_factory, _id(args, "template_id")
        )
    except (MannequinError, InvalidImageError) as exc:
        raise ToolInputError(str(exc)) from None
    return _row(created, ctx)


async def _delete_photo(ctx: ToolContext, args: dict[str, Any]) -> Any:
    reference_id = _id(args, "reference_id")
    try:
        found = await resolve_delete_reference(ctx.pool, ctx.store, reference_id)
    except ReferenceInUseError as exc:
        raise ToolInputError(str(exc)) from None
    if not found:
        raise ToolInputError(f"mannequin n° {reference_id} introuvable")
    return {"reference_id": reference_id, "deleted": True}


_TPL_ID = {"type": "integer", "minimum": 1, "description": "Identifiant du modèle."}
_TPL_FIELDS = {"name": {"type": "string"}, "gender": {"type": "string", "enum": list(GENDERS)},
               "description": {"type": "string"}}  # fmt: skip
MANNEQUIN_TOOLS = (
    Tool("list_mannequins",
         "Liste les mannequins (photos de référence de la photo portée) : nom, par défaut ou"
         " non, URL de l'image.",
         _schema({}, []), _list),
    Tool("create_mannequin",
         "Crée un mannequin VIRTUEL par l'IA (fournisseur « image ») d'après une description"
         " (âge, silhouette, cheveux, teint) ; l'atelier impose toujours une personne fictive"
         " et adulte, en pied, sur fond neutre. Prend jusqu'à une minute.",
         _schema({"label": {"type": "string"}, "description": {"type": "string"},
                  "gender": {"type": "string", "enum": list(GENDERS)}},
                 ["label", "description", "gender"]),
         _create, _CREATE),
    Tool("set_mannequin_gender",
         "Renseigne ou corrige le genre d'un mannequin (femme ou homme).",
         _schema({"reference_id": {"type": "integer", "minimum": 1},
                  "gender": {"type": "string", "enum": list(GENDERS)}},
                 ["reference_id", "gender"]),
         _set_gender, _WRITE),
    Tool("set_default_mannequin",
         "Choisit le mannequin par défaut DE SON GENRE (un défaut femme, un défaut homme) :"
         " la photo portée prend le défaut du genre de l'article.",
         _schema({"reference_id": {"type": "integer", "minimum": 1}}, ["reference_id"]),
         _set_default, _WRITE),
    Tool("list_mannequin_templates",
         "Liste les modèles de génération de mannequins (prompts : nom, genre, description)"
         " et le nombre de photos que chacun a produites.",
         _schema({}, []), _list_templates),
    Tool("create_mannequin_template",
         "Crée un modèle de génération de mannequin (prompt réutilisable).",
         _schema(_TPL_FIELDS, ["name", "gender", "description"]), _create_template, _CREATE),
    Tool("update_mannequin_template",
         "Modifie un modèle de génération ; les photos déjà générées ne changent pas.",
         _schema({"template_id": _TPL_ID, **_TPL_FIELDS},
                 ["template_id", "name", "gender", "description"]),
         _update_template, _WRITE),
    Tool("delete_mannequin_template",
         "Supprime un modèle de génération SANS photo (supprimer d'abord ses photos).",
         _schema({"template_id": _TPL_ID}, ["template_id"]), _delete_template, _DELETE),
    Tool("generate_mannequin_from_template",
         "Génère une nouvelle photo de mannequin d'après un modèle (fournisseur « image »),"
         " rattachée à ce modèle. Prend jusqu'à une minute.",
         _schema({"template_id": _TPL_ID}, ["template_id"]), _generate, _CREATE),
    Tool("delete_mannequin",
         "Supprime une photo de mannequin. Refusé si elle a servi à des photos générées.",
         _schema({"reference_id": {"type": "integer", "minimum": 1}}, ["reference_id"]),
         _delete_photo, _DELETE),
)  # fmt: skip
