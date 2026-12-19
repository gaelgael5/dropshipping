from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import asyncpg
import pytest

from atelier.capturers.service import resolve_create_capturer
from atelier.connectors.auth import Principal
from atelier.images.store import ImageStore
from atelier.mcp.server import handle_message
from atelier.mcp.tools import ToolContext
from atelier.pages.reading import PageImage
from atelier.pages.service import IncomingImage, resolve_store_pushed_page
from atelier.reading.engine import apply_config
from atelier.reading.schema import ReadingConfig
from tests.images_helpers import make_image_bytes

URL = "https://fr.shein.com/Robe-p-123.html"
G1, G2 = "https://img.ltwebstatic.com/g1_1200.jpg", "https://img.ltwebstatic.com/g2_1200.jpg"
SUGG = "https://img.ltwebstatic.com/suggestion.jpg"
DATA = {
    "productIntroData": {
        "detail": {"goods_name": "Robe longue lin", "goods_sn": "sw2212", "store": "Boutique X"},
        "price": {"amount": "19.90", "currency": "EUR"},
        "sizes": [
            {"name": "S", "stock": 3, "ship": "FR"},
            {"name": "M", "stock": 0, "ship": "CN"},
        ],
    }
}
HTML = f"""<!doctype html><html><head><title>Robe</title>
<script>window.gbRawData = {json.dumps(DATA)};</script></head><body>
<div class="product-intro"><h1 class="product-intro__head-name">Robe longue lin</h1>
<div class="composition">Composition : 100 % lin</div>
<div class="gallery"><img src="/g1_300.jpg" srcset="{G1.replace("1200", "600")} 600w, {G1} 1200w">
<img src="{G2}"></div></div>
<div class="recommend"><img src="{SUGG}"></div></body></html>"""
IMAGES = [PageImage(0, G1, "p/0.jpg", 10, 10), PageImage(1, G2, "p/1.jpg", 10, 10),
          PageImage(2, SUGG, "p/2.jpg", 10, 10)]  # fmt: skip
RAW = {"json_script": "script", "json_pattern": r"gbRawData = (\{.*\});"}
CONFIG: dict[str, Any] = {
    "landmarks": [{"selector": "h1.product-intro__head-name"}, {"selector": ".gallery img"}],
    "fields": {
        "title": {"selector": "h1.product-intro__head-name"},
        "composition": {"selector": ".composition", "pattern": r"Composition : (.+)"},
        "price": {**RAW, "path": "productIntroData.price.amount"},
        "currency": {**RAW, "path": "productIntroData.price.currency"},
        "shop_name": {**RAW, "path": "productIntroData.detail.store"},
        "site_item_id": {**RAW, "path": "productIntroData.detail.goods_sn"},
        "description": {"selector": ".description"},
    },
    "sizes": {
        "items": {**RAW, "path": "productIntroData.sizes"},
        "label": {"path": "name"},
        "available": {"path": "stock"},
        "available_pattern": r"^[1-9]",
        "ships_from": {"path": "ship"},
    },
    "images": {"selector": ".gallery img"},
}
WHO = Principal("api_key", "agent-test")


def test_engine_reads_fields_sizes_and_article_photos_only() -> None:
    result = apply_config(ReadingConfig.model_validate(CONFIG), HTML, URL, IMAGES)
    assert result.landmarks_ok
    out = result.as_dict()
    assert out["fields"]["title"] == "Robe longue lin"
    assert out["fields"]["composition"] == "100 % lin"
    assert (out["fields"]["price"], out["fields"]["currency"]) == ("19.90", "EUR")
    assert (out["fields"]["shop_name"], out["fields"]["site_item_id"]) == ("Boutique X", "sw2212")
    assert out["fields"]["sizes"] == [
        {"label": "S", "available": True, "ships_from": "FR"},
        {"label": "M", "available": False, "ships_from": "CN"},
    ]
    # Meilleure résolution du srcset reconnue ; la suggestion est exclue.
    assert out["photo_positions"] == [0, 1]
    assert out["missing_fields"] == ["description"]


def test_engine_missing_landmark_reads_nothing() -> None:
    config = {**CONFIG, "landmarks": [{"selector": "h1.product-intro__head-name"},
                                      {"selector": ".n-existe-pas"}]}  # fmt: skip
    result = apply_config(ReadingConfig.model_validate(config), HTML, URL, IMAGES)
    assert not result.landmarks_ok and result.missing_landmarks == [".n-existe-pas"]
    assert result.raw == {} and result.photo_positions == []


def test_engine_landmark_text_pattern() -> None:
    config = {**CONFIG, "landmarks": [{"selector": "h1", "text_pattern": "^Pantalon"}]}
    assert not apply_config(ReadingConfig.model_validate(config), HTML, URL, IMAGES).landmarks_ok


def test_engine_survives_malformed_page_and_bad_values() -> None:
    config = {**CONFIG, "fields": {**CONFIG["fields"], "price": {"selector": "h1"}}}
    broken = "<html><h1 class='product-intro__head-name'>x<div class=gallery><img src=a.jpg>"
    result = apply_config(ReadingConfig.model_validate(config), broken, URL, IMAGES)
    assert result.landmarks_ok
    assert "price" in result.missing_fields and "title" not in result.missing_fields
    assert result.as_dict()["ignored"][0]["field"] == "price"  # « x » n'est pas un prix


