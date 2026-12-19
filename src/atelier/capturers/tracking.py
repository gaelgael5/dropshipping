"""Suivi des captures par capteur : qui a capturé quoi, et combien, sur une période.

On compte des CANDIDATES créées, pas des appels de capture : une recapture d'un
article déjà connu ne crée rien, elle n'apparaît donc nulle part ici (ticket : on
ne rémunère pas un doublon). Les capteurs désactivés restent comptés.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from atelier.candidates.repository import _Conn

# Les périodes sont saisies en jours civils français : sans fuseau explicite, une
# capture faite à 00 h 30 le 1er serait comptée dans le mois précédent (UTC).
PERIOD_TZ = ZoneInfo("Europe/Paris")
MAX_ROWS = 500

# Champs de base contrôlés sur la candidate elle-même : une capture par URL seule
# (téléphone) n'a pas de liste de manquants fournie par l'extension.
_FIELD_LABELS = {
    "title": "titre", "description": "description", "composition": "composition",
    "price": "prix", "currency": "devise", "sizes": "tailles", "shop_name": "boutique",
    "site_item_id": "identifiant", "photos": "photos",
}  # fmt: skip


@dataclass(frozen=True)
class CaptureRow:
    candidate_id: int
    title: str | None
    captured_at: datetime
    capturer_name: str
    capturer_disabled: bool
    site_name: str | None
    missing: list[str]

    @property
    def complete(self) -> bool:
        return not self.missing


@dataclass(frozen=True)
class CapturerCount:
    capturer_id: int
    name: str
    disabled: bool
    created: int


def period_bounds(start: date, end: date) -> tuple[datetime, datetime]:
    """Bornes [début du premier jour, début du lendemain du dernier jour[ à Paris."""
    low = datetime.combine(start, time.min, PERIOD_TZ)
    high = datetime.combine(end + timedelta(days=1), time.min, PERIOD_TZ)
    return low, high


def missing_fields(reported: list[str], title: str | None, price: object, photos: int) -> list[str]:
    computed = [
        name
        for name, absent in (
            ("title", title is None),
            ("price", price is None),
            ("photos", photos == 0),
        )
        if absent
    ]
    names = list(dict.fromkeys([*computed, *reported]))
    return [_FIELD_LABELS.get(n, n) for n in names]


async def db_list_captures(
    conn: _Conn, start: date, end: date, capturer_id: int | None, limit: int = MAX_ROWS
) -> list[CaptureRow]:
    low, high = period_bounds(start, end)
    rows = await conn.fetch(
        """
        SELECT c.id, c.title, c.captured_at, k.name, k.disabled_at IS NOT NULL AS disabled,
               s.name AS site_name, l.purchase_price,
               (SELECT count(*) FROM candidate_photos p
                 WHERE p.candidate_id = c.id AND p.kind = 'visuel') AS photos,
               coalesce(x.missing_fields, '{}') AS reported
          FROM candidates c
          JOIN capturers k ON k.id = c.captured_by
          LEFT JOIN LATERAL (SELECT * FROM purchase_links l WHERE l.candidate_id = c.id
                              ORDER BY l.id LIMIT 1) l ON true
          LEFT JOIN purchase_sites s ON s.id = l.site_id
          LEFT JOIN LATERAL (SELECT missing_fields FROM captures x WHERE x.candidate_id = c.id
                              ORDER BY x.id LIMIT 1) x ON true
         WHERE c.captured_at >= $1 AND c.captured_at < $2
           AND ($3::bigint IS NULL OR c.captured_by = $3)
         ORDER BY c.captured_at DESC, c.id DESC
         LIMIT $4
        """,
        low, high, capturer_id, limit,
    )  # fmt: skip
    return [
        CaptureRow(
            r["id"],
            r["title"],
            r["captured_at"],
            r["name"],
            r["disabled"],
            r["site_name"],
            missing_fields(list(r["reported"]), r["title"], r["purchase_price"], r["photos"]),
        )
        for r in rows
    ]


async def db_count_by_capturer(
    conn: _Conn, start: date, end: date, capturer_id: int | None
) -> list[CapturerCount]:
    low, high = period_bounds(start, end)
    rows = await conn.fetch(
        """
        SELECT k.id, k.name, k.disabled_at IS NOT NULL AS disabled, count(c.id) AS created
          FROM capturers k
          LEFT JOIN candidates c
                 ON c.captured_by = k.id AND c.captured_at >= $1 AND c.captured_at < $2
         WHERE $3::bigint IS NULL OR k.id = $3
         GROUP BY k.id
         ORDER BY count(c.id) DESC, lower(k.name)
        """,
        low, high, capturer_id,
    )  # fmt: skip
    return [CapturerCount(r["id"], r["name"], r["disabled"], r["created"]) for r in rows]
