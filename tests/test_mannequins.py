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

    edits: list[tuple[str, list[bytes]]] = field(default_factory=list)

    async def generate_image(self, prompt: str) -> bytes:
        self.prompts.append(prompt)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer  # type: ignore[return-value]

    async def edit_image(self, prompt: str, images: list[Any]) -> bytes:
        self.edits.append((prompt, [i.data for i in images]))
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
        migrated_pool,
        store,
        factory({"gemini": gemini, "openai": openai}),
        "Léa",
        "Femme de 30 ans, brune",
        "femme",
    )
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
            migrated_pool,
            store,
            factory({"gemini": FakeImage(down), "openai": FakeImage(down)}),
            "L",
            "Femme brune",
            "femme",
        )
    assert await migrated_pool.fetchval("SELECT count(*) FROM reference_photos") == 0


async def _mcp(ctx: ToolContext, name: str, args: dict[str, Any]) -> tuple[bool, Any]:
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
               "params": {"name": name, "arguments": args}}  # fmt: skip
    reply = await handle_message(ctx, Principal("api_key", "agent"), message)
    assert reply is not None
    r = reply["result"]
    return (True, r["content"][0]["text"]) if r["isError"] else (False, r["structuredContent"])


async def test_mcp_mannequins_default_per_gender_and_prompt_crud(
    migrated_pool: asyncpg.Pool, store: ImageStore
) -> None:
    await _order(migrated_pool)
    ctx = ToolContext(
        migrated_pool,
        store,
        "https://a.test",
        None,
        "agent",
        None,
        factory({"gemini": FakeImage(PORTRAIT)}),
    )
    _, lea = await _mcp(
        ctx, "create_mannequin", {"label": "Léa", "description": "Femme 30 ans", "gender": "femme"}
    )
    _, ines = await _mcp(
        ctx, "create_mannequin", {"label": "Inès", "description": "Femme 25 ans", "gender": "femme"}
    )
    _, tom = await _mcp(
        ctx, "create_mannequin", {"label": "Tom", "description": "Homme 35 ans", "gender": "homme"}
    )
    # Premier de chaque genre = défaut de ce genre.
    assert (lea["default"], ines["default"], tom["default"]) == (True, False, True)
    await _mcp(ctx, "set_default_mannequin", {"reference_id": ines["reference_id"]})
    _, listed = await _mcp(ctx, "list_mannequins", {})
    defaults = sorted(m["label"] for m in listed["mannequins"] if m["default"])
    assert defaults == ["Inès", "Tom"]  # le défaut homme n'a pas bougé

    # Modèles de génération : CRUD, génération rattachée, suppression gardée.
    _, t = await _mcp(
        ctx,
        "create_mannequin_template",
        {"name": "Awa", "gender": "femme", "description": "Femme 28 ans, tresses"},
    )
    error, text = await _mcp(
        ctx, "create_mannequin_template", {"name": "awa", "gender": "femme", "description": "x y z"}
    )
    assert error and "déjà pris" in text
    _, photo = await _mcp(
        ctx, "generate_mannequin_from_template", {"template_id": t["template_id"]}
    )
    assert photo["template_id"] == t["template_id"] and photo["label"] == "Awa — n° 1"
    assert photo["gender"] == "femme" and photo["default"] is False
    _, upd = await _mcp(
        ctx,
        "update_mannequin_template",
        {
            "template_id": t["template_id"],
            "name": "Awa",
            "gender": "femme",
            "description": "Femme 28 ans, tresses, sourire",
        },
    )
    assert upd["photo_count"] == 1 and upd["description"].endswith("sourire")
    error, text = await _mcp(ctx, "delete_mannequin_template", {"template_id": t["template_id"]})
    assert error and "1 photo" in text
    await _mcp(ctx, "delete_mannequin", {"reference_id": photo["reference_id"]})
    _, gone = await _mcp(ctx, "delete_mannequin_template", {"template_id": t["template_id"]})
    assert gone["deleted"] is True
    for name, args, why in (
        ("set_default_mannequin", {"reference_id": 999}, "introuvable"),
        ("create_mannequin", {"label": "X", "description": "a", "gender": "femme"}, "description"),
        ("create_mannequin", {"label": "X", "description": "Femme", "gender": "autre"}, "genre"),
        ("generate_mannequin_from_template", {"template_id": 999}, "introuvable"),
        ("update_mannequin_template",
         {"template_id": 999, "name": "x", "gender": "femme", "description": "abc"}, "introuvable"),
        ("delete_mannequin", {"reference_id": 999}, "introuvable"),
        ("set_mannequin_gender", {"reference_id": 1, "gender": "x"}, "femme ou homme"),
    ):  # fmt: skip
        error, text = await _mcp(ctx, name, args)
        assert error and why in text, (name, text)


