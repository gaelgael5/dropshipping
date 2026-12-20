from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path

import asyncpg
import httpx
import pytest
from pydantic import SecretStr

from atelier.app import create_app
from atelier.config import Settings
from atelier.generation.order import db_set_order
from atelier.listings import drafting, platforms
from atelier.providers.base import ProviderClient
from atelier.providers.errors import ErrorKind, ProviderError
from atelier.providers.registry import ProviderSettings
from tests.conftest import gerant_cookies

TEMPLATE = "Présenter la matière, puis la coupe."
VINTED = platforms.Platform("vinted", "Vinted", 40, 300)


@dataclass
class FakeText:
    answer: object
    prompts: list[str] = field(default_factory=list)

    async def generate_text(self, prompt: str, system: str | None = None) -> str:
        self.prompts.append(prompt)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer  # type: ignore[return-value]


def factory(clients: dict[str, FakeText]):  # type: ignore[no-untyped-def]
    async def build(settings: ProviderSettings) -> ProviderClient:
        return clients[settings.name]  # type: ignore[return-value]

    return build


def _json(title: str = "Robe lin", description: str = "Belle robe en lin.") -> str:
    return json.dumps({"title": title, "description": description})


@pytest.fixture
async def ready(migrated_pool: asyncpg.Pool) -> int:
    category = await migrated_pool.fetchval(
        "INSERT INTO categories (label, description_template) VALUES ('Robes', $1) RETURNING id",
        TEMPLATE,
    )
    child = await migrated_pool.fetchval(
        "INSERT INTO categories (label, parent_id) VALUES ('Robes longues', $1) RETURNING id",
        category,
    )
    cid = await migrated_pool.fetchval(
        "INSERT INTO candidates (title, composition, category_id) VALUES ('Robe', 'lin', $1)"
        " RETURNING id",
        child,
    )
    await platforms.resolve_add_platform(migrated_pool, "vinted", "Vinted", "40", "300")
    async with migrated_pool.acquire() as conn:
        await db_set_order(conn, "texte", "gemini", "openai")
    return int(cid)


async def _listing(pool: asyncpg.Pool, cid: int) -> asyncpg.Record | None:
    return await pool.fetchrow("SELECT * FROM candidate_listings WHERE candidate_id = $1", cid)


async def test_draft_fills_title_and_description_with_inherited_template(
    migrated_pool: asyncpg.Pool, ready: int
) -> None:
    gemini = FakeText(_json())
    result = await drafting.resolve_draft(
        migrated_pool, factory({"gemini": gemini}), ready, "vinted", False
    )
    assert (result.title, result.provider) == ("Robe lin", "gemini")
    row = await _listing(migrated_pool, ready)
    assert row["title"] == "Robe lin" and row["drafted_by"] == "gemini"
    # Gabarit hérité du parent, limites de la plateforme et schéma déclaré dans le prompt.
    assert TEMPLATE in gemini.prompts[0] and "40 caractères" in gemini.prompts[0]
    assert '"required": ["title", "description"]' in gemini.prompts[0]
    assert "lin" in gemini.prompts[0]


@pytest.mark.parametrize(
    "bad",
    [
        "pas du json",
        json.dumps({"title": "x"}),
        json.dumps({"title": "x", "description": "y", "extra": 1}),
        _json(title="t" * 41),
        _json(description="d" * 301),
        _json(title="  "),
    ],
)
async def test_non_conforming_output_falls_back_then_nothing_written(
    migrated_pool: asyncpg.Pool, ready: int, bad: str
) -> None:
    clients = {"gemini": FakeText(bad), "openai": FakeText(bad)}
    with pytest.raises(drafting.DraftRefusedError, match="aucun fournisseur"):
        await drafting.resolve_draft(migrated_pool, factory(clients), ready, "vinted", False)
    assert await _listing(migrated_pool, ready) is None


async def test_fallback_used_when_principal_fails(migrated_pool: asyncpg.Pool, ready: int) -> None:
    clients = {
        "gemini": FakeText(ProviderError("gemini", ErrorKind.QUOTA, "quota")),
        "openai": FakeText("```json\n" + _json() + "\n```"),
    }
    result = await drafting.resolve_draft(migrated_pool, factory(clients), ready, "vinted", False)
    assert result.provider == "openai"


async def test_existing_text_needs_confirmation(migrated_pool: asyncpg.Pool, ready: int) -> None:
    await drafting.resolve_save_listing(migrated_pool, ready, VINTED, "Mon titre", "")
    clients = {"gemini": FakeText(_json())}
    with pytest.raises(drafting.NeedsConfirmationError):
        await drafting.resolve_draft(migrated_pool, factory(clients), ready, "vinted", False)
    assert (await _listing(migrated_pool, ready))["title"] == "Mon titre"
    await drafting.resolve_draft(migrated_pool, factory(clients), ready, "vinted", True)
    assert (await _listing(migrated_pool, ready))["title"] == "Robe lin"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("no_title", "titre de l'article"),
        ("no_category", "une catégorie"),
        ("no_template", "gabarit de description"),
        ("no_order", "fournisseur principal non choisi"),
        ("unknown_platform", "plateforme inconnue"),
    ],
)
async def test_draft_refused_says_what_is_missing(
    migrated_pool: asyncpg.Pool, ready: int, change: str, message: str
) -> None:
    slug = "vinted"
    if change == "no_title":
        await migrated_pool.execute("UPDATE candidates SET title = NULL")
    elif change == "no_category":
        await migrated_pool.execute("UPDATE candidates SET category_id = NULL")
    elif change == "no_template":
        await migrated_pool.execute("UPDATE categories SET description_template = NULL")
    elif change == "no_order":
        await migrated_pool.execute("DELETE FROM ai_provider_order")
    else:
        slug = "inconnue"
    with pytest.raises(drafting.DraftRefusedError, match=message):
        await drafting.resolve_draft(migrated_pool, factory({}), ready, slug, False)


