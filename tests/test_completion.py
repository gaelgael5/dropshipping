from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import asyncpg
import pytest

from atelier.capturers.service import resolve_create_capturer
from atelier.completion import worker
from atelier.completion.engine import CompletionError, parse_proposal
from atelier.completion.service import wanted_fields
from atelier.connectors.auth import Principal
from atelier.generation.order import db_set_order
from atelier.images.store import ImageStore
from atelier.mcp.server import handle_message
from atelier.mcp.tools import ToolContext
from atelier.pages import analysis
from atelier.pages.service import IncomingImage, resolve_store_pushed_page
from atelier.prompts import service as prompts
from atelier.providers.base import ImageInput, ProviderClient
from atelier.providers.errors import ErrorKind, ProviderError
from atelier.providers.registry import ProviderSettings
from atelier.reading.service import resolve_activate, resolve_submit_config
from tests.images_helpers import make_image_bytes

HOST = "boutique.test"
URL = f"https://{HOST}/pull-p-1.html"
G1, G2 = f"https://cdn.{HOST}/g1.jpg", f"https://cdn.{HOST}/g2.jpg"
HTML = f"""<html><body><h1 class="nom">Knit Sweater</h1><span class="prix">22,68</span>
<div class="desc">Ships from EU Warehouse. Composition : 100% Polyester. Batwing sleeve.</div>
<div class="gallery"><img src="{G1}"><img src="{G2}"></div></body></html>"""
CONFIG: dict[str, Any] = {
    "landmarks": [{"selector": "h1.nom"}],
    "fields": {"title": {"selector": "h1.nom"}, "price": {"selector": ".prix"},
               "source_text": {"selector": ".desc"}},
    "images": {"selector": ".gallery img"},
}  # fmt: skip
ANSWER = {
    "title": "Pull en maille à manches chauve-souris", "description": "Pull court en maille.",
    "brand": "Aloruh", "parcel_size": "S", "ships_from_europe": True,
    "photo_prompt": "Pull vert porté", "category_id": None,
}  # fmt: skip


@dataclass
class FakeText:
    answer: object
    calls: list[tuple[str, int]] = field(default_factory=list)

    async def generate_text(
        self, prompt: str, system: str | None = None, images: list[ImageInput] | None = None
    ) -> str:
        self.calls.append((prompt, len(images or [])))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer if isinstance(self.answer, str) else json.dumps(self.answer)


def factory(clients: dict[str, FakeText]):  # type: ignore[no-untyped-def]
    async def build(settings: ProviderSettings) -> ProviderClient:
        return clients[settings.name]  # type: ignore[return-value]

    return build


@pytest.fixture
def store(tmp_path: Path) -> ImageStore:
    return ImageStore(tmp_path)


async def _setup(pool: asyncpg.Pool, store: ImageStore, with_prompt: bool = True) -> int:
    stored = await resolve_submit_config(pool, HOST, CONFIG, None, "test")
    await resolve_activate(pool, HOST, stored.version)
    async with pool.acquire() as conn:
        await db_set_order(conn, "texte", "gemini", "openai")
    if with_prompt:
        created = await prompts.resolve_create_prompt(pool, "Fiche", "Rédige.", None, "t")
        await prompts.resolve_activate(pool, created.prompt_id, 1)
        await prompts.resolve_set_site_prompt(pool, HOST, created.prompt_id)
    capturer_id, _ = await resolve_create_capturer(pool, "Lina")
    images = [IncomingImage(i, src, make_image_bytes((40 + 10 * i, 30)))
              for i, src in enumerate((G1, G2))]  # fmt: skip
    page = await resolve_store_pushed_page(
        pool, store, capturer_id, URL, "Pull", "0.3.0", HTML.encode(), images
    )
    await analysis.resolve_analyse_next(pool, store)
    return page.page_id


async def _page(pool: asyncpg.Pool, page_id: int) -> asyncpg.Record:
    return await pool.fetchrow("SELECT * FROM pushed_pages WHERE id = $1", page_id)


# ---- Moteur ------------------------------------------------------------------------


