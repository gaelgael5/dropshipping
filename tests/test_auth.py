from __future__ import annotations

import re
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import asyncpg
import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.routing import APIRoute
from pydantic import SecretStr

from atelier.app import create_app
from atelier.auth.access import FREELANCE, PUBLIC, SESSION_COOKIE, safe_return_to
from atelier.auth.oidc import OidcClient
from atelier.config import Settings
from atelier.errors import StartupError
from tests.conftest import gerant_cookies

ISSUER = "https://idp.test/realms/maison"
CLIENT_ID = "atelier-dropshipping"
ADMIN = "gerant@exemple.test"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _jwks() -> dict[str, Any]:
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key(), as_dict=True)
    return {"keys": [{**jwk, "kid": "k1", "use": "sig", "alg": "RS256"}]}


class FakeIdp:
    """Fournisseur d'identité en mémoire : découverte, clés, et un point d'échange
    qui rend l'ID token préparé par le test."""

    def __init__(self) -> None:
        self.claims: dict[str, Any] = {}
        self.key: Any = KEY
        self.algorithm = "RS256"
        self.headers: dict[str, str] = {"kid": "k1"}
        self.exchanged: list[dict[str, str]] = []

    def token(self, nonce: str) -> str:
        now = int(time.time())
        claims = {"iss": ISSUER, "aud": CLIENT_ID, "sub": "sub-1", "iat": now,
                  "exp": now + 300, "nonce": nonce, "email": ADMIN, "email_verified": True,
                  "name": "Gael", **self.claims}  # fmt: skip
        claims = {k: v for k, v in claims.items() if v is not None}
        return jwt.encode(claims, self.key, algorithm=self.algorithm, headers=self.headers)

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/.well-known/openid-configuration"):
            return httpx.Response(200, json={
                "issuer": ISSUER, "authorization_endpoint": f"{ISSUER}/auth",
                "token_endpoint": f"{ISSUER}/token", "jwks_uri": f"{ISSUER}/certs",
            })  # fmt: skip
        if path.endswith("/certs"):
            return httpx.Response(200, json=_jwks())
        if path.endswith("/token"):
            form = dict(parse_qs(request.content.decode()))
            sent = {k: v[0] for k, v in form.items()}
            self.exchanged.append(sent)
            return httpx.Response(200, json={"id_token": self.token(self.nonce)})
        return httpx.Response(404)

    nonce = ""


@pytest.fixture
def idp() -> FakeIdp:
    return FakeIdp()


def _settings(tmp_path: Path, **extra: Any) -> Settings:
    return Settings(
        database_url=SecretStr("postgresql://u:p@h/atelier"), images_root=tmp_path,
        secrets_key=SecretStr("ab" * 32), oidc_issuer=ISSUER, oidc_client_id=CLIENT_ID,
        oidc_client_secret=SecretStr("secret-client"), admin_email=ADMIN,
        public_url="https://drp.test", **extra,
    )  # fmt: skip


@pytest.fixture
async def app_and_client(
    tmp_path: Path, migrated_pool: asyncpg.Pool, idp: FakeIdp
) -> AsyncIterator[tuple[Any, httpx.AsyncClient]]:
    app = create_app(_settings(tmp_path), migrated_pool)
    http = httpx.AsyncClient(transport=httpx.MockTransport(idp.handler))
    app.state.oidc = OidcClient(ISSUER, CLIENT_ID, SecretStr("secret-client"), http)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://drp.test"
    ) as c:
        yield app, c


@pytest.fixture
def client(app_and_client: tuple[Any, httpx.AsyncClient]) -> httpx.AsyncClient:
    return app_and_client[1]


async def _login(client: httpx.AsyncClient, idp: FakeIdp, next_path: str = "/") -> httpx.Response:
    start = await client.get("/auth/login", params={"next": next_path})
    assert start.status_code == 303
    query = parse_qs(urlsplit(start.headers["location"]).query)
    assert query["code_challenge_method"] == ["S256"] and query["scope"] == ["openid email profile"]
    assert query["redirect_uri"] == ["https://drp.test/auth/callback"]
    idp.nonce = query["nonce"][0]
    return await client.get("/auth/callback", params={"code": "c1", "state": query["state"][0]})