async def test_one_listing_per_platform(migrated_pool: asyncpg.Pool, ready: int) -> None:
    await platforms.resolve_add_platform(migrated_pool, "leboncoin", "Leboncoin", "100", "4000")
    lbc = platforms.Platform("leboncoin", "Leboncoin", 100, 4000)
    await drafting.resolve_save_listing(migrated_pool, ready, VINTED, "Court", "a")
    await drafting.resolve_save_listing(migrated_pool, ready, lbc, "Plus long titre", "b")
    rows = await migrated_pool.fetch(
        "SELECT platform_slug, title FROM candidate_listings ORDER BY platform_slug"
    )
    assert [tuple(r) for r in rows] == [("leboncoin", "Plus long titre"), ("vinted", "Court")]


async def test_manual_edit_respects_limits(migrated_pool: asyncpg.Pool, ready: int) -> None:
    with pytest.raises(drafting.DraftRefusedError, match="titre trop long"):
        await drafting.resolve_save_listing(migrated_pool, ready, VINTED, "t" * 41, "")


@pytest.mark.parametrize(
    ("slug", "label", "t", "d"),
    [
        ("Vinted!", "V", "40", "300"),
        ("v", "", "40", "300"),
        ("v", "V", "5", "300"),
        ("v", "V", "40", "x"),
    ],
)
async def test_platform_input_rules(
    migrated_pool: asyncpg.Pool, slug: str, label: str, t: str, d: str
) -> None:
    with pytest.raises(platforms.PlatformError):
        await platforms.resolve_add_platform(migrated_pool, slug, label, t, d)


async def test_platform_with_texts_cannot_be_removed(
    migrated_pool: asyncpg.Pool, ready: int
) -> None:
    await drafting.resolve_save_listing(migrated_pool, ready, VINTED, "T", "D")
    with pytest.raises(platforms.PlatformError, match="textes"):
        await platforms.resolve_delete_platform(migrated_pool, "vinted")
    with pytest.raises(platforms.PlatformError):
        await platforms.resolve_add_platform(migrated_pool, "vinted", "Vinted", "40", "300")
    assert await platforms.resolve_delete_platform(migrated_pool, "absente") is False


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


async def test_candidate_page_without_platform_points_to_platforms_page(
    client: httpx.AsyncClient, migrated_pool: asyncpg.Pool
) -> None:
    cid = await migrated_pool.fetchval("INSERT INTO candidates (title) VALUES ('R') RETURNING id")
    page = (await client.get(f"/candidates/{cid}")).text
    assert "Aucune plateforme de vente" in page and 'href="/platforms"' in page


async def test_listing_routes_save_switch_and_draft_errors(
    client: httpx.AsyncClient, ready: int
) -> None:
    page = (await client.get(f"/candidates/{ready}")).text
    assert "Rédiger une proposition" in page and "40 caractères au plus" in page
    saved = await client.post(
        f"/candidates/{ready}/listing/vinted", data={"title": "Mon titre", "description": "D"}
    )
    assert "Texte enregistré" in saved.text and "Mon titre" in saved.text
    too_long = await client.post(f"/candidates/{ready}/listing/vinted", data={"title": "t" * 41})
    assert "Titre trop long" in too_long.text
    confirm = await client.post(f"/candidates/{ready}/listing/vinted/draft")
    assert "Remplacer" in confirm.text and "Mon titre" in confirm.text
    # Sans clef dans le coffre : échec lisible, candidate inchangée.
    failed = await client.post(f"/candidates/{ready}/listing/vinted/draft", data={"confirm": "1"})
    assert "Aucun fournisseur" in failed.text and "Mon titre" in failed.text
    assert (await client.post(f"/candidates/{ready}/listing/absente/draft")).status_code == 404


async def test_platforms_page_add_and_error(client: httpx.AsyncClient) -> None:
    added = await client.post(
        "/platforms",
        data={"slug": "vinted", "label": "Vinted", "title_max": "40", "description_max": "300"},
    )
    assert added.status_code == 303
    page = (await client.get("/platforms")).text
    assert "Vinted" in page and 'href="/platforms"' in page
    bad = await client.post(
        "/platforms",
        data={"slug": "X X", "label": "x", "title_max": "40", "description_max": "300"},
    )
    assert "Identifiant" in bad.text
