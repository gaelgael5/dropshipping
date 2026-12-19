from __future__ import annotations

import shutil
from pathlib import Path

import asyncpg
import pytest
from structlog.testing import capture_logs

from atelier.candidates.capture import resolve_capture_url
from atelier.capturers import service
from atelier.migrations_runner import MIGRATIONS_DIR, resolve_apply_migrations
from tests.capturer_helpers import OWNER_CAPTURER_ID

ORIGIN_TOKEN = "jeton-statique-d-origine-7Kp"


async def _auth(pool: asyncpg.Pool, token: str) -> int | None:
    async with pool.acquire() as conn:
        return await service.db_authenticate_capturer(conn, token)


async def test_owner_capturer_is_gael_with_known_id(migrated_pool: asyncpg.Pool) -> None:
    async with migrated_pool.acquire() as conn:
        assert await service.db_get_owner_id(conn) == OWNER_CAPTURER_ID
        owner = await service.db_get_capturer(conn, OWNER_CAPTURER_ID)
    assert owner is not None
    assert (owner.name, owner.is_owner, owner.has_token) == ("Gael", True, False)


async def test_get_capturer_unknown_id_returns_none(migrated_pool: asyncpg.Pool) -> None:
    async with migrated_pool.acquire() as conn:
        assert await service.db_get_capturer(conn, 999) is None


async def test_create_capturer_token_authenticates_and_is_never_stored(
    migrated_pool: asyncpg.Pool,
) -> None:
    capturer_id, token = await service.resolve_create_capturer(migrated_pool, "  Lina  ")
    assert token.startswith("atl_cap_")
    assert await _auth(migrated_pool, token) == capturer_id
    # Le jeton en clair n'apparaît dans aucune colonne de la table.
    rows = await migrated_pool.fetch("SELECT * FROM capturers")
    dumped = " ".join(str(v) for r in rows for v in dict(r).values())
    assert token not in dumped
    assert token[len("atl_cap_") + 4 :] not in dumped
    async with migrated_pool.acquire() as conn:
        info = await service.db_get_capturer(conn, capturer_id)
    assert info is not None and info.name == "Lina" and info.last_used_at is not None


@pytest.mark.parametrize("name", ["Lina", "lina", " LINA "])
async def test_create_capturer_duplicate_name_any_case_is_refused(
    migrated_pool: asyncpg.Pool, name: str
) -> None:
    await service.resolve_create_capturer(migrated_pool, "Lina")
    with pytest.raises(service.CapturerError, match="déjà"):
        await service.resolve_create_capturer(migrated_pool, name)


@pytest.mark.parametrize("name", ["", "   ", "x" * 101])
async def test_create_capturer_invalid_name_is_refused(
    migrated_pool: asyncpg.Pool, name: str
) -> None:
    with pytest.raises(service.CapturerError):
        await service.resolve_create_capturer(migrated_pool, name)


async def test_regenerate_token_invalidates_old_one_immediately(
    migrated_pool: asyncpg.Pool,
) -> None:
    capturer_id, old = await service.resolve_create_capturer(migrated_pool, "Lina")
    new = await service.resolve_regenerate_token(migrated_pool, capturer_id)
    assert new != old
    assert await _auth(migrated_pool, old) is None
    assert await _auth(migrated_pool, new) == capturer_id


async def test_regenerate_token_of_unknown_or_disabled_capturer_raises(
    migrated_pool: asyncpg.Pool,
) -> None:
    capturer_id, _ = await service.resolve_create_capturer(migrated_pool, "Lina")
    async with migrated_pool.acquire() as conn:
        await service.db_disable_capturer(conn, capturer_id)
    for target in (capturer_id, 999):
        with pytest.raises(service.CapturerNotFoundError):
            await service.resolve_regenerate_token(migrated_pool, target)


async def test_disabled_capturer_is_refused_but_keeps_its_captures(
    migrated_pool: asyncpg.Pool,
) -> None:
    capturer_id, token = await service.resolve_create_capturer(migrated_pool, "Lina")
    captured = await resolve_capture_url(migrated_pool, capturer_id, "https://shein.com/a-p-1.html")
    async with migrated_pool.acquire() as conn:
        assert await service.db_disable_capturer(conn, capturer_id)
        assert await service.db_disable_capturer(conn, 999) is False
        info = await service.db_get_capturer(conn, capturer_id)
    assert await _auth(migrated_pool, token) is None
    assert info is not None and info.disabled_at is not None and info.capture_count == 1
    owner = await migrated_pool.fetchval(
        "SELECT captured_by FROM candidates WHERE id = $1", captured.candidate_id
    )
    assert owner == capturer_id