def test_parse_keeps_valid_values_drops_unknown_category_and_notes_filled_fields() -> None:
    raw = "```json\n" + json.dumps({**ANSWER, "category_id": 99, "brand": "b" * 300}) + "\n```"
    values, notes = parse_proposal(raw, ["title", "brand", "category_id", "ships_from_europe"],
                                   {1, 2})  # fmt: skip
    assert values == {"title": ANSWER["title"], "ships_from_europe": True}
    assert any("catégorie n° 99" in n for n in notes) and any("brand écarté" in n for n in notes)
    assert any("description" in n for n in notes if "déjà remplis" in n)


@pytest.mark.parametrize("raw", ["pas du json", json.dumps({"prix": 3}), json.dumps([1])])
def test_non_conforming_answer_is_refused(raw: str) -> None:
    with pytest.raises(CompletionError):
        parse_proposal(raw, ["title"], set())


def test_wanted_fields_only_empty_and_untouched_title() -> None:
    fiche = {"title": "Knit", "source_title": "Knit", "description": "x", "brand": None}
    wanted = wanted_fields(fiche, ships_from_europe=False)
    assert "title" in wanted and "description" not in wanted and "brand" in wanted
    assert "ships_from_europe" not in wanted
    retouched = {**fiche, "title": "Mon titre"}
    assert "title" not in wanted_fields(retouched, ships_from_europe=None)


# ---- Flux complet ------------------------------------------------------------------


async def test_reading_keeps_source_then_completion_fills_only_empty_fields(
    migrated_pool: asyncpg.Pool, store: ImageStore
) -> None:
    category = await migrated_pool.fetchval(
        "INSERT INTO categories (label, photo_prompt_template, parcel_size)"
        " VALUES ('Pulls', 'gabarit photo', 'M') RETURNING id"
    )
    page_id = await _setup(migrated_pool, store)
    page = await _page(migrated_pool, page_id)
    assert page["completion_status"] == "en_attente"
    cand = await migrated_pool.fetchrow(
        "SELECT * FROM candidates WHERE id = $1", page["candidate_id"]
    )
    assert cand["source_title"] == "Knit Sweater" and "EU Warehouse" in cand["source_text"]
    assert cand["description"] is None  # le texte source ne devient pas la description
    # Saisie à la main avant la complétion : elle ne sera pas écrasée.
    await migrated_pool.execute(
        "UPDATE candidates SET brand = 'Ma marque' WHERE id = $1", cand["id"]
    )
    gemini = FakeText({**ANSWER, "parcel_size": None, "photo_prompt": None,
                       "category_id": category})  # fmt: skip
    assert (
        await worker.resolve_complete_next(migrated_pool, store, factory({"gemini": gemini}))
        == page_id
    )
    prompt, photo_count = gemini.calls[0]
    assert photo_count == 2 and "Rédige." in prompt and f'"id": {category}' in prompt
    assert "brand" not in prompt.split("Champs à compléter : ")[1].split("\n")[0]
    cand = await migrated_pool.fetchrow("SELECT * FROM candidates WHERE id = $1", cand["id"])
    assert cand["title"] == ANSWER["title"] and cand["description"] == ANSWER["description"]
    assert cand["brand"] == "Ma marque" and cand["category_id"] == category
    # Les champs laissés vides par l'IA reçoivent les défauts de la catégorie.
    assert (cand["photo_prompt"], cand["parcel_size"]) == ("gabarit photo", "M")
    link = await migrated_pool.fetchval(
        "SELECT ships_from_europe FROM purchase_links WHERE candidate_id = $1", cand["id"]
    )
    assert link is True
    page = await _page(migrated_pool, page_id)
    assert page["completion_status"] == "faite" and "title" in page["completion_detail"]
    result = json.loads(page["completion_result"])
    assert result["provider"] == "gemini" and result["prompt_version"] == 1


