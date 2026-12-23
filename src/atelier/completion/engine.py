"""Complétion de la fiche master par l'IA : consignes, format de sortie, contrôle.

Le prompt de Gael ne porte que des consignes. Le format de la réponse est fixé ICI,
par l'atelier : chaque proposition est contrôlée champ par champ (mêmes bornes que la
fiche) avant que quoi que ce soit ne soit écrit (décision du 20 décembre 2026).
"""

from __future__ import annotations

import json
import re
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from atelier.candidates.fields import CANDIDATE_FIELDS, CANDIDATE_PREP_FIELDS, FieldValueError

# Champs que l'IA peut proposer : la liste décidée par Gael. Le prix de vente n'en fait
# PAS partie (ticket : s'arrêter et demander avant tout champ supplémentaire).
FILLABLE = (
    "title", "description", "brand", "gender", "category_id", "parcel_size",
    "ships_from_europe", "photo_prompt",
)  # fmt: skip
_TEXT_SPECS = {**CANDIDATE_FIELDS, **CANDIDATE_PREP_FIELDS}
MAX_PAGE_TEXT = 15_000  # extrait du texte de la page envoyé au modèle

SYSTEM_PROMPT = (
    "Tu complètes la fiche master d'une annonce de vente d'un article, à partir du texte"
    " de la page du fournisseur, des champs déjà lus et des photos modèles jointes."
    " Écris en français. N'invente aucune caractéristique : si une information est"
    " absente ou incertaine, mets null. Ne propose que les champs listés comme à"
    " compléter. Pour category_id, choisis UNIQUEMENT un identifiant de la liste des"
    " catégories fournie, ou null si aucune ne convient, et explique ce choix en une"
    " phrase dans category_reason : la catégorie décide du mannequin et du mode de photo"
    " (porté ou posé). Réponds UNIQUEMENT par un objet"
    " JSON conforme au schéma donné, sans texte autour."
)


class CompletionError(ValueError):
    """Réponse du modèle refusée ; le message dit pourquoi."""


class Proposal(BaseModel):
    """Schéma déclaré de la sortie : uniquement ces champs, tous facultatifs."""

    model_config = ConfigDict(extra="forbid")
    title: str | None = None
    description: str | None = None
    brand: str | None = None
    # Genre de l'article (femme, homme, mixte) : choisit le mannequin de la photo portée.
    gender: str | None = None
    category_id: int | None = None
    parcel_size: str | None = None
    ships_from_europe: bool | None = None
    photo_prompt: str | None = None
    # Pourquoi cette catégorie (ou pourquoi aucune) : journalisé et montré, jamais écrit
    # dans la fiche. Sans elle, un article non classé ne dirait pas pourquoi il s'arrête.
    category_reason: str | None = None


OUTPUT_SCHEMA = Proposal.model_json_schema()
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$")


def build_prompt(instructions: str, context: dict[str, Any], wanted: list[str]) -> str:
    page_text = str(context.get("page_text") or "")[:MAX_PAGE_TEXT]
    return (
        f"Consignes :\n{instructions}\n\n"
        f"Champs à compléter : {', '.join(wanted)}\n"
        f"Schéma JSON de la réponse : {json.dumps(OUTPUT_SCHEMA, ensure_ascii=False)}\n"
        f"Fiche actuelle : {json.dumps(context.get('fiche', {}), ensure_ascii=False)}\n"
        f"Catégories (id, chemin) : {json.dumps(context.get('categories', []), ensure_ascii=False)}\n"  # noqa: E501
        f"Texte source lu sur la page :\n{context.get('source_text') or '(aucun)'}\n\n"
        f"Texte de la page (extrait) :\n{page_text}"
    )


def parse_proposal(
    raw: str, wanted: list[str], category_ids: set[int]
) -> tuple[dict[str, Any], list[str]]:
    """(valeurs retenues, remarques). Une réponse non conforme lève CompletionError.

    Une valeur hors bornes ou une catégorie inexistante n'invalide pas toute la
    réponse : elle est écartée et signalée, le reste est retenu.
    """
    try:
        proposal = Proposal.model_validate(json.loads(_FENCE_RE.sub("", raw.strip())))
    except (json.JSONDecodeError, ValidationError) as exc:
        raise CompletionError("réponse non conforme au schéma JSON déclaré") from exc
    values: dict[str, Any] = {}
    notes: list[str] = []
    for name in wanted:
        value = getattr(proposal, name)
        if value is None:
            continue
        if name == "category_id":
            if value in category_ids:
                values[name] = value
            else:
                notes.append(f"catégorie n° {value} inexistante : ignorée")
        elif name == "ships_from_europe":
            values[name] = value
        else:
            try:
                parsed = _TEXT_SPECS[name].parse(value)
            except FieldValueError as exc:
                notes.append(f"{name} écarté : {exc}")
                continue
            if parsed is not None:
                values[name] = parsed
    if "category_id" in wanted and proposal.category_reason:
        notes.append(f"raison de la catégorie : {proposal.category_reason.strip()[:300]}")
    ignored = sorted(n for n in FILLABLE if n not in wanted and getattr(proposal, n) is not None)
    if ignored:
        notes.append("champs déjà remplis, non modifiés : " + ", ".join(ignored))
    return values, notes
