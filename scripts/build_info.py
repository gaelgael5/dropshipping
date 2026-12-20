"""Écrit les informations de construction de l'image (branche, commit, heure du build).

Exécuté PENDANT la construction de l'image, sur le dépôt cloné (Komodo, dev-deploy) :
une fois le conteneur lancé, le dépôt n'est plus là pour dire de quel code il vient.
Bibliothèque standard seulement : pas de git dans l'image, on lit .git directement.
Usage : python build_info.py <dossier .git> <fichier de sortie>
"""

from __future__ import annotations

import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

_SHA = re.compile(r"^[0-9a-f]{40}$")


def _ref_sha(git: Path, ref: str) -> str | None:
    loose = git / ref
    if loose.is_file():
        return loose.read_text().strip()
    packed = git / "packed-refs"
    if packed.is_file():
        for line in packed.read_text().splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[1] == ref:
                return parts[0]
    return None


def read_git(git: Path) -> tuple[str | None, str | None]:
    """(branche, commit) ; None quand l'information n'est pas lisible."""
    head = git / "HEAD"
    if not head.is_file():
        return None, None
    content = head.read_text().strip()
    if content.startswith("ref: "):
        ref = content[5:]
        branch = ref.removeprefix("refs/heads/")
        return branch, _ref_sha(git, ref)
    # HEAD détaché (commit épinglé) : pas de branche, seulement le commit.
    return None, content if _SHA.fullmatch(content) else None


def main(git_dir: str, out: str) -> None:
    branch, commit = read_git(Path(git_dir))
    info = {
        "branch": branch,
        "commit": commit,
        "built_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    Path(out).write_text(json.dumps(info))
    print(f"build-info : {info}")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