async def test_relaunch_never_overwrites_what_was_filled(
    migrated_pool: asyncpg.Pool, store: ImageStore
) -> None:
    page_id = await _setup(migrated_pool, store)
    await worker.resolve_complete_next(migrated_pool, store, factory({"gemini": FakeText(ANSWER)}))
    cid = (await _page(migrated_pool, page_id))["candidate_id"]
    await migrated_pool.execute("UPDATE candidates SET title = 'Retouché' WHERE id = $1", cid)
    async with migrated_pool.acquire() as conn:
        assert await worker.db_requeue_completion(conn, page_id)
    other = FakeText({**ANSWER, "title": "Autre", "description": "Autre"})
    await worker.resolve_complete_next(migrated_pool, store, factory({"gemini": other}))
    assert (
        other.calls == []
        or "title" not in other.calls[0][0].split("Champs à compléter : ")[1].split("\n")[0]
    )
    row = await migrated_pool.fetchrow(
        "SELECT title, description FROM candidates WHERE id = $1", cid
    )
    assert tuple(row) == ("Retouché", ANSWER["description"])


async def test_provider_failure_falls_back_then_errors_and_leaves_fiche_intact(
    migrated_pool: asyncpg.Pool, store: ImageStore
) -> None:
    page_id = await _setup(migrated_pool, store)
    down = ProviderError("gemini", ErrorKind.UNAVAILABLE, "panne")
    clients = {"gemini": FakeText(down), "openai": FakeText("pas du json")}
    await worker.resolve_complete_next(migrated_pool, store, factory(clients))
    page = await _page(migrated_pool, page_id)
    assert page["completion_status"] == "erreur"
    assert "gemini" in page["completion_detail"] and "openai" in page["completion_detail"]
    cand = await migrated_pool.fetchrow(
        "SELECT title, description FROM candidates WHERE id = $1", page["candidate_id"]
    )
    assert tuple(cand) == ("Knit Sweater", None)


async def test_site_without_prompt_queues_nothing_and_inactive_prompt_is_an_error(
    migrated_pool: asyncpg.Pool, store: ImageStore
) -> None:
    page_id = await _setup(migrated_pool, store, with_prompt=False)
    assert (await _page(migrated_pool, page_id))["completion_status"] is None
    created = await prompts.resolve_create_prompt(migrated_pool, "Brouillon", "x", None, "t")
    await prompts.resolve_set_site_prompt(migrated_pool, HOST, created.prompt_id)
    async with migrated_pool.acquire() as conn:
        assert await worker.db_requeue_completion(conn, page_id)
    await worker.resolve_complete_next(migrated_pool, store, factory({}))
    page = await _page(migrated_pool, page_id)
    assert (
        page["completion_status"] == "erreur" and "aucun prompt actif" in page["completion_detail"]
    )


async def test_restart_requeues_then_gives_up(
    migrated_pool: asyncpg.Pool, store: ImageStore
) -> None:
    page_id = await _setup(migrated_pool, store)
    w = worker.CompletionWorker(migrated_pool, store, factory({}), asyncio.Event())
    await migrated_pool.execute(
        "UPDATE pushed_pages SET completion_status = 'en_cours', completion_attempt = 1"
    )
    await w.recover()
    assert (await _page(migrated_pool, page_id))["completion_status"] == "en_attente"
    await migrated_pool.execute(
        "UPDATE pushed_pages SET completion_status = 'en_cours', completion_attempt = 3"
    )
    await w.recover()
    assert (await _page(migrated_pool, page_id))["completion_status"] == "erreur"


# ---- Prompts et outils MCP -----------------------------------------------------------


async def test_prompt_versions_and_site_association_refusals(migrated_pool: asyncpg.Pool) -> None:
    created = await prompts.resolve_create_prompt(migrated_pool, "Fiche", "v1", None, "t")
    assert (created.version, created.is_active) == (1, False)
    v2 = await prompts.resolve_add_version(migrated_pool, created.prompt_id, "v2", "mieux", "t")
    await prompts.resolve_activate(migrated_pool, created.prompt_id, 2)
    await prompts.resolve_activate(migrated_pool, created.prompt_id, 1)
    async with migrated_pool.acquire() as conn:
        versions = await prompts.db_list_versions(conn, created.prompt_id)
    assert [(v.version, v.is_active) for v in versions] == [(2, False), (1, True)]
    assert v2.note == "mieux"
    for call, why in (
        (prompts.resolve_create_prompt(migrated_pool, "fiche", "x", None, "t"), "déjà pris"),
        (prompts.resolve_create_prompt(migrated_pool, "", "x", None, "t"), "nom"),
        (prompts.resolve_add_version(migrated_pool, 999, "x", None, "t"), "introuvable"),
        (prompts.resolve_activate(migrated_pool, created.prompt_id, 9), "inconnue"),
        (prompts.resolve_set_site_prompt(migrated_pool, HOST, 999), "introuvable"),
    ):
        with pytest.raises(prompts.PromptError, match=why):
            await call


