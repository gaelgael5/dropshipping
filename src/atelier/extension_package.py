"""Paquet de l'extension : un seul endroit le fabrique, pour la commande et pour la page.

Usage : python -m atelier.extension_package <dossier-de-sortie>
"""

from __future__ import annotations

import io
import json
import os
import sys
import zipfile
from pathlib import Path

# Dossier de l'extension : à la racine du dépôt en développement, /app/extension dans
# l'image (copié par le Dockerfile). Réglable pour un déploiement atypique.
DEFAULT_EXTENSION_DIR = Path(__file__).resolve().parents[2] / "extension"
# Ce qui ne sert qu'au développement ne part pas chez le freelance.
_EXCLUDED = {"tests", "e2e", "node_modules", "package.json", "package-lock.json"}


class ExtensionMissingError(RuntimeError):
    pass


def extension_dir() -> Path:
    return Path(os.environ.get("ATELIER_EXTENSION_DIR", DEFAULT_EXTENSION_DIR))


def file_read_version(root: Path) -> str:
    manifest = root / "manifest.json"
    if not manifest.is_file():
        raise ExtensionMissingError(f"extension introuvable : {manifest} absent")
    return str(json.loads(manifest.read_text(encoding="utf-8"))["version"])


def file_build_zip(root: Path) -> bytes:
    """Zip de l'extension, prêt à décompresser puis à charger en mode développeur."""
    file_read_version(root)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(root.rglob("*")):
            relative = path.relative_to(root)
            if path.is_file() and not (set(relative.parts) & _EXCLUDED):
                # Dans un sous-dossier nommé : décompressé, il donne un dossier à
                # désigner tel quel dans « Charger l'extension non empaquetée ».
                archive.write(path, f"atelier-extension/{relative.as_posix()}")
    return out.getvalue()


def package_name(version: str) -> str:
    return f"atelier-extension-{version}.zip"


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage : python -m atelier.extension_package <dossier-de-sortie>", file=sys.stderr)
        return 2
    root = extension_dir()
    target = Path(argv[1]) / package_name(file_read_version(root))
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(file_build_zip(root))
    print(target)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