async def test_full_login_admin_becomes_gerant_with_secure_session(
    client: httpx.AsyncClient, idp: FakeIdp, migrated_pool: asyncpg.Pool
) -> None:
    assert (await client.get("/secrets")).status_code == 303  # pas encore connecté
    back = await _login(client, idp, "/secrets?onglet=1")
    assert back.status_code == 303 and back.headers["location"] == "/secrets?onglet=1"
    cookie = back.headers["set-cookie"]
    assert "HttpOnly" in cookie and "Secure" in cookie and "samesite=lax" in cookie.lower()
    assert (await client.get("/secrets")).status_code == 200
    assert idp.exchanged[0]["code_verifier"] and idp.exchanged[0]["client_secret"]
    row = await migrated_pool.fetchrow("SELECT role, issuer, subject FROM accounts")
    assert tuple(row) == ("gerant", ISSUER, "sub-1")
    token = client.cookies[SESSION_COOKIE]
    stored = await migrated_pool.fetchval("SELECT token_hash FROM sessions")
    assert token.encode() != stored  # seule l'empreinte est en base


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"iss": "https://autre.test"}, "InvalidIssuer"),
        ({"aud": "autre-client"}, "InvalidAudience"),
        ({"exp": int(time.time()) - 3600}, "ExpiredSignature"),
        ({"nonce": "rejoue"}, "nonce"),
        ({"sub": None}, "MissingRequiredClaim"),
    ],
)
async def test_bad_id_token_is_refused_without_session(
    client: httpx.AsyncClient, idp: FakeIdp, migrated_pool: asyncpg.Pool,
    change: dict[str, Any], reason: str,
) -> None:  # fmt: skip
    idp.claims = change
    back = await _login(client, idp)
    assert back.status_code == 400 and reason in back.text
    assert SESSION_COOKIE not in client.cookies
    assert await migrated_pool.fetchval("SELECT count(*) FROM accounts") == 0


async def test_token_signed_by_unknown_key_or_symmetric_algorithm_is_refused(
    client: httpx.AsyncClient, idp: FakeIdp
) -> None:
    idp.key = OTHER_KEY
    assert (await _login(client, idp)).status_code == 400
    # HS256 signé avec le secret client, que l'atelier connaît : ne doit jamais passer.
    idp.key, idp.algorithm = "secret-client", "HS256"
    assert (await _login(client, idp)).status_code == 400
    assert SESSION_COOKIE not in client.cookies


async def test_unknown_or_replayed_state_is_refused(
    client: httpx.AsyncClient, idp: FakeIdp
) -> None:
    bad = await client.get("/auth/callback", params={"code": "c", "state": "forge"})
    assert bad.status_code == 400 and "expiré" in bad.text
    start = await client.get("/auth/login")
    query = parse_qs(urlsplit(start.headers["location"]).query)
    idp.nonce = query["nonce"][0]
    params = {"code": "c", "state": query["state"][0]}
    assert (await client.get("/auth/callback", params=params)).status_code == 303
    assert (await client.get("/auth/callback", params=params)).status_code == 400


async def test_provider_error_on_return_is_refused(client: httpx.AsyncClient) -> None:
    start = await client.get("/auth/login")
    state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
    back = await client.get("/auth/callback", params={"error": "access_denied", "state": state})
    assert back.status_code == 400 and SESSION_COOKIE not in client.cookies


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("/candidates/3?x=1", "/candidates/3?x=1"), ("//evil.test", "/"),
     ("/\\evil.test", "/"), ("https://evil.test", "/"), (None, "/"), ("/a\nb", "/")],
)  # fmt: skip
def test_return_to_only_local_paths(raw: str | None, expected: str) -> None:
    assert safe_return_to(raw) == expected


async def test_unverified_admin_email_stays_pending_then_promoted_once_verified(
    client: httpx.AsyncClient, idp: FakeIdp, migrated_pool: asyncpg.Pool
) -> None:
    idp.claims = {"email_verified": None}
    back = await _login(client, idp)
    assert back.headers["location"] == "/auth/attente"
    assert await migrated_pool.fetchval("SELECT role FROM accounts") == "en_attente"
    assert (await client.get("/")).headers["location"] == "/auth/attente"
    assert "Gael doit valider" in (await client.get("/auth/attente")).text
    idp.claims = {"email_verified": True}
    await _login(client, idp)
    assert await migrated_pool.fetchval("SELECT role FROM accounts") == "gerant"


async def test_email_change_finds_same_account_by_subject(
    client: httpx.AsyncClient, idp: FakeIdp, migrated_pool: asyncpg.Pool
) -> None:
    await _login(client, idp)
    idp.claims = {"email": "nouvelle@exemple.test"}
    await _login(client, idp)
    rows = await migrated_pool.fetch("SELECT role, email FROM accounts")
    assert [tuple(r) for r in rows] == [("gerant", "nouvelle@exemple.test")]


async def test_stranger_is_pending_and_sees_nothing(
    client: httpx.AsyncClient, idp: FakeIdp, migrated_pool: asyncpg.Pool
) -> None:
    idp.claims = {"sub": "sub-2", "email": "inconnu@exemple.test"}
    await _login(client, idp)
    for path in ("/", "/secrets", "/moi", "/extension", "/comptes"):
        assert (await client.get(path)).headers.get("location") == "/auth/attente"
    assert (await client.post("/capturers", data={"name": "x"})).status_code == 403


