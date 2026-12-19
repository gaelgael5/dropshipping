from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

import asyncpg
import structlog

from atelier.candidates import repository as repo
from atelier.candidates.capture_payload import CaptureDetails, IgnoredField
from atelier.candidates.capture_photos import (
    DuplicatePhoto,
    IncomingPhoto,
    PhotoTriage,
    RejectedPhoto,
    resolve_triage_photos,
)
from atelier.candidates.capture_repository import db_fill_captured_details, db_insert_capture_record
from atelier.candidates.link_key import resolve_link_key
from atelier.images.normalize import OUTPUT_SUFFIX
from atelier.images.photos import candidate_dir
from atelier.images.repository import db_insert_candidate_photo
from atelier.images.store import ImageStore

log = structlog.get_logger(__name__)

_MAX_ATTEMPTS = 2


@dataclass(frozen=True)
class AcceptedPhoto:
    index: int
    photo_id: int


@dataclass(frozen=True)
class CaptureResult:
    candidate_id: int
    title: str | None
    created: bool
    first_capturer: str | None = None
    saved_fields: list[str] = field(default_factory=list)
    ignored_fields: list[IgnoredField] = field(default_factory=list)
    accepted_photos: list[AcceptedPhoto] = field(default_factory=list)
    rejected_photos: list[RejectedPhoto] = field(default_factory=list)
    duplicate_photos: list[DuplicatePhoto] = field(default_factory=list)


class _AlreadyKnown(Exception):
    """Interne : annule la transaction quand le lien existe déjà."""


async def resolve_capture_url(pool: asyncpg.Pool, capturer_id: int, raw_url: str) -> CaptureResult:
    """Capture par l'URL seule (formulaire de l'interface, raccourci du téléphone)."""
    return await resolve_capture(pool, None, capturer_id, CaptureDetails(url=raw_url), [])


async def resolve_capture(
    pool: asyncpg.Pool,
    store: ImageStore | None,
    capturer_id: int,
    details: CaptureDetails,
    photos: list[IncomingPhoto],
) -> CaptureResult:
    """Crée la candidate, son lien, ses photos et sa provenance, ou rend celle qui existe.

    Une URL déjà connue ne crée et ne modifie RIEN, photos comprises : l'article
    reste au capteur qui l'a capturé en premier (ticket). Lève InvalidUrlError si
    la chaîne n'est pas une URL ; aucun autre champ ne fait échouer la capture.
    """
    if photos and store is None:
        raise ValueError("des photos sans stockage d'images")
    triage = await resolve_triage_photos(photos)
    async with pool.acquire() as conn:
        key = await resolve_link_key(conn, details.url)
        url = key.url
        # Deux essais : le second ne sert que si le lien existant a été supprimé
        # entre l'échec de l'insertion et sa relecture.
        for _ in range(_MAX_ATTEMPTS):
            try:
                created = await _db_create_capture(
                    conn, store, capturer_id, details, triage, url.original, url.normalized,
                    key.site_id,
                )  # fmt: skip
            except _AlreadyKnown:
                existing = await repo.db_find_candidate_by_link(conn, url.normalized)
                if existing is not None:
                    log.info(
                        "capture_deja_connue", candidate_id=existing.id, capteur_id=capturer_id
                    )
                    return CaptureResult(
                        existing.id, existing.title, created=False,
                        first_capturer=existing.captured_by_name,
                        ignored_fields=details.ignored,
                    )  # fmt: skip
                continue
            log.info(
                "capture_creee",
                candidate_id=created.candidate_id,
                capteur_id=capturer_id,
                site_connu=key.site_id is not None,
                photos_acceptees=len(created.accepted_photos),
                photos_refusees=len(triage.rejected),
                champs_ecartes=[i.field for i in details.ignored],
                adaptateur=details.adapter_name,
                version_adaptateur=details.adapter_version,
            )
            return created
    raise RuntimeError(f"capture instable après {_MAX_ATTEMPTS} essais : {url.normalized}")


async def _db_create_capture(
    conn: repo._Conn,
    store: ImageStore | None,
    capturer_id: int,
    details: CaptureDetails,
    triage: PhotoTriage,
    url: str,
    normalized_url: str,
    site_id: int | None,
) -> CaptureResult:
    # UNE transaction pour tout ce que crée la capture. Si la candidate était
    # validée avant les photos, une coupure entre les deux perdrait les photos pour
    # de bon : le renvoi tomberait sur « déjà connue » et ne créerait plus rien.
    written: list[str] = []
    try:
        async with conn.transaction():
            # Idempotence jouée à l'écriture : on crée, et la contrainte d'unicité du
            # lien tranche. Une lecture préalable laisserait passer deux captures
            # simultanées de la même URL.
            candidate_id = await repo.db_insert_captured_candidate(conn, capturer_id)
            if not await repo.db_insert_captured_link_if_new(
                conn, candidate_id, url, normalized_url, site_id, capturer_id
            ):
                raise _AlreadyKnown
            await db_fill_captured_details(conn, candidate_id, normalized_url, details)
            accepted = []
            for photo in triage.prepared:  # ordre d'envoi : les id suivent cet ordre
                if store is None:  # écarté par resolve_capture ; garde pour le typage
                    raise ValueError("des photos sans stockage d'images")
                relative = await asyncio.to_thread(
                    store.file_save, candidate_dir(candidate_id), photo.image.data, OUTPUT_SUFFIX
                )
                written.append(relative)
                row = await db_insert_candidate_photo(
                    conn, candidate_id, "visuel", relative, photo.image.width, photo.image.height
                )
                accepted.append(AcceptedPhoto(photo.index, row.id))
            await db_insert_capture_record(
                conn, candidate_id, capturer_id, details, triage.rejected
            )
    except BaseException:
        # Transaction annulée : les fichiers déjà écrits ne sont référencés nulle
        # part, on ne les laisse pas sur le volume.
        for relative in written:
            if store is not None:
                await asyncio.to_thread(store.file_delete, relative)
        raise
    return CaptureResult(
        candidate_id, details.title, created=True,
        saved_fields=details.saved_fields(), ignored_fields=details.ignored,
        accepted_photos=accepted, rejected_photos=triage.rejected,
        duplicate_photos=triage.duplicates,
    )  # fmt: skip
