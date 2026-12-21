"""Complétion de la fiche master : rassembler les entrées, appeler l'IA, écrire les vides."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import asyncpg
import structlog

from atelier.candidates import categories as cats
from atelier.candidates.classify import resolve_classify_candidate
from atelier.candidates.repository import _Conn
from atelier.completion.engine import (
    FILLABLE,
    SYSTEM_PROMPT,
    CompletionError,
    build_prompt,
    parse_proposal,
)
from atelier.generation.order import db_get_order
from atelier.images.store import ImageStore
from atelier.pages.reading import db_page_image_list, html_to_text
from atelier.pages.service import db_get_page
from atelier.providers.base import ImageInput, ProviderClient
from atelier.providers.errors import ProviderError
from atelier.providers.registry import ProviderSettings, db_get_provider
from atelier.reading.schema import ReadingConfig
from atelier.reading.service import db_get_config, resolve_read_page

log = structlog.get_logger(__name__)

ClientFactory = Callable[[ProviderSettings], Awaitable[ProviderClient]]
MAX_PHOTOS = 6  # photos modèles jointes : au-delà, le coût croît sans gain de lecture
_MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
_TEXT_COLUMNS = ("description", "brand", "gender", "parcel_size", "photo_prompt")


class CompletionRefusedError(ValueError):
    """La complétion ne peut pas partir ou n'a pas abouti ; le message dit pourquoi."""


@dataclass
class Inputs:
    candidate_id: int | None
    link_id: int | None
    context: dict[str, Any]
    wanted: list[str]
    photo_paths: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Outcome:
    values: dict[str, Any]
    notes: list[str]
    provider: str
    wanted: list[str]

    def as_dict(self) -> dict[str, Any]:
        return {"proposed": self.values, "notes": self.notes, "provider": self.provider,
                "wanted": self.wanted}  # fmt: skip


async def db_category_paths(conn: _Conn) -> list[dict[str, Any]]:
    rows = await cats.db_list_categories(conn)
    labels = {r["id"]: (r["label"], r["parent_id"]) for r in rows}
    out = []
    for node in cats.flatten(cats.build_tree(rows)):
        path, current, guard = [], node.id, 0
        while current is not None and guard <= cats.MAX_DEPTH:  # profondeur bornée
            label, current = labels[current]
            path.append(label)
            guard += 1
        out.append({"id": node.id, "path": " > ".join(reversed(path))})
    return out


def wanted_fields(fiche: dict[str, Any], ships_from_europe: bool | None) -> list[str]:
    """Champs encore vides : seuls ceux-là sont proposés à l'IA (« remplir les vides »)."""
    wanted = []
    for name in FILLABLE:
        if name == "title":
            # Titre vide, ou identique au titre lu : pas retouché à la main.
            if not fiche.get("title") or fiche.get("title") == fiche.get("source_title"):
                wanted.append(name)
        elif name == "ships_from_europe":
            if ships_from_europe is None:
                wanted.append(name)
        elif fiche.get(name) in (None, ""):
            wanted.append(name)
    return wanted


async def _db_candidate_inputs(conn: _Conn, candidate_id: int) -> Inputs:
    row = await conn.fetchrow(
        "SELECT title, description, brand, gender, category_id, parcel_size, photo_prompt,"
        " composition, size, source_title, source_text FROM candidates WHERE id = $1",
        candidate_id,
    )
    if row is None:
        raise CompletionRefusedError(f"candidate n° {candidate_id} introuvable")
    link = await conn.fetchrow(
        "SELECT id, ships_from_europe, shop_name, available_sizes, purchase_price, currency"
        " FROM purchase_links WHERE candidate_id = $1 ORDER BY id LIMIT 1",
        candidate_id,
    )
    photos = await conn.fetch(
        "SELECT file_path FROM candidate_photos WHERE candidate_id = $1"
        " ORDER BY width DESC NULLS LAST, id LIMIT $2",
        candidate_id, MAX_PHOTOS,
    )  # fmt: skip
    fiche = {k: row[k] for k in row.keys() if k != "source_text"}
    ships = link["ships_from_europe"] if link else None
    if link:
        fiche["lien"] = {
            "boutique": link["shop_name"], "tailles": list(link["available_sizes"] or []),
            "prix_achat": str(link["purchase_price"]), "devise": link["currency"],
        }  # fmt: skip
    return Inputs(
        candidate_id, link["id"] if link else None,
        {"fiche": fiche, "source_text": row["source_text"]},
        wanted_fields(dict(row), ships), [p["file_path"] for p in photos],
    )  # fmt: skip


async def _page_only_inputs(pool: asyncpg.Pool, store: ImageStore, page: Any) -> Inputs:
    """Page sans candidate (test avant activation) : la lecture active tient lieu de fiche."""
    async with pool.acquire() as conn:
        stored = await db_get_config(conn, page.host, None)
        images = await db_page_image_list(conn, page.id)
    fiche: dict[str, Any] = {}
    source, paths = None, []
    if stored is not None:
        result = await resolve_read_page(
            pool, store, page.id, ReadingConfig.model_validate(stored.config)
        )
        fields = result.as_dict()["fields"]
        source = fields.pop("source_text", None)
        fiche = {k: v for k, v in fields.items() if v not in (None, [])}
        fiche["source_title"] = fiche.get("title")
        by_position = {i.position: i.file_path for i in images}
        paths = [by_position[p] for p in result.photo_positions][:MAX_PHOTOS]
    return Inputs(None, None, {"fiche": fiche, "source_text": source},
                  wanted_fields(fiche, None), paths)  # fmt: skip


