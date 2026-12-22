from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import date
from pathlib import Path

import asyncpg
import httpx
import pytest
from pydantic import SecretStr

from atelier.app import create_app
from atelier.candidates.capture import resolve_capture, resolve_capture_url
from atelier.candidates.capture_payload import CaptureDetails
from atelier.capturers import tracking
from atelier.capturers.service import db_disable_capturer, resolve_create_capturer
from atelier.config import Settings
from tests.capturer_helpers import OWNER_CAPTURER_ID
from tests.conftest import gerant_cookies

JAN = (date(2027, 1, 1), date(2027, 1, 31))


async def _capture_at(pool: asyncpg.Pool, capturer_id: int, url: str, at: str) -> int:
    result = await resolve_capture_url(pool, capturer_id, url)
    await pool.execute(
        "UPDATE candidates SET captured_at = $2::text::timestamptz WHERE id = $1",
        result.candidate_id, at,
    )  # fmt: skip
    return result.candidate_id


@pytest.fixture
async def client(tmp_path: Path, migrated_pool: asyncpg.Pool) -> AsyncIterator[httpx.AsyncClient]:
    settings = Settings(
        database_url=SecretStr("postgresql://u:p@h/atelier"),
        images_root=tmp_path,
        secrets_key=SecretStr("ab" * 32),
    )
    app = create_app(settings, migrated_pool)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        cookies=await gerant_cookies(migrated_pool), transport=transport, base_url="http://test"
    ) as c:
        yield c


async def test_count_ignores_recapture_and_keeps_disabled_capturer(
    migrated_pool: asyncpg.Pool,
) -> None:
    lina, _ = await resolve_create_capturer(migrated_pool, "Lina")
    noe, _ = await resolve_create_capturer(migrated_pool, "Noé")
    await _capture_at(migrated_pool, lina, "https://temu.com/p/1.html", "2027-01-10T10:00Z")
    await _capture_at(migrated_pool, lina, "https://temu.com/p/2.html", "2027-01-11T10:00Z")
    # Noé retombe sur un article de Lina : rien de créé, rien de compté pour lui.
    again = await resolve_capture_url(migrated_pool, noe, "https://temu.com/p/1.html")
    assert again.created is False
    async with migrated_pool.acquire() as conn:
        await db_disable_capturer(conn, lina)
        counts = {c.name: c for c in await tracking.db_count_by_capturer(conn, *JAN, None)}
        rows = await tracking.db_list_captures(conn, *JAN, None)
    assert counts["Lina"].created == 2 and counts["Lina"].disabled is True
    assert counts["Noé"].created == 0
    assert [r.capturer_name for r in rows] == ["Lina", "Lina"]
    assert all(r.capturer_disabled for r in rows)


async def test_period_follows_paris_calendar_days(migrated_pool: asyncpg.Pool) -> None:
    # 23 h 30 UTC le 31 décembre = 00 h 30 le 1er janvier à Paris : c'est janvier.
    await _capture_at(
        migrated_pool, OWNER_CAPTURER_ID, "https://temu.com/p/3.html", "2026-12-31T23:30Z"
    )
    # 23 h 30 UTC le 31 janvier = 00 h 30 le 1er février à Paris : hors janvier.
    await _capture_at(
        migrated_pool, OWNER_CAPTURER_ID, "https://temu.com/p/4.html", "2027-01-31T23:30Z"
    )
    async with migrated_pool.acquire() as conn:
        rows = await tracking.db_list_captures(conn, *JAN, None)
    assert len(rows) == 1 and rows[0].captured_at.isoformat().startswith("2026-12-31T23:30")


