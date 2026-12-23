from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import asyncpg
import pytest

from atelier.candidates.validation import resolve_validate_candidate
from atelier.connectors.auth import Principal
from atelier.generation.order import db_set_order
from atelier.images.photos import resolve_add_candidate_photo, resolve_add_reference
from atelier.images.store import ImageStore
from atelier.mcp.server import handle_message
from atelier.mcp.tools import ToolContext
from atelier.mcp.write_tools import ALL_TOOLS
from tests.capturer_helpers import OWNER_CAPTURER_ID
from tests.images_helpers import make_image_bytes

WHO = Principal("api_key", "agent-test")


@pytest.fixture
def ctx(migrated_pool: asyncpg.Pool, tmp_path: Path) -> ToolContext:
    return ToolContext(migrated_pool, ImageStore(tmp_path), "https://atelier.test", asyncio.Event())


async def _call(ctx: ToolContext, name: str, args: dict[str, Any]) -> tuple[bool, Any]:
    message = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": args},
    }
    reply = await handle_message(ctx, WHO, message)
    assert reply is not None and "result" in reply, reply
    result = reply["result"]
    if result["isError"]:
        return True, result["content"][0]["text"]
    return False, result["structuredContent"]


async def test_tools_list_has_write_tools_without_publish_or_delete(ctx: ToolContext) -> None:
    reply = await handle_message(ctx, WHO, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    names = {t["name"] for t in reply["result"]["tools"]}  # type: ignore[index]
    assert {
        "create_candidate_from_url",
        "update_candidate_field",
        "start_photo_generation",
        "get_generation_status",
        "get_photo_upload_url",
        "validate_candidate",
    } <= names
    assert not any("publish" in n for n in names)
    # Suppressions autorisées par Gael le 20 décembre 2026, et SEULEMENT celles-ci
    # (catégorie vide, plateforme inutilisée, correspondance) : toute autre est une
    # nouvelle décision, qui doit casser ce test.
    deleting = {n for n in names if any(w in n for w in ("delete", "remove"))}
    # delete_mannequin_template et delete_mannequin : demande de Gael du 21 décembre
    # (gérer les mannequins en CRUD), chacun gardé (modèle sans photo, photo inutilisée).
    assert deleting == {
        "delete_category",
        "delete_platform",
        "remove_category_platform_mapping",
        "delete_prompt",
        "delete_mannequin_template",
        "delete_mannequin",
    }
    for tool in reply["result"]["tools"]:  # type: ignore[index]
        # Aucun argument ne peut porter un binaire : que des entiers et des chaînes courtes.
        for prop in tool["inputSchema"]["properties"].values():
            # Le paramétrage de lecture est un objet JSON : jamais une image encodée.
            kinds = prop.get("type")
            kinds = kinds if isinstance(kinds, list) else [kinds]
            assert set(kinds) <= {"integer", "string", "object", "array", "boolean", "null"}
            assert "contentEncoding" not in prop


async def test_create_is_idempotent_and_attributed_to_owner(
    ctx: ToolContext, migrated_pool: asyncpg.Pool
) -> None:
    url = "https://temu.com/p/77.html"
    error, first = await _call(ctx, "create_candidate_from_url", {"url": url})
    _, again = await _call(ctx, "create_candidate_from_url", {"url": url + "?utm_source=x"})
    assert not error and first["created"] is True and again["created"] is False
    assert again["candidate_id"] == first["candidate_id"]
    assert await migrated_pool.fetchval("SELECT count(*) FROM candidates") == 1
    assert await migrated_pool.fetchval("SELECT captured_by FROM candidates") == OWNER_CAPTURER_ID


async def test_create_with_bad_url_is_readable_error(ctx: ToolContext) -> None:
    error, text = await _call(ctx, "create_candidate_from_url", {"url": "pas une url"})
    assert error and text


async def test_update_one_field_leaves_others(
    ctx: ToolContext, migrated_pool: asyncpg.Pool
) -> None:
    cid = await migrated_pool.fetchval(
        "INSERT INTO candidates (title, brand) VALUES ('Robe', 'Marque') RETURNING id"
    )
    error, data = await _call(
        ctx,
        "update_candidate_field",
        {"candidate_id": cid, "field": "sale_price", "value": "19,90"},
    )
    assert not error and data["stored"] == "19,90"
    row = await migrated_pool.fetchrow("SELECT title, brand, sale_price FROM candidates")
    assert (row["title"], row["brand"], str(row["sale_price"])) == ("Robe", "Marque", "19.90")
    # Même appel répété : même état, aucun effet de plus.
    await _call(
        ctx,
        "update_candidate_field",
        {"candidate_id": cid, "field": "sale_price", "value": "19,90"},
    )
    assert str(await migrated_pool.fetchval("SELECT sale_price FROM candidates")) == "19.90"


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ({"field": "couleur", "value": "rouge"}, "champ inconnu : « couleur »"),
        ({"field": "sale_price", "value": "abc"}, "« sale_price »"),
        ({"field": "title", "value": "x", "colour": "y"}, "colour"),
    ],
)
async def test_update_refusals_name_the_problem_and_write_nothing(
    ctx: ToolContext, migrated_pool: asyncpg.Pool, args: dict[str, str], expected: str
) -> None:
    cid = await migrated_pool.fetchval(
        "INSERT INTO candidates (title) VALUES ('Robe') RETURNING id"
    )
    error, text = await _call(ctx, "update_candidate_field", {"candidate_id": cid, **args})
    assert error and expected in text
    assert await migrated_pool.fetchval("SELECT title FROM candidates") == "Robe"


