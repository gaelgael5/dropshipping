from __future__ import annotations

import json

import asyncpg
import httpx
import pytest
from pydantic import SecretStr

from atelier.generation.order import OrderError, db_get_order, db_set_order
from atelier.providers import registry
from atelier.providers.base import ImageInput, ProviderConfig
from atelier.providers.deepseek_client import DeepSeekClient
from atelier.providers.errors import ErrorKind, ProviderError
from atelier.vault.cipher import SecretCipher

KEY = "sk-deepseek-test-91"


def _client(handler: object) -> DeepSeekClient:
    config = ProviderConfig("deepseek", SecretStr(KEY), "deepseek-flash", None)
    return DeepSeekClient(config, httpx.MockTransport(handler))  # type: ignore[arg-type]


async def test_text_with_photos_goes_to_deepseek_chat_completions() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"},
                                                      "finish_reason": "stop"}]})  # fmt: skip

    assert await _client(handler).generate_text("lis", "sys", [ImageInput(b"j")]) == "{}"
    assert seen["url"] == "https://api.deepseek.com/chat/completions"
    assert seen["auth"] == f"Bearer {KEY}"
    body = seen["body"]
    assert isinstance(body, dict) and body["model"] == "deepseek-flash"
    assert body["messages"][1]["content"][1]["type"] == "image_url"


async def test_check_model_uses_the_model_list() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/models"
        return httpx.Response(200, json={"data": [{"id": "deepseek-flash"},
                                                  {"id": "deepseek-v4-pro"}]})  # fmt: skip

    client = _client(handler)
    await client.check_model("deepseek-flash")
    with pytest.raises(ProviderError) as exc:
        await client.check_model("deepseek-chat")
    assert exc.value.kind is ErrorKind.REQUEST and "deepseek-v4-pro" in exc.value.detail


async def test_deepseek_never_generates_images() -> None:
    with pytest.raises(ProviderError, match="ne génère pas d'images"):
        await _client(lambda _: httpx.Response(500)).edit_image("x", [ImageInput(b"a")])


async def test_deepseek_provider_is_text_only(migrated_pool: asyncpg.Pool) -> None:
    pool = migrated_pool
    await registry.resolve_create_provider(
        pool, "deepseek", "deepseek", "DeepSeek", "ia/deepseek", "deepseek-flash", ""
    )
    async with pool.acquire() as conn:
        saved = await registry.db_get_provider(conn, "deepseek")
        assert saved is not None and saved.image_model is None
        await db_set_order(conn, "texte", "deepseek", "gemini")
        assert await db_get_order(conn, "texte") == ["deepseek", "gemini"]
        with pytest.raises(OrderError, match="ne génère pas d'images"):
            await db_set_order(conn, "image", "deepseek", None)
        with pytest.raises(OrderError, match="ne génère pas d'images"):
            await db_set_order(conn, "image", "gemini", "deepseek")
    with pytest.raises(registry.ProviderInputError, match="laissez le modèle image vide"):
        await registry.resolve_create_provider(
            pool, "deepseek2", "deepseek", "DS", "ia/deepseek", "deepseek-flash", "img"
        )
    with pytest.raises(registry.ProviderInputError, match="modèle invalide"):
        await registry.resolve_create_provider(
            pool, "openai2", "openai", "OA", "ia/openai", "gpt-5-mini", ""
        )


async def test_check_connection_of_text_only_provider_checks_only_text(
    migrated_pool: asyncpg.Pool,
) -> None:
    pool = migrated_pool
    cipher = SecretCipher(bytes.fromhex("ab" * 32))
    await registry.resolve_create_provider(
        pool, "deepseek", "deepseek", "DeepSeek", "ia/deepseek", "deepseek-flash", ""
    )
    from atelier.vault import service as vault

    category = await pool.fetchval("SELECT id FROM secret_categories WHERE slug = 'ia'")
    if category is None:
        category = await vault.resolve_create_category(pool, "ia", "IA")
    await vault.resolve_add_secret(pool, cipher, category, "deepseek", KEY)
    async with pool.acquire() as conn:
        settings = await registry.db_get_provider(conn, "deepseek")
    assert settings is not None

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"id": "deepseek-flash"}]})

    result = await registry.resolve_check_connection(
        pool, cipher, settings, httpx.MockTransport(handler)
    )
    assert result.ok and result.lines == ["Modèle texte « deepseek-flash » : accessible."]
