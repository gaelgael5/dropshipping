"""Client OIDC (relying party) : découverte, départ vers le fournisseur, retour validé.

Ne dépend que de ce que la norme spécifie — découverte, Authorization Code + PKCE,
JWKS, iss/aud/exp/nonce — et jamais d'un fournisseur particulier (standard OIDC
maison, §10) : changer de fournisseur reste un changement de configuration.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt
import structlog
from pydantic import SecretStr

log = structlog.get_logger(__name__)

# Algorithmes à clé publique seulement : accepter HS256 permettrait de signer un jeton
# avec le secret client, que l'atelier connaît — donc d'en fabriquer un.
ALGORITHMS = ["RS256", "RS384", "RS512", "PS256", "ES256", "ES384"]
LEEWAY_S = 60  # tolérance d'horloge entre l'atelier et le fournisseur
METADATA_TTL_S = 3600
HTTP_TIMEOUT_S = 10.0


class OidcError(Exception):
    """Retour du fournisseur refusé ; le message se montre tel quel (aucun secret)."""


@dataclass(frozen=True)
class Identity:
    issuer: str
    subject: str
    email: str | None
    email_verified: bool
    name: str | None


def new_secret() -> str:
    return secrets.token_urlsafe(32)


def pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


class OidcClient:
    def __init__(
        self, issuer: str, client_id: str, client_secret: SecretStr,
        http: httpx.AsyncClient | None = None,
    ) -> None:  # fmt: skip
        self.issuer, self.client_id, self._secret = issuer, client_id, client_secret
        self._http = http or httpx.AsyncClient(timeout=HTTP_TIMEOUT_S)
        self._metadata: dict[str, Any] | None = None
        self._metadata_at = 0.0
        self._jwks: jwt.PyJWKSet | None = None

    async def _get_json(self, url: str) -> dict[str, Any]:
        try:
            response = await self._http.get(url)
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise OidcError(f"fournisseur d'identité injoignable ({type(exc).__name__})") from None
        if not isinstance(data, dict):
            raise OidcError("réponse inattendue du fournisseur d'identité")
        return data

    async def metadata(self) -> dict[str, Any]:
        if self._metadata is None or time.monotonic() - self._metadata_at > METADATA_TTL_S:
            data = await self._get_json(f"{self.issuer}/.well-known/openid-configuration")
            # L'émetteur annoncé doit être EXACTEMENT celui configuré : c'est lui qui
            # qualifie l'ancrage (issuer, sub) des comptes.
            if data.get("issuer") != self.issuer:
                raise OidcError("l'émetteur annoncé par le fournisseur ne correspond pas")
            self._metadata, self._metadata_at = data, time.monotonic()
        return self._metadata

    async def authorize_url(self, redirect_uri: str, state: str, nonce: str, verifier: str) -> str:
        endpoint = (await self.metadata())["authorization_endpoint"]
        query = urlencode({
            "response_type": "code", "client_id": self.client_id,
            "redirect_uri": redirect_uri, "scope": "openid email profile",
            "state": state, "nonce": nonce,
            "code_challenge": pkce_challenge(verifier), "code_challenge_method": "S256",
        })  # fmt: skip
        return f"{endpoint}?{query}"

    async def exchange(self, code: str, redirect_uri: str, verifier: str, nonce: str) -> Identity:
        endpoint = (await self.metadata())["token_endpoint"]
        try:
            response = await self._http.post(endpoint, data={
                "grant_type": "authorization_code", "code": code,
                "redirect_uri": redirect_uri, "code_verifier": verifier,
                "client_id": self.client_id,
                # Le secret n'est déballé qu'ici, au point où l'échange l'exige.
                "client_secret": self._secret.get_secret_value(),
            })  # fmt: skip
        except httpx.HTTPError as exc:
            raise OidcError(f"fournisseur d'identité injoignable ({type(exc).__name__})") from None
        if response.status_code != 200:
            # Le corps d'erreur du fournisseur n'est pas journalisé : il peut citer le code.
            raise OidcError(f"échange du code refusé par le fournisseur ({response.status_code})")
        id_token = response.json().get("id_token")
        if not isinstance(id_token, str):
            raise OidcError("le fournisseur n'a pas rendu d'ID token")
        return await self.validate_id_token(id_token, nonce)

    async def _key_for(self, token: str) -> jwt.PyJWK:
        try:
            kid = jwt.get_unverified_header(token).get("kid")
        except jwt.PyJWTError:
            raise OidcError("ID token illisible") from None
        for refresh in (False, True):
            # Une clé inconnue déclenche UNE relecture du jeu de clés : le fournisseur
            # a pu les renouveler depuis la dernière lecture.
            if self._jwks is None or refresh:
                uri = (await self.metadata())["jwks_uri"]
                try:
                    self._jwks = jwt.PyJWKSet.from_dict(await self._get_json(uri))
                except jwt.PyJWTError:
                    raise OidcError("jeu de clés du fournisseur illisible") from None
            for key in self._jwks.keys:
                if kid is None or key.key_id == kid:
                    return key
        raise OidcError("ID token signé par une clé inconnue")

    async def validate_id_token(self, token: str, nonce: str) -> Identity:
        key = await self._key_for(token)
        try:
            claims = jwt.decode(
                token, key=key, algorithms=ALGORITHMS, audience=self.client_id,
                issuer=self.issuer, leeway=LEEWAY_S,
                options={"require": ["iss", "sub", "aud", "exp", "iat"]},
            )  # fmt: skip
        except jwt.PyJWTError as exc:
            raise OidcError(f"ID token refusé : {type(exc).__name__}") from None
        # Le nonce lie le jeton à CETTE connexion : un jeton rejoué ou injecté d'une
        # autre session ne le porte pas.
        if not secrets.compare_digest(str(claims.get("nonce", "")), nonce):
            raise OidcError("ID token refusé : nonce invalide")
        email = claims.get("email")
        name = claims.get("name") or claims.get("preferred_username")
        return Identity(
            issuer=self.issuer, subject=str(claims["sub"]),
            email=email.strip().lower() if isinstance(email, str) and email.strip() else None,
            # Seul un vrai booléen « true » compte : une claim absente, ou une chaîne,
            # ne prouve rien (fail closed, standard §4).
            email_verified=claims.get("email_verified") is True,
            name=str(name)[:200] if name else None,
        )  # fmt: skip