async def test_update_link_field(ctx: ToolContext, migrated_pool: asyncpg.Pool) -> None:
    _, _created = await _call(
        ctx, "create_candidate_from_url", {"url": "https://temu.com/p/9.html"}
    )
    link_id = await migrated_pool.fetchval("SELECT id FROM purchase_links")
    error, data = await _call(
        ctx, "update_purchase_link_field", {"link_id": link_id, "field": "currency", "value": "eur"}
    )
    assert not error and data["stored"] == "EUR"
    error, text = await _call(
        ctx, "update_purchase_link_field", {"link_id": 999, "field": "currency", "value": "EUR"}
    )
    assert error and "introuvable" in text


async def test_generation_start_is_idempotent_and_status_readable(
    ctx: ToolContext, migrated_pool: asyncpg.Pool
) -> None:
    cid = await migrated_pool.fetchval(
        "INSERT INTO candidates (title, photo_prompt) VALUES ('Robe', 'le prompt') RETURNING id"
    )
    error, text = await _call(ctx, "start_photo_generation", {"candidate_id": cid})
    assert error and "aucun visuel source" in text
    await resolve_add_candidate_photo(migrated_pool, ctx.store, cid, make_image_bytes())
    ref = await resolve_add_reference(
        migrated_pool, ctx.store, "Mannequin", make_image_bytes((30, 60)), "femme"
    )
    async with migrated_pool.acquire() as conn:
        await db_set_order(conn, "image", "gemini", None)
    # Article non classé : aucun mannequin proposé, on s'arrête avec la raison.
    error, text = await _call(ctx, "start_photo_generation", {"candidate_id": cid})
    assert error and "non classé" in text
    args = {"candidate_id": cid, "reference_id": ref.id}
    _, first = await _call(ctx, "start_photo_generation", args)
    _, again = await _call(ctx, "start_photo_generation", args)
    assert first["already_requested"] is False and again == {**first, "already_requested": True}
    assert ctx.wakeup is not None and ctx.wakeup.is_set()
    _, other = await _call(ctx, "start_photo_generation", {**args, "prompt": "autre"})
    assert other["job_id"] != first["job_id"]
    _, status = await _call(ctx, "get_generation_status", {"job_id": first["job_id"]})
    assert (
        status["status"] == "en_attente" and status["finished"] is False and status["photo"] is None
    )
    error, text = await _call(ctx, "get_generation_status", {"job_id": 999})
    assert error and "introuvable" in text


async def test_upload_url_points_to_http_api(ctx: ToolContext) -> None:
    _, data = await _call(ctx, "get_photo_upload_url", {"candidate_id": 5})
    assert data["upload_url"] == "https://atelier.test/api/candidates/5/photos"


async def test_validation_by_mcp_equals_interface_report(
    ctx: ToolContext, migrated_pool: asyncpg.Pool
) -> None:
    cid = await migrated_pool.fetchval(
        "INSERT INTO candidates (title) VALUES ('Robe') RETURNING id"
    )
    _, data = await _call(ctx, "validate_candidate", {"candidate_id": cid})
    report = await resolve_validate_candidate(migrated_pool, cid)
    assert report is not None
    assert json.loads(json.dumps(data)) == json.loads(json.dumps(report.as_dict(), default=str))


def test_every_tool_says_what_it_expects() -> None:
    for tool in ALL_TOOLS.values():
        assert len(tool.description) > 60, tool.name
        assert tool.schema["additionalProperties"] is False
