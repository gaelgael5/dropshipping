from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path

import asyncpg
import httpx
import pytest

from atelier.generation import repository as repo
from atelier.generation.order import OrderError, db_set_order
from atelier.generation.service import GenerationRequestError, resolve_request_generation
from atelier.generation.worker import GenerationWorker, resolve_run_one_job
from atelier.images.photos import resolve_add_candidate_photo, resolve_add_reference
from atelier.images.store import ImageStore
from atelier.providers.base import ImageInput, ProviderClient
from atelier.providers.errors import ErrorKind, ProviderError
from atelier.providers.openai_client import OpenAIClient
from atelier.providers.registry import ProviderSettings, resolve_client
from atelier.vault import service as vault
from atelier.vault.cipher import SecretCipher
from tests.images_helpers import make_image_bytes

PROMPT = "Remplacer le vêtement du mannequin par celui du visuel"


@dataclass
class FakeClient:
    name: str
    behaviour: object  # bytes à rendre, ou exception à lever, ou coroutine
    seen: list[list[ImageInput]] = field(default_factory=list)

    async def edit_image(self, prompt: str, images: list[ImageInput]) -> bytes:
        self.seen.append(images)
        if isinstance(self.behaviour, Exception):
            raise self.behaviour
        if callable(self.behaviour):
            return await self.behaviour()  # type: ignore[no-any-return]
        return self.behaviour  # type: ignore[return-value]


def factory(clients: dict[str, FakeClient]):  # type: ignore[no-untyped-def]
    async def build(settings: ProviderSettings) -> ProviderClient:
        return clients[settings.name]  # type: ignore[return-value]

    return build


@dataclass
class World:
    pool: asyncpg.Pool
    store: ImageStore
    root: Path
    candidate_id: int
    visual_id: int
    reference_id: int


async def _candidate(pool: asyncpg.Pool, store: ImageStore, color: str = "red") -> tuple[int, int]:
    cid = await pool.fetchval("INSERT INTO candidates (title) VALUES ('Robe') RETURNING id")
    photo = await resolve_add_candidate_photo(pool, store, cid, make_image_bytes(color=color))
    return cid, photo.id


@pytest.fixture
async def world(migrated_pool: asyncpg.Pool, tmp_path: Path) -> World:
    store = ImageStore(tmp_path)
    cid, visual = await _candidate(migrated_pool, store)
    reference = await resolve_add_reference(
        migrated_pool, store, "Mannequin", make_image_bytes((50, 90))
    )
    async with migrated_pool.acquire() as conn:
        await db_set_order(conn, "image", "gemini", "openai")
    return World(migrated_pool, store, tmp_path, cid, visual, reference.id)


async def _request(w: World, prompt: str = PROMPT) -> int:
    return await resolve_request_generation(
        w.pool, w.candidate_id, w.visual_id, w.reference_id, prompt
    )


def _files(root: Path) -> set[Path]:
    return {p for p in root.rglob("*.jpg")}


async def _job(w: World, job_id: int) -> repo.Job:
    async with w.pool.acquire() as conn:
        job = await repo.db_get_job(conn, job_id)
    assert job is not None
    return job


async def test_request_returns_job_at_once_without_calling_provider(world: World) -> None:
    job_id = await _request(world)
    job = await _job(world, job_id)
    assert job.status == "en_attente" and job.prompt == PROMPT and job.attempt == 0


async def test_success_records_all_inputs_on_photo_and_sends_reference_untouched(
    world: World,
) -> None:
    job_id = await _request(world)
    gemini = FakeClient("gemini", make_image_bytes((80, 120), color="green"))
    assert await resolve_run_one_job(world.pool, world.store, factory({"gemini": gemini})) == job_id
    photo = await world.pool.fetchrow("SELECT * FROM candidate_photos WHERE kind = 'generee'")
    assert photo["candidate_id"] == world.candidate_id and photo["generation_job_id"] == job_id
    assert (photo["reference_id"], photo["source_photo_id"]) == (
        world.reference_id,
        world.visual_id,
    )
    assert (photo["prompt"], photo["provider"]) == (PROMPT, "gemini")
    assert photo["provider_model"] == "gemini-nano-banana-2.1"
    assert world.store.file_exists(photo["file_path"])
    ref_path = await world.pool.fetchval("SELECT file_path FROM reference_photos")
    # La référence part octet pour octet telle que stockée : ni retouche ni redimensionnement.
    assert gemini.seen[0][1].data == world.store.resolve(ref_path).read_bytes()
    assert (await _job(world, job_id)).status == "reussi"


