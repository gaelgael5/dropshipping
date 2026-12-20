from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType

import asyncpg
import httpx
import pytest
from pydantic import SecretStr

from atelier.app import create_app
from atelier.build_info import file_read_build_info
from atelier.config import Settings
from tests.conftest import gerant_cookies

SHA = "a" * 40


def _script() -> ModuleType:
    path = Path(__file__).parents[1] / "scripts" / "build_info.py"
    spec = importlib.util.spec_from_file_location("build_info_script", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ({"HEAD": "ref: refs/heads/dev\n", "refs/heads/dev": SHA + "\n"}, ("dev", SHA)),
        ({"HEAD": "ref: refs/heads/dev\n", "packed-refs": f"# pack\n{SHA} refs/heads/dev\n"},
         ("dev", SHA)),
        ({"HEAD": SHA + "\n"}, (None, SHA)),
        ({"HEAD": "ref: refs/heads/dev\n"}, ("dev", None)),
        ({}, (None, None)),
    ],
)  # fmt: skip
def test_script_reads_branch_and_commit(
    tmp_path: Path, files: dict[str, str], expected: tuple[str | None, str | None]
) -> None:
    for name, content in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(content)
    assert _script().read_git(tmp_path) == expected


def test_script_writes_file_read_by_the_app(tmp_path: Path) -> None:
    (tmp_path / "HEAD").write_text("ref: refs/heads/dev\n")
    (tmp_path / "refs/heads").mkdir(parents=True)
    (tmp_path / "refs/heads/dev").write_text(SHA)
    out = tmp_path / "build-info.json"
    _script().main(str(tmp_path), str(out))
    info = file_read_build_info(out)
    assert (info.branch, info.commit, info.short_commit) == ("dev", SHA, "aaaaaaa")
    assert info.built_at is not None and info.built_at.tzinfo is not None


@pytest.mark.parametrize("content", [None, "pas du json", json.dumps({"built_at": "hier"})])
def test_missing_or_malformed_file_is_unknown(tmp_path: Path, content: str | None) -> None:
    path = tmp_path / "build-info.json"
    if content is not None:
        path.write_text(content)
    info = file_read_build_info(path)
    assert (info.branch, info.commit, info.built_at) == (None, None, None)


async def test_about_page_in_user_menu(tmp_path: Path, migrated_pool: asyncpg.Pool) -> None:
    settings = Settings(database_url=SecretStr("postgresql://u:p@h/a"), images_root=tmp_path,
                        secrets_key=SecretStr("ab" * 32))  # fmt: skip
    app = create_app(settings, migrated_pool)
    out = tmp_path / "build-info.json"
    out.write_text(
        json.dumps({"branch": "dev", "commit": SHA, "built_at": "2026-12-20T09:00:00+00:00"})
    )
    app.state.build_info = file_read_build_info(out)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
        cookies=await gerant_cookies(migrated_pool, "freelance"),
    ) as c:  # fmt: skip
        home = (await c.get("/moi")).text
        assert 'class="user-menu"' in home and 'href="/a-propos"' in home
        about = (await c.get("/a-propos")).text
        assert "dev" in about and "aaaaaaa" in about and "20/12/2026 à 10:00:00" in about
