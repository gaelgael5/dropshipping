from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import asyncpg
import httpx
import pytest
from pydantic import SecretStr

from atelier.connectors.auth import Principal
from atelier.generation.order import db_set_order
from atelier.images.mannequins import FRAME, MannequinError, resolve_create_mannequin
from atelier.images.store import ImageStore
from atelier.mcp.server import handle_message
from atelier.mcp.tools import ToolContext
from atelier.providers.base import ProviderClient, ProviderConfig
from atelier.providers.errors import ErrorKind, ProviderError
from atelier.providers.gemini_client import GeminiClient
from atelier.providers.openai_client import OpenAIClient
from atelier.providers.registry import ProviderSettings
from tests.images_helpers import make_image_bytes

PORTRAIT = make_image_bytes((400, 600))


@dataclass
class FakeImage:
    answer: object
    prompts: list[str] = field(default_factory=list)

    async def generate_image(self, prompt: str) -> bytes:
        self.prompts.append(prompt)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer  # type: ignore[return-value]


def factory(clients: dict[str, FakeImage]):  # type: ignore[no-untyped-def]
    async def build(settings: ProviderSettings) -> ProviderClient:
        return clients[settings.name]  # type: ignore[return-value]

    return build


async def test_openai_and_gemini_create_an_image_from_text_only() -> None:
    seen: dict[str, Any] = {}

    def openai(request: httpx.Request) -> httpx.Response:
        seen["openai"] = (request.url.path, json.loads(request.content))
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(b"o").decode()}]})

    def gemini(request: httpx.Request) -> httpx.Response:
        seen["gemini"] = json.loads(request.content)["contents"][0]["parts"]
        img = {"inlineData": {"mimeType": "image/png", "data": base64.b64encode(b"g").decode()}}
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [img]}}]})

    config = ProviderConfig("p", SecretStr("k"), "txt", "img-model")
    assert await OpenAIClient(config, httpx.MockTransport(openai)).generate_image("x") == b"o"
    assert await GeminiClient(config, httpx.MockTransport(gemini)).generate_image("y") == b"g"
    path, body = seen["openai"]
    assert path == "/v1/images/generations" and body["model"] == "img-model"
    assert body["size"] == "1024x1536"
    assert seen["gemini"] == [{"text": "y"}]  # aucun visuel en entrée


@pytest.fixture
def store(tmp_path: Path) -> ImageStore:
    return ImageStore(tmp_path)


async def _order(pool: asyncpg.Pool) -> None:
    async with pool.acquire() as conn:
        await db_set_order(conn, "image", "gemini", "openai")


async def test_mannequin_is_fictional_adult_frame_plus_description_and_falls_back(
    migrated_pool: asyncpg.Pool, store: ImageStore
) -> None:
    await _order(migrated_pool)
    gemini = FakeImage(ProviderError("gemini", ErrorKind.QUOTA, "quota"))
    openai = FakeImage(PORTRAIT)
    ref = await resolve_create_mannequin(
        migrated_pool, store, factory({"gemini": gemini, "openai": openai}),
        "Léa", "Femme de 30 ans, brune", "femme",
    )  # fmt: skip
    assert ref.label == "Léa" and ref.is_default  # premier mannequin : par défaut
    assert openai.prompts == [FRAME + "A woman. Femme de 30 ans, brune"]
    assert ref.gender == "femme"
    assert "FICTIONAL ADULT" in FRAME and "does not resemble any real" in FRAME
    assert store.resolve(ref.file_path).is_file()


@pytest.mark.parametrize(
    ("label", "description", "why"),
    [("Léa", "x", "description"), (" ", "Femme de 30 ans", "nom")],
)
async def test_bad_input_is_refused_before_any_call(
    migrated_pool: asyncpg.Pool, store: ImageStore, label: str, description: str, why: str
) -> None:
    await _order(migrated_pool)
    client = FakeImage(PORTRAIT)
    with pytest.raises(MannequinError, match=why):
        await resolve_create_mannequin(
            migrated_pool, store, factory({"gemini": client}), label, description, "femme"
        )
    assert client.prompts == []


async def test_without_image_provider_or_when_all_fail_nothing_is_saved(
    migrated_pool: asyncpg.Pool, store: ImageStore
) -> None:
    with pytest.raises(MannequinError, match="Fournisseurs"):
        await resolve_create_mannequin(
            migrated_pool, store, factory({}), "L", "Femme brune", "femme"
        )
    await _order(migrated_pool)
    down = ProviderError("x", ErrorKind.CONTENT, "refus")
    with pytest.raises(MannequinError, match=r"gemini.*openai"):
        await resolve_create_mannequin(
            migrated_pool, store, factory({"gemini": FakeImage(down), "openai": FakeImage(down)}),
            "L", "Femme brune", "femme",
        )  # fmt: skip
    assert await migrated_pool.fetchval("SELECT count(*) FROM reference_photos") == 0