async def test_principal_failure_falls_back_and_photo_names_fallback(world: World) -> None:
    job_id = await _request(world)
    clients = {
        "gemini": FakeClient("gemini", ProviderError("gemini", ErrorKind.QUOTA, "quota épuisé")),
        "openai": FakeClient("openai", make_image_bytes((40, 40))),
    }
    await resolve_run_one_job(world.pool, world.store, factory(clients))
    job = await _job(world, job_id)
    assert job.status == "reussi" and job.provider == "openai"
    assert [t["kind"] for t in job.tries] == ["quota", "ok"]


async def test_both_failing_leaves_readable_error_and_no_photo(world: World) -> None:
    files_before = _files(world.root)
    job_id = await _request(world)
    clients = {
        "gemini": FakeClient("gemini", ProviderError("gemini", ErrorKind.CONTENT, "refus")),
        "openai": FakeClient("openai", b"pas une image"),
    }
    await resolve_run_one_job(world.pool, world.store, factory(clients))
    job = await _job(world, job_id)
    assert job.status == "erreur"
    assert "gemini : contenu — refus" in job.error  # type: ignore[operator]
    assert "openai : image_illisible" in job.error  # type: ignore[operator]
    assert (
        await world.pool.fetchval("SELECT count(*) FROM candidate_photos WHERE kind = 'generee'")
        == 0
    )
    assert _files(world.root) == files_before


async def test_retry_after_error_then_success_and_never_after_success(world: World) -> None:
    job_id = await _request(world)
    failing = {
        name: FakeClient(name, ProviderError(name, ErrorKind.UNAVAILABLE, "panne"))
        for name in ("gemini", "openai")
    }
    await resolve_run_one_job(world.pool, world.store, factory(failing))
    async with world.pool.acquire() as conn:
        assert await repo.db_requeue(conn, job_id) == "erreur"
    ok = {"gemini": FakeClient("gemini", make_image_bytes())}
    await resolve_run_one_job(world.pool, world.store, factory(ok))
    async with world.pool.acquire() as conn:
        assert await repo.db_requeue(conn, job_id) == "reussi"  # refusé : déjà réussi
        assert await repo.db_requeue(conn, 999) is None
    assert (await _job(world, job_id)).status == "reussi"
    assert await resolve_run_one_job(world.pool, world.store, factory(ok)) is None
    assert (
        await world.pool.fetchval("SELECT count(*) FROM candidate_photos WHERE kind = 'generee'")
        == 1
    )


async def test_slow_generation_expires(world: World) -> None:
    job_id = await _request(world)

    async def slow() -> bytes:
        await asyncio.sleep(5)
        return make_image_bytes()

    await resolve_run_one_job(
        world.pool, world.store, factory({"gemini": FakeClient("gemini", slow)}), job_timeout_s=0.05
    )
    job = await _job(world, job_id)
    assert job.status == "expire" and "délai" in (job.error or "")


async def test_late_result_after_expiry_is_discarded_without_orphan_file(world: World) -> None:
    job_id = await _request(world)
    files_before = _files(world.root)

    async def expired_meanwhile() -> bytes:
        # Le balayage a déclaré le traitement expiré pendant l'appel au fournisseur.
        await world.pool.execute(
            "UPDATE generation_jobs SET started_at = now() - interval '1 hour' WHERE id = $1",
            job_id,
        )
        async with world.pool.acquire() as conn:
            assert await repo.db_expire_stale(conn, 60) == [job_id]
        return make_image_bytes()

    await resolve_run_one_job(
        world.pool, world.store, factory({"gemini": FakeClient("gemini", expired_meanwhile)})
    )
    assert (await _job(world, job_id)).status == "expire"
    assert (
        await world.pool.fetchval("SELECT count(*) FROM candidate_photos WHERE kind = 'generee'")
        == 0
    )
    assert _files(world.root) == files_before


