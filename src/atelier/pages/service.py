"""Pages poussées par l'extension : stockées telles quelles, avec leurs images.

Aucune candidate n'est créée ici (décision de Gael : « le serveur va stocker la
page uniquement ») ; l'analyse est l'affaire d'un service à part.
"""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import urlsplit

import asyncpg
import structlog

from atelier.candidates.repository import _Conn
from atelier.images.normalize import (
    MAX_UPLOAD_BYTES,
    OUTPUT_SUFFIX,
    InvalidImageError,
    NormalizedImage,
    normalize_image,
)
from atelier.images.store import ImageStore

log = structlog.get_logger(__name__)

MAX_PAGE_BYTES = 10 * 1024 * 1024  # décision du ticket : au-delà, demander à Gael
# « Toutes les images » (Gael) : le plafond ne sert qu'à borner une page pathologique.
MAX_PAGE_IMAGES = 300


class PushRefusedError(ValueError):
    """Envoi refusé en entier ; le message est montrable tel quel."""


@dataclass(frozen=True)
class IncomingImage:
    index: int
    source_url: str
    data: bytes


@dataclass
class PushResult:
    page_id: int
    created: bool
    accepted: list[int] = field(default_factory=list)  # positions retenues
    rejected: list[dict[str, object]] = field(default_factory=list)
    duplicates: list[int] = field(default_factory=list)


@dataclass(frozen=True)
class PushedPage:
    id: int
    capturer_name: str
    url: str
    host: str
    title: str | None
    extension_version: str | None
    html_path: str
    html_bytes: int
    pushed_at: datetime
    image_count: int
    analysis_status: str = "en_attente"
    analysis_detail: str | None = None
    candidate_id: int | None = None
    completion_status: str | None = None
    completion_detail: str | None = None


def page_dir(page_id_hint: str) -> str:
    return f"pages/{page_id_hint}"


