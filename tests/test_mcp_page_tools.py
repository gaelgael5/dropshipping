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
from atelier.connectors import api_keys
from atelier.connectors.auth import Principal
from atelier.images.store import ImageStore
from atelier.mcp.server import handle_message
from atelier.mcp.tools import ToolContext
from atelier.pages.service import IncomingImage, resolve_store_pushed_page
from tests.conftest import gerant_cookies
from tests.images_helpers import make_image_bytes

WHO = Principal("api_key", "agent-test")
BIG = "<p>" + ("é" * 30_000) + "</p>"  # caractères non ASCII : les tranches sont en caractères
HTML = (
    "<!doctype html><html><head><title>Robe</title>"
    '<script>window.__product = {"price": "12.90"};</script><style>p{color:red}</style>'
    f"</head><body><h1>Robe longue</h1><p>Prix : 12,90 €</p>{BIG}</body></html>"
)


@pytest.fixture
def ctx(migrated_pool: asyncpg.Pool, tmp_path: Path) -> ToolContext:
    return ToolContext(migrated_pool, ImageStore(tmp_path), "https://atelier.test", asyncio.Event())


async def _store(ctx: ToolContext, url: str, html: str = HTML) -> int:
    capturer_id, _ = await resolve_create_capturer(ctx.pool, f"Lina {url[-6:]}")
    images = [IncomingImage(0, "https://cdn/a.jpg", make_image_bytes((40, 30)))]
    result = await resolve_store_pushed_page(
        ctx.pool, ctx.store, capturer_id, url, "Robe", "0.3.0", html.encode(), images
    )
    return result.page_id


async def _call(ctx: ToolContext, name: str, args: dict[str, Any]) -> tuple[bool, Any]:
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
               "params": {"name": name, "arguments": args}}  # fmt: skip
    reply = await handle_message(ctx, WHO, message)
    assert reply is not None
    result = reply["result"]
    if result["isError"]:
        return True, result["content"][0]["text"]
    return False, result["structuredContent"]


async def test_list_filters_by_host_status_and_dates(ctx: ToolContext) -> None:
    shein = await _store(ctx, "https://fr.shein.com/a-p-1.html")
    await _store(ctx, "https://temu.com/p/2.html")
    _, by_host = await _call(ctx, "list_pushed_pages", {"host": "FR.SHEIN.COM"})
    assert [p["page_id"] for p in by_host["pages"]] == [shein]
    assert by_host["pages"][0]["analysis_status"] == "en_attente"
    _, waiting = await _call(ctx, "list_pushed_pages", {"status": "en_attente"})
    assert len(waiting["pages"]) == 2
    _, none = await _call(ctx, "list_pushed_pages", {"status": "annonce_creee"})
    assert none["pages"] == []
    _, future = await _call(ctx, "list_pushed_pages", {"since": "2999-01-01"})
    assert future["pages"] == []
    _, first = await _call(ctx, "list_pushed_pages", {"limit": 1})
    _, second = await _call(
        ctx, "list_pushed_pages", {"limit": 1, "before_id": first["next_before_id"]}
    )
    assert {first["pages"][0]["page_id"], second["pages"][0]["page_id"]} == {shein, shein + 1}


async def test_page_read_in_chunks_rebuilds_exactly(ctx: ToolContext) -> None:
    page_id = await _store(ctx, "https://fr.shein.com/a-p-3.html")
    parts, offset = [], 0
    while offset is not None:
        _, chunk = await _call(
            ctx, "get_pushed_page", {"page_id": page_id, "offset": offset, "length": 7000}
        )
        parts.append(chunk["content"])
        offset = chunk["next_offset"]
    assert "".join(parts) == HTML and len(parts) == 5
    assert chunk["total_length"] == len(HTML)


async def test_page_metadata_images_and_scripts(ctx: ToolContext) -> None:
    page_id = await _store(ctx, "https://fr.shein.com/a-p-4.html")
    _, page = await _call(ctx, "get_pushed_page", {"page_id": page_id})
    assert page["host"] == "fr.shein.com" and page["extension_version"] == "0.3.0"
    assert "window.__product" in page["content"]  # scripts compris : ils portent des données
    assert page["images"] == [{
        "position": 0, "source_url": "https://cdn/a.jpg", "width": 40, "height": 30,
        "url": f"https://atelier.test/api/pushed-pages/{page_id}/images/0",
    }]  # fmt: skip
    _, text = await _call(ctx, "get_pushed_page", {"page_id": page_id, "format": "text"})
    assert text["content"].startswith("Robe\nRobe longue\nPrix : 12,90 €")
    assert "window.__product" not in text["content"] and "color:red" not in text["content"]


@pytest.mark.parametrize(
    ("name", "args", "expected"),
    [
        ("get_pushed_page", {"page_id": 999}, "introuvable"),
        ("get_pushed_page", {"page_id": 1, "offset": 10**9}, "au-delà de la fin"),
        ("get_pushed_page", {"page_id": 1, "format": "pdf"}, "html ou text"),
        ("get_pushed_page", {"page_id": 1, "length": 10**6}, "length"),
        ("get_pushed_page", {"page_id": 1, "couleur": "x"}, "couleur"),
        ("list_pushed_pages", {"status": "inconnu"}, "status"),
        ("list_pushed_pages", {"since": "hier"}, "AAAA-MM-JJ"),
    ],
)
async def test_errors_are_readable(
    ctx: ToolContext, name: str, args: dict[str, Any], expected: str
) -> None:
    await _store(ctx, "https://fr.shein.com/a-p-5.html")
    error, text = await _call(ctx, name, args)
    assert error and expected in text


async def test_page_tools_are_read_only(ctx: ToolContext) -> None:
    reply = await handle_message(ctx, WHO, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    tools = {t["name"]: t for t in reply["result"]["tools"]}  # type: ignore[index]
    for name in ("list_pushed_pages", "get_pushed_page"):
        assert tools[name]["annotations"] == {"readOnlyHint": True}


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


async def test_image_url_needs_mcp_credential(
    client: httpx.AsyncClient, ctx: ToolContext, migrated_pool: asyncpg.Pool
) -> None:
    page_id = await _store(ctx, "https://fr.shein.com/a-p-6.html")
    _, key = await api_keys.resolve_create_api_key(migrated_pool, "agent")
    url = f"/api/pushed-pages/{page_id}/images/0"
    ok = await client.get(url, headers={"X-Api-Key": key})
    assert ok.status_code == 200 and ok.headers["content-type"] == "image/jpeg"
    assert (await client.get(url)).status_code == 401
    assert (await client.get(url, headers={"X-Api-Key": "atl_key_faux"})).status_code == 401
    missing = f"/api/pushed-pages/{page_id}/images/9"
    assert (await client.get(missing, headers={"X-Api-Key": key})).status_code == 404
