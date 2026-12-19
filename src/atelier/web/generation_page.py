"""Photo portée sur la fiche : demander, suivre (sans recharger), relancer, rejouer."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse

from atelier.capturers.tracking import PERIOD_TZ
from atelier.generation import repository as repo
from atelier.generation.service import (
    GenerationRequestError,
    db_generation_form,
    resolve_request_generation,
)
from atelier.images.store import ImageStore
from atelier.web.templating import templates

router = APIRouter(tags=["generation"], default_response_class=HTMLResponse)

STATUS_LABELS = {
    "en_attente": "en attente",
    "en_cours": "en cours",
    "reussi": "réussie",
    "erreur": "en erreur",
    "expire": "expirée",
}


def _sentence(exc: Exception) -> str:
    msg = str(exc)
    return f"{msg[:1].upper()}{msg[1:]}."


async def generation_context(
    request: Request, candidate_id: int, from_photo_id: int | None = None,
    error: str | None = None, values: dict[str, Any] | None = None,
) -> dict[str, Any]:  # fmt: skip
    async with request.app.state.pool.acquire() as conn:
        form = await db_generation_form(conn, candidate_id, from_photo_id)
        jobs = await repo.db_list_jobs(conn, candidate_id)
    return {
        "candidate_id": candidate_id, "gen_form": form, "jobs": jobs, "gen_error": error,
        "gen_values": values or {}, "labels": STATUS_LABELS, "url_for_media": ImageStore.url_for,
        "replaying": from_photo_id is not None, "tz": PERIOD_TZ,
    }  # fmt: skip


def _int_or_none(raw: str) -> int | None:
    return int(raw) if raw.strip().isdigit() else None


@router.get("/candidates/{candidate_id}/generation")
async def show_generation(
    request: Request, candidate_id: int, from_photo: Annotated[int | None, Query()] = None
) -> HTMLResponse:
    context = await generation_context(request, candidate_id, from_photo)
    return templates.TemplateResponse(request, "_generation.html", context)


@router.post("/candidates/{candidate_id}/generations")
async def request_generation(
    request: Request,
    candidate_id: int,
    source_photo_id: Annotated[str, Form()] = "",
    reference_id: Annotated[str, Form()] = "",
    prompt: Annotated[str, Form()] = "",
) -> HTMLResponse:
    try:
        await resolve_request_generation(
            request.app.state.pool, candidate_id, _int_or_none(source_photo_id),
            _int_or_none(reference_id), prompt,
        )  # fmt: skip
    except GenerationRequestError as exc:
        # 200 : HTMX n'insère pas une 4xx, et le formulaire doit garder sa saisie.
        values = {"prompt": prompt}
        context = await generation_context(
            request, candidate_id, error=_sentence(exc), values=values
        )
        return templates.TemplateResponse(request, "_generation.html", context)
    # La requête rend aussitôt : l'image est produite par le worker, et la ligne du
    # traitement se met à jour seule (interdit du ticket : appel synchrone bloquant).
    request.app.state.generation_wakeup.set()
    context = await generation_context(request, candidate_id)
    return templates.TemplateResponse(request, "_generation.html", context)


async def _job_or_404(request: Request, job_id: int) -> repo.Job:
    async with request.app.state.pool.acquire() as conn:
        job = await repo.db_get_job(conn, job_id)
    if job is None:
        raise HTTPException(status_code=404)
    return job


def _job_fragment(request: Request, job: repo.Job) -> HTMLResponse:
    context = {
        "job": job, "labels": STATUS_LABELS, "url_for_media": ImageStore.url_for, "tz": PERIOD_TZ,
    }  # fmt: skip
    return templates.TemplateResponse(request, "_generation_job.html", context)


@router.get("/generations/{job_id}")
async def show_job(request: Request, job_id: int) -> HTMLResponse:
    return _job_fragment(request, await _job_or_404(request, job_id))


@router.post("/generations/{job_id}/retry")
async def retry_job(request: Request, job_id: int) -> HTMLResponse:
    async with request.app.state.pool.acquire() as conn:
        previous = await repo.db_requeue(conn, job_id)
    if previous is None:
        raise HTTPException(status_code=404)
    # Un traitement réussi n'est jamais relancé : la photo existe déjà (pas de doublon).
    if previous in ("erreur", "expire"):
        request.app.state.generation_wakeup.set()
    return _job_fragment(request, await _job_or_404(request, job_id))
