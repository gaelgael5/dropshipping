from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import asyncpg
import pytest

from atelier.connectors.auth import Principal
from atelier.images.store import ImageStore
from atelier.mcp.server import handle_message
from atelier.mcp.tools import ToolContext

WHO = Principal("api_key", "agent-test")


@pytest.fixture
def ctx(migrated_pool: asyncpg.Pool, tmp_path: Path) -> ToolContext:
    return ToolContext(
        migrated_pool, ImageStore(tmp_path), "https://a.test", asyncio.Event(), "agent-test"
    )


async def _call(ctx: ToolContext, name: str, args: dict[str, Any]) -> tuple[bool, Any]:
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
               "params": {"name": name, "arguments": args}}  # fmt: skip
    reply = await handle_message(ctx, WHO, message)
    assert reply is not None
    result = reply["result"]
    if result["isError"]:
        return True, result["content"][0]["text"]
    return False, result["structuredContent"]


async def _ok(ctx: ToolContext, name: str, args: dict[str, Any]) -> Any:
    error, out = await _call(ctx, name, args)
    assert not error, out
    return out


async def _refused(ctx: ToolContext, name: str, args: dict[str, Any], why: str) -> None:
    error, text = await _call(ctx, name, args)
    assert error and why in text, text


# ---- Catégories ----------------------------------------------------------------


async def test_category_tree_create_update_inherit_and_move(ctx: ToolContext) -> None:
    root = (await _ok(ctx, "create_category", {"label": "Vêtements", "parcel_size": "M"}))[
        "category_id"
    ]
    child = (await _ok(ctx, "create_category", {"label": "Robes", "parent_id": root}))[
        "category_id"
    ]
    listed = {c["id"]: c for c in (await _ok(ctx, "list_categories", {}))["categories"]}
    assert listed[child]["depth"] == 1 and listed[child]["own_defaults"]["parcel_size"] is None
    assert listed[child]["effective_defaults"]["parcel_size"] == "M"  # hérité du parent
    stored = await _ok(
        ctx, "update_category_field", {"category_id": child, "field": "parcel_size", "value": "S"}
    )
    assert stored["stored"] == "S"
    await _ok(ctx, "move_category", {"category_id": child, "parent_id": None})
    listed = {c["id"]: c for c in (await _ok(ctx, "list_categories", {}))["categories"]}
    assert listed[child]["parent_id"] is None and listed[child]["depth"] == 0


async def test_category_refusals_name_the_problem_and_write_nothing(ctx: ToolContext) -> None:
    root = (await _ok(ctx, "create_category", {"label": "A"}))["category_id"]
    child = (await _ok(ctx, "create_category", {"label": "B", "parent_id": root}))["category_id"]
    await _refused(ctx, "create_category", {"label": ""}, "Libellé")
    await _refused(ctx, "create_category", {"label": "X", "parent_id": 999}, "introuvable")
    await _refused(
        ctx,
        "update_category_field",
        {"category_id": root, "field": "couleur", "value": "x"},
        "champ inconnu",
    )
    await _refused(
        ctx,
        "update_category_field",
        {"category_id": 999, "field": "label", "value": "x"},
        "introuvable",
    )
    await _refused(ctx, "move_category", {"category_id": root, "parent_id": child}, "boucle")
    await _refused(ctx, "move_category", {"category_id": root}, "parent_id")
    await _refused(ctx, "delete_category", {"category_id": root}, "sous-catégorie")
    await _refused(ctx, "delete_category", {"category_id": 999}, "introuvable")
    count = await ctx.pool.fetchval("SELECT count(*) FROM categories")
    assert count == 2


async def test_category_with_candidate_is_not_deleted_empty_one_is(ctx: ToolContext) -> None:
    used = (await _ok(ctx, "create_category", {"label": "Utilisée"}))["category_id"]
    empty = (await _ok(ctx, "create_category", {"label": "Vide"}))["category_id"]
    await ctx.pool.execute("INSERT INTO candidates (title, category_id) VALUES ('x', $1)", used)
    await _refused(ctx, "delete_category", {"category_id": used}, "1 candidate")
    assert (await _ok(ctx, "delete_category", {"category_id": empty}))["deleted"] is True
    assert await ctx.pool.fetchval("SELECT count(*) FROM categories") == 1


async def test_platform_mapping_set_replace_and_remove(ctx: ToolContext) -> None:
    cid = (await _ok(ctx, "create_category", {"label": "Robes"}))["category_id"]
    args = {"category_id": cid, "platform": "Vinted", "platform_category_id": "1234"}
    await _ok(ctx, "set_category_platform_mapping", args)
    await _ok(ctx, "set_category_platform_mapping", {**args, "platform_category_id": "99"})
    listed = (await _ok(ctx, "list_categories", {}))["categories"][0]
    assert listed["platform_mappings"] == [
        {"category_id": cid, "platform": "vinted", "platform_category_id": "99"}
    ]
    await _refused(
        ctx, "set_category_platform_mapping", {**args, "platform": "pas valide"}, "minuscules"
    )
    removed = await _ok(
        ctx, "remove_category_platform_mapping", {"category_id": cid, "platform": "vinted"}
    )
    assert removed["removed"] is True
    await _refused(
        ctx,
        "remove_category_platform_mapping",
        {"category_id": cid, "platform": "vinted"},
        "aucune correspondance",
    )


# ---- Règles de validation -----------------------------------------------------