async def test_capture_attributes_candidate_and_link_with_same_timestamp(
    migrated_pool: asyncpg.Pool,
) -> None:
    capturer_id, _ = await service.resolve_create_capturer(migrated_pool, "Lina")
    result = await resolve_capture_url(migrated_pool, capturer_id, "https://temu.com/p/42.html")
    row = await migrated_pool.fetchrow(
        "SELECT c.captured_by AS c_by, c.captured_at AS c_at,"
        " l.captured_by AS l_by, l.captured_at AS l_at"
        " FROM candidates c JOIN purchase_links l ON l.candidate_id = c.id WHERE c.id = $1",
        result.candidate_id,
    )
    assert row["c_by"] == row["l_by"] == capturer_id
    assert row["c_at"] is not None and row["c_at"] == row["l_at"]


async def test_recapture_by_another_capturer_keeps_first_attribution(
    migrated_pool: asyncpg.Pool,
) -> None:
    first_id, _ = await service.resolve_create_capturer(migrated_pool, "Lina")
    second_id, _ = await service.resolve_create_capturer(migrated_pool, "Noé")
    url = "https://temu.com/p/43.html"
    first = await resolve_capture_url(migrated_pool, first_id, url)
    again = await resolve_capture_url(migrated_pool, second_id, url)
    assert again.created is False
    by = await migrated_pool.fetchval(
        "SELECT captured_by FROM candidates WHERE id = $1", first.candidate_id
    )
    assert by == first_id


async def test_seed_owner_token_sets_origin_token_once(migrated_pool: asyncpg.Pool) -> None:
    await service.resolve_seed_owner_token(migrated_pool, ORIGIN_TOKEN)
    assert await _auth(migrated_pool, ORIGIN_TOKEN) == OWNER_CAPTURER_ID
    # Le jeton d'origine n'a pas de début affiché : quelques caractères aideraient à le deviner.
    prefix = await migrated_pool.fetchval("SELECT token_prefix FROM capturers WHERE is_owner")
    assert prefix is None


async def test_seed_after_regeneration_does_not_resurrect_origin_token(
    migrated_pool: asyncpg.Pool,
) -> None:
    await service.resolve_seed_owner_token(migrated_pool, ORIGIN_TOKEN)
    new = await service.resolve_regenerate_token(migrated_pool, OWNER_CAPTURER_ID)
    with capture_logs() as logs:
        await service.resolve_seed_owner_token(migrated_pool, ORIGIN_TOKEN)  # redémarrage
    assert await _auth(migrated_pool, ORIGIN_TOKEN) is None
    assert await _auth(migrated_pool, new) == OWNER_CAPTURER_ID
    assert [e["event"] for e in logs] == ["jeton_capture_env_ignore"]
    assert ORIGIN_TOKEN not in str(logs)


@pytest.mark.parametrize("token", [None, ""])
async def test_seed_without_token_leaves_owner_without_token(
    migrated_pool: asyncpg.Pool, token: str | None
) -> None:
    await service.resolve_seed_owner_token(migrated_pool, token)
    assert await migrated_pool.fetchval("SELECT token_hash FROM capturers") is None


async def test_owner_missing_raises_instead_of_guessing(migrated_pool: asyncpg.Pool) -> None:
    await migrated_pool.execute("UPDATE capturers SET is_owner = false")
    async with migrated_pool.acquire() as conn:
        with pytest.raises(RuntimeError, match="propriétaire"):
            await service.db_get_owner_id(conn)


async def test_no_log_line_contains_a_token(migrated_pool: asyncpg.Pool) -> None:
    with capture_logs() as logs:
        capturer_id, token = await service.resolve_create_capturer(migrated_pool, "Lina")
        new = await service.resolve_regenerate_token(migrated_pool, capturer_id)
        await resolve_capture_url(migrated_pool, capturer_id, "https://temu.com/p/44.html")
    assert logs
    assert token not in str(logs) and new not in str(logs)


async def test_migration_attributes_existing_rows_to_gael(
    pool: asyncpg.Pool, tmp_path: Path
) -> None:
    # Base dans l'état d'avant les capteurs (0001-0009), avec des données, puis 0010.
    await pool.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
    for sql in sorted(MIGRATIONS_DIR.glob("*.sql")):
        if int(sql.name[:4]) < 10:
            shutil.copy(sql, tmp_path / sql.name)
    await resolve_apply_migrations(pool, tmp_path)
    cid = await pool.fetchval("INSERT INTO candidates (title) VALUES ('Ancienne') RETURNING id")
    await pool.execute(
        "INSERT INTO purchase_links (candidate_id, url, normalized_url)"
        " VALUES ($1, 'https://temu.com/p/1', 'temu.com/p/1')",
        cid,
    )
    applied = await resolve_apply_migrations(pool, MIGRATIONS_DIR)
    assert 10 in applied
    gael = await pool.fetchval("SELECT id FROM capturers WHERE name = 'Gael' AND is_owner")
    cand = await pool.fetchrow("SELECT captured_by, captured_at, created_at FROM candidates")
    link = await pool.fetchrow("SELECT captured_by, captured_at FROM purchase_links")
    assert cand["captured_by"] == link["captured_by"] == gael
    assert cand["captured_at"] == cand["created_at"]
    assert link["captured_at"] is not None
