from __future__ import annotations

import re
from pathlib import Path

from pydantic import SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from atelier.errors import StartupError

ENV_PREFIX = "ATELIER_"
_HEX_KEY_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_PUBLIC_URL_RE = re.compile(
    r"^https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[A-Za-z0-9._~/-]*[A-Za-z0-9._~-])?$"
)


class Settings(BaseSettings):
    # Aucune valeur par défaut pour la base et le volume : un défaut
    # « pratique » (localhost, /tmp...) ferait démarrer l'atelier contre une
    # ressource qui n'est pas la sienne au lieu d'échouer. Seuls l'adresse
    # d'écoute et les délais ont un défaut, car ils ne désignent aucune ressource.
    model_config = SettingsConfigDict(env_prefix=ENV_PREFIX, extra="forbid")

    database_url: SecretStr
    images_root: Path
    # Jeton d'origine du capteur « Gael », lu au démarrage tant que ce capteur n'a pas
    # encore de jeton (voir resolve_seed_owner_token). Facultatif : une fois amorcé ou
    # régénéré depuis l'écran Capteurs, il ne sert plus — l'exiger encore forcerait à
    # garder dans l'environnement un jeton peut-être révoqué.
    capture_token: SecretStr | None = None
    # Clef maîtresse du coffre de secrets : 32 octets en hexadécimal. Hors base, pour
    # qu'une sauvegarde ou une base volée ne livre aucun secret. La perdre rend le
    # coffre illisible : elle se sauvegarde à part, jamais avec la base.
    secrets_key: SecretStr
    http_host: str = "127.0.0.1"
    http_port: int = 8000
    db_connect_timeout_s: float = 10.0
    # Adresse publique (sans / final) annoncée aux clients OAuth/MCP. Facultative :
    # sans elle, l'adresse de la requête est utilisée, ce qui suffit en accès direct.
    public_url: str | None = None
    # Connexion à l'interface par le fournisseur d'identité de la maison (OIDC).
    # Facultatives ICI pour que les tests construisent l'application sans fournisseur ;
    # le démarrage réel les exige (require_oidc). Sans elles, l'interface reste fermée :
    # jamais ouverte faute de configuration.
    oidc_issuer: str | None = None
    oidc_client_id: str | None = None
    oidc_client_secret: SecretStr | None = None
    # Email (vérifié chez le fournisseur) du gérant : seul ce compte devient gérant à sa
    # première connexion ; tous les autres arrivent « en attente ».
    admin_email: str | None = None

    @field_validator("secrets_key")
    @classmethod
    def _check_secrets_key(cls, value: SecretStr) -> SecretStr:
        # Le message ne cite jamais la valeur reçue (voir _describe_invalid_settings).
        if not _HEX_KEY_RE.fullmatch(value.get_secret_value()):
            raise ValueError("64 caractères hexadécimaux attendus (openssl rand -hex 32)")
        return value

    @field_validator("public_url")
    @classmethod
    def _check_public_url(cls, value: str | None) -> str | None:
        if not value:
            return None  # variable présente mais vide (compose) = non configurée
        if not _PUBLIC_URL_RE.fullmatch(value):
            raise ValueError("adresse http(s) sans / final, ni requête, ni fragment attendue")
        return value

    @field_validator("oidc_issuer")
    @classmethod
    def _check_issuer(cls, value: str | None) -> str | None:
        if not value:
            return None
        if not _PUBLIC_URL_RE.fullmatch(value) or not value.startswith("https://"):
            raise ValueError("adresse https de l'émetteur, sans / final, attendue")
        return value

    @field_validator("oidc_client_id", "admin_email")
    @classmethod
    def _blank_is_none(cls, value: str | None) -> str | None:
        return (value or "").strip() or None

    def oidc_missing(self) -> list[str]:
        """Variables de connexion manquantes (vide = connexion configurée)."""
        values = {
            "OIDC_ISSUER": self.oidc_issuer, "OIDC_CLIENT_ID": self.oidc_client_id,
            "OIDC_CLIENT_SECRET": (
                self.oidc_client_secret.get_secret_value() if self.oidc_client_secret else None
            ),
            "ADMIN_EMAIL": self.admin_email,
            # L'URI de retour déclarée chez le fournisseur et le cookie « Secure » se
            # déduisent de l'adresse publique : sans elle, ils viendraient de l'hôte
            # interne vu derrière le relais (http://…:8000), que le fournisseur refuse.
            "PUBLIC_URL (https)": (
                self.public_url if (self.public_url or "").startswith("https://") else None
            ),
        }  # fmt: skip
        return [f"{ENV_PREFIX}{name}" for name, value in values.items() if not value]

    def require_oidc(self) -> None:
        # Au démarrage réel : un atelier exposé sur Internet ne s'ouvre jamais sans
        # sa connexion. Mieux vaut un conteneur qui refuse de démarrer en nommant la
        # variable qu'une interface ouverte à tous.
        missing = self.oidc_missing()
        if missing:
            raise StartupError("Connexion non configurée — définir " + ", ".join(missing))

    def secrets_key_bytes(self) -> bytes:
        return bytes.fromhex(self.secrets_key.get_secret_value())


def load_settings() -> Settings:
    try:
        return Settings()
    except ValidationError as exc:
        raise StartupError(_describe_invalid_settings(exc)) from None


def _describe_invalid_settings(exc: ValidationError) -> str:
    # On ne reprend que le nom de la variable et la nature du problème : le
    # message standard de pydantic recopie la valeur reçue, qui peut être un
    # mot de passe ou un jeton.
    problems = [
        f"{ENV_PREFIX}{'.'.join(str(part) for part in err['loc']).upper()} : {err['msg']}"
        for err in exc.errors()
    ]
    return "Configuration invalide — " + " ; ".join(problems)
