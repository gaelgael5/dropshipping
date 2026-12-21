from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import asyncpg
import httpx
import pytest
from pydantic import SecretStr

from atelier.app import create_app
from atelier.config import Settings
from atelier.generation.order import db_set_order
from atelier.images.photos import resolve_add_candidate_photo, resolve_add_reference
from atelier.images.store import ImageStore
from tests.conftest import gerant_cookies
from tests.images_helpers import make_image_bytes


@pytest.fixture
async def client(tmp_path: Path, migrated_pool: asyncpg.Pool) -> AsyncIterator[httpx.AsyncClient]:
    settings = Settings(
        database_url=SecretStr("postgresql://u:p@h/atelier"),
        images_root=tmp_path,
        secrets_key=SecretStr("ab" * 32),
    )
    app = create_app(settings, migrated_pool)
    async with httpx.AsyncClient(
        cookies=await gerant_cookies(migrated_pool),
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
    ) as c:
        yield c


@pytest.fixture
async def candidate(migrated_pool: asyncpg.Pool, tmp_path: Path) -> dict[str, int]:
    store = ImageStore(tmp_path)
    cid = await migrated_pool.fetchval(
        "INSERT INTO candidates (title, photo_prompt) VALUES ('Robe', 'prompt de catégorie')"
        " RETURNING id"
    )
    visual = await resolve_add_candidate_photo(migrated_pool, store, cid, make_image_bytes())
    ref = await resolve_add_reference(
        migrated_pool, store, "Mannequin", make_image_bytes((40, 80)), "femme"
    )
    return {"id": cid, "visual": visual.id, "reference": ref.id}


def _form(c: dict[str, int], prompt: str = "un prompt") -> dict[str, str]:
    return {
        "source_photo_id": str(c["visual"]),
        "reference_id": str(c["reference"]),
        "prompt": prompt,
    }


async def test_candidate_page_prefills_form_from_category_prompt(
    client: httpx.AsyncClient, candidate: dict[str, int]
) -> None:
    page = (await client.get(f"/candidates/{candidate['id']}")).text
    assert "Photo portée" in page and "prompt de catégorie" in page
    assert "(défaut femme)" in page


async def test_request_without_order_says_so_and_keeps_prompt(
    client: httpx.AsyncClient, candidate: dict[str, int]
) -> None:
    reply = await client.post(
        f"/candidates/{candidate['id']}/generations", data=_form(candidate, "gardé")
    )
    assert reply.status_code == 200
    assert "Fournisseur principal non choisi" in reply.text and "gardé" in reply.text


async def test_request_returns_polling_job_then_finished_job_stops_polling(
    client: httpx.AsyncClient, candidate: dict[str, int], migrated_pool: asyncpg.Pool
) -> None:
    async with migrated_pool.acquire() as conn:
        await db_set_order(conn, "image", "gemini", None)
    reply = await client.post(f"/candidates/{candidate['id']}/generations", data=_form(candidate))
    assert "en attente" in reply.text and 'hx-trigger="every 2s"' in reply.text
    job_id = await migrated_pool.fetchval("SELECT id FROM generation_jobs")
    await migrated_pool.execute(
        "UPDATE generation_jobs SET status = 'erreur', error = 'motif lisible' WHERE id = $1",
        job_id,
    )
    fragment = (await client.get(f"/generations/{job_id}")).text
    assert "hx-trigger" not in fragment and "motif lisible" in fragment and "Relancer" in fragment
    retried = (await client.post(f"/generations/{job_id}/retry")).text
    assert "en attente" in retried and 'hx-trigger="every 2s"' in retried


async def test_unknown_job_is_404(client: httpx.AsyncClient) -> None:
    assert (await client.get("/generations/999")).status_code == 404
    assert (await client.post("/generations/999/retry")).status_code == 404


async def test_replay_form_takes_inputs_of_generated_photo(
    client: httpx.AsyncClient, candidate: dict[str, int], migrated_pool: asyncpg.Pool
) -> None:
    job_id = await migrated_pool.fetchval(
        "INSERT INTO generation_jobs (candidate_id, reference_id, source_photo_id, prompt, status)"
        " VALUES ($1, $2, $3, 'prompt du rejeu', 'reussi') RETURNING id",
        candidate["id"], candidate["reference"], candidate["visual"],
    )  # fmt: skip
    photo_id = await migrated_pool.fetchval(
        "INSERT INTO candidate_photos (candidate_id, kind, file_path, width, height,"
        " generation_job_id, reference_id, source_photo_id, prompt, provider, provider_model)"
        " VALUES ($1, 'generee', 'candidates/x.jpg', 1, 1, $2, $3, $4, 'prompt du rejeu',"
        " 'gemini', 'm') RETURNING id",
        candidate["id"], job_id, candidate["reference"], candidate["visual"],
    )  # fmt: skip
    page = (await client.get(f"/candidates/{candidate['id']}")).text
    assert f"from_photo={photo_id}" in page and "Produite par" in page
    form = (
        await client.get(f"/candidates/{candidate['id']}/generation?from_photo={photo_id}")
    ).text
    assert "Rejeu" in form and "prompt du rejeu" in form and "prompt de catégorie" not in form


async def test_generated_photo_without_inputs_is_refused_by_database(
    candidate: dict[str, int], migrated_pool: asyncpg.Pool
) -> None:
    with pytest.raises(asyncpg.CheckViolationError):
        await migrated_pool.execute(
            "INSERT INTO candidate_photos (candidate_id, kind, file_path, width, height)"
            " VALUES ($1, 'generee', 'candidates/y.jpg', 1, 1)",
            candidate["id"],
        )


async def test_providers_page_sets_order_and_refuses_same_fallback(
    client: httpx.AsyncClient, migrated_pool: asyncpg.Pool
) -> None:
    page = (await client.get("/providers")).text
    assert "génération des photos portées bloquée" in page
    bad = await client.post(
        "/providers/order/image", data={"principal": "gemini", "fallback": "gemini"}
    )
    assert "autre fournisseur" in bad.text
    ok = await client.post(
        "/providers/order/image", data={"principal": "openai", "fallback": "gemini"}
    )
    assert ok.status_code == 204 and ok.headers["hx-redirect"] == "/providers"
    page = (await client.get("/providers")).text
    assert "génération des photos portées bloquée" not in page
