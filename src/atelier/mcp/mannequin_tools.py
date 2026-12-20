"""Outils MCP des mannequins virtuels (photos de référence de la photo portée)."""

from __future__ import annotations

from typing import Any

from atelier.images import repository as repo
from atelier.images.mannequins import MannequinError, resolve_create_mannequin
from atelier.images.normalize import InvalidImageError
from atelier.images.photos import GENDERS
from atelier.mcp.category_tools import _CREATE, _WRITE, _id, _str
from atelier.mcp.tools import Tool, ToolContext, ToolInputError, _schema


def _row(r: repo.ReferenceRow, ctx: ToolContext) -> dict[str, Any]:
    return {
        "reference_id": r.id, "label": r.label, "gender": r.gender, "default": r.is_default,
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
         "Choisit le mannequin utilisé par défaut pour les photos portées.",
         _schema({"reference_id": {"type": "integer", "minimum": 1}}, ["reference_id"]),
         _set_default, _WRITE),
)  # fmt: skip
