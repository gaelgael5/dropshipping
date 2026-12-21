from __future__ import annotations

import hashlib
from pathlib import Path

from fastapi.templating import Jinja2Templates

_PACKAGE_DIR = Path(__file__).parent.parent

templates = Jinja2Templates(directory=_PACKAGE_DIR / "templates")


def _asset_version(name: str) -> str:
    return hashlib.sha256((_PACKAGE_DIR / "static" / name).read_bytes()).hexdigest()[:10]


# Empreinte du contenu ajoutée à l'adresse des fichiers statiques : le relais public
# (Cloudflare) les garde en cache, et sans elle un déploiement continuerait de servir
# l'ancienne feuille de style. Le contenu change → l'adresse change → cache contourné.
templates.env.globals["asset_v"] = {
    name: _asset_version(name) for name in ("atelier.css", "htmx.min.js", "slug.js", "lightbox.js")
}
