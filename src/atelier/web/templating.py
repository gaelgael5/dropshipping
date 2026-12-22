from __future__ import annotations

import hashlib
from pathlib import Path

from fastapi.templating import Jinja2Templates

from atelier.articles.labels import ANALYSIS_ALERTS, ANALYSIS_LABELS, COMPLETION_LABELS
from atelier.capturers.tracking import PERIOD_TZ

_PACKAGE_DIR = Path(__file__).parent.parent

templates = Jinja2Templates(directory=_PACKAGE_DIR / "templates")


def _asset_version(name: str) -> str:
    return hashlib.sha256((_PACKAGE_DIR / "static" / name).read_bytes()).hexdigest()[:10]


# Empreinte du contenu ajoutée à l'adresse des fichiers statiques : le relais public
# (Cloudflare) les garde en cache, et sans elle un déploiement continuerait de servir
# l'ancienne feuille de style. Le contenu change → l'adresse change → cache contourné.
templates.env.globals["asset_v"] = {
    name: _asset_version(name)
    for name in ("atelier.css", "htmx.min.js", "slug.js", "lightbox.js", "articles.js")
}

templates.env.globals["analysis_labels"] = ANALYSIS_LABELS
templates.env.globals["analysis_alerts"] = ANALYSIS_ALERTS
templates.env.globals["completion_labels"] = COMPLETION_LABELS
# Heures affichées à Paris : c'est aussi le fuseau des périodes du compteur.
templates.env.globals["paris_tz"] = PERIOD_TZ
