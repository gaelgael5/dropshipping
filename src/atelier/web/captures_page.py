"""Écran de suivi des captures : liste filtrable, compteur par capteur, export."""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, Response

from atelier.capturers import tracking
from atelier.capturers.service import db_list_capturers
from atelier.web.templating import templates

router = APIRouter(tags=["captures"], default_response_class=HTMLResponse)


@dataclass(frozen=True)
class _Filters:
    start: date
    end: date
    capturer_id: int | None
    error: str | None = None


def _parse_filters(start: str, end: str, capturer: str) -> _Filters:
    # Par défaut, le mois en cours : c'est la période sur laquelle Gael rémunère.
    today = datetime.now(tracking.PERIOD_TZ).date()
    default = _Filters(today.replace(day=1), today, None)
    try:
        start_d = date.fromisoformat(start) if start else default.start
        end_d = date.fromisoformat(end) if end else default.end
        capturer_id = int(capturer) if capturer else None
    except ValueError:
        return _Filters(
            default.start, default.end, None, "Filtre invalide : période du mois en cours affichée."
        )
    if start_d > end_d:
        return _Filters(
            end_d, start_d, capturer_id, "Dates inversées : période remise dans l'ordre."
        )
    return _Filters(start_d, end_d, capturer_id)


@router.get("/captures")
async def show_captures(
    request: Request,
    start: Annotated[str, Query()] = "",
    end: Annotated[str, Query()] = "",
    capturer: Annotated[str, Query()] = "",
) -> HTMLResponse:
    filters = _parse_filters(start, end, capturer)
    async with request.app.state.pool.acquire() as conn:
        rows = await tracking.db_list_captures(
            conn, filters.start, filters.end, filters.capturer_id
        )
        counts = await tracking.db_count_by_capturer(
            conn, filters.start, filters.end, filters.capturer_id
        )
        capturers = await db_list_capturers(conn)
    context = {
        "filters": filters,
        "rows": rows,
        "counts": counts,
        "total": sum(c.created for c in counts),
        "capturers": capturers,
        "truncated": len(rows) >= tracking.MAX_ROWS,
        "max_rows": tracking.MAX_ROWS,
        "tz": tracking.PERIOD_TZ,
    }
    return templates.TemplateResponse(request, "captures.html", context)


@router.get("/captures/export.csv", response_model=None)
async def export_counts(
    request: Request,
    start: Annotated[str, Query()] = "",
    end: Annotated[str, Query()] = "",
    capturer: Annotated[str, Query()] = "",
) -> Response:
    filters = _parse_filters(start, end, capturer)
    async with request.app.state.pool.acquire() as conn:
        counts = await tracking.db_count_by_capturer(
            conn, filters.start, filters.end, filters.capturer_id
        )
    out = io.StringIO()
    # Point-virgule et BOM : un tableur réglé en français ouvre le fichier sans
    # assistant d'import, accents compris. Aucun montant : les tarifs ne sont pas décidés.
    writer = csv.writer(out, delimiter=";")
    writer.writerow(["Capteur", "État", "Candidates créées", "Du", "Au"])
    for c in counts:
        writer.writerow([
            c.name, "désactivé" if c.disabled else "actif", c.created,
            filters.start.isoformat(), filters.end.isoformat(),
        ])  # fmt: skip
    name = f"captures_{filters.start.isoformat()}_{filters.end.isoformat()}.csv"
    return Response(
        "﻿" + out.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )
