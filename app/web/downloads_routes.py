from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.clients.radarr_client import RadarrClient
from app.clients.sonarr_client import SonarrClient
from app.core.database import get_session
from app.services.downloads_service import DownloadIssueCount, DownloadsService, Provider, ReleaseReview
from app.services.replacement_service import ReleaseReplacementService
from app.services.settings_service import SettingsService
from app.web.settings_routes import get_settings_service

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
router = APIRouter()
NO_STORE = {"Cache-Control": "no-store"}
DIGEST_PATTERN = r"^[0-9a-f]{64}$"


def get_radarr_client(
    settings: SettingsService = Depends(get_settings_service),
) -> RadarrClient | None:
    resolved = settings.resolve()
    if resolved.radarr_base_url and resolved.radarr_api_key:
        return RadarrClient(resolved.radarr_base_url, resolved.radarr_api_key)
    return None


def get_downloads_service(
    settings: SettingsService = Depends(get_settings_service),
    radarr: RadarrClient | None = Depends(get_radarr_client),
) -> DownloadsService:
    sonarr_settings = settings.resolve_sonarr()
    sonarr = None
    if sonarr_settings.base_url and sonarr_settings.api_key:
        sonarr = SonarrClient(sonarr_settings.base_url, sonarr_settings.api_key)
    return DownloadsService(radarr, sonarr)


def get_replacements(
    session: Session = Depends(get_session),
    downloads: DownloadsService = Depends(get_downloads_service),
) -> ReleaseReplacementService:
    return ReleaseReplacementService(session, downloads)


@router.get("/downloads", response_class=HTMLResponse)
def downloads_page(
    request: Request,
    service: DownloadsService = Depends(get_downloads_service),
) -> HTMLResponse:
    downloads = service.import_issues()
    return templates.TemplateResponse(
        request, "downloads.html", {
            "app_name": "Blip",
            "downloads": downloads.radarr,
            "sonarr_downloads": downloads.sonarr,
            "download_issue_count": downloads.summary().model_dump(),
        }
    )


@router.get("/downloads/count")
def downloads_count(
    response: Response,
    service: DownloadsService = Depends(get_downloads_service),
) -> DownloadIssueCount:
    response.headers["Cache-Control"] = "no-store"
    return service.import_issues().summary()


def _render_review(
    request: Request, review: ReleaseReview, provider: Provider, queue_id: int, snapshot: str,
    confirmation: str | None = None, *, status_code: int = 200,
) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "release_review.html", {
            "app_name": "Blip", "review": review, "provider": provider, "queue_id": queue_id,
            "snapshot": snapshot, "confirmation": confirmation,
        }, status_code=status_code, headers=NO_STORE,
    )


def _replacement_redirect(request: Request, replacement_id: int) -> RedirectResponse:
    return RedirectResponse(
        request.url_for("replacement_result", replacement_id=replacement_id).path,
        status_code=303, headers=NO_STORE,
    )


@router.get("/downloads/review/{provider}/{queue_id}", response_class=HTMLResponse)
def review_release(
    request: Request,
    provider: Provider,
    queue_id: int,
    snapshot: Annotated[str, Query(pattern=DIGEST_PATTERN)],
    service: DownloadsService = Depends(get_downloads_service),
    replacements: ReleaseReplacementService = Depends(get_replacements),
) -> Response:
    confirmation = replacements.confirmation(provider, queue_id, snapshot)
    if confirmation is not None and (previous := replacements.previous(provider, queue_id, confirmation)):
        return _replacement_redirect(request, previous.id)
    review = service.review_release(provider, queue_id, snapshot)
    confirmation = confirmation or replacements.confirmation(provider, queue_id, snapshot, review)
    return _render_review(request, review, provider, queue_id, snapshot, confirmation)


@router.post("/downloads/replace/{provider}/{queue_id}", response_class=HTMLResponse)
def replace_release(
    request: Request,
    provider: Provider,
    queue_id: int,
    snapshot: Annotated[str, Form(pattern=DIGEST_PATTERN)],
    confirmation: Annotated[str, Form(pattern=DIGEST_PATTERN)],
    replacements: ReleaseReplacementService = Depends(get_replacements),
) -> Response:
    result = replacements.confirm(provider, queue_id, snapshot, confirmation)
    if isinstance(result, ReleaseReview):
        return _render_review(request, result, provider, queue_id, snapshot, status_code=409)
    return _replacement_redirect(request, result.id)


@router.get("/downloads/replacements/{replacement_id}", response_class=HTMLResponse)
def replacement_result(
    request: Request,
    replacement_id: int,
    replacements: ReleaseReplacementService = Depends(get_replacements),
) -> HTMLResponse:
    replacement = replacements.get(replacement_id)
    if replacement is None:
        raise HTTPException(status_code=404)
    return templates.TemplateResponse(
        request, "release_replacement.html", {
            "app_name": "Blip", "replacement": replacement, "can_retry": replacements.can_retry(replacement),
        }, headers=NO_STORE,
    )


@router.post("/downloads/replacements/{replacement_id}/retry")
def retry_replacement_search(
    request: Request,
    replacement_id: int,
    attempt: Annotated[int, Form(ge=0)],
    confirmation: Annotated[str, Form(pattern=DIGEST_PATTERN)],
    replacements: ReleaseReplacementService = Depends(get_replacements),
) -> RedirectResponse:
    replacement = replacements.get(replacement_id)
    if replacement is None or replacement.confirmation != confirmation:
        raise HTTPException(status_code=404)
    replacements.retry_search(replacement, attempt)
    return _replacement_redirect(request, replacement.id)
