"""Outils MCP d'écriture : créer, compléter un champ, lancer et suivre une génération.

Découpés par décision (ticket) : jamais un outil qui prend tous les champs d'une
candidate, qu'un agent remplirait de travers. Aucun ne publie ni ne supprime ; aucun
ne transporte de binaire (une image entre par l'API HTTP, l'outil rend l'URL de dépôt).
"""

from __future__ import annotations

from typing import Any

from atelier.candidates.capture import resolve_capture_url
from atelier.candidates.fiche import NotFoundError, resolve_update_field
from atelier.candidates.fields import (
    CANDIDATE_FIELDS,
    CANDIDATE_PREP_FIELDS,
    LINK_FIELDS,
    FieldValueError,
)
from atelier.candidates.url_normalizer import InvalidUrlError
from atelier.capturers.service import db_get_owner_id
from atelier.generation import repository as jobs
from atelier.generation.service import (
    GenerationRequestError,
    db_generation_form,
    resolve_request_generation_once,
)
from atelier.mcp.category_tools import CATEGORY_TOOLS
from atelier.mcp.mannequin_tools import MANNEQUIN_TOOLS
from atelier.mcp.page_tools import PAGE_TOOLS
from atelier.mcp.prompt_tools import PROMPT_TOOLS
from atelier.mcp.reading_tools import READING_TOOLS, RELAUNCH_TOOL
from atelier.mcp.settings_tools import SETTINGS_TOOLS
from atelier.mcp.tools import _ID, TOOLS, Tool, ToolContext, ToolInputError, _int, _schema

_CANDIDATE_EDITABLE = {**CANDIDATE_FIELDS, **CANDIDATE_PREP_FIELDS}
_WRITE = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True}


def _text(args: dict[str, Any], name: str, required: bool = True) -> str | None:
    value = args.get(name)
    if value is None and not required:
        return None
    if not isinstance(value, str):
        raise ToolInputError(f"« {name} » doit être une chaîne")
    return value


async def _create_from_url(ctx: ToolContext, args: dict[str, Any]) -> Any:
    url = _text(args, "url")
    async with ctx.pool.acquire() as conn:
        # La surface MCP sert l'agent de Gael (ticket : pas d'autre agent sans lui
        # demander) : ce qu'elle crée est attribué au capteur propriétaire.
        owner_id = await db_get_owner_id(conn)
    try:
        result = await resolve_capture_url(ctx.pool, owner_id, url or "")
    except InvalidUrlError as exc:
        raise ToolInputError(str(exc)) from None
    return {"candidate_id": result.candidate_id, "created": result.created, "title": result.title}


async def _update_field(
    ctx: ToolContext, args: dict[str, Any], table: str, specs: dict[str, Any], id_name: str
) -> Any:
    row_id = _int(args, id_name, None, 1, 2**62)
    field, value = _text(args, "field"), _text(args, "value")
    if row_id is None:
        raise ToolInputError(f"« {id_name} » est obligatoire")
    if field not in specs:
        # Refus qui NOMME le champ, avant toute écriture (ticket).
        raise ToolInputError(f"champ inconnu : « {field} » ; champs possibles : {', '.join(specs)}")
    try:
        stored = await resolve_update_field(ctx.pool, table, row_id, field or "", value or "")
    except FieldValueError as exc:
        raise ToolInputError(f"« {field} » : {exc}") from None
    except NotFoundError:
        raise ToolInputError(f"n° {row_id} introuvable") from None
    return {id_name: row_id, "field": field, "stored": specs[field or ""].display(stored)}


async def _update_candidate_field(ctx: ToolContext, args: dict[str, Any]) -> Any:
    return await _update_field(ctx, args, "candidates", _CANDIDATE_EDITABLE, "candidate_id")


async def _update_link_field(ctx: ToolContext, args: dict[str, Any]) -> Any:
    return await _update_field(ctx, args, "purchase_links", LINK_FIELDS, "link_id")


async def _start_generation(ctx: ToolContext, args: dict[str, Any]) -> Any:
    cid = _int(args, "candidate_id", None, 1, 2**62)
    if cid is None:
        raise ToolInputError("« candidate_id » est obligatoire")
    async with ctx.pool.acquire() as conn:
        defaults = await db_generation_form(conn, cid)
    source = _int(args, "source_photo_id", defaults.source_photo_id, 1, 2**62)
    reference = _int(args, "reference_id", defaults.reference_id, 1, 2**62)
    prompt = _text(args, "prompt", required=False)
    try:
        request = await resolve_request_generation_once(
            ctx.pool,
            cid,
            source,
            reference,
            defaults.prompt if prompt is None else prompt,
            # Pas de mannequin pour la catégorie : refus avec la raison (pas de repli).
            no_reference_reason=defaults.reference_note,
        )
    except GenerationRequestError as exc:
        raise ToolInputError(str(exc)) from None
    if ctx.wakeup is not None and not request.reused:
        ctx.wakeup.set()
    return {"job_id": request.job_id, "already_requested": request.reused}