async def test_mannequins_page_by_prompt_with_crud_and_gender(
    migrated_pool: asyncpg.Pool, tmp_path: Path
) -> None:
    from atelier.app import create_app
    from atelier.config import Settings
    from tests.conftest import gerant_cookies

    settings = Settings(
        database_url=SecretStr("postgresql://u:p@h/a"),
        images_root=tmp_path,
        secrets_key=SecretStr("ab" * 32),
    )
    app = create_app(settings, migrated_pool)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
        cookies=await gerant_cookies(migrated_pool),
    ) as c:  # fmt: skip
        page = (await c.get("/references")).text
        assert "<h1>Mannequins</h1>" in page and 'action="/references/templates"' in page
        made = await c.post(
            "/references/templates",
            data={"name": "Léa", "gender": "femme", "description": "Femme 30 ans"},
        )
        assert made.status_code == 303
        tid = await migrated_pool.fetchval("SELECT id FROM mannequin_templates")
        bad = await c.post(
            "/references/templates", data={"name": "Léa", "gender": "femme", "description": "abc"}
        )
        assert bad.status_code == 422 and "déjà pris" in bad.text
        await c.post(
            f"/references/templates/{tid}",
            data={"name": "Léa", "gender": "femme", "description": "Femme 31 ans"},
        )
        assert (
            await migrated_pool.fetchval("SELECT description FROM mannequin_templates")
            == "Femme 31 ans"
        )
        # Générer sans fournisseur « image » : refus lisible, rien d'enregistré.
        gen = await c.post(f"/references/templates/{tid}/generate")
        assert gen.status_code == 422 and "Fournisseurs" in gen.text
        # Ajout à la main, renommage, genre, suppression.
        await c.post(
            "/references",
            data={"label": "Moi", "gender": "femme"},
            files={"file": ("a.jpg", PORTRAIT, "image/jpeg")},
        )
        ref = await migrated_pool.fetchval("SELECT id FROM reference_photos")
        assert (await c.post(f"/references/{ref}/label", data={"label": "Lou"})).status_code == 303
        assert (await c.post(f"/references/{ref}/label", data={"label": " "})).status_code == 422
        assert (
            await c.post(f"/references/{ref}/gender", data={"gender": "homme"})
        ).status_code == 303
        row = await migrated_pool.fetchrow("SELECT label, gender, is_default FROM reference_photos")
        assert tuple(row) == ("Lou", "homme", True)  # devient le défaut homme (aucun avant)
        assert (await c.post(f"/references/{ref}/gender", data={"gender": "x"})).status_code == 422
        missing = await c.post(
            "/references", data={"label": "x"}, files={"file": ("a.jpg", PORTRAIT, "image/jpeg")}
        )
        assert missing.status_code == 422
        assert (await c.post(f"/references/{ref}/delete")).status_code == 303
        assert (await c.post(f"/references/{ref}/delete")).status_code == 404
        assert (await c.post(f"/references/templates/{tid}/delete")).status_code == 303
        assert (await c.post(f"/references/templates/{tid}/delete")).status_code == 409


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
        cid,
        used.id,
    )
    assert await resolve_delete_reference(migrated_pool, store, unused.id) is True
    assert not store.resolve(unused.file_path).exists()
    assert await resolve_delete_reference(migrated_pool, store, unused.id) is False
    with pytest.raises(ReferenceInUseError):
        await resolve_delete_reference(migrated_pool, store, used.id)
    assert store.resolve(used.file_path).exists()
    assert "relaxed natural pose" in FRAME and "warm genuine smile" in FRAME