async def test_rules_list_create_update_and_toggle(ctx: ToolContext) -> None:
    listed = await _ok(ctx, "list_validation_rules", {})
    assert "min_photos" in listed["kinds"] and len(listed["rules"]) == 6
    rule = await _ok(
        ctx,
        "create_validation_rule",
        {
            "code": "trois_photos",
            "kind": "min_photos",
            "params": {"min": 3},
            "message": "Trois photos au moins.",
        },
    )
    assert rule["params"] == {"min": 3} and rule["enabled"] is True and rule["position"] == 70
    updated = await _ok(
        ctx,
        "update_validation_rule",
        {"rule_id": rule["id"], "field": "params", "value": {"min": 2}},
    )
    assert updated["params"] == {"min": 2}
    moved = await _ok(
        ctx, "update_validation_rule", {"rule_id": rule["id"], "field": "position", "value": 5}
    )
    assert moved["position"] == 5
    off = await _ok(ctx, "set_validation_rule_enabled", {"rule_id": rule["id"], "enabled": False})
    assert off == {"rule_id": rule["id"], "enabled": False}


@pytest.mark.parametrize(
    ("args", "why"),
    [
        ({"code": "x", "kind": "inconnu", "message": "m"}, "type inconnu"),
        (
            {"code": "x", "kind": "field_required", "params": {"field": "couleur"}, "message": "m"},
            "« field »",
        ),
        ({"code": "x", "kind": "min_photos", "params": {"min": -1}, "message": "m"}, "« min »"),
        (
            {"code": "x", "kind": "min_photos", "params": {"max": 2}, "message": "m"},
            "paramètre(s) inconnu(s)",
        ),
        ({"code": "Pas Bon", "kind": "min_photos", "message": "m"}, "« code »"),
        ({"code": "x", "kind": "min_photos", "message": "  "}, "« message »"),
        ({"code": "titre_requis", "kind": "min_photos", "message": "m"}, "déjà pris"),
    ],
)
async def test_badly_configured_rule_is_refused(
    ctx: ToolContext, args: dict[str, Any], why: str
) -> None:
    await _refused(ctx, "create_validation_rule", args, why)
    assert await ctx.pool.fetchval("SELECT count(*) FROM validation_rules") == 6


async def test_rule_update_refusals(ctx: ToolContext) -> None:
    rule_id = await ctx.pool.fetchval("SELECT id FROM validation_rules WHERE code = 'titre_requis'")
    await _refused(
        ctx,
        "update_validation_rule",
        {"rule_id": rule_id, "field": "params", "value": {"field": "x"}},
        "« field »",
    )
    await _refused(
        ctx,
        "update_validation_rule",
        {"rule_id": rule_id, "field": "kind", "value": "x"},
        "champ inconnu",
    )
    await _refused(
        ctx,
        "update_validation_rule",
        {"rule_id": 999, "field": "message", "value": "x"},
        "introuvable",
    )
    await _refused(
        ctx, "update_validation_rule", {"rule_id": rule_id, "field": "message"}, "« value »"
    )
    await _refused(
        ctx, "set_validation_rule_enabled", {"rule_id": rule_id, "enabled": "oui"}, "true ou false"
    )
    await _refused(
        ctx, "set_validation_rule_enabled", {"rule_id": 999, "enabled": True}, "introuvable"
    )


# ---- Plateformes -----------------------------------------------------------------


async def test_platform_create_update_and_delete(ctx: ToolContext) -> None:
    created = await _ok(
        ctx,
        "create_platform",
        {
            "slug": "Vinted",
            "label": "Vinted",
            "title_max": 100,
            "description_max": 2000,
        },
    )
    assert created == {"slug": "vinted", "label": "Vinted", "title_max": 100,
                       "description_max": 2000}  # fmt: skip
    updated = await _ok(
        ctx, "update_platform_field", {"slug": "vinted", "field": "title_max", "value": 80}
    )
    assert updated["title_max"] == 80
    assert (await _ok(ctx, "list_platforms", {}))["platforms"] == [updated]
    assert (await _ok(ctx, "delete_platform", {"slug": "vinted"}))["deleted"] is True


async def test_platform_refusals(ctx: ToolContext) -> None:
    base = {"slug": "vinted", "label": "Vinted", "title_max": 100, "description_max": 2000}
    await _ok(ctx, "create_platform", base)
    await _refused(ctx, "create_platform", base, "déjà pris")
    await _refused(ctx, "create_platform", {**base, "slug": "x", "title_max": 5}, "titre")
    await _refused(
        ctx,
        "update_platform_field",
        {"slug": "vinted", "field": "description_max", "value": 10},
        "description",
    )
    await _refused(
        ctx,
        "update_platform_field",
        {"slug": "vinted", "field": "slug", "value": "x"},
        "champ inconnu",
    )
    await _refused(
        ctx,
        "update_platform_field",
        {"slug": "absente", "field": "label", "value": "x"},
        "introuvable",
    )
    cid = await ctx.pool.fetchval("INSERT INTO candidates (title) VALUES ('x') RETURNING id")
    await ctx.pool.execute(
        "INSERT INTO candidate_listings (candidate_id, platform_slug, title)"
        " VALUES ($1, 'vinted', 't')",
        cid,
    )
    await _refused(ctx, "delete_platform", {"slug": "vinted"}, "textes d'annonce")
    await _refused(ctx, "delete_platform", {"slug": "absente"}, "introuvable")


async def test_destructive_tools_are_annotated(ctx: ToolContext) -> None:
    reply = await handle_message(ctx, WHO, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert reply is not None
    destructive = {t["name"] for t in reply["result"]["tools"]
                   if t["annotations"].get("destructiveHint")}  # fmt: skip
    assert destructive - {"delete_prompt", "delete_mannequin_template", "delete_mannequin"} == {
        "delete_category",
        "remove_category_platform_mapping",
        "delete_platform",
    }