def host_of(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise PushRefusedError("adresse de page invalide : http(s) attendu")
    return parts.hostname.lower()


async def _prepare_images(
    images: list[IncomingImage],
) -> tuple[list[tuple[IncomingImage, NormalizedImage]], list[dict[str, object]], list[int]]:
    kept: list[tuple[IncomingImage, NormalizedImage]] = []
    rejected: list[dict[str, object]] = []
    duplicates: list[int] = []
    seen: set[str] = set()
    for image in images:
        if len(kept) >= MAX_PAGE_IMAGES:
            rejected.append(
                {"index": image.index, "reason": f"au-delà de {MAX_PAGE_IMAGES} images"}
            )
            continue
        digest = hashlib.sha256(image.data).hexdigest()
        if digest in seen:
            duplicates.append(image.index)
            continue
        if len(image.data) > MAX_UPLOAD_BYTES:
            rejected.append({"index": image.index, "reason": "image trop lourde (20 Mo maximum)"})
            continue
        try:
            normalized = await asyncio.to_thread(normalize_image, image.data)
        except InvalidImageError as exc:
            # Refus image par image : une icône SVG ou un fichier corrompu ne fait
            # pas échouer l'envoi de la page.
            rejected.append({"index": image.index, "reason": str(exc)})
            continue
        seen.add(digest)
        kept.append((image, normalized))
    return kept, rejected, duplicates


async def resolve_store_pushed_page(
    pool: asyncpg.Pool, store: ImageStore, capturer_id: int, url: str, title: str | None,
    extension_version: str | None, html: bytes, images: list[IncomingImage],
) -> PushResult:  # fmt: skip
    host = host_of(url)
    if not html:
        raise PushRefusedError("page vide")
    if len(html) > MAX_PAGE_BYTES:
        raise PushRefusedError(f"page trop lourde : {MAX_PAGE_BYTES // (1024 * 1024)} Mo au plus")
    sha = hashlib.sha256(html).hexdigest()
    async with pool.acquire() as conn:
        existing = await conn.fetchval(
            "SELECT id FROM pushed_pages WHERE capturer_id = $1 AND content_sha256 = $2",
            capturer_id, sha,
        )  # fmt: skip
    if existing is not None:
        # Même envoi rejoué (coupure réseau, double geste) : rien de stocké une 2e fois.
        return PushResult(existing, created=False)
    kept, rejected, duplicates = await _prepare_images(images)
    folder = page_dir(sha[:16])
    written: list[str] = []
    try:
        html_path = await asyncio.to_thread(store.file_save, folder, html, ".html")
        written.append(html_path)
        stored = []
        for image, normalized in kept:
            path = await asyncio.to_thread(store.file_save, folder, normalized.data, OUTPUT_SUFFIX)
            written.append(path)
            stored.append((image, normalized, path))
        page_id = await _db_insert_page(
            pool,
            capturer_id,
            url,
            host,
            title,
            extension_version,
            html_path,
            len(html),
            sha,
            stored,
        )
    except BaseException:
        for path in written:
            await asyncio.to_thread(store.file_delete, path)
        raise
    if page_id is None:  # envoi identique arrivé en même temps : l'autre a gagné
        for path in written:
            await asyncio.to_thread(store.file_delete, path)
        async with pool.acquire() as conn:
            winner = await conn.fetchval(
                "SELECT id FROM pushed_pages WHERE capturer_id = $1 AND content_sha256 = $2",
                capturer_id, sha,
            )  # fmt: skip
        return PushResult(int(winner), created=False)
    log.info("page_poussee", page_id=page_id, hote=host, capteur_id=capturer_id,
             images=len(stored), refusees=len(rejected))  # fmt: skip
    return PushResult(page_id, True, [i.index for i, _, _ in stored], rejected, duplicates)


async def _db_insert_page(
    pool: asyncpg.Pool, capturer_id: int, url: str, host: str, title: str | None,
    extension_version: str | None, html_path: str, html_bytes: int, sha: str,
    stored: list[tuple[IncomingImage, NormalizedImage, str]],
) -> int | None:  # fmt: skip
    async with pool.acquire() as conn, conn.transaction():
        # ON CONFLICT plutôt qu'attraper l'erreur : le doublon est un cas normal ici.
        page_id = await conn.fetchval(
            "INSERT INTO pushed_pages (capturer_id, url, host, title, extension_version,"
            " html_path, html_bytes, content_sha256) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)"
            " ON CONFLICT (capturer_id, content_sha256) DO NOTHING RETURNING id",
            capturer_id, url, host, title, extension_version, html_path, html_bytes, sha,
        )  # fmt: skip
        if page_id is None:
            return None
        await conn.executemany(
            "INSERT INTO pushed_page_images (page_id, position, source_url, file_path, width,"
            " height) VALUES ($1, $2, $3, $4, $5, $6)",
            [(page_id, img.index, img.source_url, path, norm.width, norm.height)
             for img, norm, path in stored],
        )  # fmt: skip
    return int(page_id)


_SELECT = """
SELECT p.id, k.name AS capturer_name, p.url, p.host, p.title, p.extension_version,
       p.html_path, p.html_bytes, p.pushed_at,
       (SELECT count(*) FROM pushed_page_images i WHERE i.page_id = p.id) AS image_count,
       p.analysis_status, p.analysis_detail, p.candidate_id,
       p.completion_status, p.completion_detail
  FROM pushed_pages p JOIN capturers k ON k.id = p.capturer_id
"""


async def db_get_page(conn: _Conn, page_id: int) -> PushedPage | None:
    row = await conn.fetchrow(f"{_SELECT} WHERE p.id = $1", page_id)
    return PushedPage(**dict(row)) if row else None


async def db_list_pages(
    conn: _Conn, limit: int = 100, capturer_id: int | None = None
) -> list[PushedPage]:
    # capturer_id borne la liste aux pages d'un seul capteur : c'est l'espace d'un
    # freelance, qui ne doit jamais voir celles des autres.
    rows = await conn.fetch(
        f"{_SELECT} WHERE ($2::bigint IS NULL OR p.capturer_id = $2)"
        " ORDER BY p.pushed_at DESC, p.id DESC LIMIT $1",
        limit, capturer_id,
    )  # fmt: skip
    return [PushedPage(**dict(r)) for r in rows]


async def db_page_images(conn: _Conn, page_id: int) -> list[tuple[str, str]]:
    """(adresse d'origine, chemin stocké) de chaque image, dans l'ordre de la page."""
    rows = await conn.fetch(
        "SELECT source_url, file_path FROM pushed_page_images WHERE page_id = $1 ORDER BY position",
        page_id,
    )
    return [(r["source_url"], r["file_path"]) for r in rows]
