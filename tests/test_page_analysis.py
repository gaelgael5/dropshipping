from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import asyncpg
import httpx
import pytest
from pydantic import SecretStr

from atelier.app import create_app
from atelier.capturers.service import resolve_create_capturer
from atelier.config import Settings
from atelier.connectors.auth import Principal
from atelier.images.store import ImageStore
from atelier.mcp.server import handle_message
from atelier.mcp.tools import ToolContext
from atelier.pages import analysis
from atelier.pages.service import IncomingImage, resolve_store_pushed_page
from atelier.reading.service import resolve_activate, resolve_submit_config
from tests.conftest import gerant_cookies
from tests.images_helpers import make_image_bytes

HOST = "boutique.test"
URL = f"https://{HOST}/robe-p-1.html"
G1, G2, SUGG = (f"https://cdn.{HOST}/{n}.jpg" for n in ("g1", "g2", "sugg"))
HTML = f"""<html><body><h1 class="nom">Robe lin</h1><span class="prix">19,90</span>
<div class="gallery"><img src="{G1}"><img src="{G2}"></div>
<div class="reco"><img src="{SUGG}"></div></body></html>"""
CONFIG: dict[str, Any] = {
    "landmarks": [{"selector": "h1.nom"}],
    "fields": {
        "title": {"selector": "h1.nom"},
        "price": {"selector": ".prix"},
        "composition": {"selector": ".compo"},
    },
    "images": {"selector": ".gallery img"},
}


@pytest.fixture
def store(tmp_path: Path) -> ImageStore:
    return ImageStore(tmp_path)


async def _push(pool: asyncpg.Pool, store: ImageStore, url: str = URL, name: str = "Lina") -> int:
    capturer_id, _ = await resolve_create_capturer(pool, name)
    images = [
        IncomingImage(i, src, make_image_bytes((30 + 10 * i, 20)))
        for i, src in enumerate((G1, G2, SUGG))
    ]
    html = HTML if url == URL else HTML.replace("Robe lin", f"Robe {url[-8:]}")
    result = await resolve_store_pushed_page(
        pool, store, capturer_id, url, "Robe", "0.3.0", html.encode(), images
    )
    return result.page_id


async def _configure(pool: asyncpg.Pool, config: dict[str, Any] = CONFIG) -> None:
    stored = await resolve_submit_config(pool, HOST, config, None, "test")
    await resolve_activate(pool, HOST, stored.version)


async def _page(pool: asyncpg.Pool, page_id: int) -> asyncpg.Record:
    return await pool.fetchrow("SELECT * FROM pushed_pages WHERE id = $1", page_id)


async def test_unknown_site_stops_at_not_configured(
    migrated_pool: asyncpg.Pool, store: ImageStore
) -> None:
    page_id = await _push(migrated_pool, store)
    assert await analysis.resolve_analyse_next(migrated_pool, store) == page_id
    page = await _page(migrated_pool, page_id)
    assert page["analysis_status"] == "site_non_parametre" and HOST in page["analysis_detail"]
    assert await migrated_pool.fetchval("SELECT count(*) FROM candidates") == 0
    assert await analysis.resolve_analyse_next(migrated_pool, store) is None


async def test_missing_landmark_stops_at_page_modified(
    migrated_pool: asyncpg.Pool, store: ImageStore
) -> None:
    await _configure(
        migrated_pool, {**CONFIG, "landmarks": [{"selector": "h1.nom"}, {"selector": ".fiche"}]}
    )
    page_id = await _push(migrated_pool, store)
    await analysis.resolve_analyse_next(migrated_pool, store)
    page = await _page(migrated_pool, page_id)
    assert page["analysis_status"] == "page_modifiee" and ".fiche" in page["analysis_detail"]
    assert page["reading_version"] == 1
    assert await migrated_pool.fetchval("SELECT count(*) FROM candidates") == 0


