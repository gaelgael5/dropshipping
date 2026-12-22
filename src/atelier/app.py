from __future__ import annotations

import asyncio
from pathlib import Path

import asyncpg
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from atelier.api import capture, health, mcp_route, oauth_routes, pages_api, photos_api
from atelier.auth import routes as auth_routes
from atelier.auth.access import AccessMiddleware
from atelier.auth.oidc import OidcClient
from atelier.build_info import file_read_build_info
from atelier.config import Settings
from atelier.form_encoding import Utf8FormBodyMiddleware
from atelier.images.store import ImageStore
from atelier.vault.cipher import SecretCipher
from atelier.web import (
    about_page,
    accounts_page,
    articles_page,
    candidate_page,
    capturers_page,
    captures_page,
    categories_page,
    connectors_page,
    extension_page,
    generation_page,
    listings_page,
    mannequins_page,
    pages,
    photos,
    prompts_page,
    providers_page,
    pushed_pages_page,
    secrets_page,
    validation_page,
)

_PACKAGE_DIR = Path(__file__).parent


def _oidc_client(settings: Settings) -> OidcClient | None:
    issuer, client_id, secret = (
        settings.oidc_issuer,
        settings.oidc_client_id,
        settings.oidc_client_secret,
    )
    if settings.oidc_missing() or not (issuer and client_id and secret):
        return None
    return OidcClient(issuer, client_id, secret)


def create_app(settings: Settings, pool: asyncpg.Pool) -> FastAPI:
    """Assemble l'application à partir de ressources déjà ouvertes.

    La base et le volume sont vérifiés AVANT (voir __main__) plutôt que dans un
    lifespan FastAPI : un échec dans le lifespan est rapporté par uvicorn sous
    forme de trace brute, alors que le socle exige un message explicite.
    """
    app = FastAPI(title="Atelier d'annonces candidates")
    app.add_middleware(Utf8FormBodyMiddleware)
    # Ajouté en dernier = exécuté en premier : aucune route, aucun autre filtre ne
    # voit une requête que le contrôle d'accès n'a pas laissée passer.
    app.add_middleware(AccessMiddleware)
    app.state.settings = settings
    app.state.pool = pool
    app.state.image_store = ImageStore(settings.images_root)
    app.state.secret_cipher = SecretCipher(settings.secrets_key_bytes())
    # Réveille le worker de génération dès qu'un traitement est mis en file.
    app.state.generation_wakeup = asyncio.Event()
    # Réveille le service d'analyse dès qu'une page poussée arrive.
    app.state.analysis_wakeup = asyncio.Event()
    # Réveille la complétion par l'IA dès qu'une relance est demandée.
    app.state.completion_wakeup = asyncio.Event()
    app.state.build_info = file_read_build_info()
    # Sans configuration, aucun client : la page de connexion répond « indisponible »
    # et tout reste fermé (le démarrage réel exige la configuration, voir __main__).
    app.state.oidc = _oidc_client(settings)
    app.mount("/static", StaticFiles(directory=_PACKAGE_DIR / "static"), name="static")
    # Une surface = un routeur : pages HTML, API HTTP, et plus tard outils MCP,
    # pour qu'elles évoluent (auth, préfixe, format d'erreur) indépendamment.
    app.include_router(articles_page.router)
    app.include_router(pages.router)
    app.include_router(candidate_page.router)
    app.include_router(categories_page.router)
    app.include_router(validation_page.router)
    app.include_router(photos.router)
    app.include_router(mannequins_page.router)
    app.include_router(secrets_page.router)
    app.include_router(capturers_page.router)
    app.include_router(captures_page.router)
    app.include_router(generation_page.router)
    app.include_router(listings_page.router)
    app.include_router(providers_page.router)
    app.include_router(health.router)
    app.include_router(capture.router)
    app.include_router(connectors_page.router)
    app.include_router(oauth_routes.router)
    app.include_router(mcp_route.router)
    app.include_router(photos_api.router)
    app.include_router(pages_api.router)
    app.include_router(pushed_pages_page.router)
    app.include_router(extension_page.router)
    app.include_router(auth_routes.router)
    app.include_router(accounts_page.router)
    app.include_router(about_page.router)
    app.include_router(prompts_page.router)
    return app