async def _call(ctx: ToolContext, name: str, args: dict[str, Any]) -> tuple[bool, Any]:
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
               "params": {"name": name, "arguments": args}}  # fmt: skip
    reply = await handle_message(ctx, Principal("api_key", "agent"), message)
    assert reply is not None
    result = reply["result"]
    return (True, result["content"][0]["text"]) if result["isError"] else (
        False, result["structuredContent"])  # fmt: skip


async def test_mcp_prompt_tools_and_dry_run_writes_nothing(
    migrated_pool: asyncpg.Pool, store: ImageStore
) -> None:
    page_id = await _setup(migrated_pool, store, with_prompt=False)
    gemini = FakeText(ANSWER)
    wakeup = asyncio.Event()
    ctx = ToolContext(migrated_pool, store, "https://a.test", None, "agent", None,
                      factory({"gemini": gemini}), wakeup)  # fmt: skip
    _, created = await _call(ctx, "create_prompt", {"name": "Fiche", "instructions": "Rédige."})
    pid = created["prompt_id"]
    _, v2 = await _call(ctx, "add_prompt_version", {"prompt_id": pid, "instructions": "Mieux."})
    assert v2["version"] == 2 and v2["created_by"] == "agent"
    await _call(ctx, "activate_prompt_version", {"prompt_id": pid, "version": 2})
    _, linked = await _call(ctx, "set_site_prompt", {"host": HOST, "prompt_id": pid})
    assert linked == {"host": HOST, "prompt_id": pid}
    _, listed = await _call(ctx, "list_prompts", {})
    assert listed["prompts"][0]["active_version"] == 2 and listed["sites"][0]["host"] == HOST
    _, got = await _call(ctx, "get_prompt", {"prompt_id": pid})
    assert got["instructions"] == "Mieux."
    _, tested = await _call(ctx, "test_completion_prompt", {"page_id": page_id, "prompt_id": pid})
    assert tested["proposed"]["title"] == ANSWER["title"] and tested["written"] == []
    assert "Mieux." in gemini.calls[0][0]
    cid = (await _page(migrated_pool, page_id))["candidate_id"]
    assert (
        await migrated_pool.fetchval("SELECT title FROM candidates WHERE id = $1", cid)
        == "Knit Sweater"
    )
    _, relaunched = await _call(ctx, "relaunch_completion", {"page_id": page_id})
    assert relaunched["requeued"] and wakeup.is_set()
    for name, args, why in (
        ("get_prompt", {"prompt_id": 999}, "introuvable"),
        ("set_site_prompt", {"host": "pas un hôte", "prompt_id": pid}, "hôte invalide"),
        ("set_site_prompt", {"host": HOST}, "prompt_id"),
        ("activate_prompt_version", {"prompt_id": pid}, "version"),
        ("test_completion_prompt", {"page_id": page_id, "instructions": "  "}, "instructions"),
        ("test_completion_prompt", {"page_id": 999, "instructions": "x"}, "introuvable"),
        ("relaunch_completion", {"page_id": 999}, "introuvable"),
        ("create_prompt", {"name": "x", "instructions": ""}, "consignes"),
    ):
        error, text = await _call(ctx, name, args)
        assert error and why in text, (name, text)


