from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path

import asyncpg
import httpx
import pytest
from pydantic import SecretStr

from atelier.app import create_app
from atelier.config import Settings
from atelier.connectors import api_keys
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


@pytest.fixture
async def key(migrated_pool: asyncpg.Pool) -> str:
    _, raw = await api_keys.resolve_create_api_key(migrated_pool, "agent")
    return raw


async def _upload(
    client: httpx.AsyncClient, cid: int, headers: dict[str, str], data: bytes | None = None
) -> httpx.Response:
    files = {"file": ("v.png", data or make_image_bytes(), "image/png")}
    return await client.post(f"/api/candidates/{cid}/photos", files=files, headers=headers)


@pytest.mark.parametrize("scheme", ["bearer", "x-api-key"])
async def test_upload_with_mcp_credential_stores_visual(
    client: httpx.AsyncClient, migrated_pool: asyncpg.Pool, key: str, scheme: str
) -> None:
    cid = await migrated_pool.fetchval("INSERT INTO candidates DEFAULT VALUES RETURNING id")
    headers = {"Authorization": f"Bearer {key}"} if scheme == "bearer" else {"X-Api-Key": key}
    reply = await _upload(client, cid, headers)
    assert reply.status_code == 201 and reply.json()["kind"] == "visuel"
    assert await migrated_pool.fetchval("SELECT count(*) FROM candidate_photos") == 1


@pytest.mark.parametrize(
    "headers", [{}, {"X-Api-Key": "atl_key_faux"}, {"Authorization": "Basic x"}]
)
async def test_upload_without_valid_credential_is_401_and_stores_nothing(
    client: httpx.AsyncClient, migrated_pool: asyncpg.Pool, headers: dict[str, str]
) -> None:
    cid = await migrated_pool.fetchval("INSERT INTO candidates DEFAULT VALUES RETURNING id")
    assert (await _upload(client, cid, headers)).status_code == 401
    assert await migrated_pool.fetchval("SELECT count(*) FROM candidate_photos") == 0


async def test_upload_errors_are_readable(
    client: httpx.AsyncClient, migrated_pool: asyncpg.Pool, key: str
) -> None:
    cid = await migrated_pool.fetchval("INSERT INTO candidates DEFAULT VALUES RETURNING id")
    bad = await _upload(client, cid, {"X-Api-Key": key}, b"pas une image")
    assert bad.status_code == 422 and "image" in bad.json()["error"]
    missing = await _upload(client, 999, {"X-Api-Key": key})
    assert missing.status_code == 404


def test_agent_contract_paths_exist_in_app(tmp_path: Path) -> None:
    # Le contrat publié (contracts/) doit décrire des routes réelles de l'application.
    spec = json.loads((Path(__file__).parents[1] / "contracts/agent.openapi.json").read_text())
    settings = Settings(
        database_url=SecretStr("postgresql://u:p@h/atelier"),
        images_root=tmp_path,
        secrets_key=SecretStr("ab" * 32),
    )
    app = create_app(settings, None)  # type: ignore[arg-type]
    generated = app.openapi()["paths"]
    for path, operations in spec["paths"].items():
        for method in operations:
            assert method in generated.get(path, {}), (path, method)
