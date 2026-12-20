from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import asyncpg
import httpx
import pytest
from pydantic import SecretStr

from atelier.api import capture as capture_api
from atelier.app import create_app
from atelier.candidates import capture as capture_service
from atelier.candidates.capture_payload import CAPTURE_FIELDS
from atelier.capturers.service import resolve_create_capturer, resolve_seed_owner_token
from atelier.config import Settings
from tests.conftest import gerant_cookies
from tests.images_helpers import make_image_bytes

TOKEN = "jeton-de-capture-enrichie-4Rt"
URL = "https://shein.com/robe-p-123.html"


@pytest.fixture
async def client(tmp_path: Path, migrated_pool: asyncpg.Pool) -> AsyncIterator[httpx.AsyncClient]:
    settings = Settings(
        database_url=SecretStr("postgresql://u:p@h/atelier"),
        images_root=tmp_path,
        secrets_key=SecretStr("ab" * 32),
    )
    await resolve_seed_owner_token(migrated_pool, TOKEN)
    app = create_app(settings, migrated_pool)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        cookies=await gerant_cookies(migrated_pool), transport=transport, base_url="http://test"
    ) as c:
        yield c


def _files_on_volume(root: Path) -> list[Path]:
    return [p for p in root.rglob("*") if p.is_file() and not p.name.startswith(".probe")]


async def _send(
    client: httpx.AsyncClient,
    meta: dict[str, Any],
    photos: list[tuple[str, bytes]],
    token: str = TOKEN,
) -> httpx.Response:
    files = [("photos", (name, data, "image/png")) for name, data in photos]
    return await client.post(
        "/api/capture",
        data={"capture": json.dumps(meta)},
        files=files,
        headers={"X-Capture-Token": token},
    )


async def test_enriched_capture_saves_fields_photos_and_provenance(
    client: httpx.AsyncClient, migrated_pool: asyncpg.Pool
) -> None:
    meta = {
        "url": URL, "title": "Robe longue", "composition": "coton", "price": "9.90",
        "currency": "EUR", "shop_name": "Boutique X", "site_item_id": "sw9",
        "sizes": [{"label": "S", "available": True, "ships_from": "FR"},
                  {"label": "M", "available": False}],
        "missing_fields": ["description"], "extension_version": "0.3.0",
        "adapter_name": "shein", "adapter_version": "2", "raw": {"h1": "Robe longue"},
    }  # fmt: skip
    reply = await _send(client, meta, [("a.png", make_image_bytes())])
    assert reply.status_code == 201, reply.text
    body = reply.json()
    assert body["created"] is True and body["title"] == "Robe longue"
    assert "composition" in body["saved_fields"] and "price" in body["saved_fields"]
    assert body["photos"]["accepted"][0]["index"] == 0 and body["photos"]["processed"] is True
    cid = body["candidate_id"]
    cand = await migrated_pool.fetchrow(
        "SELECT title, composition, sale_price, brand FROM candidates WHERE id = $1", cid
    )
    # Le prix lu est un prix d'ACHAT, la boutique un fait du fournisseur : ni le prix
    # de vente ni la marque de vente ne sont remplis.
    assert (cand["title"], cand["composition"]) == ("Robe longue", "coton")
    assert cand["sale_price"] is None and cand["brand"] is None
    link = await migrated_pool.fetchrow(
        "SELECT purchase_price, currency, available_sizes, size_offers, shop_name,"
        " site_item_id, ships_from_europe FROM purchase_links WHERE candidate_id = $1",
        cid,
    )
    assert str(link["purchase_price"]) == "9.90" and link["currency"] == "EUR"
    assert link["available_sizes"] == ["S"] and link["ships_from_europe"] is None
    assert json.loads(link["size_offers"])[0] == {
        "label": "S",
        "available": True,
        "ships_from": "FR",
    }
    assert (link["shop_name"], link["site_item_id"]) == ("Boutique X", "sw9")
    record = await migrated_pool.fetchrow("SELECT * FROM captures WHERE candidate_id = $1", cid)
    assert record["extension_version"] == "0.3.0" and record["adapter_version"] == "2"
    assert json.loads(record["raw"]) == {"h1": "Robe longue"}
    assert record["missing_fields"] == ["description"]


async def test_photos_keep_send_order_and_duplicates_count_once(
    client: httpx.AsyncClient, migrated_pool: asyncpg.Pool
) -> None:
    # Largeurs choisies pour qu'aucun tri (nom, taille) ne retombe sur l'ordre d'envoi.
    wide, narrow, mid = (make_image_bytes((90, 10)), make_image_bytes((30, 10)),
                         make_image_bytes((60, 10)))  # fmt: skip
    photos = [("z.png", wide), ("a.png", narrow), ("copie.png", wide), ("m.png", mid)]
    reply = await _send(client, {"url": URL}, photos)
    body = reply.json()
    assert [p["index"] for p in body["photos"]["accepted"]] == [0, 1, 3]
    assert body["photos"]["duplicates"] == [{"index": 2, "same_as": 0}]
    widths = await migrated_pool.fetch(
        "SELECT width FROM candidate_photos WHERE candidate_id = $1 ORDER BY id",
        body["candidate_id"],
    )
    assert [w["width"] for w in widths] == [90, 30, 60]