async def test_filter_by_capturer(migrated_pool: asyncpg.Pool) -> None:
    lina, _ = await resolve_create_capturer(migrated_pool, "Lina")
    await _capture_at(migrated_pool, lina, "https://temu.com/p/5.html", "2027-01-05T10:00Z")
    await _capture_at(
        migrated_pool, OWNER_CAPTURER_ID, "https://temu.com/p/6.html", "2027-01-05T10:00Z"
    )
    async with migrated_pool.acquire() as conn:
        rows = await tracking.db_list_captures(conn, *JAN, lina)
        counts = await tracking.db_count_by_capturer(conn, *JAN, lina)
    assert [r.capturer_name for r in rows] == ["Lina"]
    assert [(c.name, c.created) for c in counts] == [("Lina", 1)]


async def test_missing_fields_combine_reported_and_computed(migrated_pool: asyncpg.Pool) -> None:
    details = CaptureDetails(
        url="https://shein.com/a-p-7.html", title="Robe", missing_fields=["composition"]
    )
    result = await resolve_capture(migrated_pool, None, OWNER_CAPTURER_ID, details, [])
    await migrated_pool.execute(
        "UPDATE candidates SET captured_at = '2027-01-08T10:00Z' WHERE id = $1",
        result.candidate_id,
    )
    async with migrated_pool.acquire() as conn:
        [row] = await tracking.db_list_captures(conn, *JAN, None)
    assert row.missing == ["prix", "photos", "composition"] and row.complete is False
    assert row.site_name == "Shein" and row.title == "Robe"


def test_missing_fields_empty_when_everything_is_there() -> None:
    assert tracking.missing_fields([], "Robe", 9, 2) == []


async def test_page_lists_captures_and_counter(
    client: httpx.AsyncClient, migrated_pool: asyncpg.Pool
) -> None:
    await _capture_at(
        migrated_pool, OWNER_CAPTURER_ID, "https://temu.com/p/8.html", "2027-01-08T10:00Z"
    )
    # L'ancien écran Captures redirige vers les Articles filtrés sur la période.
    old = await client.get("/captures", params={"start": "2027-01-01", "end": "2027-01-31"})
    assert old.status_code == 303
    assert old.headers["location"] == "/?start=2027-01-01&end=2027-01-31"
    page = await client.get(old.headers["location"])
    assert page.status_code == 200
    assert "compteur par capteur" in page.text and "incomplète" in page.text
    assert "Manque : titre, prix, photos" in page.text
    assert "/captures/export.csv?start=2027-01-01&amp;end=2027-01-31" in page.text


async def test_page_says_when_period_has_no_capture(client: httpx.AsyncClient) -> None:
    page = await client.get("/", params={"start": "2027-01-01", "end": "2027-01-31"})
    assert "Aucun article pour ces filtres" in page.text
    assert 'class="article-row' not in page.text


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({"start": "hier"}, "Filtre invalide"),
        ({"capturer": "abc"}, "Filtre invalide"),
        ({"start": "2027-02-01", "end": "2027-01-01"}, "Dates inversées"),
    ],
)
async def test_page_bad_filters_show_message(
    client: httpx.AsyncClient, params: dict[str, str], message: str
) -> None:
    page = await client.get("/", params=params)
    assert page.status_code == 200 and message in page.text


async def test_export_is_spreadsheet_ready_without_amounts(
    client: httpx.AsyncClient, migrated_pool: asyncpg.Pool
) -> None:
    lina, _ = await resolve_create_capturer(migrated_pool, "Lina")
    await _capture_at(migrated_pool, lina, "https://temu.com/p/9.html", "2027-01-09T10:00Z")
    reply = await client.get(
        "/captures/export.csv", params={"start": "2027-01-01", "end": "2027-01-31"}
    )
    assert reply.status_code == 200
    assert reply.headers["content-type"].startswith("text/csv")
    assert "captures_2027-01-01_2027-01-31.csv" in reply.headers["content-disposition"]
    text = reply.content.decode("utf-8")
    assert text.startswith("﻿Capteur;État;Candidates créées;Du;Au")
    assert "Lina;actif;1;2027-01-01;2027-01-31" in text
    assert "Gael;actif;0;" in text
    assert "€" not in text and "montant" not in text.lower()
