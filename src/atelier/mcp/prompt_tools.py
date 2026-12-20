"""Outils MCP des prompts IA et de la complétion de la fiche master (20 décembre 2026).

L'agent écrit et teste les prompts lui-même (décision de Gael) ; le test n'écrit
RIEN, il rend ce que la complétion produirait sur une page poussée.
"""

from __future__ import annotations

from typing import Any

from atelier.completion.service import CompletionRefusedError, resolve_inputs, resolve_propose
from atelier.completion.worker import db_requeue_completion
from atelier.mcp.category_tools import _CREATE, _DELETE, _WRITE, _id, _str
from atelier.mcp.tools import Tool, ToolContext, ToolInputError, _int, _schema
from atelier.prompts import service as prompts
from atelier.reading.service import ReadingConfigError

_PROMPT_ID = {"type": "integer", "minimum": 1, "description": "Identifiant du prompt."}
_VERSION = {"type": "integer", "minimum": 1}
_HOST = {"type": "string", "description": "Hôte du site d'achat, ex. fr.shein.com."}
_INSTR = {"type": "string", "description": "Consignes données au modèle (texte libre)."}


def _guard(exc: Exception) -> ToolInputError:
    return ToolInputError(str(exc))


async def _list(ctx: ToolContext, _args: dict[str, Any]) -> Any:
    async with ctx.pool.acquire() as conn:
        versions = await prompts.db_list_versions(conn)
        sites = await prompts.db_site_prompts(conn)
    by_prompt: dict[int, dict[str, Any]] = {}
    for v in versions:
        entry = by_prompt.setdefault(
            v.prompt_id,
            {"prompt_id": v.prompt_id, "name": v.name, "versions": [], "active_version": None},
        )
        entry["versions"].append({"version": v.version, "note": v.note, "active": v.is_active})
        if v.is_active:
            entry["active_version"] = v.version
    linked = [{"host": h, "prompt_id": p, "name": n} for h, (p, n) in sites.items()]
    return {"prompts": list(by_prompt.values()), "sites": linked}


async def _get(ctx: ToolContext, args: dict[str, Any]) -> Any:
    prompt_id, version = _id(args, "prompt_id"), _int(args, "version", None, 1, 10**6)
    async with ctx.pool.acquire() as conn:
        found = await prompts.db_get_version(conn, prompt_id, version)
    if found is None:
        what = f"version {version}" if version else "aucune version active"
        raise ToolInputError(f"prompt n° {prompt_id} : {what} introuvable")
    return found.as_dict()


async def _create(ctx: ToolContext, args: dict[str, Any]) -> Any:
    try:
        created = await prompts.resolve_create_prompt(
            ctx.pool, args.get("name"), args.get("instructions"),
            _str(args, "note", required=False) or None, ctx.caller,
        )  # fmt: skip
    except prompts.PromptError as exc:
        raise _guard(exc) from None
    return {
        **created.as_dict(),
        "message": "Version 1 enregistrée, inactive : testez puis activez.",
    }


async def _add_version(ctx: ToolContext, args: dict[str, Any]) -> Any:
    try:
        created = await prompts.resolve_add_version(
            ctx.pool, _id(args, "prompt_id"), args.get("instructions"),
            _str(args, "note", required=False) or None, ctx.caller,
        )  # fmt: skip
    except prompts.PromptError as exc:
        raise _guard(exc) from None
    return created.as_dict()


async def _activate(ctx: ToolContext, args: dict[str, Any]) -> Any:
    version = _int(args, "version", None, 1, 10**6)
    if version is None:
        raise ToolInputError("« version » est obligatoire")
    try:
        active = await prompts.resolve_activate(ctx.pool, _id(args, "prompt_id"), version)
    except prompts.PromptError as exc:
        raise _guard(exc) from None
    return active.as_dict()


async def _set_site(ctx: ToolContext, args: dict[str, Any]) -> Any:
    if "prompt_id" not in args:
        raise ToolInputError("« prompt_id » est obligatoire (null pour retirer l'association)")
    prompt_id = _int(args, "prompt_id", None, 1, 2**62)
    try:
        host = await prompts.resolve_set_site_prompt(ctx.pool, args.get("host"), prompt_id)
    except (prompts.PromptError, ReadingConfigError) as exc:
        raise _guard(exc) from None
    return {"host": host, "prompt_id": prompt_id}


async def _test(ctx: ToolContext, args: dict[str, Any]) -> Any:
    page_id = _id(args, "page_id")
    instructions = args.get("instructions")
    if instructions is None:
        async with ctx.pool.acquire() as conn:
            found = await prompts.db_get_version(
                conn, _id(args, "prompt_id"), _int(args, "version", None, 1, 10**6)
            )
        if found is None:
            raise ToolInputError("prompt ou version introuvable (ou aucune version active)")
        instructions = found.instructions
    if not isinstance(instructions, str) or not instructions.strip():
        raise ToolInputError("« instructions » : texte non vide attendu")
    if ctx.client_factory is None:
        raise ToolInputError("aucun fournisseur IA joignable depuis ce contexte")
    try:
        inputs = await resolve_inputs(ctx.pool, ctx.store, page_id)
        outcome = await resolve_propose(ctx.pool, ctx.store, ctx.client_factory, instructions,
                                        inputs)  # fmt: skip
    except CompletionRefusedError as exc:
        raise _guard(exc) from None
    return {**outcome.as_dict(), "page_id": page_id, "candidate_id": inputs.candidate_id,
            "photos_sent": len(inputs.photo_paths), "written": []}  # fmt: skip