def _read_photo(store: ImageStore, relative: str) -> ImageInput:
    path = store.resolve(relative)
    return ImageInput(path.read_bytes(), _MIME.get(Path(relative).suffix.lower(), "image/jpeg"))


async def resolve_inputs(pool: asyncpg.Pool, store: ImageStore, page_id: int) -> Inputs:
    async with pool.acquire() as conn:
        page = await db_get_page(conn, page_id)
        if page is None:
            raise CompletionRefusedError(f"page poussée n° {page_id} introuvable")
        inputs = (
            await _db_candidate_inputs(conn, page.candidate_id)
            if page.candidate_id is not None else None
        )  # fmt: skip
        categories = await db_category_paths(conn)
    if inputs is None:
        inputs = await _page_only_inputs(pool, store, page)
    raw = await asyncio.to_thread(store.resolve(page.html_path).read_bytes)
    inputs.context["page_text"] = await asyncio.to_thread(
        html_to_text, raw.decode("utf-8", errors="replace")
    )
    inputs.context["categories"] = categories
    return inputs


async def resolve_propose(
    pool: asyncpg.Pool, store: ImageStore, client_factory: ClientFactory, instructions: str,
    inputs: Inputs,
) -> Outcome:  # fmt: skip
    """Appelle le fournisseur « texte » (principal puis repli) ; n'écrit RIEN."""
    if not inputs.wanted:
        return Outcome({}, ["tous les champs sont déjà remplis"], "aucun", [])
    async with pool.acquire() as conn:
        providers = [
            p for n in await db_get_order(conn, "texte") if (p := await db_get_provider(conn, n))
        ]
    if not providers:
        raise CompletionRefusedError(
            "fournisseur principal non choisi : réglez l'ordre sur la page Fournisseurs"
        )
    photos = [await asyncio.to_thread(_read_photo, store, p) for p in inputs.photo_paths]
    prompt = build_prompt(instructions, inputs.context, inputs.wanted)
    category_ids = {c["id"] for c in inputs.context["categories"]}
    failures = []
    # Aucune connexion tenue pendant l'appel au modèle (jusqu'à deux minutes).
    for settings in providers:
        try:
            client = await client_factory(settings)
            raw = await client.generate_text(prompt, SYSTEM_PROMPT, photos)
            values, notes = parse_proposal(raw, inputs.wanted, category_ids)
        except ProviderError as exc:
            failures.append(f"{settings.name} : {exc.kind.value} — {exc.detail}")
            continue
        except CompletionError as exc:
            failures.append(f"{settings.name} : {exc}")
            continue
        return Outcome(values, notes, settings.name, inputs.wanted)
    raise CompletionRefusedError(
        "aucun fournisseur n'a produit une réponse conforme (" + " ; ".join(failures) + ")"
    )


async def resolve_apply(pool: asyncpg.Pool, inputs: Inputs, values: dict[str, Any]) -> list[str]:
    """Écrit les valeurs proposées dans les SEULS champs encore vides ; rend ce qui l'a été.

    La condition « vide » est revérifiée dans chaque UPDATE : une saisie faite pendant
    l'appel au modèle (qui peut durer) n'est jamais écrasée.
    """
    if inputs.candidate_id is None:
        raise CompletionRefusedError("aucune candidate à compléter pour cette page")
    cid, written = inputs.candidate_id, []
    async with pool.acquire() as conn:
        if "title" in values and await conn.fetchval(
            "UPDATE candidates SET title = $2, updated_at = now() WHERE id = $1"
            " AND (title IS NULL OR title = source_title) RETURNING 1", cid, values["title"],
        ):  # fmt: skip
            written.append("title")
        for column in _TEXT_COLUMNS:
            # Colonnes issues de _TEXT_COLUMNS (liste fermée) : sûres à interpoler.
            if column in values and await conn.fetchval(
                f"UPDATE candidates SET {column} = $2, updated_at = now() WHERE id = $1"  # noqa: S608
                f" AND ({column} IS NULL OR {column} = '') RETURNING 1", cid, values[column],
            ):  # fmt: skip
                written.append(column)
        if "ships_from_europe" in values and inputs.link_id and await conn.fetchval(
            "UPDATE purchase_links SET ships_from_europe = $2, updated_at = now()"
            " WHERE id = $1 AND ships_from_europe IS NULL RETURNING 1",
            inputs.link_id, values["ships_from_europe"],
        ):  # fmt: skip
            written.append("ships_from_europe")
        unclassified = await conn.fetchval(
            "SELECT category_id IS NULL FROM candidates WHERE id = $1", cid
        )
    # Catégorie en dernier : son classement remplit, avec ses défauts, les champs que
    # l'IA a laissés vides (et seulement ceux-là).
    if "category_id" in values and unclassified:
        await resolve_classify_candidate(pool, cid, values["category_id"])
        written.append("category_id")
    log.info("completion_ecrite", candidate_id=cid, champs=written)
    return written
