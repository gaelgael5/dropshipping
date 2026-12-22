"""Liste fusionnée « Articles » : une ligne par candidate, avec sa dernière page poussée.

Remplace trois listes qui montraient le même article sous trois angles (Candidates,
Travaux, Captures ; demande de Gael du 22 décembre 2026). Les pages poussées SANS
candidate (site non paramétré, erreur, analyse en attente) sont listées à part : sans
elles, un site à paramétrer disparaîtrait de la vue.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from atelier.candidates.repository import _Conn
from atelier.capturers.tracking import missing_fields
from atelier.pages.service import _SELECT as PAGE_SELECT
from atelier.pages.service import PushedPage


@dataclass(frozen=True)
class ArticleFilters:
    capturer_id: int | None = None
    low: datetime | None = None  # bornes [low, high[ sur la date de capture
    high: datetime | None = None


@dataclass(frozen=True)
class ArticleRow:
    id: int
    title: str | None
    status: str
    captured_at: datetime
    category_label: str | None
    host: str | None
    capturer_name: str | None
    thumb: str | None
    page_id: int | None
    analysis_status: str | None
    completion_status: str | None
    missing: list[str]


async def db_list_articles(
    conn: _Conn, filters: ArticleFilters, before_id: int | None, limit: int
) -> list[ArticleRow]:
    # Pagination par curseur sur l'id (comme l'ancienne liste) : coût constant.
    # La date de capture (repli : création) est celle du compteur de rémunération,
    # pour que filtrer une période montre exactement les candidates comptées.
    rows = await conn.fetch(
        """
        SELECT c.id, c.title, c.status, coalesce(c.captured_at, c.created_at) AS captured_at,
               cat.label AS category_label, k.name AS capturer_name,
               substring(l.url FROM '^[a-zA-Z]+://([^/:?#]+)') AS host, l.purchase_price,
               ph.file_path AS thumb, ph.photo_count,
               pg.id AS page_id, pg.analysis_status, pg.completion_status,
               coalesce(x.missing_fields, '{}') AS reported
          FROM candidates c
          LEFT JOIN categories cat ON cat.id = c.category_id
          LEFT JOIN capturers k ON k.id = c.captured_by
          LEFT JOIN LATERAL (SELECT url, purchase_price FROM purchase_links
                              WHERE candidate_id = c.id ORDER BY id LIMIT 1) l ON true
          LEFT JOIN LATERAL (SELECT min(file_path) FILTER (WHERE rn = 1) AS file_path,
                                    count(*) AS photo_count
                               FROM (SELECT file_path, row_number() OVER (ORDER BY id) AS rn
                                       FROM candidate_photos
                                      WHERE candidate_id = c.id AND kind = 'visuel') v) ph ON true
          LEFT JOIN LATERAL (SELECT id, analysis_status, completion_status FROM pushed_pages
                              WHERE candidate_id = c.id ORDER BY pushed_at DESC, id DESC
                              LIMIT 1) pg ON true
          LEFT JOIN LATERAL (SELECT missing_fields FROM captures
                              WHERE candidate_id = c.id ORDER BY id LIMIT 1) x ON true
         WHERE ($1::bigint IS NULL OR c.id < $1)
           AND ($2::bigint IS NULL OR c.captured_by = $2)
           AND ($3::timestamptz IS NULL OR coalesce(c.captured_at, c.created_at) >= $3)
           AND ($4::timestamptz IS NULL OR coalesce(c.captured_at, c.created_at) < $4)
         ORDER BY c.id DESC
         LIMIT $5
        """,
        before_id, filters.capturer_id, filters.low, filters.high, limit,
    )  # fmt: skip
    return [
        ArticleRow(
            r["id"],
            r["title"],
            r["status"],
            r["captured_at"],
            r["category_label"],
            r["host"],
            r["capturer_name"],
            r["thumb"],
            r["page_id"],
            r["analysis_status"],
            r["completion_status"],
            missing_fields(list(r["reported"]), r["title"], r["purchase_price"], r["photo_count"]),
        )
        for r in rows
    ]


async def db_list_orphan_pages(
    conn: _Conn, filters: ArticleFilters, limit: int = 100
) -> list[PushedPage]:
    """Pages poussées qui n'ont (encore) produit aucune candidate, plus récentes d'abord."""
    rows = await conn.fetch(
        f"""{PAGE_SELECT}
         WHERE p.candidate_id IS NULL
           AND ($1::bigint IS NULL OR p.capturer_id = $1)
           AND ($2::timestamptz IS NULL OR p.pushed_at >= $2)
           AND ($3::timestamptz IS NULL OR p.pushed_at < $3)
         ORDER BY p.pushed_at DESC, p.id DESC
         LIMIT $4
        """,
        filters.capturer_id, filters.low, filters.high, limit,
    )  # fmt: skip
    return [PushedPage(**dict(r)) for r in rows]


async def db_pages_of_candidate(conn: _Conn, candidate_id: int) -> list[PushedPage]:
    """Pages poussées rattachées à une candidate (la plus récente d'abord)."""
    rows = await conn.fetch(
        f"""{PAGE_SELECT}
         WHERE p.candidate_id = $1
         ORDER BY p.pushed_at DESC, p.id DESC
        """,
        candidate_id,
    )
    return [PushedPage(**dict(r)) for r in rows]


@dataclass(frozen=True)
class CapturerTotal:
    name: str
    disabled: bool
    created: int


async def db_count_by_capturer(conn: _Conn, filters: ArticleFilters) -> list[CapturerTotal]:
    """Candidates créées par capteur sous les mêmes filtres que la liste (rémunération).

    Même règle que l'ancien écran Captures : on compte des candidates, jamais des
    recaptures, et les capteurs désactivés restent comptés.
    """
    rows = await conn.fetch(
        """
        SELECT k.name, k.disabled_at IS NOT NULL AS disabled, count(c.id) AS created
          FROM capturers k
          JOIN candidates c ON c.captured_by = k.id
         WHERE ($1::bigint IS NULL OR k.id = $1)
           AND ($2::timestamptz IS NULL OR coalesce(c.captured_at, c.created_at) >= $2)
           AND ($3::timestamptz IS NULL OR coalesce(c.captured_at, c.created_at) < $3)
         GROUP BY k.id
         ORDER BY count(c.id) DESC, lower(k.name)
        """,
        filters.capturer_id, filters.low, filters.high,
    )  # fmt: skip
    return [CapturerTotal(r["name"], r["disabled"], r["created"]) for r in rows]
