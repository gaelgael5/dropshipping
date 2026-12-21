from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import asyncpg
from asyncpg.pool import PoolConnectionProxy

_Conn = asyncpg.Connection | PoolConnectionProxy


@dataclass(frozen=True)
class PhotoRow:
    id: int
    candidate_id: int
    kind: str
    file_path: str
    width: int
    height: int
    created_at: datetime


@dataclass(frozen=True)
class ReferenceRow:
    id: int
    label: str
    file_path: str
    width: int
    height: int
    is_default: bool
    created_at: datetime
    gender: str | None = None  # « femme » ou « homme » ; None : pas encore renseigné
    template_id: int | None = None  # modèle de génération qui l'a produit ; None : à la main


def _returned(row: asyncpg.Record | None) -> asyncpg.Record:
    # INSERT ... RETURNING rend toujours une ligne ; l'absence serait une panne.
    if row is None:
        raise RuntimeError("INSERT ... RETURNING n'a rendu aucune ligne")
    return row


def _photo(r: asyncpg.Record) -> PhotoRow:
    return PhotoRow(
        r["id"], r["candidate_id"], r["kind"], r["file_path"], r["width"], r["height"],
        r["created_at"],
    )  # fmt: skip


def _reference(r: asyncpg.Record) -> ReferenceRow:
    return ReferenceRow(
        r["id"], r["label"], r["file_path"], r["width"], r["height"], r["is_default"],
        r["created_at"], r["gender"], r["template_id"],
    )  # fmt: skip


async def db_candidate_exists(conn: _Conn, candidate_id: int) -> bool:
    return bool(await conn.fetchval("SELECT 1 FROM candidates WHERE id = $1", candidate_id))


async def db_insert_candidate_photo(
    conn: _Conn, candidate_id: int, kind: str, file_path: str, width: int, height: int
) -> PhotoRow:
    row = await conn.fetchrow(
        "INSERT INTO candidate_photos (candidate_id, kind, file_path, width, height)"
        " VALUES ($1, $2, $3, $4, $5) RETURNING *",
        candidate_id, kind, file_path, width, height,
    )  # fmt: skip
    return _photo(_returned(row))


async def db_list_candidate_photos(conn: _Conn, candidate_id: int) -> list[PhotoRow]:
    rows = await conn.fetch(
        "SELECT * FROM candidate_photos WHERE candidate_id = $1 ORDER BY id", candidate_id
    )
    return [_photo(r) for r in rows]


async def db_delete_candidate_photo(conn: _Conn, photo_id: int) -> PhotoRow | None:
    row = await conn.fetchrow("DELETE FROM candidate_photos WHERE id = $1 RETURNING *", photo_id)
    return _photo(row) if row else None


async def db_insert_reference(
    conn: _Conn, label: str, file_path: str, width: int, height: int,
    gender: str | None = None, template_id: int | None = None,
) -> ReferenceRow:  # fmt: skip
    # La première référence déposée devient celle par défaut : sans cela, la
    # génération n'aurait aucune référence tant qu'on n'a pas pensé à en désigner une.
    row = await conn.fetchrow(
        "INSERT INTO reference_photos"
        " (label, file_path, width, height, gender, template_id, is_default)"
        " VALUES ($1, $2, $3, $4, $5, $6,"
        # Premier mannequin d'un genre : il devient le défaut de CE genre (un défaut
        # par genre, décision du 21 décembre 2026). Sans genre, jamais par défaut.
        "         $5::text IS NOT NULL AND NOT EXISTS"
        "         (SELECT 1 FROM reference_photos WHERE is_default AND gender = $5))"
        " RETURNING *",
        label, file_path, width, height, gender, template_id,
    )  # fmt: skip
    return _reference(_returned(row))


async def db_list_references(conn: _Conn) -> list[ReferenceRow]:
    rows = await conn.fetch("SELECT * FROM reference_photos ORDER BY id DESC")
    return [_reference(r) for r in rows]


async def db_get_default_reference(conn: _Conn, gender: str | None) -> ReferenceRow | None:
    """Mannequin par défaut pour un article de ce genre.

    Article neutre : la mise en scène neutre par défaut, jamais une personne. Article
    femme ou homme : le défaut de ce genre, à défaut celui de l'autre. Article mixte ou
    sans genre : le défaut femme, à défaut le défaut homme (l'atelier vend surtout de la
    mode femme ; repli volontaire, documenté au ticket). Une personne n'est jamais
    remplacée par une mise en scène, ni l'inverse.
    """
    wanted = ["neutre"] if gender == "neutre" else ["femme", "homme"]
    row = await conn.fetchrow(
        "SELECT * FROM reference_photos WHERE is_default AND gender = ANY($2::text[])"
        " ORDER BY gender = $1 DESC, gender = 'femme' DESC LIMIT 1",
        gender, wanted,
    )  # fmt: skip
    return _reference(row) if row else None


async def db_set_default_reference(conn: _Conn, reference_id: int) -> bool:
    """Désigne le défaut de SON genre ; refuse (False) un mannequin introuvable ou sans genre."""
    # Une seule transaction : retirer l'ancien défaut du même genre et poser le nouveau
    # (l'index partiel par genre refuserait deux défauts du même genre à la fois).
    async with conn.transaction():
        gender = await conn.fetchval(
            "SELECT gender FROM reference_photos WHERE id = $1 FOR UPDATE", reference_id
        )
        if gender is None:
            return False
        await conn.execute(
            "UPDATE reference_photos SET is_default = false WHERE is_default AND gender = $1",
            gender,
        )
        await conn.execute(
            "UPDATE reference_photos SET is_default = true WHERE id = $1", reference_id
        )
    return True


async def db_set_reference_gender(conn: _Conn, reference_id: int, gender: str) -> bool:
    # Changer de genre fait perdre le statut de défaut (il valait pour l'ancien genre) ;
    # le mannequin devient le défaut du nouveau genre si celui-ci n'en a pas.
    async with conn.transaction():
        done = await conn.fetchval(
            "UPDATE reference_photos SET is_default = false, gender = $2"
            " WHERE id = $1 RETURNING 1",
            reference_id, gender,
        )  # fmt: skip
        if done is None:
            return False
        await conn.execute(
            "UPDATE reference_photos SET is_default = true WHERE id = $1"
            " AND NOT EXISTS (SELECT 1 FROM reference_photos WHERE is_default AND gender = $2)",
            reference_id, gender,
        )  # fmt: skip
    return True


async def db_rename_reference(conn: _Conn, reference_id: int, label: str) -> bool:
    done = await conn.fetchval(
        "UPDATE reference_photos SET label = $2 WHERE id = $1 RETURNING 1", reference_id, label
    )
    return done is not None
