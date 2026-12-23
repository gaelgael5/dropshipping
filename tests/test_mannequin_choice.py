"""Choix du mannequin par la catégorie de l'article (profil associé, en remontant)."""

from __future__ import annotations

from pathlib import Path

import asyncpg
import pytest

from atelier.candidates.categories import resolve_create_category
from atelier.generation.service import db_generation_form
from atelier.images import mannequin_choice as choice
from atelier.images import mannequin_templates as tpl
from atelier.images.mannequins import MannequinError
from atelier.images.photos import resolve_add_reference
from atelier.images.store import ImageStore
from tests.images_helpers import make_image_bytes


async def _profile(
    pool: asyncpg.Pool, store: ImageStore, name: str, gender: str
) -> tuple[int, int]:
    tid = await tpl.resolve_create_template(pool, name, gender, f"{name} description")
    ref = await resolve_add_reference(
        pool, store, f"{name} — n° 1", make_image_bytes(), gender, tid
    )
    return tid, ref.id


async def test_pick_climbs_to_nearest_profile_and_mode_follows_profile(
    migrated_pool: asyncpg.Pool, tmp_path: Path
) -> None:
    store = ImageStore(tmp_path)
    femme = await resolve_create_category(migrated_pool, "Femme", None)
    hauts = await resolve_create_category(migrated_pool, "Hauts", femme)
    tshirts = await resolve_create_category(migrated_pool, "T-shirts", hauts)
    pulls = await resolve_create_category(migrated_pool, "Pulls", hauts)
    robes = await resolve_create_category(migrated_pool, "Robes", femme)
    chloe, chloe_ref = await _profile(migrated_pool, store, "Chloé", "femme")
    parquet, parquet_ref = await _profile(migrated_pool, store, "Parquet", "neutre")
    cid = await migrated_pool.fetchval("INSERT INTO candidates (title) VALUES ('x') RETURNING id")
    async with migrated_pool.acquire() as conn:
        await choice.db_set_template_categories(conn, chloe, [hauts])
        await choice.db_set_template_categories(conn, parquet, [tshirts])
        unclassified = await choice.db_pick_for_candidate(conn, cid)
        picks = {}
        for cat in (pulls, tshirts, robes):
            await conn.execute("UPDATE candidates SET category_id = $2 WHERE id = $1", cid, cat)
            picks[cat] = await choice.db_pick_for_candidate(conn, cid)
        form = await db_generation_form(conn, cid)  # catégorie Robes : aucun profil
    assert unclassified.reference is None and "non classé" in unclassified.reason
    # Pulls → remonte à Hauts → Chloé, porté ; T-shirts → profil plus précis, posé.
    assert picks[pulls].reference.id == chloe_ref and picks[pulls].mode == "porté"
    assert picks[tshirts].reference.id == parquet_ref and picks[tshirts].mode == "posé"
    assert picks[robes].reference is None
    assert picks[robes].reason == "aucun mannequin pour Femme > Robes"
    # Aucun repli sur un défaut du genre : rien n'est présélectionné, la raison est rendue.
    assert form.reference_id is None and form.reference_note == picks[robes].reason


async def test_one_profile_per_category_and_profile_photo_rule(
    migrated_pool: asyncpg.Pool, tmp_path: Path
) -> None:
    store = ImageStore(tmp_path)
    robes = await resolve_create_category(migrated_pool, "Robes", None)
    chloe, first = await _profile(migrated_pool, store, "Chloé", "femme")
    lea, _ = await _profile(migrated_pool, store, "Léa", "femme")
    empty = await tpl.resolve_create_template(migrated_pool, "Vide", "femme", "sans photo")
    second = await resolve_add_reference(
        migrated_pool, store, "Chloé — n° 2", make_image_bytes(), "femme", chloe
    )
    async with migrated_pool.acquire() as conn:
        await choice.db_set_template_categories(conn, chloe, [robes])
        with pytest.raises(MannequinError, match="Robes \\(Chloé\\)"):
            await choice.db_set_template_categories(conn, lea, [robes])
        with pytest.raises(MannequinError, match="inconnue"):
            await choice.db_set_template_categories(conn, lea, [99999])
        with pytest.raises(MannequinError, match="introuvable"):
            await choice.db_set_template_categories(conn, 99999, [])
        # Sans défaut : la plus ancienne photo du profil ; avec défaut : celle-là.
        assert (await choice.db_profile_photo(conn, chloe)).id == first
        await conn.execute("UPDATE reference_photos SET is_default = (id = $1)", second.id)
        assert (await choice.db_profile_photo(conn, chloe)).id == second.id
        assert await choice.db_profile_photo(conn, empty) is None
        await choice.db_set_template_categories(conn, chloe, [])
        await choice.db_set_template_categories(conn, empty, [robes])
        cid = await conn.fetchval(
            "INSERT INTO candidates (title, category_id) VALUES ('x', $1) RETURNING id", robes
        )
        pick = await choice.db_pick_for_candidate(conn, cid)
        assert await choice.db_template_categories(conn) == {empty: [robes]}
    assert pick.reference is None and "Vide" in pick.reason and "aucune photo" in pick.reason


async def test_pages_set_profile_categories_and_automation(
    migrated_pool: asyncpg.Pool, tmp_path: Path
) -> None:
    import httpx
    from pydantic import SecretStr

    from atelier.app import create_app
    from atelier.automation import db_get_automation
    from atelier.config import Settings
    from tests.conftest import gerant_cookies

    settings = Settings(database_url=SecretStr("postgresql://u:p@h/a"), images_root=tmp_path,
                        secrets_key=SecretStr("ab" * 32))  # fmt: skip
    app = create_app(settings, migrated_pool)
    robes = await resolve_create_category(migrated_pool, "Robes", None)
    chloe = await tpl.resolve_create_template(migrated_pool, "Chloé", "femme", "Femme 35 ans")
    lea = await tpl.resolve_create_template(migrated_pool, "Léa", "femme", "Femme 25 ans")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
        cookies=await gerant_cookies(migrated_pool),
    ) as c:  # fmt: skip
        url = f"/references/templates/{chloe}/categories"
        assert (await c.post(url, data={"category_id": str(robes)})).status_code == 303
        page = (await c.get("/references")).text
        assert f'action="{url}"' in page and '<span class="muted">(Chloé)</span>' in page
        taken = await c.post(f"/references/templates/{lea}/categories",
                             data={"category_id": str(robes)})  # fmt: skip
        assert taken.status_code == 422 and "déjà associée" in taken.text
        assert (await c.post(url, data={})).status_code == 303  # tout décocher
        assert "(Chloé)" not in (await c.get("/references")).text
        # Automatisation : cases absentes = pas à pas.
        assert 'name="auto_photo"' in (await c.get("/prompts")).text
        await c.post("/prompts/automation", data={"auto_photo": "on"})
    async with migrated_pool.acquire() as conn:
        auto = await db_get_automation(conn)
    assert (auto.auto_completion, auto.auto_photo) == (False, True)