async def test_prompts_page_create_version_activate_and_link_site(
    migrated_pool: asyncpg.Pool, tmp_path: Path
) -> None:
    import httpx
    from pydantic import SecretStr

    from atelier.app import create_app
    from atelier.config import Settings
    from tests.conftest import gerant_cookies

    store = ImageStore(tmp_path)
    page_id = await _setup(migrated_pool, store, with_prompt=False)
    settings = Settings(database_url=SecretStr("postgresql://u:p@h/a"), images_root=tmp_path,
                        secrets_key=SecretStr("ab" * 32))  # fmt: skip
    app = create_app(settings, migrated_pool)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
        cookies=await gerant_cookies(migrated_pool),
    ) as c:  # fmt: skip
        assert (
            await c.post("/prompts", data={"name": "Fiche", "instructions": "v1"})
        ).status_code == 303
        bad = await c.post("/prompts", data={"name": "Fiche", "instructions": "x"})
        assert bad.status_code == 400 and "déjà pris" in bad.text
        pid = await migrated_pool.fetchval("SELECT id FROM prompts")
        await c.post(f"/prompts/{pid}/versions", data={"instructions": "v2", "note": "n"})
        await c.post(f"/prompts/{pid}/versions/2/activate")
        await c.post("/prompts/sites", data={"host": HOST, "prompt_id": str(pid)})
        page = (await c.get("/prompts")).text
        assert HOST in page and "Version 2" in page and "active" in page
        assert await migrated_pool.fetchval("SELECT prompt_id FROM site_prompts") == pid
        panel = (await c.get(f"/articles/p/{page_id}")).text
        assert "Complétion IA" in panel and f'action="/pages/{page_id}/completion"' in panel
        relaunched = await c.post(f"/pages/{page_id}/completion")
        assert relaunched.status_code == 303 and relaunched.headers["location"].startswith("/?")
        assert (await _page(migrated_pool, page_id))["completion_status"] == "en_attente"
        assert (await c.post("/pages/999/completion")).status_code == 409
        refused = await c.post(f"/prompts/{pid}/delete")
        assert refused.status_code == 400 and HOST in refused.text
        await c.post(f"/prompts/{pid}/rename", data={"name": "Fiche master"})
        assert await migrated_pool.fetchval("SELECT name FROM prompts") == "Fiche master"
        bad_name = await c.post(f"/prompts/{pid}/rename", data={"name": " "})
        assert bad_name.status_code == 400
        await c.post("/prompts/sites", data={"host": HOST, "prompt_id": ""})
        assert await migrated_pool.fetchval("SELECT count(*) FROM site_prompts") == 0
        assert (await c.post(f"/prompts/{pid}/delete")).status_code == 303
        assert await migrated_pool.fetchval("SELECT count(*) FROM prompts") == 0
        assert (await c.post("/prompts/999/delete")).status_code == 400


async def test_dry_run_on_page_not_yet_analysed_uses_active_reading(
    migrated_pool: asyncpg.Pool, store: ImageStore
) -> None:
    await _setup(migrated_pool, store, with_prompt=False)
    capturer_id = await migrated_pool.fetchval("SELECT id FROM capturers WHERE name = 'Lina'")
    images = [IncomingImage(0, G1, make_image_bytes((50, 40)))]
    fresh = await resolve_store_pushed_page(
        migrated_pool, store, capturer_id, URL + "?v=2", "Pull", "0.3.0",
        HTML.replace("Knit Sweater", "Wool Coat").encode(), images,
    )  # fmt: skip
    gemini = FakeText(ANSWER)
    ctx = ToolContext(migrated_pool, store, "https://a.test", None, "agent", None,
                      factory({"gemini": gemini}))  # fmt: skip
    error, out = await _call(ctx, "test_completion_prompt",
                             {"page_id": fresh.page_id, "instructions": "Rédige."})  # fmt: skip
    assert not error and out["candidate_id"] is None and out["photos_sent"] == 1
    prompt = gemini.calls[0][0]
    assert "Wool Coat" in prompt and "EU Warehouse" in prompt


