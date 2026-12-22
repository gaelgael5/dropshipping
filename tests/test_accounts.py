from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import asyncpg
import httpx
import pytest
from pydantic import SecretStr

from atelier.app import create_app
from atelier.auth.access import SESSION_COOKIE
from atelier.capturers.service import resolve_create_capturer
from atelier.config import Settings
from atelier.images.store import ImageStore
from atelier.pages.service import resolve_store_pushed_page
from tests.conftest import gerant_cookies


@pytest.fixture
async def app_client(
    tmp_path: Path, migrated_pool: asyncpg.Pool
) -> AsyncIterator[httpx.AsyncClient]:
    settings = Settings(
        database_url=SecretStr("postgresql://u:p@h/atelier"), images_root=tmp_path,
        secrets_key=SecretStr("ab" * 32),
    )  # fmt: skip
    app = create_app(settings, migrated_pool)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        yield c


async def _pending(pool: asyncpg.Pool, subject: str = "s-1") -> int:
    account_id: int = await pool.fetchval(
        "INSERT INTO accounts (issuer, subject, email) VALUES ('https://idp.test', $1, $1)"
        " RETURNING id",
        subject,
    )
    return account_id


async def _push(pool: asyncpg.Pool, tmp_path: Path, capturer_id: int, url: str) -> None:
    await resolve_store_pushed_page(
        pool, ImageStore(tmp_path), capturer_id, url, url[-6:], "0.3.0", b"<html></html>", []
    )


async def test_gerant_accepts_pending_as_freelance_on_new_capturer(
    app_client: httpx.AsyncClient, migrated_pool: asyncpg.Pool
) -> None:
    app_client.cookies.update(await gerant_cookies(migrated_pool))
    account_id = await _pending(migrated_pool)
    page = await app_client.get("/comptes")
    assert "en attente" in page.text and f"/comptes/{account_id}/accepter" in page.text
    done = await app_client.post(f"/comptes/{account_id}/accepter", data={"new_name": "Noé"})
    assert done.status_code == 303
    row = await migrated_pool.fetchrow(
        "SELECT a.role, k.name FROM accounts a JOIN capturers k ON k.id = a.capturer_id"
        " WHERE a.id = $1",
        account_id,
    )
    assert tuple(row) == ("freelance", "Noé")


@pytest.mark.parametrize("target", ["owner", "linked", "none"])
async def test_accept_refuses_owner_already_linked_or_missing_capturer(
    app_client: httpx.AsyncClient, migrated_pool: asyncpg.Pool, target: str
) -> None:
    app_client.cookies.update(await gerant_cookies(migrated_pool))
    account_id = await _pending(migrated_pool)
    data: dict[str, str] = {}
    if target == "owner":
        data["capturer_id"] = str(
            await migrated_pool.fetchval("SELECT id FROM capturers WHERE is_owner")
        )
    elif target == "linked":
        other = await _pending(migrated_pool, "s-2")
        cid, _ = await resolve_create_capturer(migrated_pool, "Lina")
        await app_client.post(f"/comptes/{other}/accepter", data={"capturer_id": str(cid)})
        data["capturer_id"] = str(cid)
    refused = await app_client.post(f"/comptes/{account_id}/accepter", data=data)
    assert refused.status_code == 400 and 'role="alert"' in refused.text
    role = await migrated_pool.fetchval("SELECT role FROM accounts WHERE id = $1", account_id)
    assert role == "en_attente"


async def test_gerant_account_cannot_be_changed_from_the_page(
    app_client: httpx.AsyncClient, migrated_pool: asyncpg.Pool
) -> None:
    app_client.cookies.update(await gerant_cookies(migrated_pool))
    gerant = await migrated_pool.fetchval("SELECT id FROM accounts WHERE role = 'gerant'")
    refused = await app_client.post(f"/comptes/{gerant}/refuser")
    assert refused.status_code == 400 and "gérant" in refused.text
    assert (await app_client.post("/comptes/999/refuser")).status_code == 400


