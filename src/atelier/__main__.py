from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import Awaitable, Callable

import asyncpg
import structlog
import uvicorn
from fastapi import FastAPI

from atelier.app import create_app
from atelier.capturers.service import resolve_seed_owner_token
from atelier.completion.worker import CompletionWorker
from atelier.config import Settings, load_settings
from atelier.db import db_open_pool
from atelier.errors import StartupError
from atelier.generation.worker import GenerationWorker
from atelier.migrations_runner import MIGRATIONS_DIR, resolve_apply_migrations
from atelier.pages.analysis import AnalysisWorker
from atelier.providers.base import ProviderClient
from atelier.providers.registry import ProviderSettings, resolve_client
from atelier.storage import file_check_images_root_writable

log = structlog.get_logger(__name__)


def _configure_logging() -> None:
    # Journaux JSON sur la sortie standard : c'est le flux du conteneur qui est collecté.
    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(message)s")
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.JSONRenderer(),
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
    )


async def _serve(settings: Settings) -> None:
    settings.require_oidc()
    await asyncio.to_thread(file_check_images_root_writable, settings.images_root)
    # Le secret n'est déballé qu'ici, au point où la connexion l'exige.
    pool = await db_open_pool(
        settings.database_url.get_secret_value(), settings.db_connect_timeout_s
    )
    try:
        applied = await resolve_apply_migrations(pool, MIGRATIONS_DIR)
        log.info("demarrage", migrations_appliquees=applied)
        # Après les migrations : la table des capteurs doit exister. Le secret n'est
        # déballé qu'ici, pour être aussitôt réduit à son empreinte.
        token = settings.capture_token
        await resolve_seed_owner_token(pool, token.get_secret_value() if token else None)
        app = create_app(settings, pool)
        worker = _generation_worker(app, pool)
        # Reprise des traitements interrompus AVANT d'ouvrir le serveur : un seul
        # processus sert l'atelier, rien d'autre ne peut les mener à cet instant.
        await worker.recover()
        analysis = AnalysisWorker(pool, app.state.image_store, app.state.analysis_wakeup)
        await analysis.recover()
        completion = CompletionWorker(
            pool, app.state.image_store, _client_factory(app, pool), app.state.completion_wakeup
        )
        await completion.recover()
        tasks = [
            asyncio.create_task(worker.run_loops(), name="generation-worker"),
            asyncio.create_task(analysis.run_loops(), name="analysis-worker"),
            asyncio.create_task(completion.run_loops(), name="completion-worker"),
        ]
        try:
            config = uvicorn.Config(app, host=settings.http_host, port=settings.http_port)
            await uvicorn.Server(config).serve()
        finally:
            for task in tasks:
                task.cancel()
    finally:
        await pool.close()


def _client_factory(
    app: FastAPI, pool: asyncpg.Pool
) -> Callable[[ProviderSettings], Awaitable[ProviderClient]]:
    cipher = app.state.secret_cipher

    async def client_for(settings: ProviderSettings) -> ProviderClient:
        return await resolve_client(pool, cipher, settings)

    return client_for


def _generation_worker(app: FastAPI, pool: asyncpg.Pool) -> GenerationWorker:
    return GenerationWorker(
        pool, app.state.image_store, _client_factory(app, pool), app.state.generation_wakeup
    )


def main() -> int:
    _configure_logging()
    try:
        asyncio.run(_serve(load_settings()))
    except StartupError as exc:
        log.error("demarrage_impossible", raison=str(exc))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