async def test_rename_and_delete_prompt_refused_while_a_site_uses_it(
    migrated_pool: asyncpg.Pool, store: ImageStore
) -> None:
    ctx = ToolContext(migrated_pool, store, "https://a.test", None, "agent")
    _, created = await _call(ctx, "create_prompt", {"name": "Fiche", "instructions": "x"})
    pid = created["prompt_id"]
    await _call(ctx, "add_prompt_version", {"prompt_id": pid, "instructions": "y"})
    _, other = await _call(ctx, "create_prompt", {"name": "Autre", "instructions": "x"})
    error, text = await _call(ctx, "rename_prompt", {"prompt_id": pid, "name": "autre"})
    assert error and "déjà pris" in text
    _, renamed = await _call(ctx, "rename_prompt", {"prompt_id": pid, "name": "Fiche master"})
    assert renamed["name"] == "Fiche master"
    await _call(ctx, "set_site_prompt", {"host": HOST, "prompt_id": pid})
    error, text = await _call(ctx, "delete_prompt", {"prompt_id": pid})
    assert error and HOST in text and "retirez" in text
    assert await migrated_pool.fetchval("SELECT count(*) FROM prompt_versions") == 3
    await _call(ctx, "set_site_prompt", {"host": HOST, "prompt_id": None})
    _, deleted = await _call(ctx, "delete_prompt", {"prompt_id": pid})
    assert deleted == {"prompt_id": pid, "deleted": True}
    assert await migrated_pool.fetchval("SELECT count(*) FROM prompt_versions") == 1
    for name, args in (("delete_prompt", {"prompt_id": pid}),
                       ("rename_prompt", {"prompt_id": pid, "name": "x"})):  # fmt: skip
        error, text = await _call(ctx, name, args)
        assert error and "introuvable" in text
    assert other["prompt_id"] != pid


async def test_completion_picks_mannequin_by_category_or_stops_and_auto_photo(
    migrated_pool: asyncpg.Pool, store: ImageStore
) -> None:
    from atelier.images import mannequin_choice, mannequin_templates
    from atelier.images.photos import resolve_add_reference

    pulls = await migrated_pool.fetchval(
        "INSERT INTO categories (label) VALUES ('Pulls') RETURNING id"
    )
    robes = await migrated_pool.fetchval(
        "INSERT INTO categories (label) VALUES ('Robes') RETURNING id"
    )
    tid = await mannequin_templates.resolve_create_template(
        migrated_pool, "Chloé", "femme", "Femme"
    )
    ref = await resolve_add_reference(
        migrated_pool, store, "Chloé — n° 1", make_image_bytes(), "femme", tid
    )
    async with migrated_pool.acquire() as conn:
        await mannequin_choice.db_set_template_categories(conn, tid, [pulls])
        await db_set_order(conn, "image", "gemini", None)
    await migrated_pool.execute("UPDATE automation_settings SET auto_photo = true")
    page_id = await _setup(migrated_pool, store)
    answer = {**ANSWER, "category_id": pulls, "category_reason": "c'est un pull"}
    await worker.resolve_complete_next(migrated_pool, store, factory({"gemini": FakeText(answer)}))
    page = await _page(migrated_pool, page_id)
    detail = page["completion_detail"]
    assert "raison de la catégorie : c'est un pull" in detail
    assert "mannequin : Chloé pour Pulls (porté)" in detail and "photo portée lancée" in detail
    job = await migrated_pool.fetchrow("SELECT reference_id, prompt FROM generation_jobs")
    assert (job["reference_id"], job["prompt"]) == (ref.id, "Pull vert porté")
    # Catégorie sans profil : arrêt journalisé, aucune photo demandée.
    await migrated_pool.execute(
        "UPDATE candidates SET category_id = NULL, photo_prompt = NULL, title = NULL"
    )
    async with migrated_pool.acquire() as conn:
        await worker.db_requeue_completion(conn, page_id)
    await worker.resolve_complete_next(
        migrated_pool, store, factory({"gemini": FakeText({**ANSWER, "category_id": robes})})
    )
    assert (
        "arrêt : aucun mannequin pour Robes"
        in (await _page(migrated_pool, page_id))["completion_detail"]
    )
    assert await migrated_pool.fetchval("SELECT count(*) FROM generation_jobs") == 1


async def test_step_by_step_mode_does_not_queue_completion(
    migrated_pool: asyncpg.Pool, store: ImageStore
) -> None:
    await migrated_pool.execute("UPDATE automation_settings SET auto_completion = false")
    page_id = await _setup(migrated_pool, store)
    page = await _page(migrated_pool, page_id)
    assert page["candidate_id"] is not None and page["completion_status"] is None
