from __future__ import annotations

import io
import json
import zipfile
from collections.abc import AsyncIterator
from pathlib import Path

import asyncpg
import httpx
import pytest
from pydantic import SecretStr

from atelier import extension_package
from atelier.app import create_app
from atelier.config import Settings
from tests.conftest import gerant_cookies

REPO_EXTENSION = Path(__file__).resolve().parents[1] / "extension"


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
        base_url="http://atelier.test",
    ) as c:
        yield c


def _version() -> str:
    return str(json.loads((REPO_EXTENSION / "manifest.json").read_text())["version"])


async def test_page_shows_version_address_and_steps(client: httpx.AsyncClient) -> None:
    page = (await client.get("/extension")).text
    assert f"Télécharger la version {_version()}" in page and 'href="/extension"' in page
    assert 'value="http://atelier.test"' in page  # adresse à saisir, copiable
    assert "Pousser sur le site" in page and 'href="/capturers"' in page
    assert "atl_cap_" not in page


async def test_download_is_the_extension_without_dev_files(client: httpx.AsyncClient) -> None:
    reply = await client.get("/extension/download")
    assert reply.status_code == 200 and reply.headers["content-type"] == "application/zip"
    assert f"atelier-extension-{_version()}.zip" in reply.headers["content-disposition"]
    names = zipfile.ZipFile(io.BytesIO(reply.content)).namelist()
    assert "atelier-extension/manifest.json" in names
    assert "atelier-extension/background.js" in names
    assert not any("/tests/" in n or "/e2e/" in n or n.endswith("package.json") for n in names)
    assert not any("atl_cap_" in zipfile.ZipFile(io.BytesIO(reply.content)).read(n).decode(
        errors="ignore") for n in names)  # fmt: skip


async def test_missing_extension_is_said_and_download_404(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("ATELIER_EXTENSION_DIR", str(tmp_path / "absente"))
    assert "introuvable" in (await client.get("/extension")).text
    assert (await client.get("/extension/download")).status_code == 404


def test_command_writes_versioned_package(tmp_path: Path) -> None:
    assert extension_package.main(["prog", str(tmp_path)]) == 0
    assert (tmp_path / f"atelier-extension-{_version()}.zip").is_file()
    assert extension_package.main(["prog"]) == 2


async def test_guide_screenshots_are_served(client: httpx.AsyncClient) -> None:
    page = (await client.get("/extension")).text
    for name in ("1-extensions.png", "2-configuration.png", "3-resultat.png"):
        assert f"/static/extension-guide/{name}" in page
        assert (await client.get(f"/static/extension-guide/{name}")).status_code == 200