async def test_good_page_creates_listing_with_article_photos_only(
    migrated_pool: asyncpg.Pool, store: ImageStore
) -> None:
    await _configure(migrated_pool)
    page_id = await _push(migrated_pool, store)
    await analysis.resolve_analyse_next(migrated_pool, store)
    page = await _page(migrated_pool, page_id)
    assert page["analysis_status"] == "annonce_creee" and page["candidate_id"] is not None
    cand = await migrated_pool.fetchrow(
        "SELECT c.title, k.name FROM candidates c"
        " JOIN capturers k ON k.id = c.captured_by WHERE c.id = $1",
        page["candidate_id"],
    )
    assert (cand["title"], cand["name"]) == ("Robe lin", "Lina")  # attribuée à qui a poussé
    price = await migrated_pool.fetchval(
        "SELECT purchase_price FROM purchase_links WHERE candidate_id = $1", page["candidate_id"]
    )
    assert str(price) == "19.90"
    widths = await migrated_pool.fetch(
        "SELECT width FROM candidate_photos WHERE candidate_id = $1 ORDER BY id",
        page["candidate_id"],
    )
    assert [w["width"] for w in widths] == [30, 40]  # galerie seulement, dans l'ordre de la page
    record = await migrated_pool.fetchrow(
        "SELECT * FROM captures WHERE candidate_id = $1", page["candidate_id"]
    )
    assert (record["adapter_name"], record["adapter_version"]) == (f"lecture:{HOST}", "1")
    assert record["missing_fields"] == ["composition"]


async def test_known_url_is_already_known_and_unchanged(
    migrated_pool: asyncpg.Pool, store: ImageStore
) -> None:
    await _configure(migrated_pool)
    first = await _push(migrated_pool, store)
    await analysis.resolve_analyse_next(migrated_pool, store)
    await migrated_pool.execute("UPDATE candidates SET title = 'Corrigé à la main'")
    second = await _push(migrated_pool, store, URL + "?utm_source=x", name="Noé")
    await analysis.resolve_analyse_next(migrated_pool, store)
    page = await _page(migrated_pool, second)
    assert page["analysis_status"] == "deja_connue" and "Lina" in page["analysis_detail"]
    assert page["candidate_id"] == (await _page(migrated_pool, first))["candidate_id"]
    assert await migrated_pool.fetchval("SELECT count(*) FROM candidates") == 1
    assert await migrated_pool.fetchval("SELECT title FROM candidates") == "Corrigé à la main"


async def test_known_url_pushed_again_adds_only_missing_photos(
    migrated_pool: asyncpg.Pool, store: ImageStore
) -> None:
    # Cas réel : une première poussée (ancienne extension) n'avait qu'une grande photo.
    await _configure(migrated_pool)
    lina, _ = await resolve_create_capturer(migrated_pool, "Lina")
    images = [
        IncomingImage(i, src, make_image_bytes((30 + 10 * i, 20)))
        for i, src in enumerate((G1, G2, SUGG))
    ]
    one_photo = HTML.replace(f'<img src="{G2}">', "")
    await resolve_store_pushed_page(
        migrated_pool, store, lina, URL, "Robe", "0.3.0", one_photo.encode(), images
    )
    await analysis.resolve_analyse_next(migrated_pool, store)
    await migrated_pool.execute("UPDATE candidates SET title = 'Corrigé à la main'")
    second = await _push(migrated_pool, store, name="Noé")
    await analysis.resolve_analyse_next(migrated_pool, store)
    page = await _page(migrated_pool, second)
    assert page["analysis_status"] == "deja_connue"
    assert "1 photo ajoutée" in page["analysis_detail"]
    widths = await migrated_pool.fetch(
        "SELECT width FROM candidate_photos WHERE candidate_id = $1 ORDER BY id",
        page["candidate_id"],
    )
    assert [w["width"] for w in widths] == [30, 40]  # l'existante d'abord, sans doublon
    assert await migrated_pool.fetchval("SELECT title FROM candidates") == "Corrigé à la main"
    # Repoussée une troisième fois : plus rien ne manque, rien n'est ajouté.
    third = await _push(migrated_pool, store, name="Ana")
    await analysis.resolve_analyse_next(migrated_pool, store)
    assert "ajoutée" not in (await _page(migrated_pool, third))["analysis_detail"]
    assert await migrated_pool.fetchval("SELECT count(*) FROM candidate_photos") == 2


async def test_relaunch_after_configuring_creates_listing_and_never_duplicates(
    migrated_pool: asyncpg.Pool, store: ImageStore
) -> None:
    page_id = await _push(migrated_pool, store)
    await analysis.resolve_analyse_next(migrated_pool, store)
    await _configure(migrated_pool)
    async with migrated_pool.acquire() as conn:
        assert await analysis.db_requeue_host(conn, HOST, analysis.RELAUNCHABLE) == [page_id]
    await analysis.resolve_analyse_next(migrated_pool, store)
    assert (await _page(migrated_pool, page_id))["analysis_status"] == "annonce_creee"
    async with migrated_pool.acquire() as conn:
        assert await analysis.db_requeue_page(conn, page_id) == "annonce_creee"
        assert await analysis.db_requeue_page(conn, 999) is None
    await analysis.resolve_analyse_next(migrated_pool, store)
    assert (await _page(migrated_pool, page_id))["analysis_status"] == "deja_connue"
    assert await migrated_pool.fetchval("SELECT count(*) FROM candidates") == 1


