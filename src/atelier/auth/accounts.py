"""Comptes de l'interface, sessions et connexions en cours."""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime

import asyncpg
import structlog

from atelier.auth.oidc import Identity
from atelier.candidates.repository import _Conn

log = structlog.get_logger(__name__)

SESSION_DAYS = 7
LOGIN_REQUEST_TTL_S = 600  # le temps de taper son mot de passe chez le fournisseur
ROLES = ("gerant", "freelance", "en_attente", "refuse")


class AccountError(ValueError):
    """Décision refusée, au message montrable tel quel."""


@dataclass(frozen=True)
class Account:
    id: int
    role: str
    capturer_id: int | None
    email: str | None
    display_name: str | None

    @property
    def label(self) -> str:
        return self.display_name or self.email or f"compte n° {self.id}"


@dataclass(frozen=True)
class AccountRow:
    id: int
    role: str
    capturer_id: int | None
    capturer_name: str | None
    email: str | None
    email_verified: bool
    display_name: str | None
    created_at: datetime
    last_login_at: datetime | None


def _digest(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8")).digest()


_ACCOUNT = "SELECT id, role, capturer_id, email, display_name FROM accounts"


async def resolve_login(pool: asyncpg.Pool, who: Identity, admin_email: str) -> Account:
    """Retrouve (ou crée) le compte de cette identité, et décide de son rôle."""
    # Le gérant est désigné par un email VÉRIFIÉ chez le fournisseur : un email non
    # vérifié permettrait à n'importe qui de se déclarer gérant (standard §4).
    is_admin = who.email_verified and who.email == admin_email.strip().lower()
    async with pool.acquire() as conn, conn.transaction():
        # Ancrage sur (émetteur, sujet) : un changement d'email chez le fournisseur
        # retrouve le même compte, et ses droits.
        row = await conn.fetchrow(
            "INSERT INTO accounts (issuer, subject, email, email_verified, display_name,"
            " role, last_login_at, decided_at)"
            " VALUES ($1, $2, $3, $4, $5, CASE WHEN $6 THEN 'gerant' ELSE 'en_attente' END,"
            "         now(), CASE WHEN $6 THEN now() END)"
            " ON CONFLICT (issuer, subject) DO UPDATE SET email = $3, email_verified = $4,"
            "   display_name = $5, last_login_at = now(),"
            # Promotion seulement depuis « en attente » : un compte refusé ou freelance ne
            # devient pas gérant par une modification de son email chez le fournisseur.
            "   role = CASE WHEN $6 AND accounts.role = 'en_attente' THEN 'gerant'"
            "               ELSE accounts.role END"
            " RETURNING id, role, capturer_id, email, display_name",
            who.issuer, who.subject, who.email, who.email_verified, who.name, is_admin,
        )  # fmt: skip
    if row is None:  # INSERT ... ON CONFLICT DO UPDATE rend toujours une ligne
        raise RuntimeError("compte introuvable après écriture")
    account = Account(**dict(row))
    log.info("connexion", compte=account.id, role=account.role)
    return account


async def db_create_session(conn: _Conn, account_id: int) -> str:
    token = secrets.token_urlsafe(32)
    await conn.execute(
        "INSERT INTO sessions (token_hash, account_id, expires_at)"
        " VALUES ($1, $2, now() + make_interval(days => $3))",
        _digest(token), account_id, SESSION_DAYS,
    )  # fmt: skip
    return token


async def db_session_account(conn: _Conn, token: str) -> Account | None:
    row = await conn.fetchrow(
        "SELECT a.id, a.role, a.capturer_id, a.email, a.display_name"
        "  FROM sessions s JOIN accounts a ON a.id = s.account_id"
        " WHERE s.token_hash = $1 AND s.expires_at > now()",
        _digest(token),
    )
    return Account(**dict(row)) if row else None


async def db_delete_session(conn: _Conn, token: str) -> None:
    await conn.execute("DELETE FROM sessions WHERE token_hash = $1", _digest(token))


async def db_save_login_request(
    conn: _Conn, state: str, nonce: str, verifier: str, return_to: str
) -> None:
    # Ménage au passage : une connexion abandonnée ne laisse rien au-delà de sa durée.
    await conn.execute(
        "DELETE FROM login_requests WHERE created_at < now() - make_interval(secs => $1)",
        LOGIN_REQUEST_TTL_S,
    )
    await conn.execute(
        "INSERT INTO login_requests (state_hash, nonce, code_verifier, return_to)"
        " VALUES ($1, $2, $3, $4)",
        _digest(state), nonce, verifier, return_to,
    )  # fmt: skip


async def db_take_login_request(conn: _Conn, state: str) -> tuple[str, str, str] | None:
    """(nonce, vérificateur, retour) d'une connexion en cours ; usage unique."""
    row = await conn.fetchrow(
        "DELETE FROM login_requests WHERE state_hash = $1"
        " AND created_at > now() - make_interval(secs => $2)"
        " RETURNING nonce, code_verifier, return_to",
        _digest(state), LOGIN_REQUEST_TTL_S,
    )  # fmt: skip
    return (row["nonce"], row["code_verifier"], row["return_to"]) if row else None


async def db_list_accounts(conn: _Conn) -> list[AccountRow]:
    rows = await conn.fetch(
        "SELECT a.id, a.role, a.capturer_id, k.name AS capturer_name, a.email,"
        "       a.email_verified, a.display_name, a.created_at, a.last_login_at"
        "  FROM accounts a LEFT JOIN capturers k ON k.id = a.capturer_id"
        " ORDER BY a.role = 'en_attente' DESC, a.created_at DESC"
    )
    return [AccountRow(**dict(r)) for r in rows]


async def _decidable(conn: _Conn, account_id: int) -> str:
    role = await conn.fetchval("SELECT role FROM accounts WHERE id = $1 FOR UPDATE", account_id)
    if role is None:
        raise AccountError("compte introuvable")
    # Le gérant n'est jamais modifié depuis la page : se retirer soi-même son accès
    # fermerait l'atelier sans autre porte (il se désigne par ATELIER_ADMIN_EMAIL).
    if role == "gerant":
        raise AccountError("le compte gérant ne se modifie pas depuis cette page")
    return str(role)


async def resolve_accept_freelance(pool: asyncpg.Pool, account_id: int, capturer_id: int) -> None:
    async with pool.acquire() as conn, conn.transaction():
        await _decidable(conn, account_id)
        usable = await conn.fetchval(
            "SELECT NOT is_owner AND disabled_at IS NULL FROM capturers WHERE id = $1",
            capturer_id,
        )
        if not usable:
            raise AccountError("capteur introuvable, désactivé, ou réservé au gérant")
        try:
            await conn.execute(
                "UPDATE accounts SET role = 'freelance', capturer_id = $2, decided_at = now()"
                " WHERE id = $1",
                account_id, capturer_id,
            )  # fmt: skip
        except asyncpg.UniqueViolationError:
            raise AccountError("ce capteur est déjà relié à un autre compte") from None
    log.info("compte_accepte", compte=account_id, capteur=capturer_id)


async def resolve_refuse(pool: asyncpg.Pool, account_id: int) -> None:
    """Refuse ou retire l'accès : le compte ne voit plus rien, ses sessions tombent."""
    async with pool.acquire() as conn, conn.transaction():
        await _decidable(conn, account_id)
        await conn.execute(
            "UPDATE accounts SET role = 'refuse', capturer_id = NULL, decided_at = now()"
            " WHERE id = $1",
            account_id,
        )
        # Les sessions ouvertes sont coupées tout de suite, pas à leur expiration.
        await conn.execute("DELETE FROM sessions WHERE account_id = $1", account_id)
    log.info("compte_refuse", compte=account_id)
