"""Outils MCP de lecture des pages poussées par l'extension (lecture seule).

Un agent lit ces pages pour écrire le paramétrage de lecture d'un site. Une page
peut peser plusieurs Mo : elle se lit par tranches. Les images sont rendues par URL,
jamais en binaire.
"""

from __future__ import annotations

import asyncio
from datetime import date
from typing import Any

from atelier.mcp.tools import Tool, ToolContext, ToolInputError, _int, _schema
from atelier.pages.reading import (
    ANALYSIS_STATUSES,
    db_find_pages,
    db_page_image_list,
    html_to_text,
)
from atelier.pages.service import PushedPage, db_get_page

DEFAULT_CHUNK = 50_000
MAX_CHUNK = 100_000  # caractères : une réponse d'outil raisonnable pour un agent


def _date(args: dict[str, Any], name: str) -> date | None:
    raw = args.get(name)
    if raw is None:
        return None
    try:
        return date.fromisoformat(str(raw))
    except ValueError:
        raise ToolInputError(f"« {name} » : date AAAA-MM-JJ attendue") from None


def _meta(page: PushedPage) -> dict[str, Any]:
    return {
        "page_id": page.id, "url": page.url, "host": page.host, "title": page.title,
        "pushed_at": page.pushed_at.isoformat(), "capturer": page.capturer_name,
        "extension_version": page.extension_version, "analysis_status": page.analysis_status,
        "html_bytes": page.html_bytes, "image_count": page.image_count,
    }  # fmt: skip


async def _list_pages(ctx: ToolContext, args: dict[str, Any]) -> Any:
    status = args.get("status")
    if status is not None and status not in ANALYSIS_STATUSES:
        raise ToolInputError(f"« status » : une valeur parmi {', '.join(ANALYSIS_STATUSES)}")
    host = args.get("host")
    if host is not None and not isinstance(host, str):
        raise ToolInputError("« host » doit être une chaîne")
    limit = _int(args, "limit", 20, 1, 100) or 20
    before = _int(args, "before_id", None, 1, 2**62)
    async with ctx.pool.acquire() as conn:
        pages = await db_find_pages(
            conn, host.lower() if host else None, _date(args, "since"), _date(args, "until"),
            status, before, limit,
        )  # fmt: skip
    return {
        "pages": [_meta(p) for p in pages],
        "next_before_id": pages[-1].id if len(pages) == limit else None,
    }


async def _get_page(ctx: ToolContext, args: dict[str, Any]) -> Any:
    page_id = _int(args, "page_id", None, 1, 2**62)
    if page_id is None:
        raise ToolInputError("« page_id » est obligatoire")
    fmt = args.get("format", "html")
    if fmt not in ("html", "text"):
        raise ToolInputError("« format » : html ou text")
    offset = _int(args, "offset", 0, 0, 2**62) or 0
    length = _int(args, "length", DEFAULT_CHUNK, 1, MAX_CHUNK) or DEFAULT_CHUNK
    async with ctx.pool.acquire() as conn:
        page = await db_get_page(conn, page_id)
        images = await db_page_image_list(conn, page_id) if page else []
    if page is None:
        raise ToolInputError(f"page poussée n° {page_id} introuvable")
    raw = await asyncio.to_thread(ctx.store.resolve(page.html_path).read_bytes)
    document = raw.decode("utf-8", errors="replace")
    content = html_to_text(document) if fmt == "text" else document
    if offset > len(content):
        raise ToolInputError(f"« offset » au-delà de la fin ({len(content)} caractères)")
    end = min(offset + length, len(content))
    return {
        **_meta(page),
        "format": fmt,
        "total_length": len(content),
        "offset": offset,
        "content": content[offset:end],
        # Prochaine tranche : None une fois la fin atteinte (relire jusque-là).
        "next_offset": end if end < len(content) else None,
        "images": [
            {
                "position": i.position,
                "source_url": i.source_url,
                "width": i.width,
                "height": i.height,
                "url": f"{ctx.public_base}/api/pushed-pages/{page.id}/images/{i.position}",
            }
            for i in images
        ],
    }


PAGE_TOOLS = (
    Tool(
        "list_pushed_pages",
        "Liste les pages poussées par l'extension (clic droit « Pousser sur le site »), des"
        " plus récentes aux plus anciennes. Filtres : host (ex. fr.shein.com), since/until"
        " (dates AAAA-MM-JJ, jours de Paris), status (état d'analyse : "
        + ", ".join(ANALYSIS_STATUSES)
        + "). Page suivante : repasser next_before_id en before_id.",
        _schema(
            {
                "host": {"type": "string"},
                "since": {"type": "string"},
                "until": {"type": "string"},
                "status": {"type": "string", "enum": list(ANALYSIS_STATUSES)},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
                "before_id": {"type": "integer", "minimum": 1},
            },
            [],
        ),
        _list_pages,
    ),
    Tool(
        "get_pushed_page",
        "Lit une page poussée : métadonnées, contenu par tranches, et liste de ses images"
        " (adresse d'origine, dimensions, URL lisible avec la même accréditation que /mcp)."
        " format=html : la page telle qu'affichée, scripts compris (données utiles) ;"
        " format=text : le texte visible, sans balises ni scripts. Lire tranche après"
        " tranche en repassant next_offset en offset jusqu'à next_offset=null.",
        _schema(
            {
                "page_id": {"type": "integer", "minimum": 1},
                "format": {"type": "string", "enum": ["html", "text"], "default": "html"},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
                "length": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_CHUNK,
                    "default": DEFAULT_CHUNK,
                },
            },
            ["page_id"],
        ),
        _get_page,
    ),
)
