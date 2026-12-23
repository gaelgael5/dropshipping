"""Écran Articles : liste fusionnée (candidates + pages à traiter), filtres, panneau."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import date
from pathlib import Path

import asyncpg
import httpx
import pytest
from pydantic import SecretStr

from atelier.app import create_app
from atelier.articles import repository as repo
from atelier.capturers.service import resolve_create_capturer
from atelier.capturers.tracking import period_bounds
from atelier.config import Settings
from atelier.images.store import ImageStore
from atelier.pages.service import IncomingImage, resolve_store_pushed_page
from tests.capturer_helpers import OWNER_CAPTURER_ID
from tests.conftest import gerant_cookies
from tests.images_helpers import make_image_bytes


@pytest.fixture
async def client(tmp_path: Path, migrated_pool: asyncpg.Pool) -> AsyncIterator[httpx.AsyncClient]:
    settings = Settings(
        database_url=SecretStr("postgresql://u:p@h/atelier"),
        images_root=tmp_path,
        secrets_key=SecretStr("ab" * 32),
    )
    app = create_app(settings, migrated_pool)
    async with httpx.AsyncClient(
        cookies=await gerant_cookies(migrated_pool),
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
    ) as c:
        yield c


async def _candidate(pool: asyncpg.Pool, title: str, capturer: int, at: str) -> int:
    cid: int = await pool.fetchval(
        "INSERT INTO candidates (title, captured_by, captured_at)"
        " VALUES ($1, $2, $3::text::timestamptz) RETURNING id",
        title, capturer, at,
    )  # fmt: skip
    return cid


async def _page(pool: asyncpg.Pool, url: str, candidate_id: int | None = None) -> int:
    pid: int = await pool.fetchval(
        "INSERT INTO pushed_pages (capturer_id, url, host, title, html_path, html_bytes,"
        " content_sha256, candidate_id, analysis_status)"
        " VALUES ($1, $2, 'boutique.test', $3, $4, 10, $4, $5, $6) RETURNING id",
        OWNER_CAPTURER_ID, url, f"Page {url[-1]}", f"pages/{url[-1]}.html", candidate_id,
        "annonce_creee" if candidate_id else "site_non_parametre",
    )  # fmt: skip
    return pid


async def test_db_list_articles_filters_by_capturer_and_period(
    migrated_pool: asyncpg.Pool,
) -> None:
    lina, _ = await resolve_create_capturer(migrated_pool, "Lina")
    jan = await _candidate(migrated_pool, "Robe de janvier", lina, "2027-01-10T10:00Z")
    feb = await _candidate(migrated_pool, "Jupe de février", OWNER_CAPTURER_ID, "2027-02-03T10:00Z")
    low, high = period_bounds(date(2027, 1, 1), date(2027, 1, 31))
    async with migrated_pool.acquire() as conn:
        everything = await repo.db_list_articles(conn, repo.ArticleFilters(), None, 10)
        january = await repo.db_list_articles(conn, repo.ArticleFilters(None, low, high), None, 10)
        of_lina = await repo.db_list_articles(conn, repo.ArticleFilters(lina), None, 10)
        nobody = await repo.db_list_articles(conn, repo.ArticleFilters(99999), None, 10)
        counts = await repo.db_count_by_capturer(conn, repo.ArticleFilters(None, low, high))
    assert [r.id for r in everything] == [feb, jan]  # plus récente d'abord
    assert [r.id for r in january] == [jan] and [r.id for r in of_lina] == [jan]
    assert nobody == []
    assert [(c.name, c.created) for c in counts] == [("Lina", 1)]
    assert january[0].capturer_name == "Lina" and january[0].thumb is None
    assert "photos" in january[0].missing


async def test_db_orphan_pages_lists_only_pages_without_candidate(
    migrated_pool: asyncpg.Pool,
) -> None:
    cid = await _candidate(migrated_pool, "Robe", OWNER_CAPTURER_ID, "2027-01-10T10:00Z")
    linked = await _page(migrated_pool, "https://boutique.test/1", cid)
    orphan = await _page(migrated_pool, "https://boutique.test/2")
    async with migrated_pool.acquire() as conn:
        orphans = await repo.db_list_orphan_pages(conn, repo.ArticleFilters())
        of_candidate = await repo.db_pages_of_candidate(conn, cid)
        none = await repo.db_pages_of_candidate(conn, 99999)
    assert [p.id for p in orphans] == [orphan]
    assert [p.id for p in of_candidate] == [linked] and none == []


async def test_list_shows_rows_orphans_and_opens_selection(
    client: httpx.AsyncClient, migrated_pool: asyncpg.Pool
) -> None:
    cid = await _candidate(migrated_pool, "Robe verte", OWNER_CAPTURER_ID, "2027-01-10T10:00Z")
    linked = await _page(migrated_pool, "https://boutique.test/1", cid)
    orphan = await _page(migrated_pool, "https://boutique.test/2")
    page = (await client.get("/")).text
    assert "Robe verte" in page and f'hx-get="/articles/c/{cid}"' in page
    assert "À traiter" in page and f'hx-get="/articles/p/{orphan}"' in page
    assert "Cliquez sur un article" in page
    # Sélection dans l'URL : la fiche est rendue directement dans le panneau (rechargement).
    selected = (await client.get(f"/?c={cid}")).text
    assert "Attributs de vente" in selected and "Pages source" in selected
    assert f'action="/pages/{linked}/analyse"' in selected
    gone = await client.get("/?c=99999")
    assert gone.status_code == 200 and "Cet article n" in gone.text


async def test_panels_are_fragments_and_404_when_unknown(
    client: httpx.AsyncClient, migrated_pool: asyncpg.Pool
) -> None:
    cid = await _candidate(migrated_pool, "Robe", OWNER_CAPTURER_ID, "2027-01-10T10:00Z")
    orphan = await _page(migrated_pool, "https://boutique.test/2")
    fiche = await client.get(f"/articles/c/{cid}")
    assert fiche.status_code == 200 and "<html" not in fiche.text
    assert "Attributs de vente" in fiche.text
    page = await client.get(f"/articles/p/{orphan}")
    assert page.status_code == 200 and "<html" not in page.text
    assert 'sandbox title="Page poussée"' in page.text and "site non paramétré" in page.text
    assert (await client.get("/articles/c/99999")).status_code == 404
    assert (await client.get("/articles/p/99999")).status_code == 404


async def test_filters_keep_in_links_and_more_rows(
    client: httpx.AsyncClient, migrated_pool: asyncpg.Pool
) -> None:
    lina, _ = await resolve_create_capturer(migrated_pool, "Lina")
    cid = await _candidate(migrated_pool, "Robe", lina, "2027-01-10T10:00Z")
    page = (await client.get("/", params={"capturer": str(lina)})).text
    assert f'href="/?capturer={lina}&amp;c={cid}"' in page
    assert "Lina : <strong>1</strong>" in page
    assert "Choisissez une période pour exporter" in page
    more = await client.get("/articles/rows", params={"before": cid + 1, "capturer": "99999"})
    assert more.status_code == 200 and 'class="article-row' not in more.text


async def test_old_addresses_redirect(client: httpx.AsyncClient) -> None:
    assert (await client.get("/pages")).headers["location"] == "/"
    old = await client.get("/captures")
    assert old.status_code == 303 and old.headers["location"].startswith("/?start=")


def _files(root: Path) -> list[Path]:
    return [p for p in root.rglob("*") if p.is_file()]


async def test_delete_orphan_page_removes_row_images_and_files(
    client: httpx.AsyncClient, migrated_pool: asyncpg.Pool, tmp_path: Path
) -> None:
    store = ImageStore(tmp_path)
    pushed = await resolve_store_pushed_page(
        migrated_pool, store, OWNER_CAPTURER_ID, "https://boutique.test/a", "A", "0.4.0",
        b"<html>a</html>", [IncomingImage(0, "https://cdn/x.jpg", make_image_bytes((30, 20)))],
    )  # fmt: skip
    files = _files(tmp_path)
    assert len(files) == 2  # le document et son image
    detail = (await client.get(f"/articles/p/{pushed.page_id}")).text
    assert f'hx-post="/pages/{pushed.page_id}/delete"' in detail
    response = await client.post(f"/pages/{pushed.page_id}/delete")
    assert response.status_code == 204 and response.headers["hx-redirect"] == "/"
    assert await migrated_pool.fetchval("SELECT count(*) FROM pushed_pages") == 0
    assert await migrated_pool.fetchval("SELECT count(*) FROM pushed_page_images") == 0
    assert _files(tmp_path) == []
    assert (await client.post(f"/pages/{pushed.page_id}/delete")).status_code == 404


async def test_delete_page_refused_when_linked_or_running(
    client: httpx.AsyncClient, migrated_pool: asyncpg.Pool
) -> None:
    cid = await _candidate(migrated_pool, "Robe", OWNER_CAPTURER_ID, "2027-01-10T10:00Z")
    linked = await _page(migrated_pool, "https://boutique.test/1", cid)
    running = await _page(migrated_pool, "https://boutique.test/2")
    await migrated_pool.execute(
        "UPDATE pushed_pages SET analysis_status = 'en_cours' WHERE id = $1", running
    )
    assert "/delete" not in (await client.get(f"/articles/p/{linked}")).text
    for page_id in (linked, running):
        refused = await client.post(f"/pages/{page_id}/delete")
        assert refused.status_code == 409, page_id
    assert await migrated_pool.fetchval("SELECT count(*) FROM pushed_pages") == 2


async def test_running_work_polls_and_reloads_when_status_changes(
    client: httpx.AsyncClient, migrated_pool: asyncpg.Pool
) -> None:
    cid = await _candidate(migrated_pool, "Robe", OWNER_CAPTURER_ID, "2027-01-10T10:00Z")
    pid = await _page(migrated_pool, "https://boutique.test/1", cid)
    await migrated_pool.execute(
        "UPDATE pushed_pages SET completion_status = 'en_cours' WHERE id = $1", pid
    )
    poll = f'hx-get="/pages/{pid}/progress?a=annonce_creee&amp;c=en_cours"'
    assert poll in (await client.get(f"/articles/c/{cid}")).text
    url = f"/pages/{pid}/progress?a=annonce_creee&c=en_cours"
    still = await client.get(url)
    assert still.status_code == 204 and "hx-refresh" not in still.headers
    await migrated_pool.execute(
        "UPDATE pushed_pages SET completion_status = 'faite' WHERE id = $1", pid
    )
    assert (await client.get(url)).headers["hx-refresh"] == "true"
    assert "/progress" not in (await client.get(f"/articles/c/{cid}")).text  # plus de sondage
    assert (await client.get("/pages/999/progress?a=x")).headers["hx-refresh"] == "true"