async def test_bad_photo_is_refused_alone_with_its_reason(
    client: httpx.AsyncClient, migrated_pool: asyncpg.Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("atelier.candidates.capture_photos.MAX_UPLOAD_BYTES", 2000)
    heavy = make_image_bytes((400, 400), fmt="BMP")
    photos = [
        ("texte.png", b"pas une image"),
        ("ok.png", make_image_bytes()),
        ("lourde.bmp", heavy),
    ]
    reply = await _send(client, {"url": URL}, photos)
    assert reply.status_code == 201
    body = reply.json()
    assert [p["index"] for p in body["photos"]["accepted"]] == [1]
    rejected = {r["filename"]: r["reason"] for r in body["photos"]["rejected"]}
    assert "pas une image" in rejected["texte.png"] and "lourde" in rejected["lourde.bmp"]
    stored = await migrated_pool.fetchval(
        "SELECT rejected_photos FROM captures WHERE candidate_id = $1", body["candidate_id"]
    )
    assert len(json.loads(stored)) == 2


async def test_photos_beyond_limit_are_refused_one_by_one(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("atelier.candidates.capture_photos.MAX_PHOTOS", 2)
    photos = [(f"{i}.png", make_image_bytes((10 + i, 10))) for i in range(3)]
    body = (await _send(client, {"url": URL}, photos)).json()
    assert len(body["photos"]["accepted"]) == 2
    assert body["photos"]["rejected"][0]["index"] == 2


async def test_known_url_changes_nothing_and_names_first_capturer(
    client: httpx.AsyncClient, migrated_pool: asyncpg.Pool, tmp_path: Path
) -> None:
    await _send(client, {"url": URL, "title": "Premier"}, [("a.png", make_image_bytes())])
    _, lina = await resolve_create_capturer(migrated_pool, "Lina")
    files_before = _files_on_volume(tmp_path)
    reply = await _send(
        client, {"url": URL + "?utm_source=x", "title": "Second"},
        [("b.png", make_image_bytes((20, 20), color="blue"))], token=lina,
    )  # fmt: skip
    assert reply.status_code == 200
    body = reply.json()
    assert body["created"] is False and body["first_captured_by"] == "Gael"
    assert "Gael" in body["message"] and body["photos"] == {
        "processed": False, "accepted": [], "rejected": [], "duplicates": []
    }  # fmt: skip
    assert await migrated_pool.fetchval("SELECT title FROM candidates") == "Premier"
    assert await migrated_pool.fetchval("SELECT count(*) FROM candidate_photos") == 1
    assert await migrated_pool.fetchval("SELECT count(*) FROM captures") == 1
    assert _files_on_volume(tmp_path) == files_before


async def test_failure_mid_capture_leaves_nothing_and_replay_succeeds(
    client: httpx.AsyncClient,
    migrated_pool: asyncpg.Pool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = capture_service.db_insert_candidate_photo
    calls = 0

    async def fail_on_second(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise ConnectionError("coupure simulée")
        return await real(*args, **kwargs)

    monkeypatch.setattr(capture_service, "db_insert_candidate_photo", fail_on_second)
    photos = [("a.png", make_image_bytes()), ("b.png", make_image_bytes((20, 20)))]
    with pytest.raises(ConnectionError):
        await _send(client, {"url": URL}, photos)
    assert await migrated_pool.fetchval("SELECT count(*) FROM candidates") == 0
    assert _files_on_volume(tmp_path) == []
    monkeypatch.setattr(capture_service, "db_insert_candidate_photo", real)
    replay = await _send(client, {"url": URL}, photos)
    assert replay.status_code == 201 and len(replay.json()["photos"]["accepted"]) == 2


async def test_exact_resend_creates_no_duplicate(
    client: httpx.AsyncClient, migrated_pool: asyncpg.Pool
) -> None:
    photos = [("a.png", make_image_bytes())]
    first = await _send(client, {"url": URL, "title": "Robe"}, photos)
    again = await _send(client, {"url": URL, "title": "Robe"}, photos)
    assert (first.status_code, again.status_code) == (201, 200)
    assert again.json()["candidate_id"] == first.json()["candidate_id"]
    assert await migrated_pool.fetchval("SELECT count(*) FROM candidate_photos") == 1


async def test_capture_is_attributed_to_presented_token(
    client: httpx.AsyncClient, migrated_pool: asyncpg.Pool
) -> None:
    lina_id, lina = await resolve_create_capturer(migrated_pool, "Lina")
    reply = await client.post("/api/capture", json={"url": URL}, headers={"X-Capture-Token": lina})
    body = reply.json()
    record = await migrated_pool.fetchrow(
        "SELECT c.captured_by, k.capturer_id FROM candidates c"
        " JOIN captures k ON k.candidate_id = c.id WHERE c.id = $1",
        body["candidate_id"],
    )
    assert record["captured_by"] == record["capturer_id"] == lina_id


async def test_url_only_json_keeps_phone_contract(client: httpx.AsyncClient) -> None:
    reply = await client.post("/api/capture", json={"url": URL}, headers={"X-Capture-Token": TOKEN})
    assert reply.status_code == 201
    body = reply.json()
    assert (body["title"], body["created"], body["message"]) == (None, True, "Candidate créée")
    assert body["saved_fields"] == [] and body["ignored_fields"] == []


async def test_malformed_field_in_json_is_reported_and_capture_succeeds(
    client: httpx.AsyncClient,
) -> None:
    reply = await client.post(
        "/api/capture",
        json={"url": URL, "price": "gratuit", "title": "Robe"},
        headers={"X-Capture-Token": TOKEN},
    )
    assert reply.status_code == 201
    assert [i["field"] for i in reply.json()["ignored_fields"]] == ["price"]


@pytest.mark.parametrize("chunked", [False, True])
async def test_oversized_body_is_refused_with_the_limit(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, chunked: bool
) -> None:
    monkeypatch.setattr(capture_api, "MAX_BODY_BYTES", 1000)
    payload = json.dumps({"url": URL, "description": "x" * 2000}).encode()

    async def pieces() -> AsyncIterator[bytes]:
        for start in range(0, len(payload), 500):
            yield payload[start : start + 500]

    reply = await client.post(
        "/api/capture",
        content=pieces() if chunked else payload,
        headers={"X-Capture-Token": TOKEN, "Content-Type": "application/json"},
    )
    assert reply.status_code == 413
    assert "1000 octets" in reply.json()["error"]


@pytest.mark.parametrize(
    "data", [{"capture": "pas du json"}, {"autre": "{}"}, {"capture": '{"title": "sans url"}'}]
)
async def test_multipart_without_usable_capture_part_is_422(
    client: httpx.AsyncClient, data: dict[str, str]
) -> None:
    reply = await client.post(
        "/api/capture",
        data=data,
        files=[("photos", ("a.png", make_image_bytes(), "image/png"))],
        headers={"X-Capture-Token": TOKEN},
    )
    assert reply.status_code == 422 and "capture" in reply.json()["error"]


async def test_invalid_token_is_refused_before_reading_photos(client: httpx.AsyncClient) -> None:
    reply = await _send(client, {"url": URL}, [("a.png", make_image_bytes())], token="faux")
    assert reply.status_code == 401


async def test_response_matches_published_contract(client: httpx.AsyncClient) -> None:
    # Le contrat publié (contracts/) fait foi pour l'extension : une clé ajoutée ou
    # retirée côté code sans mise à jour du contrat doit casser ici.
    spec = json.loads((Path(__file__).parents[1] / "contracts/capture.openapi.json").read_text())
    outcome = spec["components"]["schemas"]["CaptureOutcome"]
    created = (await _send(client, {"url": URL}, [("a.png", make_image_bytes())])).json()
    assert set(created) == set(outcome["properties"]) == set(outcome["required"])
    photos = outcome["properties"]["photos"]
    assert set(created["photos"]) == set(photos["required"])
    details = spec["components"]["schemas"]["CaptureDetails"]["properties"]
    assert set(details) == set(CAPTURE_FIELDS) | {"url", "raw"}


async def test_preflight_allows_extension_origin_with_token_header(
    client: httpx.AsyncClient,
) -> None:
    reply = await client.options(
        "/api/capture",
        headers={
            "Origin": "chrome-extension://abcdef",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "x-capture-token",
        },
    )
    assert reply.status_code == 204
    assert reply.headers["access-control-allow-origin"] == "*"
    assert "X-Capture-Token" in reply.headers["access-control-allow-headers"]
    assert "access-control-allow-credentials" not in reply.headers


@pytest.mark.parametrize("token", [TOKEN, "faux"])
async def test_every_capture_response_is_readable_cross_origin(
    client: httpx.AsyncClient, token: str
) -> None:
    # Un 401 illisible ferait croire à l'extension que l'atelier est injoignable.
    reply = await client.post("/api/capture", json={"url": URL}, headers={"X-Capture-Token": token})
    assert reply.headers["access-control-allow-origin"] == "*"


async def test_cors_is_limited_to_the_capture_call(client: httpx.AsyncClient) -> None:
    assert "access-control-allow-origin" not in (await client.get("/capturers")).headers


@pytest.mark.parametrize("version", ["0.2.0", "abc"])
async def test_old_extension_is_asked_to_update(client: httpx.AsyncClient, version: str) -> None:
    reply = await client.post(
        "/api/capture",
        json={"url": URL, "extension_version": version},
        headers={"X-Capture-Token": TOKEN},
    )
    assert reply.status_code == 426 and "page Extension" in reply.json()["error"]


async def test_phone_without_version_is_not_asked_to_update(client: httpx.AsyncClient) -> None:
    reply = await client.post("/api/capture", json={"url": URL}, headers={"X-Capture-Token": TOKEN})
    assert reply.status_code == 201