async def test_restart_requeues_then_gives_up(
    migrated_pool: asyncpg.Pool, store: ImageStore
) -> None:
    page_id = await _push(migrated_pool, store)
    worker = analysis.AnalysisWorker(migrated_pool, store, asyncio.Event())
    await migrated_pool.execute(
        "UPDATE pushed_pages SET analysis_status = 'en_cours', analysis_attempt = 1"
    )
    await worker.recover()
    assert (await _page(migrated_pool, page_id))["analysis_status"] == "en_attente"
    await migrated_pool.execute(
        "UPDATE pushed_pages SET analysis_status = 'en_cours', analysis_attempt = 3"
    )
    await worker.recover()
    assert (await _page(migrated_pool, page_id))["analysis_status"] == "erreur"


async def test_crash_on_a_page_is_an_error_not_a_stop(
    migrated_pool: asyncpg.Pool, store: ImageStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _configure(migrated_pool)
    page_id = await _push(migrated_pool, store)

    def boom(*_: Any) -> None:
        raise ValueError("page illisible")

    monkeypatch.setattr(analysis, "apply_config", boom)
    assert await analysis.resolve_analyse_next(migrated_pool, store) == page_id
    page = await _page(migrated_pool, page_id)
    assert page["analysis_status"] == "erreur" and "page illisible" in page["analysis_detail"]


async def test_late_result_does_not_overwrite_newer_attempt(
    migrated_pool: asyncpg.Pool, store: ImageStore
) -> None:
    page_id = await _push(migrated_pool, store)
    async with migrated_pool.acquire() as conn:
        claim = await analysis._db_claim(conn)
    assert claim is not None
    # Une reprise a eu lieu entre-temps (nouvel essai) : l'ancien résultat est écarté.
    await migrated_pool.execute("UPDATE pushed_pages SET analysis_attempt = analysis_attempt + 1")
    assert await analysis._db_finish(migrated_pool, claim, "erreur", "tardif") is False
    assert (await _page(migrated_pool, page_id))["analysis_status"] == "en_cours"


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


async def test_travaux_page_shows_state_and_relaunches(
    client: httpx.AsyncClient, migrated_pool: asyncpg.Pool, tmp_path: Path
) -> None:
    store = ImageStore(tmp_path)
    page_id = await _push(migrated_pool, store)
    await analysis.resolve_analyse_next(migrated_pool, store)
    assert (await client.get("/pages")).headers["location"] == "/"
    # Page sans candidate : dans le bloc « À traiter » de la liste, détail dans le panneau.
    page = (await client.get("/")).text
    assert "À traiter" in page and "site non paramétré" in page
    assert f'hx-get="/articles/p/{page_id}"' in page
    panel = (await client.get(f"/articles/p/{page_id}")).text
    assert f'action="/pages/{page_id}/analyse"' in panel
    relaunched = await client.post(f"/pages/{page_id}/analyse")
    assert relaunched.status_code == 303 and relaunched.headers["location"] == f"/?p={page_id}"
    assert (await _page(migrated_pool, page_id))["analysis_status"] == "en_attente"
    assert (await client.post("/pages/999/analyse")).status_code == 404


async def test_mcp_relaunch_tool(migrated_pool: asyncpg.Pool, store: ImageStore) -> None:
    page_id = await _push(migrated_pool, store)
    await analysis.resolve_analyse_next(migrated_pool, store)
    wakeup = asyncio.Event()
    ctx = ToolContext(migrated_pool, store, "https://a.test", None, "agent", wakeup)
    message = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "relaunch_page_analysis", "arguments": {"host": HOST}},
    }
    reply = await handle_message(ctx, Principal("api_key", "agent"), message)
    assert reply["result"]["structuredContent"] == {"host": HOST, "requeued": [page_id], "count": 1}  # type: ignore[index]
    assert wakeup.is_set()
    bad = {
        **message,
        "params": {
            "name": "relaunch_page_analysis",
            "arguments": {"host": HOST, "statuses": ["en_cours"]},
        },
    }
    assert (await handle_message(ctx, Principal("api_key", "agent"), bad))["result"]["isError"]  # type: ignore[index]