async def test_concurrent_jobs_on_two_candidates_do_not_mix(world: World) -> None:
    other_id, other_visual = await _candidate(world.pool, world.store, color="blue")
    first = await _request(world)
    second = await resolve_request_generation(
        world.pool, other_id, other_visual, world.reference_id, "autre"
    )

    async def answer() -> bytes:
        await asyncio.sleep(0.05)
        return make_image_bytes()

    clients = factory({"gemini": FakeClient("gemini", answer)})
    await asyncio.gather(
        resolve_run_one_job(world.pool, world.store, clients),
        resolve_run_one_job(world.pool, world.store, clients),
    )
    rows = await world.pool.fetch(
        "SELECT candidate_id, source_photo_id, generation_job_id, prompt FROM candidate_photos"
        " WHERE kind = 'generee' ORDER BY generation_job_id"
    )
    assert [tuple(r) for r in rows] == [
        (world.candidate_id, world.visual_id, first, PROMPT),
        (other_id, other_visual, second, "autre"),
    ]


async def test_restart_requeues_interrupted_job_then_gives_up(world: World) -> None:
    job_id = await _request(world)
    worker = GenerationWorker(world.pool, world.store, factory({}), asyncio.Event())
    await world.pool.execute(
        "UPDATE generation_jobs SET status = 'en_cours', attempt = 1 WHERE id = $1", job_id
    )
    await worker.recover()
    assert (await _job(world, job_id)).status == "en_attente"
    await world.pool.execute(
        "UPDATE generation_jobs SET status = 'en_cours', attempt = 3 WHERE id = $1", job_id
    )
    await worker.recover()
    job = await _job(world, job_id)
    assert job.status == "erreur" and "redémarrage" in (job.error or "")


async def test_deleted_source_fails_with_clear_reason(world: World) -> None:
    job_id = await _request(world)
    await world.pool.execute("DELETE FROM candidate_photos WHERE id = $1", world.visual_id)
    await resolve_run_one_job(world.pool, world.store, factory({}))
    job = await _job(world, job_id)
    assert job.status == "erreur" and "visuel source" in (job.error or "")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("no_visual", "aucun visuel source"),
        ("foreign_visual", "visuel source de cette candidate"),
        ("no_reference", "choisissez un mannequin"),
        ("empty_prompt", "prompt vide"),
        ("no_order", "fournisseur principal non choisi"),
    ],
)
async def test_request_refused_says_what_is_missing(
    world: World, change: str, message: str
) -> None:
    candidate_id, source, reference, prompt = (
        world.candidate_id,
        world.visual_id,
        world.reference_id,
        PROMPT,
    )
    if change == "no_visual":
        candidate_id = await world.pool.fetchval(
            "INSERT INTO candidates DEFAULT VALUES RETURNING id"
        )
    elif change == "foreign_visual":
        _, source = await _candidate(world.pool, world.store, color="blue")
    elif change == "no_reference":
        reference = 999
    elif change == "empty_prompt":
        prompt = "   "
    else:
        await world.pool.execute("DELETE FROM ai_provider_order")
    with pytest.raises(GenerationRequestError, match=message):
        await resolve_request_generation(world.pool, candidate_id, source, reference, prompt)


async def test_order_rules(world: World) -> None:
    async with world.pool.acquire() as conn:
        for args in (
            ("image", "", None),
            ("image", "gemini", "gemini"),
            ("image", "inconnu", None),
            ("x", "gemini", None),
        ):
            with pytest.raises(OrderError):
                await db_set_order(conn, *args)
        await db_set_order(conn, "image", "openai", "gemini")  # échange principal / repli
        rows = await conn.fetch("SELECT rank, provider_name FROM ai_provider_order ORDER BY rank")
    assert [tuple(r) for r in rows] == [(1, "openai"), (2, "gemini")]


