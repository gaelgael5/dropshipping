from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import asyncpg
import httpx
import pytest
from pydantic import SecretStr

from atelier.api import pages_api
from atelier.app import create_app
from atelier.capturers.service import resolve_create_capturer
from atelier.config import Settings
from atelier.pages import service
from atelier.web.pushed_pages_page import rewrite_images
from tests.conftest import gerant_cookies
from tests.images_helpers import make_image_bytes

URL = "https://boutique.test/robe-p-1.html"
IMG_A = "https://cdn.boutique.test/a.jpg?w=800&h=600"
IMG_B = "https://cdn.boutique.test/b.jpg"
HTML = f"""<!doctype html><html><head><title>Robe</title>
<script>window.__data = {{"price": "12.90"}}; document.cookie</script></head>
<body><h1>Robe</h1><img src="{IMG_A.replace("&", "&amp;")}"><img src="{IMG_B}">
<form><input name="q" value="recherche"></form></body></html>"""


def _files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.is_file())


@pytest.fixture
async def token(migrated_pool: asyncpg.Pool) -> str:
    _, raw = await resolve_create_capturer(migrated_pool, "Lina")
    return raw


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


async def _push(
    client: httpx.AsyncClient,
    token: str,
    html: str = HTML,
    images: list[tuple[str, bytes]] | None = None,
    meta: dict[str, Any] | None = None,
) -> httpx.Response:
    images = (
        images
        if images is not None
        else [
            (IMG_A, make_image_bytes((80, 60))),
            (IMG_B, make_image_bytes((40, 90), color="blue")),
        ]
    )
    body = {"url": URL, "title": "Robe", "extension_version": "0.3.0",
            "images": [src for src, _ in images], **(meta or {})}  # fmt: skip
    files = [("html", ("page.html", html.encode(), "text/html"))]
    files += [("images", (f"{i}.png", data, "image/png")) for i, (_, data) in enumerate(images)]
    return await client.post(
        "/api/pages", data={"page": json.dumps(body)}, files=files,
        headers={"X-Capture-Token": token},
    )  # fmt: skip


async def test_push_stores_page_and_images_without_candidate(
    client: httpx.AsyncClient, migrated_pool: asyncpg.Pool, token: str, tmp_path: Path
) -> None:
    reply = await _push(client, token)
    assert reply.status_code == 201, reply.text
    body = reply.json()
    assert body["created"] is True and body["images"]["accepted"] == [0, 1]
    assert body["message"] == "Page reçue, 2 image(s)"
    assert reply.headers["access-control-allow-origin"] == "*"
    page = await migrated_pool.fetchrow("SELECT * FROM pushed_pages")
    assert (page["host"], page["title"], page["extension_version"]) == (
        "boutique.test",
        "Robe",
        "0.3.0",
    )
    # Page stockée TELLE QUELLE, scripts et formulaires compris (décision de Gael).
    assert (tmp_path / page["html_path"]).read_text() == HTML
    sources = await migrated_pool.fetch(
        "SELECT source_url FROM pushed_page_images ORDER BY position"
    )
    assert [r["source_url"] for r in sources] == [IMG_A, IMG_B]
    assert await migrated_pool.fetchval("SELECT count(*) FROM candidates") == 0
    who = await migrated_pool.fetchval(
        "SELECT k.name FROM pushed_pages p JOIN capturers k ON k.id = p.capturer_id"
    )
    assert who == "Lina"


async def test_same_push_twice_stores_once(
    client: httpx.AsyncClient, migrated_pool: asyncpg.Pool, token: str, tmp_path: Path
) -> None:
    first = await _push(client, token)
    files_after_first = _files(tmp_path)
    again = await _push(client, token)
    assert again.status_code == 200 and again.json()["created"] is False
    assert again.json()["page_id"] == first.json()["page_id"]
    assert await migrated_pool.fetchval("SELECT count(*) FROM pushed_pages") == 1
    assert _files(tmp_path) == files_after_first


async def test_bad_or_duplicate_images_are_refused_one_by_one(
    client: httpx.AsyncClient, token: str
) -> None:
    same = make_image_bytes((50, 50))
    images = [(IMG_A, same), ("https://x/svg.svg", b"<svg/>"), (IMG_B, same)]
    body = (await _push(client, token, images=images)).json()
    assert body["images"]["accepted"] == [0]
    assert body["images"]["duplicates"] == [2]
    assert [r["index"] for r in body["images"]["rejected"]] == [1]


