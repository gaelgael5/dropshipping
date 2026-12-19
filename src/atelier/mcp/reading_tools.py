"""Outils MCP des paramétrages de lecture : envoyer, tester, activer, consulter.

Demande de Gael (19 décembre 2026) : « une primitive mcp pour piloter le paramétrage
de la page » et « une primitive pour pouvoir envoyer le paramétrage de lecture ».
"""

from __future__ import annotations

from typing import Any

from atelier.mcp.tools import Tool, ToolContext, ToolInputError, _int, _schema
from atelier.pages.analysis import RELAUNCHABLE, db_requeue_host
from atelier.pages.reading import ANALYSIS_STATUSES
from atelier.reading.schema import ReadingConfig
from atelier.reading.service import (
    ReadingConfigError,
    clean_host,
    db_get_config,
    db_list_configs,
    resolve_activate,
    resolve_read_page,
    resolve_submit_config,
    validate_config,
)

_WRITE = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False}
_HOST = {"type": "string", "description": "Hôte du site d'achat, ex. fr.shein.com."}

FORMAT_HELP = (
    " Format (JSON, aucun code) : {landmarks: [{selector, text_pattern?}] (au moins un :"
    " éléments qui prouvent que la page n'a pas bougé), fields: {title|description|"
    "composition|price|currency|shop_name|site_item_id: Règle}, sizes?: {items: Règle"
    " (liste d'éléments ou tableau JSON), label: Règle, available?: Règle,"
    " available_pattern?, ships_from?: Règle} (règles relatives à chaque élément),"
    " images?: {selector? (balises img), url_pattern? (motif sur l'adresse d'origine)}}."
    " Règle = {selector?, attribute?, json_script?, json_pattern?, path?, pattern?} :"
    " selector (CSS) + attribute ou texte, OU json_script (CSS du <script>) +"
    " json_pattern (groupe 1 = le JSON) + path (a.b.0.c) ; pattern : motif appliqué à la"
    " valeur (groupe 1)."
)


def _guard(error: ReadingConfigError) -> ToolInputError:
    return ToolInputError(str(error))


async def _submit(ctx: ToolContext, args: dict[str, Any]) -> Any:
    note = args.get("note")
    if note is not None and not isinstance(note, str):
        raise ToolInputError("« note » doit être une chaîne")
    try:
        stored = await resolve_submit_config(
            ctx.pool, args.get("host"), args.get("config"), note, by=ctx.caller or "agent"
        )
    except ReadingConfigError as exc:
        raise _guard(exc) from None
    return {
        **stored.summary(),
        "message": "Version enregistrée, inactive : testez-la puis activez-la.",
    }


async def _test(ctx: ToolContext, args: dict[str, Any]) -> Any:
    page_id = _int(args, "page_id", None, 1, 2**62)
    if page_id is None:
        raise ToolInputError("« page_id » est obligatoire")
    try:
        if args.get("config") is not None:
            config = validate_config(args["config"])
            source = "paramétrage fourni"
        else:
            host = clean_host(args.get("host"))
            version = _int(args, "version", None, 1, 10**6)
            async with ctx.pool.acquire() as conn:
                stored = await db_get_config(conn, host, version)
            if stored is None:
                what = f"version {version}" if version else "aucune version active"
                raise ToolInputError(
                    f"{host} : {what} — fournissez config, ou une version existante"
                )
            config = ReadingConfig.model_validate(stored.config)
            source = f"{host} v{stored.version}"
        result = await resolve_read_page(ctx.pool, ctx.store, page_id, config)
    except ReadingConfigError as exc:
        raise _guard(exc) from None
    # Rien n'est écrit : c'est le résultat que produirait l'analyse avec ce paramétrage.
    return {"page_id": page_id, "source": source, **result.as_dict()}


async def _activate(ctx: ToolContext, args: dict[str, Any]) -> Any:
    version = _int(args, "version", None, 1, 10**6)
    if version is None:
        raise ToolInputError("« version » est obligatoire")
    try:
        stored = await resolve_activate(ctx.pool, args.get("host"), version)
    except ReadingConfigError as exc:
        raise _guard(exc) from None
    return stored.summary()


async def _list(ctx: ToolContext, args: dict[str, Any]) -> Any:
    try:
        host = clean_host(args["host"]) if args.get("host") is not None else None
    except ReadingConfigError as exc:
        raise _guard(exc) from None
    async with ctx.pool.acquire() as conn:
        configs = await db_list_configs(conn, host)
    return {"configs": [c.summary() for c in configs]}


