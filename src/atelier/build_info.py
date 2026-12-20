"""Informations de construction de l'image : branche, commit, heure du build."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

# Écrit par l'étape « buildinfo » du Dockerfile (scripts/build_info.py).
BUILD_INFO_PATH = Path("/app/build-info.json")


@dataclass(frozen=True)
class BuildInfo:
    branch: str | None
    commit: str | None
    built_at: datetime | None

    @property
    def short_commit(self) -> str | None:
        return self.commit[:7] if self.commit else None


def file_read_build_info(path: Path = BUILD_INFO_PATH) -> BuildInfo:
    # Repli volontaire : hors image (poste de dev, tests), le fichier n'existe pas ; la
    # page « À propos » dit alors « inconnu » au lieu d'empêcher l'atelier de démarrer.
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return BuildInfo(None, None, None)
    built = data.get("built_at")
    try:
        built_at = datetime.fromisoformat(built) if isinstance(built, str) else None
    except ValueError:
        built_at = None
    branch, commit = data.get("branch"), data.get("commit")
    return BuildInfo(
        branch if isinstance(branch, str) else None,
        commit if isinstance(commit, str) else None,
        built_at,
    )
