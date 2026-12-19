from __future__ import annotations

from pathlib import Path

import pytest

from atelier.config import load_settings
from atelier.errors import StartupError

SECRET_PASSWORD = "s3cr3t-Zq9"


def _set_env(monkeypatch: pytest.MonkeyPatch, **values: str) -> None:
    for key in ("DATABASE_URL", "IMAGES_ROOT", "CAPTURE_TOKEN", "HTTP_PORT", "PUBLIC_URL"):
        monkeypatch.delenv(f"ATELIER_{key}", raising=False)
    # Clef maîtresse valide par défaut : ces tests portent sur les autres variables.
    monkeypatch.setenv("ATELIER_SECRETS_KEY", "cd" * 32)
    for key, value in values.items():
        monkeypatch.setenv(f"ATELIER_{key}", value)


def test_load_settings_all_present_reads_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _set_env(
        monkeypatch,
        DATABASE_URL=f"postgresql://u:{SECRET_PASSWORD}@db.example:6543/atelier",
        IMAGES_ROOT=str(tmp_path),
        CAPTURE_TOKEN="tok-123",
    )
    settings = load_settings()
    assert settings.images_root == tmp_path
    assert settings.capture_token.get_secret_value() == "tok-123"


def test_load_settings_secret_repr_is_masked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _set_env(
        monkeypatch,
        DATABASE_URL=f"postgresql://u:{SECRET_PASSWORD}@h/atelier",
        IMAGES_ROOT=str(tmp_path),
        CAPTURE_TOKEN="tok-123",
    )
    settings = load_settings()
    assert SECRET_PASSWORD not in repr(settings)
    assert "tok-123" not in repr(settings)


def test_load_settings_missing_variables_names_each_one(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_env(monkeypatch, IMAGES_ROOT="/data")
    with pytest.raises(StartupError) as exc:
        load_settings()
    assert "ATELIER_DATABASE_URL" in str(exc.value)
    # Le jeton d'origine est facultatif depuis les capteurs : il n'est lu qu'à l'amorçage.
    assert "ATELIER_CAPTURE_TOKEN" not in str(exc.value)


def test_load_settings_invalid_value_does_not_echo_secrets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _set_env(
        monkeypatch,
        DATABASE_URL=f"postgresql://u:{SECRET_PASSWORD}@h/atelier",
        IMAGES_ROOT=str(tmp_path),
        CAPTURE_TOKEN=SECRET_PASSWORD,
        HTTP_PORT="pas-un-nombre",
    )
    with pytest.raises(StartupError) as exc:
        load_settings()
    assert "ATELIER_HTTP_PORT" in str(exc.value)
    assert SECRET_PASSWORD not in str(exc.value)
    assert "pas-un-nombre" not in str(exc.value)


@pytest.mark.parametrize("key", ["", "zz" * 32, "ab" * 31, "not-a-key-but-a-password-Xy7"])
def test_load_settings_bad_secrets_key_refused_without_echo(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, key: str
) -> None:
    _set_env(
        monkeypatch,
        DATABASE_URL="postgresql://u:p@h/atelier",
        IMAGES_ROOT=str(tmp_path),
        CAPTURE_TOKEN="tok",
        SECRETS_KEY=key,
    )
    with pytest.raises(StartupError) as exc:
        load_settings()
    assert "ATELIER_SECRETS_KEY" in str(exc.value)
    if key:
        assert key not in str(exc.value)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("", None),
        ("https://a.example", "https://a.example"),
        ("http://h:8110/x", "http://h:8110/x"),
    ],
)
def test_load_settings_public_url_accepted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, raw: str, expected: str | None
) -> None:
    _set_env(monkeypatch, DATABASE_URL="postgresql://u:p@h/a", IMAGES_ROOT=str(tmp_path),
             CAPTURE_TOKEN="t", PUBLIC_URL=raw)  # fmt: skip
    assert load_settings().public_url == expected


@pytest.mark.parametrize("raw", ["https://a.example/", "ftp://a", "https://a.example?x=1"])
def test_load_settings_public_url_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, raw: str
) -> None:
    _set_env(monkeypatch, DATABASE_URL="postgresql://u:p@h/a", IMAGES_ROOT=str(tmp_path),
             CAPTURE_TOKEN="t", PUBLIC_URL=raw)  # fmt: skip
    with pytest.raises(StartupError, match="ATELIER_PUBLIC_URL"):
        load_settings()