async def test_provider_key_never_reaches_job_row(world: World) -> None:
    key = "sk-cle-secrete-123456789"
    cipher = SecretCipher(bytes.fromhex("ab" * 32))
    cat = await world.pool.fetchval("SELECT id FROM secret_categories WHERE slug = 'openai'")
    await vault.resolve_add_secret(world.pool, cipher, cat, "api_key", key)
    async with world.pool.acquire() as conn:
        await db_set_order(conn, "image", "openai", None)
    job_id = await _request(world)

    def refuse(request: httpx.Request) -> httpx.Response:
        # Le fournisseur recopie la clef dans son message d'erreur : elle doit être masquée.
        return httpx.Response(
            401, json={"error": {"message": f"Incorrect API key provided: {key}"}}
        )

    async def real_client(settings: ProviderSettings) -> ProviderClient:
        client = await resolve_client(world.pool, cipher, settings, httpx.MockTransport(refuse))
        assert isinstance(client, OpenAIClient)
        return client

    await resolve_run_one_job(world.pool, world.store, real_client)
    row = await world.pool.fetchrow(
        "SELECT error, tries::text FROM generation_jobs WHERE id = $1", job_id
    )
    assert row["error"] and key not in row["error"] and key not in row["tries"]
    assert "authentification" in row["error"]


async def test_model_gets_several_garment_views_then_the_person_and_a_fidelity_instruction(
    world: World,
) -> None:
    from atelier.generation.worker import EDIT_INSTRUCTION

    # Quatre autres vues du vêtement, de tailles différentes : les plus grandes partent.
    sizes = [(30, 40), (90, 120), (60, 80), (120, 160)]
    for size in sizes:
        await resolve_add_candidate_photo(
            world.pool, world.store, world.candidate_id, make_image_bytes(size)
        )
    seen: dict[str, object] = {}

    class Capture(FakeClient):
        async def edit_image(self, prompt: str, images: list[ImageInput]) -> bytes:
            seen["prompt"], seen["images"] = prompt, images
            return make_image_bytes((80, 120))

    await _request(world)
    await resolve_run_one_job(world.pool, world.store, factory({"gemini": Capture("gemini", b"")}))
    images = seen["images"]
    assert isinstance(images, list) and len(images) == 5  # 4 vues du vêtement + la personne
    chosen = await world.pool.fetchval(
        "SELECT file_path FROM candidate_photos WHERE id = $1", world.visual_id
    )
    assert images[0].data == world.store.resolve(chosen).read_bytes()  # le visuel choisi en tête
    ref_path = await world.pool.fetchval("SELECT file_path FROM reference_photos")
    assert images[-1].data == world.store.resolve(ref_path).read_bytes()  # la personne en dernier
    prompt = str(seen["prompt"])
    assert prompt.startswith(EDIT_INSTRUCTION.format(n=4)) and prompt.endswith(PROMPT)
    assert "EXACTLY this garment" in prompt and "Do not redesign" in prompt
    # La plus petite vue (30x40) n'a pas été retenue.
    smallest = await world.pool.fetchval("SELECT file_path FROM candidate_photos WHERE width = 30")
    assert all(i.data != world.store.resolve(smallest).read_bytes() for i in images)


async def test_generation_form_proposes_the_largest_visual(world: World) -> None:
    from atelier.generation.service import db_generation_form

    big = await resolve_add_candidate_photo(
        world.pool, world.store, world.candidate_id, make_image_bytes((300, 400))
    )
    async with world.pool.acquire() as conn:
        form = await db_generation_form(conn, world.candidate_id)
    assert form.source_photo_id == big.id


async def test_neutral_reference_lays_the_item_in_the_setting_without_person(
    world: World,
) -> None:
    from atelier.generation.worker import SCENE_INSTRUCTION

    await world.pool.execute("UPDATE reference_photos SET gender = 'neutre'")
    seen: dict[str, str] = {}

    class Capture(FakeClient):
        async def edit_image(self, prompt: str, images: list[ImageInput]) -> bytes:
            seen["prompt"] = prompt
            return make_image_bytes((80, 120))

    await _request(world)
    await resolve_run_one_job(world.pool, world.store, factory({"gemini": Capture("gemini", b"")}))
    assert seen["prompt"].startswith(SCENE_INSTRUCTION.format(n=1))
    assert "NO person" in seen["prompt"] and seen["prompt"].endswith(PROMPT)


async def test_article_gender_accepts_neutral() -> None:
    from atelier.candidates.fields import CANDIDATE_FIELDS, FieldValueError

    parse = CANDIDATE_FIELDS["gender"].parse
    assert parse("Neutre") == "neutre" and parse("") is None
    with pytest.raises(FieldValueError, match="neutre"):
        parse("enfant")
