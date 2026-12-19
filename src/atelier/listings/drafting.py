"""Rédaction assistée du titre et de la description d'une candidate, par plateforme.

Motif repris de la génération : un prompt + un schéma JSON déclaré, une sortie
validée contre ce schéma, une bascule principal -> repli. Rien n'est écrit tant
qu'une sortie entièrement conforme n'est pas obtenue (ticket : pas de champ à moitié).
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import asyncpg
import structlog
from pydantic import BaseModel, ConfigDict, ValidationError

from atelier.candidates.categories import db_effective_defaults
from atelier.candidates.repository import _Conn
from atelier.generation.order import db_get_order
from atelier.listings.platforms import Platform, db_get_platform
from atelier.providers.base import ProviderClient
from atelier.providers.errors import ProviderError
from atelier.providers.registry import ProviderSettings, db_get_provider

log = structlog.get_logger(__name__)

ClientFactory = Callable[[ProviderSettings], Awaitable[ProviderClient]]

# Consignes de rédaction (pas un gabarit : le gabarit vient de la catégorie).
SYSTEM_PROMPT = (
    "Tu rédiges une annonce de vente en français à partir des attributs fournis et du"
    " gabarit de description de la catégorie. N'invente aucune caractéristique absente"
    " des attributs. Réponds UNIQUEMENT par un objet JSON conforme au schéma donné,"
    " sans texte autour."
)


class DraftOutput(BaseModel):
    """Schéma déclaré de la sortie : exactement ces deux champs, non vides."""

    model_config = ConfigDict(extra="forbid")
    title: str
    description: str


OUTPUT_SCHEMA = DraftOutput.model_json_schema()


class DraftRefusedError(ValueError):
    """La rédaction ne peut pas partir ; le message dit ce qui manque."""


class NeedsConfirmationError(Exception):
    """Un texte existe déjà pour cette plateforme : le remplacer exige une confirmation."""


class InvalidDraftError(ValueError):
    pass


@dataclass(frozen=True)
class DraftResult:
    title: str
    description: str
    provider: str


_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$")


def parse_draft(raw: str, platform: Platform) -> DraftOutput:
    """Valide une sortie de modèle contre le schéma ET les limites de la plateforme."""
    try:
        output = DraftOutput.model_validate(json.loads(_FENCE_RE.sub("", raw.strip())))
    except (json.JSONDecodeError, ValidationError) as exc:
        raise InvalidDraftError("sortie non conforme au schéma JSON déclaré") from exc
    title, description = output.title.strip(), output.description.strip()
    if not title or not description:
        raise InvalidDraftError("titre ou description vide")
    if len(title) > platform.title_max:
        raise InvalidDraftError(f"titre trop long ({len(title)} > {platform.title_max})")
    if len(description) > platform.description_max:
        raise InvalidDraftError(
            f"description trop longue ({len(description)} > {platform.description_max})"
        )
    return DraftOutput(title=title, description=description)


async def db_drafting_inputs(conn: _Conn, candidate_id: int) -> tuple[dict[str, Any], str | None]:
    row = await conn.fetchrow(
        "SELECT c.title, c.brand, c.size, c.composition, c.category_id, k.label AS category,"
        " (SELECT l.available_sizes FROM purchase_links l WHERE l.candidate_id = c.id"
        "   ORDER BY l.id LIMIT 1) AS sizes"
        " FROM candidates c LEFT JOIN categories k ON k.id = c.category_id WHERE c.id = $1",
        candidate_id,
    )
    if row is None:
        raise DraftRefusedError("candidate introuvable")
    template = None
    if row["category_id"] is not None:
        template = (await db_effective_defaults(conn, row["category_id"]))["description_template"]
    attributes = {
        "titre_capture": row["title"], "marque": row["brand"], "taille": row["size"],
        "composition": row["composition"], "categorie": row["category"],
        "tailles_disponibles": list(row["sizes"] or []),
    }  # fmt: skip
    return {k: v for k, v in attributes.items() if v not in (None, [], "")}, template


def missing_inputs(attributes: dict[str, Any], template: str | None) -> list[str]:
    missing = []
    if "titre_capture" not in attributes:
        missing.append("le titre de l'article")
    if "categorie" not in attributes:
        # Pas de gabarit par défaut : il faudrait l'écrire quelque part (interdit dans le
        # code), on explique plutôt comment débloquer.
        missing.append("une catégorie (le gabarit de description vient d'elle)")
    elif not template:
        missing.append("un gabarit de description sur la catégorie ou l'un de ses parents")
    return missing


def build_prompt(attributes: dict[str, Any], template: str, platform: Platform) -> str:
    return (
        f"Plateforme : {platform.label}. Titre : {platform.title_max} caractères au plus."
        f" Description : {platform.description_max} caractères au plus.\n"
        f"Schéma JSON de la réponse : {json.dumps(OUTPUT_SCHEMA, ensure_ascii=False)}\n"
        f"Attributs : {json.dumps(attributes, ensure_ascii=False)}\n"
        f"Gabarit de description de la catégorie :\n{template}"
    )


async def resolve_draft(
    pool: asyncpg.Pool, client_factory: ClientFactory, candidate_id: int, platform_slug: str,
    confirm: bool,
) -> DraftResult:  # fmt: skip
    async with pool.acquire() as conn:
        platform = await db_get_platform(conn, platform_slug)
        if platform is None:
            raise DraftRefusedError("plateforme inconnue")
        attributes, template = await db_drafting_inputs(conn, candidate_id)
        missing = missing_inputs(attributes, template)
        if missing:
            raise DraftRefusedError("il manque " + ", ".join(missing))
        existing = await conn.fetchrow(
            "SELECT title, description FROM candidate_listings"
            " WHERE candidate_id = $1 AND platform_slug = $2",
            candidate_id, platform_slug,
        )  # fmt: skip
        if existing and (existing["title"] or existing["description"]) and not confirm:
            raise NeedsConfirmationError
        providers = [
            p for n in await db_get_order(conn, "texte") if (p := await db_get_provider(conn, n))
        ]
    if not providers:
        raise DraftRefusedError(
            "fournisseur principal non choisi : réglez l'ordre sur la page Fournisseurs"
        )
    prompt = build_prompt(attributes, template or "", platform)
    failures = []
    # Aucune connexion tenue pendant l'appel au modèle (jusqu'à deux minutes).
    for settings in providers:
        try:
            client = await client_factory(settings)
            output = parse_draft(await client.generate_text(prompt, SYSTEM_PROMPT), platform)
        except ProviderError as exc:
            failures.append(f"{settings.name} : {exc.kind.value} — {exc.detail}")
            continue
        except InvalidDraftError as exc:
            failures.append(f"{settings.name} : {exc}")
            continue
        await _db_save_draft(pool, candidate_id, platform_slug, output, settings)
        log.info(
            "redaction_reussie",
            candidate_id=candidate_id,
            plateforme=platform_slug,
            fournisseur=settings.name,
        )
        return DraftResult(output.title, output.description, settings.name)
    log.info("redaction_echouee", candidate_id=candidate_id, plateforme=platform_slug)
    raise DraftRefusedError(
        "aucun fournisseur n'a produit un texte conforme (" + " ; ".join(failures) + ")"
    )


async def _db_save_draft(
    pool: asyncpg.Pool, candidate_id: int, platform_slug: str, output: DraftOutput,
    settings: ProviderSettings,
) -> None:  # fmt: skip
    # Une seule instruction : titre ET description, ou rien.
    await pool.execute(
        "INSERT INTO candidate_listings (candidate_id, platform_slug, title, description,"
        " drafted_by, drafted_model, drafted_at, updated_at)"
        " VALUES ($1, $2, $3, $4, $5, $6, now(), now())"
        " ON CONFLICT (candidate_id, platform_slug) DO UPDATE SET title = EXCLUDED.title,"
        " description = EXCLUDED.description, drafted_by = EXCLUDED.drafted_by,"
        " drafted_model = EXCLUDED.drafted_model, drafted_at = now(), updated_at = now()",
        candidate_id, platform_slug, output.title, output.description, settings.name,
        settings.text_model,
    )  # fmt: skip


async def db_get_listing(
    conn: _Conn, candidate_id: int, platform_slug: str
) -> dict[str, Any] | None:
    row = await conn.fetchrow(
        "SELECT title, description, drafted_by, drafted_model, drafted_at FROM candidate_listings"
        " WHERE candidate_id = $1 AND platform_slug = $2",
        candidate_id, platform_slug,
    )  # fmt: skip
    return dict(row) if row else None


async def resolve_save_listing(
    pool: asyncpg.Pool, candidate_id: int, platform: Platform, title: str, description: str
) -> None:
    """Saisie à la main : mêmes limites que la rédaction assistée."""
    clean_title, clean_description = title.strip(), description.strip()
    if len(clean_title) > platform.title_max:
        raise DraftRefusedError(f"titre trop long ({len(clean_title)} > {platform.title_max})")
    if len(clean_description) > platform.description_max:
        raise DraftRefusedError(
            f"description trop longue ({len(clean_description)} > {platform.description_max})"
        )
    await pool.execute(
        "INSERT INTO candidate_listings"
        " (candidate_id, platform_slug, title, description, updated_at)"
        " VALUES ($1, $2, $3, $4, now())"
        " ON CONFLICT (candidate_id, platform_slug) DO UPDATE SET title = EXCLUDED.title,"
        " description = EXCLUDED.description, updated_at = now()",
        candidate_id, platform.slug, clean_title or None, clean_description or None,
    )  # fmt: skip
