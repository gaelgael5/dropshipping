"""Validation d'une candidate : dire si elle est prête, et sinon ce qui manque et pourquoi.

Les règles vivent dans la table validation_rules. Ce module ne porte que les TYPES
d'évaluateurs (le « langage » des règles) ; aucune règle concrète n'est écrite ici.
La validation ne modifie jamais la candidate, et n'empêche jamais de l'enregistrer.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

import asyncpg
import structlog

from atelier.candidates import repository as repo

log = structlog.get_logger(__name__)

# Champs qu'une règle « field_required » peut viser, avec leur nom lisible.
REQUIRABLE_FIELDS: dict[str, str] = {
    "title": "Titre",
    "description": "Description",
    "brand": "Marque",
    "size": "Taille",
    "sale_price": "Prix de vente",
    "category_id": "Catégorie",
    "photo_prompt": "Prompt de génération de photo",
    "parcel_size": "Taille de colis",
}


@dataclass(frozen=True)
class Missing:
    rule: str  # code de la règle
    target: str  # champ ou objet concerné
    reason: str  # en clair, pour la personne comme pour un agent


@dataclass(frozen=True)
class ValidationReport:
    candidate_id: int
    ready: bool
    missing: list[Missing]

    def as_dict(self) -> dict[str, Any]:
        return {
            "candidate_id": self.candidate_id,
            "ready": self.ready,
            "missing": [asdict(m) for m in self.missing],
        }


@dataclass(frozen=True)
class _Snapshot:
    candidate: dict[str, Any]
    photo_count: int
    links: list[dict[str, Any]]


class RuleConfigError(ValueError):
    pass


def _field_required(snap: _Snapshot, params: dict[str, Any], message: str) -> Missing | None:
    field = params.get("field")
    if field not in REQUIRABLE_FIELDS:
        raise RuleConfigError(f"champ inconnu : {field!r}")
    value = snap.candidate.get(field)
    if value is None or (isinstance(value, str) and not value.strip()):
        return Missing("", field, message)
    return None


def _min_photos(snap: _Snapshot, params: dict[str, Any], message: str) -> Missing | None:
    minimum = params.get("min", 1)
    if not isinstance(minimum, int) or minimum < 0:
        raise RuleConfigError(f"minimum invalide : {minimum!r}")
    if snap.photo_count >= minimum:
        return None
    return Missing("", "photos", f"{message} ({snap.photo_count} sur {minimum} requise(s)).")


def _link_size_and_europe(snap: _Snapshot, params: dict[str, Any], message: str) -> Missing | None:
    # Une candidate sans lien produit un manque explicite, jamais une erreur technique.
    if not snap.links:
        return Missing("", "purchase_links", f"{message} Aucun lien d'achat n'est rattaché.")
    size = (snap.candidate.get("size") or "").strip().lower()
    if not size:
        return Missing("", "size", f"{message} La taille retenue n'est pas renseignée.")
    for link in snap.links:
        sizes = {s.strip().lower() for s in link["available_sizes"]}
        if link["ships_from_europe"] is True and size in sizes:
            return None
    return Missing("", "purchase_links", message)


_EVALUATORS: dict[str, Callable[[_Snapshot, dict[str, Any], str], Missing | None]] = {
    "field_required": _field_required,
    "min_photos": _min_photos,
    "link_size_and_europe": _link_size_and_europe,
}
RULE_KINDS = tuple(_EVALUATORS)


async def _db_snapshot(conn: repo._Conn, candidate_id: int) -> _Snapshot | None:
    row = await conn.fetchrow("SELECT * FROM candidates WHERE id = $1", candidate_id)
    if row is None:
        return None
    photos = await conn.fetchval(
        "SELECT count(*) FROM candidate_photos WHERE candidate_id = $1", candidate_id
    )
    links = await conn.fetch(
        "SELECT ships_from_europe, available_sizes FROM purchase_links WHERE candidate_id = $1",
        candidate_id,
    )
    return _Snapshot(dict(row), int(photos), [dict(link) for link in links])


async def db_list_rules(conn: repo._Conn, enabled_only: bool = False) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        "SELECT * FROM validation_rules WHERE NOT $1 OR enabled ORDER BY position, id",
        enabled_only,
    )
    return [{**dict(r), "params": _params(r["params"])} for r in rows]


def _params(raw: object) -> dict[str, Any]:
    value = json.loads(raw) if isinstance(raw, str) else raw
    return value if isinstance(value, dict) else {}


async def resolve_validate_candidate(
    pool: asyncpg.Pool, candidate_id: int
) -> ValidationReport | None:
    """Évalue TOUTES les règles actives (pas seulement jusqu'au premier échec).

    Rend None pour une candidate inexistante : à l'appelant de répondre proprement.
    """
    async with pool.acquire() as conn:
        snap = await _db_snapshot(conn, candidate_id)
        if snap is None:
            return None
        rules = await db_list_rules(conn, enabled_only=True)
    missing = [m for rule in rules if (m := _evaluate(rule, snap)) is not None]
    return ValidationReport(candidate_id, ready=not missing, missing=missing)


def _evaluate(rule: dict[str, Any], snap: _Snapshot) -> Missing | None:
    evaluator = _EVALUATORS.get(rule["kind"])
    try:
        if evaluator is None:
            raise RuleConfigError(f"type de règle inconnu : {rule['kind']!r}")
        found = evaluator(snap, rule["params"], rule["message"])
    except RuleConfigError as exc:
        # Une règle mal saisie en base ne fait pas tomber la validation : elle est
        # rendue comme un manque lisible, pour être vue et corrigée.
        log.warning("regle_mal_configuree", code=rule["code"], raison=str(exc))
        return Missing(rule["code"], "règle", f"Règle « {rule['code']} » mal configurée : {exc}.")
    return Missing(rule["code"], found.target, found.reason) if found else None


async def resolve_add_field_rule(pool: asyncpg.Pool, field: str, message: str) -> int:
    if field not in REQUIRABLE_FIELDS:
        raise ValueError(f"Champ inconnu : {field}")
    text = message.strip() or f"Le champ « {REQUIRABLE_FIELDS[field]} » est obligatoire."
    async with pool.acquire() as conn:
        rule_id = await conn.fetchval(
            "INSERT INTO validation_rules (code, kind, params, message, position)"
            " VALUES ($1, 'field_required', $2::jsonb, $3,"
            " (SELECT coalesce(max(position), 0) + 10 FROM validation_rules))"
            " ON CONFLICT (code) DO UPDATE SET enabled = true RETURNING id",
            f"champ_{field}_requis", json.dumps({"field": field}), text,
        )  # fmt: skip
    return int(rule_id)


async def db_set_rule_enabled(conn: repo._Conn, rule_id: int, enabled: bool) -> bool:
    done = await conn.fetchval(
        "UPDATE validation_rules SET enabled = $2 WHERE id = $1 RETURNING 1", rule_id, enabled
    )
    return done is not None


# Paramètres acceptés par type d'évaluateur. Vérifiés À L'ÉCRITURE (outil MCP) : une
# règle mal paramétrée est refusée en nommant l'erreur, au lieu d'être enregistrée puis
# rendue comme « règle mal configurée » sur chaque fiche.
RULE_PARAMS: dict[str, dict[str, str]] = {
    "field_required": {"field": "champ obligatoire : " + ", ".join(REQUIRABLE_FIELDS)},
    "min_photos": {"min": "nombre minimal de photos, entier de 0 à 50 (défaut 1)"},
    "link_size_and_europe": {},
}
RULE_EDITABLE = ("message", "params", "position")
_CODE_RE = re.compile(r"^[a-z0-9_]{1,60}$")


def check_rule_params(kind: str, params: object) -> dict[str, Any]:
    if kind not in RULE_PARAMS:
        raise RuleConfigError(
            f"type inconnu : {kind!r} ; types possibles : {', '.join(RULE_KINDS)}"
        )
    if not isinstance(params, dict):
        raise RuleConfigError("« params » doit être un objet")
    unknown = sorted(set(params) - set(RULE_PARAMS[kind]))
    if unknown:
        raise RuleConfigError(f"paramètre(s) inconnu(s) pour {kind} : {', '.join(unknown)}")
    if kind == "field_required" and params.get("field") not in REQUIRABLE_FIELDS:
        raise RuleConfigError("« field » : " + RULE_PARAMS[kind]["field"])
    if kind == "min_photos" and "min" in params:
        value = params["min"]
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 50:
            raise RuleConfigError("« min » : entier de 0 à 50 attendu")
    return params


def _message(raw: object) -> str:
    text = raw.strip() if isinstance(raw, str) else ""
    if not 1 <= len(text) <= 500:
        raise RuleConfigError("« message » : texte de 1 à 500 caractères attendu")
    return text


def _position(raw: object) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int) or not 0 <= raw <= 100000:
        raise RuleConfigError("« position » : entier de 0 à 100000 attendu")
    return raw


async def resolve_create_rule(
    pool: asyncpg.Pool, code: object, kind: str, params: object, message: object,
    position: object | None,
) -> dict[str, Any]:  # fmt: skip
    if not isinstance(code, str) or not _CODE_RE.fullmatch(code):
        raise RuleConfigError("« code » : minuscules, chiffres et _, 60 caractères au plus")
    clean = check_rule_params(kind, params)
    text = _message(message)
    pos = None if position is None else _position(position)
    try:
        row = await pool.fetchrow(
            "INSERT INTO validation_rules (code, kind, params, message, position)"
            " VALUES ($1, $2, $3::jsonb, $4,"
            " coalesce($5, (SELECT coalesce(max(position), 0) + 10 FROM validation_rules)))"
            " RETURNING *",
            code, kind, json.dumps(clean), text, pos,
        )  # fmt: skip
    except asyncpg.UniqueViolationError:
        raise RuleConfigError(f"le code « {code} » est déjà pris") from None
    if row is None:  # INSERT ... RETURNING rend toujours la ligne écrite
        raise RuntimeError("règle introuvable après écriture")
    log.info("regle_creee", code=code, type=kind)
    return {**dict(row), "params": _params(row["params"])}


async def resolve_update_rule(
    pool: asyncpg.Pool, rule_id: int, field: str, value: object
) -> dict[str, Any] | None:
    """Modifie UN champ d'une règle ; rend la règle, ou None si elle n'existe pas."""
    if field not in RULE_EDITABLE:
        raise RuleConfigError(f"champ inconnu ; champs possibles : {', '.join(RULE_EDITABLE)}")
    async with pool.acquire() as conn, conn.transaction():
        kind = await conn.fetchval(
            "SELECT kind FROM validation_rules WHERE id = $1 FOR UPDATE", rule_id
        )
        if kind is None:
            return None
        if field == "params":
            stored: object = json.dumps(check_rule_params(kind, value))
        elif field == "message":
            stored = _message(value)
        else:
            stored = _position(value)
        cast = "::jsonb" if field == "params" else ""
        # Nom de colonne issu de RULE_EDITABLE (liste blanche), jamais de la requête.
        row = await conn.fetchrow(
            f"UPDATE validation_rules SET {field} = $2{cast} WHERE id = $1 RETURNING *",  # noqa: S608
            rule_id, stored,
        )  # fmt: skip
    log.info("regle_modifiee", regle=rule_id, champ=field)
    return {**dict(row), "params": _params(row["params"])} if row else None