async def _get(ctx: ToolContext, args: dict[str, Any]) -> Any:
    try:
        host = clean_host(args.get("host"))
    except ReadingConfigError as exc:
        raise _guard(exc) from None
    version = _int(args, "version", None, 1, 10**6)
    async with ctx.pool.acquire() as conn:
        stored = await db_get_config(conn, host, version)
    if stored is None:
        raise ToolInputError(
            f"{host} : {'version ' + str(version) if version else 'aucune version active'}"
        )
    return {**stored.summary(), "config": stored.config}


READING_TOOLS = (
    Tool(
        "submit_reading_config",
        "Envoie un paramétrage de lecture pour un site (hôte). Il est validé (sélecteurs,"
        " motifs, champs connus) puis enregistré comme nouvelle version, INACTIVE : le"
        " tester avec test_reading_config, puis l'activer avec activate_reading_config."
        + FORMAT_HELP,
        _schema(
            {
                "host": _HOST,
                "config": {"type": "object", "description": "Le paramétrage."},
                "note": {"type": "string", "description": "Ce qui change dans cette version."},
            },
            ["host", "config"],
        ),
        _submit,
        _WRITE,
    ),
    Tool(
        "test_reading_config",
        "Applique un paramétrage à une page poussée SANS rien écrire et rend ce que"
        " produirait l'analyse : repères manquants, champs lus et validés, positions des"
        " photos retenues, champs manquants. Donner config (paramétrage non enregistré),"
        " ou host (+ version ; par défaut la version active).",
        _schema(
            {
                "page_id": {"type": "integer", "minimum": 1},
                "host": _HOST,
                "version": {"type": "integer", "minimum": 1},
                "config": {"type": "object", "description": "Paramétrage à essayer."},
            },
            ["page_id"],
        ),
        _test,
    ),
    Tool(
        "activate_reading_config",
        "Active une version du paramétrage d'un site ; la version active précédente est"
        " désactivée (toutes restent dans l'historique). C'est la version active que"
        " l'analyse des pages poussées applique.",
        _schema({"host": _HOST, "version": {"type": "integer", "minimum": 1}}, ["host", "version"]),
        _activate,
        {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
    ),
    Tool(
        "list_reading_configs",
        "Liste les paramétrages de lecture et leur historique (versions, active ou non,"
        " auteur, dates), pour tous les sites ou pour un hôte.",
        _schema({"host": _HOST}, []),
        _list,
    ),
    Tool(
        "get_reading_config",
        "Rend le contenu d'un paramétrage de lecture : la version demandée, ou à défaut la"
        " version active du site.",
        _schema({"host": _HOST, "version": {"type": "integer", "minimum": 1}}, ["host"]),
        _get,
    ),
)


async def _relaunch(ctx: ToolContext, args: dict[str, Any]) -> Any:
    statuses = args.get("statuses", list(RELAUNCHABLE))
    if (
        not isinstance(statuses, list)
        or not set(statuses) <= set(ANALYSIS_STATUSES)
        or "en_cours" in statuses
    ):
        raise ToolInputError(
            "« statuses » : liste d'états parmi "
            + ", ".join(s for s in ANALYSIS_STATUSES if s != "en_cours")
        )
    try:
        host = clean_host(args.get("host"))
    except ReadingConfigError as exc:
        raise _guard(exc) from None
    async with ctx.pool.acquire() as conn:
        page_ids = await db_requeue_host(conn, host, tuple(statuses))
    if page_ids and ctx.analysis_wakeup is not None:
        ctx.analysis_wakeup.set()
    return {"host": host, "requeued": page_ids, "count": len(page_ids)}


RELAUNCH_TOOL = Tool(
    "relaunch_page_analysis",
    "Relance l'analyse des pages poussées d'un site, par exemple après l'activation d'un"
    " paramétrage de lecture. Par défaut, reprend les pages « site_non_parametre »,"
    " « page_modifiee » et « erreur » ; une page dont l'annonce existe déjà n'est pas"
    " recréée (l'URL connue ne crée rien). Rend les pages remises en attente.",
    _schema(
        {
            "host": _HOST,
            "statuses": {
                "type": "array",
                "items": {"type": "string"},
                "description": "États à relancer (défaut : " + ", ".join(RELAUNCHABLE) + ").",
            },
        },
        ["host"],
    ),
    _relaunch,
    _WRITE,
)