async def test_mcp_mannequin_tools(migrated_pool: asyncpg.Pool, store: ImageStore) -> None:
    await _order(migrated_pool)
    ctx = ToolContext(migrated_pool, store, "https://a.test", None, "agent", None,
                      factory({"gemini": FakeImage(PORTRAIT)}))  # fmt: skip

    async def call(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": name, "arguments": args}}  # fmt: skip
        reply = await handle_message(ctx, Principal("api_key", "agent"), message)
        assert reply is not None
        r = reply["result"]
        return (True, r["content"][0]["text"]) if r["isError"] else (False, r["structuredContent"])

    _, first = await call(
        "create_mannequin", {"label": "Léa", "description": "Femme 30 ans", "gender": "femme"}
    )
    _, second = await call(
        "create_mannequin", {"label": "Tom", "description": "Homme 35 ans", "gender": "homme"}
    )
    _, chosen = await call("set_default_mannequin", {"reference_id": second["reference_id"]})
    assert chosen["default"] is True
    _, listed = await call("list_mannequins", {})
    defaults = [m["label"] for m in listed["mannequins"] if m["default"]]
    assert defaults == ["Tom"] and first["url"].startswith("/media/")
    error, text = await call("set_default_mannequin", {"reference_id": 999})
    assert error and "introuvable" in text
    error, text = await call(
        "create_mannequin", {"label": "X", "description": "a", "gender": "femme"}
    )
    assert error and "description" in text
    error, text = await call(
        "create_mannequin", {"label": "X", "description": "Femme 30 ans", "gender": "autre"}
    )
    assert error and "genre" in text
    _, fixed = await call("set_mannequin_gender", {"reference_id": first["reference_id"],
                                                    "gender": "homme"})  # fmt: skip
    assert fixed["gender"] == "homme" and second["gender"] == "homme"
    error, text = await call("set_mannequin_gender", {"reference_id": 1, "gender": "x"})
    assert error and "femme ou homme" in text


async def test_mannequins_page_offers_creation_and_reports_missing_provider(
    migrated_pool: asyncpg.Pool, tmp_path: Path
) -> None:
    from atelier.app import create_app
    from atelier.config import Settings
    from tests.conftest import gerant_cookies

    settings = Settings(database_url=SecretStr("postgresql://u:p@h/a"), images_root=tmp_path,
                        secrets_key=SecretStr("ab" * 32))  # fmt: skip
    app = create_app(settings, migrated_pool)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
        cookies=await gerant_cookies(migrated_pool),
    ) as c:  # fmt: skip
        page = (await c.get("/references")).text
        assert "<h1>Mannequins</h1>" in page and 'action="/references/mannequin"' in page
        reply = await c.post(
            "/references/mannequin",
            data={"label": "Léa", "description": "Femme 30 ans", "gender": "femme"},
        )
        assert reply.status_code == 422 and "Fournisseurs" in reply.text
        assert 'name="gender" required' in page
        missing = await c.post("/references", data={"label": "x"},
                               files={"file": ("a.jpg", PORTRAIT, "image/jpeg")})  # fmt: skip
        assert missing.status_code == 422 and "femme ou homme" in missing.text
        await c.post("/references", data={"label": "Léa", "gender": "femme"},
                     files={"file": ("a.jpg", PORTRAIT, "image/jpeg")})  # fmt: skip
        ref = await migrated_pool.fetchval("SELECT id FROM reference_photos")
        assert (
            await c.post(f"/references/{ref}/gender", data={"gender": "homme"})
        ).status_code == 303
        assert await migrated_pool.fetchval("SELECT gender FROM reference_photos") == "homme"
        assert (await c.post(f"/references/{ref}/gender", data={"gender": "x"})).status_code == 422
        assert (await c.post("/references/999/gender", data={"gender": "femme"})).status_code == 404


async def test_unused_mannequin_can_be_deleted_used_one_cannot(
    migrated_pool: asyncpg.Pool, store: ImageStore
) -> None:
    from atelier.images.photos import ReferenceInUseError, resolve_delete_reference

    await _order(migrated_pool)
    make = factory({"gemini": FakeImage(PORTRAIT)})
    unused = await resolve_create_mannequin(
        migrated_pool, store, make, "A", "Femme 30 ans", "femme"
    )
    used = await resolve_create_mannequin(migrated_pool, store, make, "B", "Femme 40 ans", "femme")
    cid = await migrated_pool.fetchval("INSERT INTO candidates (title) VALUES ('x') RETURNING id")
    await migrated_pool.execute(
        "INSERT INTO generation_jobs (candidate_id, reference_id, prompt) VALUES ($1, $2, 'p')",
        cid, used.id,
    )  # fmt: skip
    assert await resolve_delete_reference(migrated_pool, store, unused.id) is True
    assert not store.resolve(unused.file_path).exists()
    assert await resolve_delete_reference(migrated_pool, store, unused.id) is False
    with pytest.raises(ReferenceInUseError):
        await resolve_delete_reference(migrated_pool, store, used.id)
    assert store.resolve(used.file_path).exists()
    assert "relaxed natural pose" in FRAME and "warm genuine smile" in FRAME