@pytest.mark.parametrize(
    ("config", "where"),
    [
        ({"landmarks": []}, "landmarks"),
        ({"landmarks": [{"selector": "h1[["}]}, "sélecteur CSS invalide"),
        ({"landmarks": [{"selector": "h1"}], "fields": {"couleur": {"selector": "h1"}}}, "couleur"),
        (
            {
                "landmarks": [{"selector": "h1"}],
                "fields": {"title": {"selector": "h1", "pattern": "("}},
            },
            "expression régulière invalide",
        ),
        (
            {
                "landmarks": [{"selector": "h1"}],
                "fields": {"title": {"selector": "h1", "json_script": "s"}},
            },
            "SOIT",
        ),
        (
            {"landmarks": [{"selector": "h1"}], "fields": {"title": {"json_pattern": "x"}}},
            "json_script",
        ),
        ({"landmarks": [{"selector": "h1"}], "fields": {"title": {"code": "alert(1)"}}}, "code"),
        ({"landmarks": [{"selector": "h1"}], "images": {}}, "selector ou url_pattern"),
        ({"landmarks": [{"selector": "h1"}], "fields": {"title": {"path": "a b"}}}, "chemin JSON"),
    ],
)
async def test_invalid_config_is_refused_naming_the_error(
    ctx: ToolContext, config: dict[str, Any], where: str
) -> None:
    error, text = await _call(
        ctx, "submit_reading_config", {"host": "fr.shein.com", "config": config}
    )
    assert error and where in text
    assert await ctx.pool.fetchval("SELECT count(*) FROM reading_configs") == 0


@pytest.fixture
def ctx(migrated_pool: asyncpg.Pool, tmp_path: Path) -> ToolContext:
    return ToolContext(
        migrated_pool, ImageStore(tmp_path), "https://atelier.test", asyncio.Event(), "agent-test"
    )


async def _call(ctx: ToolContext, name: str, args: dict[str, Any]) -> tuple[bool, Any]:
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
               "params": {"name": name, "arguments": args}}  # fmt: skip
    reply = await handle_message(ctx, WHO, message)
    assert reply is not None
    result = reply["result"]
    return (
        (True, result["content"][0]["text"])
        if result["isError"]
        else (False, result["structuredContent"])
    )


async def _pushed(ctx: ToolContext) -> int:
    capturer_id, _ = await resolve_create_capturer(ctx.pool, "Lina")
    images = [
        IncomingImage(i, src, make_image_bytes((20 + i, 20)))
        for i, src in enumerate([G1, G2, SUGG])
    ]
    result = await resolve_store_pushed_page(ctx.pool, ctx.store, capturer_id, URL, "Robe", "0.3.0",
                                             HTML.encode(), images)  # fmt: skip
    return result.page_id


async def test_submit_versions_activate_and_history(ctx: ToolContext) -> None:
    _, v1 = await _call(
        ctx, "submit_reading_config", {"host": "FR.Shein.com", "config": CONFIG, "note": "v1"}
    )
    _, v2 = await _call(ctx, "submit_reading_config", {"host": "fr.shein.com", "config": CONFIG})
    assert (v1["version"], v2["version"], v1["active"], v1["created_by"]) == (
        1,
        2,
        False,
        "agent-test",
    )
    error, text = await _call(ctx, "get_reading_config", {"host": "fr.shein.com"})
    assert error and "aucune version active" in text
    await _call(ctx, "activate_reading_config", {"host": "fr.shein.com", "version": 1})
    _, active = await _call(ctx, "activate_reading_config", {"host": "fr.shein.com", "version": 2})
    assert active["active"] is True
    _, listing = await _call(ctx, "list_reading_configs", {"host": "fr.shein.com"})
    assert [(c["version"], c["active"]) for c in listing["configs"]] == [(2, True), (1, False)]
    _, got = await _call(ctx, "get_reading_config", {"host": "fr.shein.com"})
    assert got["version"] == 2 and got["config"]["landmarks"][0]["selector"].startswith("h1")
    error, text = await _call(
        ctx, "activate_reading_config", {"host": "fr.shein.com", "version": 9}
    )
    assert error and "inconnue" in text


async def test_test_tool_reads_page_without_writing(ctx: ToolContext) -> None:
    page_id = await _pushed(ctx)
    counts = await ctx.pool.fetchrow(
        "SELECT (SELECT count(*) FROM candidates) c, (SELECT count(*) FROM reading_configs) r"
    )
    _, given = await _call(ctx, "test_reading_config", {"page_id": page_id, "config": CONFIG})
    assert given["fields"]["title"] == "Robe longue lin" and given["photo_positions"] == [0, 1]
    assert given["source"] == "paramétrage fourni"
    await _call(ctx, "submit_reading_config", {"host": "fr.shein.com", "config": CONFIG})
    await _call(ctx, "activate_reading_config", {"host": "fr.shein.com", "version": 1})
    _, by_host = await _call(
        ctx, "test_reading_config", {"page_id": page_id, "host": "fr.shein.com"}
    )
    # Même moteur, même page : même résultat qu'avec le paramétrage fourni directement.
    assert {k: v for k, v in by_host.items() if k != "source"} == {
        k: v for k, v in given.items() if k != "source"
    }
    after = await ctx.pool.fetchrow(
        "SELECT (SELECT count(*) FROM candidates) c, (SELECT count(*) FROM reading_configs) r"
    )
    assert (after["c"], after["r"]) == (counts["c"], counts["r"] + 1)  # seul l'envoi écrit


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ({"page_id": 999, "config": CONFIG}, "introuvable"),
        ({"page_id": 1, "host": "fr.shein.com"}, "aucune version active"),
        ({"page_id": 1, "host": "pas un hôte"}, "hôte invalide"),
        ({"page_id": 1, "config": {"landmarks": []}}, "landmarks"),
    ],
)
async def test_test_tool_errors(ctx: ToolContext, args: dict[str, Any], expected: str) -> None:
    await _pushed(ctx)
    error, text = await _call(ctx, "test_reading_config", args)
    assert error and expected in text
