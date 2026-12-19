"""Tri des photos reçues avec une capture : refusées une à une, jamais toutes.

Tout le travail d'image (vérification, normalisation) se fait ICI, avant que la
capture ne prenne une connexion : une transaction ouverte pendant le décodage de
trente images bloquerait la base pour rien.
"""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass

from atelier.images.normalize import (
    MAX_UPLOAD_BYTES,
    InvalidImageError,
    NormalizedImage,
    normalize_image,
)

MAX_PHOTOS = 30


@dataclass(frozen=True)
class IncomingPhoto:
    filename: str
    data: bytes


@dataclass(frozen=True)
class PreparedPhoto:
    index: int  # position dans l'envoi, à partir de 0
    image: NormalizedImage


@dataclass(frozen=True)
class RejectedPhoto:
    index: int
    filename: str
    reason: str

    def as_json(self) -> dict[str, object]:
        return {"index": self.index, "filename": self.filename, "reason": self.reason}


@dataclass(frozen=True)
class DuplicatePhoto:
    index: int
    same_as: int

    def as_json(self) -> dict[str, int]:
        return {"index": self.index, "same_as": self.same_as}


@dataclass
class PhotoTriage:
    prepared: list[PreparedPhoto]
    rejected: list[RejectedPhoto]
    duplicates: list[DuplicatePhoto]


async def resolve_triage_photos(photos: list[IncomingPhoto]) -> PhotoTriage:
    triage = PhotoTriage([], [], [])
    seen: dict[str, int] = {}
    for index, photo in enumerate(photos):
        if index >= MAX_PHOTOS:
            triage.rejected.append(
                RejectedPhoto(index, photo.filename, f"au-delà de {MAX_PHOTOS} photos par capture")
            )
            continue
        # Empreinte des octets REÇUS : deux envois du même fichier sont un doublon,
        # même si la normalisation les rendrait identiques de toute façon.
        digest = hashlib.sha256(photo.data).hexdigest()
        if digest in seen:
            triage.duplicates.append(DuplicatePhoto(index, seen[digest]))
            continue
        if len(photo.data) > MAX_UPLOAD_BYTES:
            limit_mb = MAX_UPLOAD_BYTES // (1024 * 1024)
            triage.rejected.append(
                RejectedPhoto(index, photo.filename, f"trop lourde ({limit_mb} Mo maximum)")
            )
            continue
        try:
            image = await asyncio.to_thread(normalize_image, photo.data)
        except InvalidImageError as exc:
            triage.rejected.append(RejectedPhoto(index, photo.filename, str(exc)))
            continue
        seen[digest] = index
        triage.prepared.append(PreparedPhoto(index, image))
    return triage