async def test_logout_kills_server_session(
    client: httpx.AsyncClient, idp: FakeIdp, migrated_pool: asyncpg.Pool
) -> None:
    await _login(client, idp)
    token = client.cookies[SESSION_COOKIE]
    assert (await client.post("/auth/logout")).status_code == 200
    assert await migrated_pool.fetchval("SELECT count(*) FROM sessions") == 0
    # Le jeton rejoué après déconnexion n'ouvre plus rien.
    client.cookies.set(SESSION_COOKIE, token)
    assert (await client.get("/secrets")).status_code == 303


def _api_routes(routes: list[Any]) -> list[APIRoute]:
    # Les routeurs inclus sont enveloppés : on descend jusqu'aux routes réelles, pour
    # que le test voie TOUTES les routes, y compris celles absentes du schéma OpenAPI.
    found: list[APIRoute] = []
    for route in routes:
        if isinstance(route, APIRoute):
            found.append(route)
        elif hasattr(route, "original_router"):
            found.extend(_api_routes(route.original_router.routes))
    return found


def _concrete(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "1", path)


async def test_every_route_is_closed_without_session_except_declared_public(
    app_and_client: tuple[Any, httpx.AsyncClient],
) -> None:
    app, client = app_and_client
    checked = 0
    for route in _api_routes(app.routes):
        for method in route.methods:
            path = _concrete(route.path)
            if any(method in m and p.fullmatch(path) for m, p in PUBLIC):
                continue
            response = await client.request(method, path)
            # Refus AVANT la route : redirection vers la connexion ou 401, jamais autre chose.
            assert response.status_code in (303, 401), (method, path, response.status_code)
            if response.status_code == 303:
                assert response.headers["location"].startswith("/auth/login?next=")
            checked += 1
    assert checked > 50


def test_public_and_freelance_lists_are_exactly_the_intended_ones() -> None:
    # Toute ouverture supplémentaire doit être une décision, donc casser ce test.
    assert len(PUBLIC) == 12 and len(FREELANCE) == 4


async def test_machine_routes_still_reach_their_own_auth_without_session(
    client: httpx.AsyncClient,
) -> None:
    # Sans session, l'appel arrive jusqu'à la route, qui exige SA propre accréditation.
    assert (await client.post("/api/capture", json={"url": "https://a.test/x"})).status_code == 401
    assert (await client.post("/mcp", json={})).status_code == 401
    assert (await client.get("/.well-known/oauth-authorization-server")).status_code == 200
    assert (await client.options("/api/pages")).status_code in (200, 204)
    assert (await client.get("/api/health")).status_code == 200


async def test_oauth_consent_requires_gerant(
    client: httpx.AsyncClient, migrated_pool: asyncpg.Pool
) -> None:
    consent = await client.get("/oauth/authorize", params={"client_id": "x"})
    assert consent.status_code == 303
    assert consent.headers["location"] == "/auth/login?next=%2Foauth%2Fauthorize%3Fclient_id%3Dx"
    client.cookies.update(await gerant_cookies(migrated_pool, "freelance"))
    assert (await client.get("/oauth/authorize")).status_code == 403


def test_startup_refuses_without_oidc_configuration(tmp_path: Path) -> None:
    settings = Settings(
        database_url=SecretStr("postgresql://u:p@h/atelier"), images_root=tmp_path,
        secrets_key=SecretStr("ab" * 32), oidc_issuer=ISSUER, oidc_client_id=" ",
    )  # fmt: skip
    with pytest.raises(StartupError) as exc:
        settings.require_oidc()
    message = str(exc.value)
    assert "ATELIER_OIDC_CLIENT_ID" in message and "ATELIER_OIDC_CLIENT_SECRET" in message
    assert "ATELIER_ADMIN_EMAIL" in message and "ATELIER_OIDC_ISSUER" not in message
    assert "ATELIER_PUBLIC_URL" in message
    _settings(tmp_path).require_oidc()  # complète : aucune erreur
    plain_http = _settings(tmp_path).model_copy(update={"public_url": "http://drp.test"})
    assert plain_http.oidc_missing() == ["ATELIER_PUBLIC_URL (https)"]


async def test_without_oidc_login_is_unavailable_and_everything_closed(
    tmp_path: Path, migrated_pool: asyncpg.Pool
) -> None:
    settings = Settings(
        database_url=SecretStr("postgresql://u:p@h/atelier"), images_root=tmp_path,
        secrets_key=SecretStr("ab" * 32),
    )  # fmt: skip
    app = create_app(settings, migrated_pool)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        assert (await c.get("/auth/login")).status_code == 503
        assert (await c.get("/")).status_code == 303
