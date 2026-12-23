"""Mannequins virtuels : photos de référence créées par l'IA (décision de Gael du
20 décembre 2026 : « je n'ai pas de mannequin, il n'y en aura jamais »)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import asyncpg
import structlog

from atelier.generation.order import db_get_order
from atelier.images import repository as repo
from atelier.images.photos import GENDERS, resolve_add_reference
from atelier.images.store import ImageStore
from atelier.providers.base import ImageInput, ProviderClient
from atelier.providers.errors import ProviderError
from atelier.providers.registry import ProviderSettings, db_get_provider

log = structlog.get_logger(__name__)

ClientFactory = Callable[[ProviderSettings], Awaitable[ProviderClient]]
MAX_DESCRIPTION = 1000

# Cadre TOUJOURS ajouté à la description, quelle qu'elle soit : une personne fictive et
# adulte (jamais une vraie personne, jamais un mineur), photographiée de façon à servir
# de base à la photo portée (en pied, vêtements unis près du corps, fond simple).
# Pose détendue et sourire naturel : demande de Gael (20 décembre 2026), les premiers
# mannequins, en pose neutre de face, paraissaient crispés.
FRAME = (
    "Natural, candid-looking lifestyle fashion photograph of a FICTIONAL ADULT person who"
    " does not exist and does not resemble any real or famous person. Full body, feet"
    " visible, standing in a relaxed natural pose (weight on one leg, shoulders loose, one"
    " hand casually near the hip or in a pocket), warm genuine smile, soft friendly eyes,"
    " at ease and not stiff, as if photographed mid-moment by a friend. Wearing plain"
    " fitted neutral basics (plain white t-shirt, plain black leggings), no logo, no"
    " accessories. Simple light neutral background, soft natural daylight, gentle"
    " shadows, realistic skin texture, sharp focus, high resolution. Person description: "
)


_GENDER_EN = {"femme": "A woman. ", "homme": "A man. "}

# Genre « neutre » : une mise en scène SANS personne, où l'article sera posé ensuite.
SCENE_FRAME = (
    "Realistic product photography setting with NO person, no mannequin, no hands and no"
    " clothing: an empty, clean surface ready to receive an item laid on it, seen from"
    " slightly above, soft natural daylight, gentle shadows, sharp focus, high resolution."
    " Setting description: "
)


# Profil cohérent (demande de Gael, 23 décembre 2026) : un modèle comme « Chloé » est UNE
# personne. Ses photos suivantes partent d'une photo existante du profil : même visage,
# même lieu (on se photographie toujours au même endroit), mais pose légèrement
# différente, car personne ne reprend exactement la même position. Généré d'après le
# seul texte, chaque nouveau « Chloé » serait une autre femme dans un autre décor.
PERSONA_INSTRUCTION = (
    "The image shows a FICTIONAL ADULT person. Create a NEW photo of this exact same person"
    " (same face, hair, skin tone and body) in the same place: same room, same background,"
    " same decor, same light and same camera distance, as if taken a few minutes later."
    " The pose must be slightly different and natural (head angle, arms, hands, weight on"
    " the other leg), never an exact copy and never a dramatic change. Full body, feet"
    " visible, warm genuine smile, face fully visible. Person description: "
)
PERSONA_SCENE_INSTRUCTION = (
    "The image shows an empty product photography setting with NO person. Create a NEW"
    " photo of the same place: same surface, same decor, same light, with a very slightly"
    " different camera angle or framing, still with NO person, no hands and no item."
    " Setting description: "
)


class MannequinError(ValueError):
    """Création refusée ou impossible ; le message se montre tel quel."""


async def resolve_create_mannequin(
    pool: asyncpg.Pool, store: ImageStore, client_factory: ClientFactory, label: str,
    description: str, gender: str, template_id: int | None = None,
    anchor: bytes | None = None,
) -> repo.ReferenceRow:  # fmt: skip
    """Crée une photo de mannequin ; `anchor` = photo du même profil à prolonger."""
    text = description.strip()
    if gender not in GENDERS:
        raise MannequinError("genre : femme, homme ou neutre")
    if not 3 <= len(text) <= MAX_DESCRIPTION:
        raise MannequinError(f"la description doit faire de 3 à {MAX_DESCRIPTION} caractères")
    if not label.strip():
        raise MannequinError("donnez un nom au mannequin")
    async with pool.acquire() as conn:
        providers = [
            p for n in await db_get_order(conn, "image") if (p := await db_get_provider(conn, n))
        ]
    if not providers:
        raise MannequinError(
            "aucun fournisseur pour la génération d'images : réglez l'ordre sur la page"
            " Fournisseurs"
        )
    failures = []
    # Aucune connexion tenue pendant l'appel au modèle (jusqu'à deux minutes).
    for settings in providers:
        try:
            client = await client_factory(settings)
            if anchor is not None:
                persona = PERSONA_SCENE_INSTRUCTION if gender == "neutre" else PERSONA_INSTRUCTION
                raw = await client.edit_image(persona + text, [ImageInput(anchor)])
            else:
                # Le genre choisi est dit explicitement au modèle, avant la description.
                frame = SCENE_FRAME if gender == "neutre" else FRAME + _GENDER_EN[gender]
                raw = await client.generate_image(frame + text)
        except ProviderError as exc:
            failures.append(f"{settings.name} : {exc.kind.value} — {exc.detail}")
            continue
        reference = await resolve_add_reference(pool, store, label, raw, gender, template_id)
        log.info("mannequin_cree", reference_id=reference.id, fournisseur=settings.name)
        return reference
    raise MannequinError(
        "aucun fournisseur n'a produit le mannequin (" + " ; ".join(failures) + ")"
    )
