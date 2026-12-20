"""Filtre d'accès : chaque requête passe ici avant d'atteindre une route.

REFUS PAR DÉFAUT. Une route n'est ouverte sans session, ou à un freelance, que si elle
figure explicitement dans les listes ci-dessous ; toute autre route — y compris une
route ajoutée plus tard et oubliée ici — est réservée au gérant. L'inverse (ouvrir par
défaut, fermer au cas par cas) exposerait sur Internet chaque oubli.
"""

from __future__ import annotations

import re
from urllib.parse import quote

import structlog
from starlette.requests import HTTPConnection
from starlette.responses import PlainTextResponse, RedirectResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from atelier.auth.accounts import Account, db_session_account

log = structlog.get_logger(__name__)

SESSION_COOKIE = "atelier_session"
LOGIN_PATH = "/auth/login"
WAITING_PATH = "/auth/attente"

_Rule = tuple[frozenset[str], re.Pattern[str]]


def _rules(*pairs: tuple[str, str]) -> tuple[_Rule, ...]:
    return tuple((frozenset(m.split()), re.compile(p)) for m, p in pairs)


# Sans session. Ces routes sont appelées par des machines qui s'authentifient
# AUTREMENT (jeton de capteur, clé d'API ou jeton OAuth, vérifiés par la route
# elle-même), ou ne portent rien de privé. Les méthodes sont listées : une méthode
# non prévue sur un chemin ouvert reste fermée.
PUBLIC = _rules(
    ("GET", r"/api/health"),
    ("GET HEAD", r"/static/.+"),
    ("POST OPTIONS", r"/api/capture"),  # extension et raccourci : jeton de capteur
    ("POST OPTIONS", r"/api/pages"),  # extension : jeton de capteur
    ("GET POST DELETE", r"/mcp"),  # agent : clé d'API ou jeton OAuth
    ("POST", r"/oauth/token"),
    ("POST", r"/oauth/register"),
    ("GET", r"/\.well-known/oauth-[a-z-]+(/mcp)?"),
    ("POST", r"/api/candidates/[0-9]+/photos"),  # agent : même accréditation que /mcp
    ("GET", r"/api/pushed-pages/[0-9]+/images/[0-9]+"),  # agent : idem
    ("GET", r"/auth/login"),
    ("GET", r"/auth/callback"),
)
# Toute personne connectée, même en attente de validation ou refusée.
ANY_ACCOUNT = _rules(("GET", WAITING_PATH), ("POST", r"/auth/logout"), ("GET", r"/a-propos"))
# Espace du freelance (décision de Gael du 20 décembre 2026 : « son espace seulement »).
FREELANCE = _rules(
    ("GET", r"/extension"),
    ("GET", r"/extension/download"),
    ("GET", r"/moi"),
    ("POST", r"/moi/jeton"),
)


def _match(rules: tuple[_Rule, ...], method: str, path: str) -> bool:
    return any(method in methods and pattern.fullmatch(path) for methods, pattern in rules)


def allowed(account: Account | None, method: str, path: str) -> bool:
    """Décision d'accès, pure : testable route par route."""
    if _match(PUBLIC, method, path):
        return True
    if account is None:
        return False
    if _match(ANY_ACCOUNT, method, path):
        return True
    if account.role == "freelance":
        return _match(FREELANCE, method, path)
    return account.role == "gerant"


def safe_return_to(raw: str | None) -> str:
    """Chemin local de retour après connexion ; tout le reste ramène à l'accueil.

    Une adresse de retour est une entrée de l'utilisateur : « //site.tiers » ou
    « /\\site.tiers » sont lus par les navigateurs comme un autre site, et
    renverraient une personne fraîchement connectée vers une page piégée.
    """
    if not raw or not raw.startswith("/") or raw.startswith("//") or "\\" in raw:
        return "/"
    if any(ord(c) < 0x20 for c in raw):
        return "/"
    return raw


class AccessMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        conn = HTTPConnection(scope)
        method, path = scope["method"], scope["path"]
        account = None
        token = conn.cookies.get(SESSION_COOKIE)
        if token:
            async with conn.app.state.pool.acquire() as db:
                account = await db_session_account(db, token)
        # Le compte est relu en base à CHAQUE requête (pas gardé dans le cookie) : un
        # compte retiré ou rétrogradé perd l'accès à sa requête suivante.
        scope.setdefault("state", {})["account"] = account
        if allowed(account, method, path):
            await self.app(scope, receive, send)
            return
        await self._refuse(conn, account, method, path)(scope, receive, send)

    @staticmethod
    def _refuse(conn: HTTPConnection, account: Account | None, method: str, path: str) -> Response:
        htmx = conn.headers.get("hx-request") == "true"
        if account is None:
            target = path + (f"?{conn.url.query}" if conn.url.query else "")
            login = f"{LOGIN_PATH}?next={quote(target, safe='')}"
            if method == "GET" and not htmx:
                return RedirectResponse(login, status_code=303)
            return PlainTextResponse(
                "Connexion requise.", status_code=401, headers={"HX-Redirect": login}
            )
        if account.role in ("en_attente", "refuse"):
            if method == "GET" and not htmx:
                return RedirectResponse(WAITING_PATH, status_code=303)
            return PlainTextResponse("Compte sans accès.", status_code=403)
        log.info("acces_refuse", compte=account.id, role=account.role, chemin=path)
        return PlainTextResponse("Accès réservé au gérant de l'atelier.", status_code=403)