async def _rename(ctx: ToolContext, args: dict[str, Any]) -> Any:
    prompt_id = _id(args, "prompt_id")
    try:
        name = await prompts.resolve_rename_prompt(ctx.pool, prompt_id, args.get("name"))
    except prompts.PromptError as exc:
        raise _guard(exc) from None
    return {"prompt_id": prompt_id, "name": name}


async def _delete(ctx: ToolContext, args: dict[str, Any]) -> Any:
    prompt_id = _id(args, "prompt_id")
    try:
        await prompts.resolve_delete_prompt(ctx.pool, prompt_id)
    except prompts.PromptError as exc:
        raise _guard(exc) from None
    return {"prompt_id": prompt_id, "deleted": True}


async def _relaunch(ctx: ToolContext, args: dict[str, Any]) -> Any:
    page_id = _id(args, "page_id")
    async with ctx.pool.acquire() as conn:
        if not await db_requeue_completion(conn, page_id):
            raise ToolInputError(
                f"page n° {page_id} : introuvable, sans candidate, ou complétion en cours"
            )
    if ctx.completion_wakeup is not None:
        ctx.completion_wakeup.set()
    return {"page_id": page_id, "requeued": True}


PROMPT_TOOLS = (
    Tool("list_prompts",
         "Liste les prompts de complétion (versions, version active) et les sites auxquels"
         " un prompt est associé.",
         _schema({}, []), _list),
    Tool("get_prompt",
         "Lit les consignes d'un prompt : la version demandée, ou la version active.",
         _schema({"prompt_id": _PROMPT_ID, "version": _VERSION}, ["prompt_id"]), _get),
    Tool("create_prompt",
         "Crée un prompt de complétion de la fiche master (version 1, INACTIVE). Le prompt"
         " ne porte que des consignes : le format de sortie est fixé par l'atelier (titre,"
         " description, marque, catégorie de l'arbre, taille de colis, expédition depuis"
         " l'Europe, prompt photo ; seuls les champs vides sont remplis).",
         _schema({"name": {"type": "string"}, "instructions": _INSTR,
                  "note": {"type": "string"}}, ["name", "instructions"]),
         _create, _CREATE),
    Tool("add_prompt_version",
         "Ajoute une nouvelle version (INACTIVE) aux consignes d'un prompt ; les versions"
         " précédentes restent dans l'historique.",
         _schema({"prompt_id": _PROMPT_ID, "instructions": _INSTR,
                  "note": {"type": "string"}}, ["prompt_id", "instructions"]),
         _add_version, _CREATE),
    Tool("activate_prompt_version",
         "Active une version d'un prompt ; la version active précédente est désactivée.",
         _schema({"prompt_id": _PROMPT_ID, "version": _VERSION}, ["prompt_id", "version"]),
         _activate, _WRITE),
    Tool("rename_prompt",
         "Renomme un prompt. Ses versions, sa version active et ses sites associés ne"
         " changent pas.",
         _schema({"prompt_id": _PROMPT_ID, "name": {"type": "string"}}, ["prompt_id", "name"]),
         _rename, _WRITE),
    Tool("delete_prompt",
         "Supprime un prompt et toutes ses versions. REFUSÉ tant qu'un site l'utilise :"
         " retirer d'abord l'association avec set_site_prompt (prompt_id null).",
         _schema({"prompt_id": _PROMPT_ID}, ["prompt_id"]),
         _delete, _DELETE),
    Tool("set_site_prompt",
         "Associe un prompt au paramétrage d'un site (prompt_id null : retire l'association)."
         " Après la lecture d'une page de ce site, la fiche créée est complétée par ce prompt.",
         _schema({"host": _HOST, "prompt_id": {"type": ["integer", "null"], "minimum": 1}},
                 ["host", "prompt_id"]),
         _set_site, _WRITE),
    Tool("test_completion_prompt",
         "Essaie un prompt sur une page poussée SANS RIEN ÉCRIRE : rend ce que le modèle"
         " propose pour les champs encore vides. Donner instructions (texte non enregistré)"
         " ou prompt_id (+ version ; défaut : la version active). Appelle réellement le"
         " fournisseur IA « texte ».",
         _schema({"page_id": {"type": "integer", "minimum": 1}, "prompt_id": _PROMPT_ID,
                  "version": _VERSION, "instructions": _INSTR}, ["page_id"]),
         _test),
    Tool("relaunch_completion",
         "Relance la complétion par l'IA de la fiche créée depuis une page poussée. Seuls"
         " les champs encore vides seront remplis.",
         _schema({"page_id": {"type": "integer", "minimum": 1}}, ["page_id"]),
         _relaunch, _WRITE),
)  # fmt: skip