async def test_revoking_freelance_cuts_open_sessions_immediately(
    app_client: httpx.AsyncClient, migrated_pool: asyncpg.Pool
) -> None:
    freelance = await gerant_cookies(migrated_pool, "freelance")
    gerant = await gerant_cookies(migrated_pool)
    app_client.cookies.update(freelance)
    assert (await app_client.get("/moi")).status_code == 200
    account_id = await migrated_pool.fetchval("SELECT id FROM accounts WHERE role = 'freelance'")
    app_client.cookies.update(gerant)
    assert (await app_client.post(f"/comptes/{account_id}/refuser")).status_code == 303
    app_client.cookies.update(freelance)
    assert (await app_client.get("/moi")).headers["location"].startswith("/auth/login")
    assert (
        await migrated_pool.fetchval(
            "SELECT count(*) FROM sessions WHERE account_id = $1", account_id
        )
        == 0
    )


async def test_freelance_sees_only_own_space(
    app_client: httpx.AsyncClient, migrated_pool: asyncpg.Pool, tmp_path: Path
) -> None:
    app_client.cookies.update(await gerant_cookies(migrated_pool, "freelance"))
    mine = await migrated_pool.fetchval("SELECT capturer_id FROM accounts")
    other, _ = await resolve_create_capturer(migrated_pool, "Autre")
    await _push(migrated_pool, tmp_path, mine, "https://a.test/ma-robe")
    await _push(migrated_pool, tmp_path, other, "https://a.test/sa-jupe")
    space = await app_client.get("/moi")
    assert space.status_code == 200 and "a-robe" in space.text and "a-jupe" not in space.text
    assert "Mon espace" in space.text and "/secrets" not in space.text  # menu réduit
    assert (await app_client.get("/extension")).status_code == 200
    for path in (
        "/", "/pages", "/pages/1", "/capturers", "/secrets", "/comptes", "/media/x.jpg",
        "/articles/c/1", "/articles/p/1", "/articles/rows?before=9",
    ):  # fmt: skip
        assert (await app_client.get(path)).status_code == 403, path
    # Le jeton d'un autre capteur n'est pas atteignable en changeant l'adresse.
    assert (await app_client.post(f"/capturers/{other}/token")).status_code == 403
    assert (await app_client.post("/pages/1/delete")).status_code == 403


async def test_freelance_regenerates_own_token_shown_once(
    app_client: httpx.AsyncClient, migrated_pool: asyncpg.Pool
) -> None:
    app_client.cookies.update(await gerant_cookies(migrated_pool, "freelance"))
    shown = await app_client.post("/moi/jeton")
    assert shown.status_code == 200 and shown.headers["cache-control"] == "no-store"
    token = shown.text.split('id="my-token" class="code-big" readonly value="')[1].split('"')[0]
    owner = await migrated_pool.fetchval(
        "SELECT a.capturer_id FROM accounts a JOIN capturers k ON k.id = a.capturer_id"
        " WHERE k.token_prefix = $1",
        token[:12],
    )
    assert owner is not None
    assert token not in (await app_client.get("/moi")).text  # plus jamais affiché


async def test_freelance_with_disabled_capturer_cannot_regenerate(
    app_client: httpx.AsyncClient, migrated_pool: asyncpg.Pool
) -> None:
    app_client.cookies.update(await gerant_cookies(migrated_pool, "freelance"))
    await migrated_pool.execute("UPDATE capturers SET disabled_at = now() WHERE NOT is_owner")
    assert (await app_client.post("/moi/jeton")).status_code == 403
    assert "désactivé" in (await app_client.get("/moi")).text


async def test_gerant_without_capturer_has_no_personal_space(
    app_client: httpx.AsyncClient, migrated_pool: asyncpg.Pool
) -> None:
    app_client.cookies.update(await gerant_cookies(migrated_pool))
    assert (await app_client.get("/moi")).status_code == 403
    assert SESSION_COOKIE in app_client.cookies
