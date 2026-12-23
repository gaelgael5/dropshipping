"""Page « Prompts » : consignes de complétion versionnées, et leur association aux sites."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from atelier.automation import Automation, db_get_automation, db_set_automation
from atelier.completion.worker import db_requeue_completion
from atelier.prompts import service as prompts
from atelier.reading.service import ReadingConfigError, db_list_configs
from atelier.web.articles_page import article_location
from atelier.web.templating import templates

router = APIRouter(tags=["prompts"], default_response_class=HTMLResponse)


async def _page(request: Request, error: str | None = None) -> HTMLResponse:
    async with request.app.state.pool.acquire() as conn:
        versions = await prompts.db_list_versions(conn)
        sites = await prompts.db_site_prompts(conn)
        hosts = sorted({c.host for c in await db_list_configs(conn, None)} | set(sites))
        automation = await db_get_automation(conn)
    grouped: dict[int, list[prompts.PromptVersion]] = {}
    for v in versions:
        grouped.setdefault(v.prompt_id, []).append(v)
    context = {"prompts": grouped, "sites": sites, "hosts": hosts, "error": error,
               "automation": automation}  # fmt: skip
    return templates.TemplateResponse(
        request, "prompts.html", context, status_code=400 if error else 200
    )


def _who(request: Request) -> str | None:
    account = request.state.account
    return account.label if account else None


@router.post("/prompts/automation", response_model=None)
async def save_automation(
    request: Request, auto_completion: Annotated[str, Form()] = "",
    auto_photo: Annotated[str, Form()] = "",
) -> Response:  # fmt: skip
    # Case décochée = champ absent du formulaire : absent vaut « pas à pas ».
    settings = Automation(auto_completion == "on", auto_photo == "on")
    async with request.app.state.pool.acquire() as conn:
        await db_set_automation(conn, settings)
    return RedirectResponse("/prompts", status_code=303)


@router.get("/prompts")
async def show_prompts(request: Request) -> HTMLResponse:
    return await _page(request)


@router.post("/prompts", response_model=None)
async def create_prompt(
    request: Request, name: Annotated[str, Form()] = "",
    instructions: Annotated[str, Form()] = "", note: Annotated[str, Form()] = "",
) -> Response:  # fmt: skip
    try:
        await prompts.resolve_create_prompt(
            request.app.state.pool, name, instructions, note.strip() or None, _who(request)
        )
    except prompts.PromptError as exc:
        return await _page(request, str(exc))
    return RedirectResponse("/prompts", status_code=303)


@router.post("/prompts/{prompt_id:int}/versions", response_model=None)
async def add_version(
    request: Request, prompt_id: int, instructions: Annotated[str, Form()] = "",
    note: Annotated[str, Form()] = "",
) -> Response:  # fmt: skip
    try:
        await prompts.resolve_add_version(
            request.app.state.pool, prompt_id, instructions, note.strip() or None, _who(request)
        )
    except prompts.PromptError as exc:
        return await _page(request, str(exc))
    return RedirectResponse("/prompts", status_code=303)


@router.post("/prompts/{prompt_id:int}/versions/{version:int}/activate", response_model=None)
async def activate(request: Request, prompt_id: int, version: int) -> Response:
    try:
        await prompts.resolve_activate(request.app.state.pool, prompt_id, version)
    except prompts.PromptError as exc:
        return await _page(request, str(exc))
    return RedirectResponse("/prompts", status_code=303)


@router.post("/prompts/{prompt_id:int}/rename", response_model=None)
async def rename(request: Request, prompt_id: int, name: Annotated[str, Form()] = "") -> Response:
    try:
        await prompts.resolve_rename_prompt(request.app.state.pool, prompt_id, name)
    except prompts.PromptError as exc:
        return await _page(request, str(exc))
    return RedirectResponse("/prompts", status_code=303)


@router.post("/prompts/{prompt_id:int}/delete", response_model=None)
async def delete(request: Request, prompt_id: int) -> Response:
    try:
        await prompts.resolve_delete_prompt(request.app.state.pool, prompt_id)
    except prompts.PromptError as exc:
        return await _page(request, str(exc))
    return RedirectResponse("/prompts", status_code=303)


@router.post("/prompts/sites", response_model=None)
async def set_site(
    request: Request, host: Annotated[str, Form()] = "", prompt_id: Annotated[str, Form()] = ""
) -> Response:
    try:
        await prompts.resolve_set_site_prompt(
            request.app.state.pool, host, int(prompt_id) if prompt_id.isdigit() else None
        )
    except (prompts.PromptError, ReadingConfigError) as exc:
        return await _page(request, str(exc))
    return RedirectResponse("/prompts", status_code=303)


@router.post("/pages/{page_id:int}/completion", response_model=None)
async def relaunch_completion(request: Request, page_id: int) -> Response:
    async with request.app.state.pool.acquire() as conn:
        if not await db_requeue_completion(conn, page_id):
            raise HTTPException(status_code=409)
    request.app.state.completion_wakeup.set()
    return Response(status_code=303, headers={"Location": await article_location(request, page_id)})