async def test_upload_a_photo_for_an_existing_mannequin(
    migrated_pool: asyncpg.Pool, tmp_path: Path
) -> None:
    from atelier.app import create_app
    from atelier.config import Settings
    from atelier.images import mannequin_templates as tpl
    from tests.conftest import gerant_cookies

    settings = Settings(database_url=SecretStr("postgresql://u:p@h/a"), images_root=tmp_path,
                        secrets_key=SecretStr("ab" * 32))  # fmt: skip
    app = create_app(settings, migrated_pool)
    tid = await tpl.resolve_create_template(migrated_pool, "Hugo", "homme", "Homme 32 ans")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
        cookies=await gerant_cookies(migrated_pool),
    ) as c:  # fmt: skip
        page = (await c.get("/references")).text
        assert f'action="/references/templates/{tid}/upload"' in page
        photo = {"file": ("h.jpg", PORTRAIT, "image/jpeg")}
        assert (await c.post(f"/references/templates/{tid}/upload", files=photo)).status_code == 303
        row = await migrated_pool.fetchrow(
            "SELECT label, gender, template_id, is_default FROM reference_photos"
        )
        # Rangée avec le modèle, son genre repris, défaut homme (le premier de ce genre).
        assert tuple(row) == ("Hugo — n° 1", "homme", tid, True)
        bad = {"file": ("x.jpg", b"pas une image", "image/jpeg")}
        assert (await c.post(f"/references/templates/{tid}/upload", files=bad)).status_code == 422
        assert (await c.post("/references/templates/999/upload", files=photo)).status_code == 404


async def test_neutral_setting_has_no_person_and_is_used_only_for_neutral_articles(
    migrated_pool: asyncpg.Pool, store: ImageStore
) -> None:
    from atelier.images import repository as repo
    from atelier.images.mannequins import SCENE_FRAME

    await _order(migrated_pool)
    client = FakeImage(PORTRAIT)
    make = factory({"gemini": client})
    scene = await resolve_create_mannequin(
        migrated_pool, store, make, "Parquet clair", "Parquet en chêne clair", "neutre"
    )
    assert client.prompts[-1] == SCENE_FRAME + "Parquet en chêne clair"
    assert "NO person" in SCENE_FRAME and scene.is_default  # premier neutre : défaut neutre
    async with migrated_pool.acquire() as conn:
        # Sans mannequin de personne : un article femme ne prend JAMAIS la mise en scène.
        assert await repo.db_get_default_reference(conn, "femme") is None
        neutral = await repo.db_get_default_reference(conn, "neutre")
    assert neutral is not None and neutral.id == scene.id
    woman = await resolve_create_mannequin(migrated_pool, store, make, "Léa", "Femme", "femme")
    async with migrated_pool.acquire() as conn:
        mixed = await repo.db_get_default_reference(conn, "mixte")
        still = await repo.db_get_default_reference(conn, "neutre")
    assert mixed is not None and mixed.id == woman.id
    assert still is not None and still.id == scene.id


async def test_template_next_photo_is_same_person_and_place_from_existing_photo(
    migrated_pool: asyncpg.Pool, store: ImageStore
) -> None:
    from atelier.images import mannequin_templates as tpl
    from atelier.images.mannequins import FRAME, PERSONA_INSTRUCTION, PERSONA_SCENE_INSTRUCTION

    await _order(migrated_pool)
    client = FakeImage(PORTRAIT)
    make = factory({"gemini": client})
    tid = await tpl.resolve_create_template(migrated_pool, "Chloé", "femme", "Femme 35 ans")
    first = await tpl.resolve_generate_from_template(migrated_pool, store, make, tid)
    # Première photo du profil : créée d'après le texte seul.
    assert client.prompts == [FRAME + "A woman. Femme 35 ans"] and client.edits == []
    second = await tpl.resolve_generate_from_template(migrated_pool, store, make, tid)
    # Suivantes : à partir de la photo du profil, même personne, même lieu, pose voisine.
    prompt, images = client.edits[-1]
    assert prompt == PERSONA_INSTRUCTION + "Femme 35 ans" and len(client.prompts) == 1
    assert images == [store.resolve(first.file_path).read_bytes()]
    assert second.label == "Chloé — n° 2"
    assert "same place" in PERSONA_INSTRUCTION and "slightly different" in PERSONA_INSTRUCTION
    sid = await tpl.resolve_create_template(migrated_pool, "Parquet", "neutre", "Parquet clair")
    await tpl.resolve_generate_from_template(migrated_pool, store, make, sid)
    await tpl.resolve_generate_from_template(migrated_pool, store, make, sid)
    assert client.edits[-1][0] == PERSONA_SCENE_INSTRUCTION + "Parquet clair"
