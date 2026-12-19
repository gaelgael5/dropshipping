"""Lecture d'une page poussée pour un agent : filtres, tranches, version texte."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from html.parser import HTMLParser

from atelier.candidates.repository import _Conn
from atelier.capturers.tracking import PERIOD_TZ
from atelier.pages.service import _SELECT, PushedPage

ANALYSIS_STATUSES = (
    "en_attente", "en_cours", "site_non_parametre", "page_modifiee", "annonce_creee",
    "deja_connue", "erreur",
)  # fmt: skip


@dataclass(frozen=True)
class PageImage:
    position: int
    source_url: str
    file_path: str
    width: int
    height: int


async def db_find_pages(
    conn: _Conn, host: str | None, since: date | None, until: date | None,
    status: str | None, before_id: int | None, limit: int,
) -> list[PushedPage]:  # fmt: skip
    # Jours civils de Paris, comme l'écran Captures.
    low = datetime.combine(since, time.min, PERIOD_TZ) if since else None
    high = datetime.combine(until + timedelta(days=1), time.min, PERIOD_TZ) if until else None
    rows = await conn.fetch(
        f"{_SELECT} WHERE ($1::text IS NULL OR p.host = $1)"
        " AND ($2::timestamptz IS NULL OR p.pushed_at >= $2)"
        " AND ($3::timestamptz IS NULL OR p.pushed_at < $3)"
        " AND ($4::text IS NULL OR p.analysis_status = $4)"
        " AND ($5::bigint IS NULL OR p.id < $5)"
        " ORDER BY p.id DESC LIMIT $6",
        host, low, high, status, before_id, limit,
    )  # fmt: skip
    return [PushedPage(**dict(r)) for r in rows]


async def db_page_image_list(conn: _Conn, page_id: int) -> list[PageImage]:
    rows = await conn.fetch(
        "SELECT position, source_url, file_path, width, height FROM pushed_page_images"
        " WHERE page_id = $1 ORDER BY position",
        page_id,
    )
    return [PageImage(**dict(r)) for r in rows]


async def db_page_image(conn: _Conn, page_id: int, position: int) -> PageImage | None:
    row = await conn.fetchrow(
        "SELECT position, source_url, file_path, width, height FROM pushed_page_images"
        " WHERE page_id = $1 AND position = $2",
        page_id, position,
    )  # fmt: skip
    return PageImage(**dict(row)) if row else None


class _TextExtractor(HTMLParser):
    # Le contenu des scripts et styles n'est pas du texte lisible : écarté de la
    # version texte (il reste lisible dans la version HTML, par tranches).
    _SKIPPED = frozenset({"script", "style", "noscript", "template"})
    _BLOCKS = frozenset(
        ("p", "div", "li", "br", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section", "article")
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._SKIPPED:
            self._skip_depth += 1
        elif tag in self._BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIPPED and self._skip_depth:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if not self._skip_depth and data.strip():
            self.parts.append(" ".join(data.split()) + " ")


def html_to_text(document: str) -> str:
    extractor = _TextExtractor()
    extractor.feed(document)
    lines = (line.strip() for line in "".join(extractor.parts).splitlines())
    return "\n".join(line for line in lines if line)
