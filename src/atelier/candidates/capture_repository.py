"""Écritures propres à la capture enrichie : champs lus sur la page, provenance."""

from __future__ import annotations

import json

from atelier.candidates.capture_payload import CaptureDetails
from atelier.candidates.capture_photos import RejectedPhoto
from atelier.candidates.repository import _Conn


async def db_fill_captured_details(
    conn: _Conn, candidate_id: int, normalized_url: str, details: CaptureDetails
) -> None:
    """Pose les champs lus sur la page, sur la candidate et sur son lien tout juste créés.

    Appelée uniquement dans la transaction qui CRÉE la candidate : une URL déjà
    connue ne passe jamais ici, rien d'existant n'est donc réécrit.
    """
    await conn.execute(
        "UPDATE candidates SET title = $2, description = $3, composition = $4 WHERE id = $1",
        candidate_id, details.title, details.description, details.composition,
    )  # fmt: skip
    offers = [s.as_json() for s in details.sizes]
    await conn.execute(
        "UPDATE purchase_links SET purchase_price = $2, currency = $3, available_sizes = $4,"
        " size_offers = $5::jsonb, shop_name = $6, site_item_id = $7"
        " WHERE normalized_url = $1",
        normalized_url, details.purchase_price, details.currency, details.available_sizes,
        json.dumps(offers) if offers else None, details.shop_name, details.site_item_id,
    )  # fmt: skip


async def db_insert_capture_record(
    conn: _Conn,
    candidate_id: int,
    capturer_id: int,
    details: CaptureDetails,
    rejected: list[RejectedPhoto],
) -> int:
    ignored = [{"field": i.field, "reason": i.reason} for i in details.ignored]
    return await conn.fetchval(  # type: ignore[no-any-return]
        "INSERT INTO captures (candidate_id, capturer_id, extension_version, adapter_name,"
        " adapter_version, missing_fields, raw, ignored_fields, rejected_photos)"
        " VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb, $8::jsonb, $9::jsonb) RETURNING id",
        candidate_id, capturer_id, details.extension_version, details.adapter_name,
        details.adapter_version, details.missing_fields,
        None if details.raw is None else json.dumps(details.raw),
        json.dumps(ignored), json.dumps([r.as_json() for r in rejected]),
    )  # fmt: skip