async def test_page_too_heavy_is_refused_with_limit(
    client: httpx.AsyncClient, token: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "MAX_PAGE_BYTES", 100)
    monkeypatch.setattr(pages_api, "MAX_PAGE_BYTES", 100)
    reply = await _push(client, token)
    assert reply.status_code == 413 and "Mo au plus" in reply.json()["error"]


async def test_body_too_large_is_413(
    client: httpx.AsyncClient, token: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pages_api, "MAX_PUSH_BYTES", 1000)
    reply = await _push(client, token)
    assert reply.status_code == 413 and "1000 octets" in reply.json()["error"]


@pytest.mark.parametrize("bad", ["", "faux", None])
async def test_bad_token_is_401_and_stores_nothing(
    client: httpx.AsyncClient, migrated_pool: asyncpg.Pool, bad: str | None
) -> None:
    headers = {} if bad is None else {"X-Capture-Token": bad}
    reply = await client.post("/api/pages", data={"page": "{}"}, headers=headers)
    assert reply.status_code == 401 and reply.headers["access-control-allow-origin"] == "*"
    assert await migrated_pool.fetchval("SELECT count(*) FROM pushed_pages") == 0


@pytest.mark.parametrize(
    "meta",
    [{"url": "ftp://x/y"}, {"url": 3}, {"images": ["un seul"]}],
)
async def test_malformed_push_is_422(
    client: httpx.AsyncClient, token: str, meta: dict[str, Any]
) -> None:
    assert (await _push(client, token, meta=meta)).status_code == 422


async def test_preflight_allows_extension(client: httpx.AsyncClient) -> None:
    reply = await client.options("/api/pages")
    assert (
        reply.status_code == 204
        and "X-Capture-Token" in reply.headers["access-control-allow-headers"]
    )


async def test_document_is_served_sandboxed_with_local_images(
    client: httpx.AsyncClient, token: str
) -> None:
    page_id = (await _push(client, token)).json()["page_id"]
    doc = await client.get(f"/pages/{page_id}/document")
    csp = doc.headers["content-security-policy"]
    # Aucun script (sandbox sans allow-scripts), origine opaque (pas de allow-same-origin),
    # rien chargé depuis le site d'achat (default-src 'none').
    assert (
        csp.startswith("sandbox;") and "allow-scripts" not in csp and "allow-same-origin" not in csp
    )
    assert "default-src 'none'" in csp and "img-src 'self' data:" in csp
    assert "cdn.boutique.test" not in doc.text and "/media/pages/" in doc.text
    page = await client.get(f"/pages/{page_id}")
    assert 'sandbox title="Page poussée"' in page.text and "Lina" in page.text
    listing = await client.get("/")
    assert f'hx-get="/articles/p/{page_id}"' in listing.text
    assert f'href="/?p={page_id}"' in page.text  # retour à la liste, page sélectionnée


async def test_unknown_page_is_404(client: httpx.AsyncClient) -> None:
    assert (await client.get("/pages/999")).status_code == 404
    assert (await client.get("/pages/999/document")).status_code == 404


def test_rewrite_handles_escaped_ampersand() -> None:
    doc = '<img src="https://c/x.jpg?a=1&amp;b=2"><img src="https://c/y.jpg">'
    out = rewrite_images(doc, [("https://c/x.jpg?a=1&b=2", "pages/p/1.jpg")])
    assert out == '<img src="/media/pages/p/1.jpg"><img src="https://c/y.jpg">'


@pytest.mark.parametrize("version", ["0.2.0", None, "x.y"])
async def test_old_or_unknown_extension_version_is_asked_to_update(
    client: httpx.AsyncClient, migrated_pool: asyncpg.Pool, token: str, version: str | None
) -> None:
    reply = await _push(client, token, meta={"extension_version": version})
    assert reply.status_code == 426
    assert "0.3.0" in reply.json()["error"] and "page Extension" in reply.json()["error"]
    assert await migrated_pool.fetchval("SELECT count(*) FROM pushed_pages") == 0