async def _generation_status(ctx: ToolContext, args: dict[str, Any]) -> Any:
    job_id = _int(args, "job_id", None, 1, 2**62)
    if job_id is None:
        raise ToolInputError("« job_id » est obligatoire")
    async with ctx.pool.acquire() as conn:
        job = await jobs.db_get_job(conn, job_id)
    if job is None:
        raise ToolInputError(f"traitement n° {job_id} introuvable")
    photo = None
    if job.photo_id is not None and job.photo_path is not None:
        photo = {"id": job.photo_id, "url": ctx.public_base + ctx.store.url_for(job.photo_path),
                 "provider": job.provider}  # fmt: skip
    return {"job_id": job.id, "candidate_id": job.candidate_id, "status": job.status,
            "finished": job.finished, "error": job.error, "photo": photo}  # fmt: skip


async def _upload_url(ctx: ToolContext, args: dict[str, Any]) -> Any:
    cid = _int(args, "candidate_id", None, 1, 2**62)
    if cid is None:
        raise ToolInputError("« candidate_id » est obligatoire")
    return {
        "upload_url": f"{ctx.public_base}/api/candidates/{cid}/photos",
        "method": "POST",
        "encoding": "multipart/form-data, fichier dans le champ « file »",
        "auth": "la même que pour /mcp : Authorization: Bearer <jeton> ou X-Api-Key",
        "note": "Le fichier passe par HTTP, jamais par un appel d'outil.",
    }


_FIELD_ARGS = {
    "field": {"type": "string", "description": "Nom du champ (liste dans la description)."},
    "value": {"type": "string", "description": "Nouvelle valeur, en texte ; vide = effacer."},
}

WRITE_TOOLS = (
    Tool(
        "create_candidate_from_url",
        "Crée une candidate à partir de l'URL d'un article sur un site d'achat. Si l'URL"
        " (normalisée) est déjà connue, rend la candidate existante sans rien créer :"
        " l'appel peut être répété sans doublon.",
        _schema({"url": {"type": "string", "description": "URL de la page produit."}}, ["url"]),
        _create_from_url,
        _WRITE,
    ),
    Tool(
        "update_candidate_field",
        "Modifie UN attribut d'une candidate ; les autres restent tels quels. Champs : "
        + ", ".join(f"{n} ({s.label})" for n, s in _CANDIDATE_EDITABLE.items())
        + ". Prix au format 12,50. Rend la valeur retenue.",
        _schema({"candidate_id": _ID, **_FIELD_ARGS}, ["candidate_id", "field", "value"]),
        _update_candidate_field,
        _WRITE,
    ),
    Tool(
        "update_purchase_link_field",
        "Modifie UN attribut d'un lien d'achat (identifiant dans get_candidate). Champs : "
        + ", ".join(f"{n} ({s.label})" for n, s in LINK_FIELDS.items())
        + ". Devise en code ISO (EUR) ; expédition Europe : oui, non ou inconnu ;"
        " tailles séparées par des virgules.",
        _schema(
            {
                "link_id": {"type": "integer", "minimum": 1, "description": "Identifiant du lien."},
                **_FIELD_ARGS,
            },
            ["link_id", "field", "value"],
        ),
        _update_link_field,
        _WRITE,
    ),
    Tool(
        "start_photo_generation",
        "Lance la génération de la photo portée (asynchrone) et rend un job_id à suivre avec"
        " get_generation_status. Sans argument optionnel : premier visuel, référence par"
        " défaut, prompt de la candidate. Répété aux mêmes entrées, rend le traitement"
        " existant tant qu'il est en attente, en cours ou réussi (already_requested) ;"
        " après un échec, en crée un nouveau.",
        _schema(
            {
                "candidate_id": _ID,
                "source_photo_id": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Visuel source.",
                },
                "reference_id": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Photo de référence.",
                },
                "prompt": {
                    "type": "string",
                    "description": "Prompt ; défaut : celui de la candidate.",
                },
            },
            ["candidate_id"],
        ),
        _start_generation,
        _WRITE,
    ),
    Tool(
        "get_generation_status",
        "État d'une génération : en_attente, en_cours, reussi, erreur ou expire ; motif en"
        " cas d'échec ; URL de la photo produite une fois réussie.",
        _schema({"job_id": {"type": "integer", "minimum": 1}}, ["job_id"]),
        _generation_status,
    ),
    Tool(
        "get_photo_upload_url",
        "Rend l'URL HTTP où déposer un visuel pour une candidate (POST multipart, champ"
        " « file », même authentification que /mcp). Les images ne passent jamais par un"
        " appel d'outil.",
        _schema({"candidate_id": _ID}, ["candidate_id"]),
        _upload_url,
    ),
)

ALL_TOOLS: dict[str, Tool] = {
    **TOOLS,
    **{t.name: t for t in WRITE_TOOLS},
    **{t.name: t for t in PAGE_TOOLS},
    **{t.name: t for t in READING_TOOLS},
    RELAUNCH_TOOL.name: RELAUNCH_TOOL,
    **{t.name: t for t in CATEGORY_TOOLS},
    **{t.name: t for t in SETTINGS_TOOLS},
    **{t.name: t for t in PROMPT_TOOLS},
    **{t.name: t for t in MANNEQUIN_TOOLS},
}
