"""Choix du mannequin d'un article par sa catégorie (décision de Gael, 23 décembre 2026).

L'IA ne choisit PAS le mannequin : elle catégorise, et l'atelier en déduit le profil par
une règle fixe et vérifiable. On part de la catégorie de l'article et on remonte vers ses
parents jusqu'au premier profil associé (une catégorie n'a qu'un profil ; une catégorie
plus précise peut avoir le sien). Le mode suit le profil : une personne → photo portée,
une mise en scène « neutre » → article posé (le travailleur lit le genre du profil).

Pas de repli sur le mannequin par défaut du genre : si rien ne correspond, on s'arrête,
la raison est rendue (affichée et journalisée). Gael garde le choix manuel.
"""

from __future__ import annotations

from dataclasses import dataclass

from atelier.candidates.repository import _Conn
from atelier.images import repository as repo
from atelier.images.mannequins import MannequinError

MAX_CLIMB = 20  # garde contre une boucle dans l'arbre (l'arbre est borné bien avant)


@dataclass(frozen=True)
class MannequinPick:
    reference: repo.ReferenceRow | None
    reason: str  # pourquoi ce choix, ou pourquoi aucun : montrable tel quel

    @property
    def mode(self) -> str | None:
        if self.reference is None:
            return None
        return "posé" if self.reference.gender == "neutre" else "porté"


async def db_profile_photo(conn: _Conn, template_id: int) -> repo.ReferenceRow | None:
    """Photo qui représente le profil : sa photo par défaut s'il en a une, sinon la plus
    ancienne. Sert de mannequin aux photos portées ET de base aux nouvelles photos du
    profil : une seule règle, pour que les deux montrent la même personne."""
    row = await conn.fetchrow(
        "SELECT * FROM reference_photos WHERE template_id = $1"
        " ORDER BY is_default DESC, id LIMIT 1",
        template_id,
    )
    return repo._reference(row) if row else None


async def db_category_path(conn: _Conn, category_id: int) -> list[tuple[int, str]]:
    """De la catégorie à la racine : [(id, libellé), …] ; vide si elle n'existe pas."""
    chain: list[tuple[int, str]] = []
    current: int | None = category_id
    while current is not None and len(chain) < MAX_CLIMB:
        row = await conn.fetchrow("SELECT label, parent_id FROM categories WHERE id = $1", current)
        if row is None:
            break
        chain.append((current, row["label"]))
        current = row["parent_id"]
    return chain


def path_label(chain: list[tuple[int, str]]) -> str:
    return " > ".join(label for _, label in reversed(chain))


async def db_pick_for_candidate(conn: _Conn, candidate_id: int) -> MannequinPick:
    category_id = await conn.fetchval(
        "SELECT category_id FROM candidates WHERE id = $1", candidate_id
    )
    if category_id is None:
        return MannequinPick(None, "article non classé : aucun mannequin choisi")
    chain = await db_category_path(conn, category_id)
    where = path_label(chain)
    for cid, label in chain:  # du plus précis au plus général
        row = await conn.fetchrow(
            "SELECT t.id, t.name FROM mannequin_template_categories m"
            " JOIN mannequin_templates t ON t.id = m.template_id WHERE m.category_id = $1",
            cid,
        )
        if row is None:
            continue
        photo = await db_profile_photo(conn, row["id"])
        if photo is None:
            return MannequinPick(None, f"le profil {row['name']} (pour {label}) n'a aucune photo")
        mode = "posé" if photo.gender == "neutre" else "porté"
        return MannequinPick(photo, f"{row['name']} pour {where} ({mode})")
    return MannequinPick(None, f"aucun mannequin pour {where}")


async def db_template_categories(conn: _Conn) -> dict[int, list[int]]:
    rows = await conn.fetch(
        "SELECT template_id, category_id FROM mannequin_template_categories ORDER BY category_id"
    )
    out: dict[int, list[int]] = {}
    for r in rows:
        out.setdefault(r["template_id"], []).append(r["category_id"])
    return out


async def db_set_template_categories(
    conn: _Conn, template_id: int, category_ids: list[int]
) -> None:
    """Remplace les catégories du profil. Refuse une catégorie déjà prise par un autre
    profil : « un seul profil par catégorie », la précision se fait par sous-catégorie."""
    async with conn.transaction():
        if not await conn.fetchval(
            "SELECT 1 FROM mannequin_templates WHERE id = $1 FOR UPDATE", template_id
        ):
            raise MannequinError(f"modèle n° {template_id} introuvable")
        taken = await conn.fetch(
            "SELECT c.label, t.name FROM mannequin_template_categories m"
            " JOIN categories c ON c.id = m.category_id"
            " JOIN mannequin_templates t ON t.id = m.template_id"
            " WHERE m.category_id = ANY($1::bigint[]) AND m.template_id <> $2",
            category_ids, template_id,
        )  # fmt: skip
        if taken:
            which = ", ".join(f"{r['label']} ({r['name']})" for r in taken)
            raise MannequinError(f"catégorie déjà associée à un autre profil : {which}")
        known = await conn.fetchval(
            "SELECT count(*) FROM categories WHERE id = ANY($1::bigint[])", category_ids
        )
        if known != len(set(category_ids)):
            raise MannequinError("catégorie inconnue")
        await conn.execute(
            "DELETE FROM mannequin_template_categories WHERE template_id = $1", template_id
        )
        await conn.executemany(
            "INSERT INTO mannequin_template_categories (category_id, template_id) VALUES ($1, $2)",
            [(c, template_id) for c in sorted(set(category_ids))],
        )
