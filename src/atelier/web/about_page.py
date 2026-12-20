"""Page « À propos » (menu utilisateur) : de quel code vient l'atelier qui tourne."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from atelier.capturers.tracking import PERIOD_TZ
from atelier.web.templating import templates

router = APIRouter(tags=["about"], default_response_class=HTMLResponse)


@router.get("/a-propos")
async def about(request: Request) -> HTMLResponse:
    context = {"info": request.app.state.build_info, "tz": PERIOD_TZ}
    return templates.TemplateResponse(request, "about.html", context)
