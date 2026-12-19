"""Capteurs : création, jeton affiché une fois, régénération, désactivation, authentification."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import asyncpg
import structlog

from atelier.candidates import repository as repo
from atelier.connectors.tokens import CAPTURE_TOKEN_PREFIX, new_token, token_hash

log = structlog.get_logger(__name__)

MAX_NAME_CHARS = 100
_DISPLAY_PREFIX_CHARS = len(CAPTURE_TOKEN_PREFIX) + 4


class CapturerError(ValueError):
    """Erreur de saisie, au message montrable tel quel."""


class CapturerNotFoundError(LookupError):
    pass


@dataclass(frozen=True)
class CapturerInfo:
    # Volontairement SANS empreinte de jeton : c'est ce qui circule vers les pages.
    id: int
    name: str
    token_prefix: str | None
    has_token: bool
    is_owner: bool
    created_at: datetime
    last_used_at: datetime | None
    disabled_at: datetime | None
    capture_count: int


def _name(raw: str) -> str:
    name = raw.strip()
    if not 1 <= len(name) <= MAX_NAME_CHARS:
        raise CapturerError(f"le nom doit faire de 1 à {MAX_NAME_CHARS} caractères")
    return name


def _new_capture_token() -> tuple[str, bytes, str]:
    raw = new_token(CAPTURE_TOKEN_PREFIX)
    return raw, token_hash(raw), raw[:_DISPLAY_PREFIX_CHARS]


async def resolve_create_capturer(pool: asyncpg.Pool, raw_name: str) -> tuple[int, str]:
    """Rend (identifiant, jeton en clair). Le jeton en clair n'existe QUE dans ce retour."""
    name = _name(raw_name)
    raw, digest, prefix = _new_capture_token()
    try:
        capturer_id = await pool.fetchval(
            "INSERT INTO capturers (name, token_hash, token_prefix) VALUES ($1, $2, $3)"
            " RETURNING id",
            name, digest, prefix,
        )  # fmt: skip
    except asyncpg.UniqueViolationError:
        # Requête isolée, hors transaction : la violation n'avorte rien d'autre. Seul
        # le nom peut entrer en conflit, l'empreinte d'un jeton de 256 bits ne le peut pas.
        raise CapturerError(f"un capteur s'appelle déjà « {name} »") from None
    log.info("capteur_cree", capteur_id=capturer_id, nom=name)
    return int(capturer_id), raw


async def resolve_regenerate_token(pool: asyncpg.Pool, capturer_id: int) -> str:
    """Remplace le jeton : l'ancien cesse de fonctionner dès cette écriture."""
    raw, digest, prefix = _new_capture_token()
    # Un capteur désactivé n'a pas de jeton à régénérer : le régénérer ne doit pas
    # servir de réactivation détournée.
    done = await pool.fetchval(
        "UPDATE capturers SET token_hash = $2, token_prefix = $3"
        " WHERE id = $1 AND disabled_at IS NULL RETURNING 1",
        capturer_id, digest, prefix,
    )  # fmt: skip
    if done is None:
        raise CapturerNotFoundError(capturer_id)
    log.info("capteur_jeton_regenere", capteur_id=capturer_id)
    return raw


async def db_disable_capturer(conn: repo._Conn, capturer_id: int) -> bool:
    # On ne supprime jamais un capteur : ses captures restent à son nom (rémunération).
    done = await conn.fetchval(
        "UPDATE capturers SET disabled_at = coalesce(disabled_at, now()) WHERE id = $1 RETURNING 1",
        capturer_id,
    )
    if done is not None:
        log.info("capteur_desactive", capteur_id=capturer_id)
    return done is not None


_SELECT_CAPTURERS = """
    SELECT c.id, c.name, c.token_prefix, c.token_hash IS NOT NULL AS has_token,
           c.is_owner, c.created_at, c.last_used_at, c.disabled_at,
           (SELECT count(*) FROM candidates k WHERE k.captured_by = c.id) AS capture_count
    FROM capturers c
"""


async def db_list_capturers(conn: repo._Conn) -> list[CapturerInfo]:
    rows = await conn.fetch(
        _SELECT_CAPTURERS + " ORDER BY c.disabled_at IS NOT NULL, lower(c.name)"
    )
    return [CapturerInfo(**dict(r)) for r in rows]


async def db_get_capturer(conn: repo._Conn, capturer_id: int) -> CapturerInfo | None:
    row = await conn.fetchrow(_SELECT_CAPTURERS + " WHERE c.id = $1", capturer_id)
    return CapturerInfo(**dict(row)) if row else None


async def db_authenticate_capturer(conn: repo._Conn, presented: str) -> int | None:
    """Rend le capteur actif porteur de ce jeton, ou None — sans dire pourquoi.

    Jeton inconnu et capteur désactivé donnent le même None : l'appelant ne peut pas
    révéler à un tiers lequel des deux cas s'applique.
    """
    # Recherche par empreinte plutôt que comparaison du jeton : rien en clair en base,
    # et l'index unique rend la recherche directe. La durée ne renseigne pas sur le
    # jeton, puisque c'est l'empreinte (imprévisible) qui est comparée.
    capturer_id = await conn.fetchval(
        "UPDATE capturers SET last_used_at = now()"
        " WHERE token_hash = $1 AND disabled_at IS NULL RETURNING id",
        token_hash(presented),
    )
    return int(capturer_id) if capturer_id is not None else None


async def db_get_owner_id(conn: repo._Conn) -> int:
    owner_id = await conn.fetchval("SELECT id FROM capturers WHERE is_owner")
    if owner_id is None:
        # La migration 0010 le crée : son absence est une base abîmée, pas un cas normal.
        raise RuntimeError("capteur propriétaire introuvable (migration 0010 non appliquée ?)")
    return int(owner_id)


async def resolve_seed_owner_token(pool: asyncpg.Pool, raw: str | None) -> None:
    """Donne au capteur propriétaire le jeton statique d'origine, une seule fois.

    Le raccourci du téléphone de Gael doit continuer à marcher sans reconfiguration.
    L'amorçage n'a lieu que tant que le propriétaire n'a AUCUN jeton : réécrire à
    chaque démarrage ressusciterait un jeton que Gael a régénéré pour le révoquer.
    """
    if not raw:
        return
    digest = token_hash(raw)
    seeded = await pool.fetchval(
        "UPDATE capturers SET token_hash = $1 WHERE is_owner AND token_hash IS NULL RETURNING id",
        digest,
    )
    if seeded is not None:
        log.info("capteur_proprietaire_amorce", capteur_id=seeded)
        return
    current = await pool.fetchval("SELECT token_hash FROM capturers WHERE is_owner")
    if current != digest:
        # Pas une erreur : le jeton a été régénéré depuis l'écran. La variable n'est
        # plus lue, on le dit pour qu'elle ne soit pas crue encore active.
        log.info("jeton_capture_env_ignore", raison="jeton du propriétaire déjà attribué")
