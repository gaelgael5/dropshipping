"""Libellés des états d'une page poussée, partagés par tous les écrans qui les montrent."""

from __future__ import annotations

ANALYSIS_LABELS = {
    "en_attente": "en attente", "en_cours": "en cours",
    "site_non_parametre": "site non paramétré", "page_modifiee": "page modifiée",
    "annonce_creee": "annonce créée", "deja_connue": "déjà connue", "erreur": "erreur",
}  # fmt: skip
ANALYSIS_ALERTS = frozenset({"site_non_parametre", "page_modifiee", "erreur"})
COMPLETION_LABELS = {
    "en_attente": "en attente", "en_cours": "en cours", "faite": "faite", "erreur": "erreur",
}  # fmt: skip
