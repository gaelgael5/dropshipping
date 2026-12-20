from __future__ import annotations

import re
from collections.abc import AsyncIterator
from pathlib import Path

import asyncpg
import httpx
import pytest
from pydantic import SecretStr

from atelier.app import create_app
from atelier.config import Settings
from tests.capturer_helpers import OWNER_CAPTURER_ID
from tests.conftest import gerant_cookies

INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}}}  # fmt: skip
_TOKEN_RE = re.compile(r'value="(atl_cap_[^"]+)"')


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


async def _create(client: httpx.AsyncClient, name: str) -> str:
    reply = await client.post("/capturers", data={"name": name})
    assert reply.status_code == 200
    assert reply.headers["cache-control"] == "no-store"
    match = _TOKEN_RE.search(reply.text)
    assert match, reply.text
    return match.group(1)


async def _capture(client: httpx.AsyncClient, token: str, url: str) -> httpx.Response:
    return await client.post("/api/capture", json={"url": url}, headers={"X-Capture-Token": token})


async def test_capturers_page_lists_owner_and_is_in_nav(client: httpx.AsyncClient) -> None:
    page = await client.get("/capturers")
    assert page.status_code == 200
    assert 'href="/capturers"' in page.text
    assert "Gael" in page.text and "propriétaire" in page.text


async def test_new_capturer_form_is_served(client: httpx.AsyncClient) -> None:
    form = await client.get("/capturers/new")
    assert 'hx-post="/capturers"' in form.text


async def test_created_token_is_shown_once_then_never_again(client: httpx.AsyncClient) -> None:
    token = await _create(client, "Lina")
    page = await client.get("/capturers")
    assert "Lina" in page.text
    assert token not in page.text
    assert token[:12] in page.text  # le début, pour reconnaître le jeton


async def test_duplicate_name_keeps_form_open_with_message(client: httpx.AsyncClient) -> None:
    await _create(client, "Lina")
    reply = await client.post("/capturers", data={"name": "LINA"})
    assert reply.status_code == 200
    assert "déjà" in reply.text and 'hx-post="/capturers"' in reply.text
    assert "atl_cap_" not in reply.text


async def test_capture_with_capturer_token_is_attributed_to_capturer(
    client: httpx.AsyncClient, migrated_pool: asyncpg.Pool
) -> None:
    token = await _create(client, "Lina")
    reply = await _capture(client, token, "https://shein.com/a-p-9.html")
    assert reply.status_code == 201
    by = await migrated_pool.fetchval(
        "SELECT k.name FROM candidates c JOIN capturers k ON k.id = c.captured_by WHERE c.id = $1",
        reply.json()["candidate_id"],
    )
    assert by == "Lina"


async def test_disabled_token_is_refused_like_unknown_token(
    client: httpx.AsyncClient, migrated_pool: asyncpg.Pool
) -> None:
    token = await _create(client, "Lina")
    capturer_id = await migrated_pool.fetchval("SELECT id FROM capturers WHERE name = 'Lina'")
    reply = await client.post(f"/capturers/{capturer_id}/disable")
    assert reply.status_code == 204 and reply.headers["hx-redirect"] == "/capturers"
    disabled = await _capture(client, token, "https://shein.com/a-p-10.html")
    unknown = await _capture(client, "atl_cap_inconnu", "https://shein.com/a-p-10.html")
    assert disabled.status_code == unknown.status_code == 401
    assert disabled.json() == unknown.json()


async def test_disable_unknown_capturer_returns_404(client: httpx.AsyncClient) -> None:
    assert (await client.post("/capturers/999/disable")).status_code == 404


async def test_regenerate_route_shows_new_token_and_old_one_stops(
    client: httpx.AsyncClient, migrated_pool: asyncpg.Pool
) -> None:
    old = await _create(client, "Lina")
    capturer_id = await migrated_pool.fetchval("SELECT id FROM capturers WHERE name = 'Lina'")
    reply = await client.post(f"/capturers/{capturer_id}/token")
    assert reply.status_code == 200 and reply.headers["cache-control"] == "no-store"
    match = _TOKEN_RE.search(reply.text)
    assert match and match.group(1) != old
    assert (await _capture(client, old, "https://temu.com/p/1.html")).status_code == 401
    assert (await _capture(client, match.group(1), "https://temu.com/p/1.html")).status_code == 201


async def test_regenerate_unknown_capturer_returns_404(client: httpx.AsyncClient) -> None:
    assert (await client.post("/capturers/999/token")).status_code == 404


@pytest.mark.parametrize("header", ["X-Api-Key", "Authorization"])
async def test_capturer_token_does_not_open_mcp(client: httpx.AsyncClient, header: str) -> None:
    token = await _create(client, "Lina")
    value = f"Bearer {token}" if header == "Authorization" else token
    reply = await client.post("/mcp", json=INIT, headers={header: value})
    assert reply.status_code == 401


async def test_form_capture_from_interface_is_attributed_to_owner(
    client: httpx.AsyncClient, migrated_pool: asyncpg.Pool
) -> None:
    reply = await client.post("/capture", data={"url": "https://temu.com/p/77.html"})
    assert reply.status_code == 303
    by = await migrated_pool.fetchval("SELECT captured_by FROM candidates")
    assert by == OWNER_CAPTURER_ID
