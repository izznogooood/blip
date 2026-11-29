import logging
from json import JSONDecodeError
from typing import Literal
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, Form, Path, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.clients.sonarr_client import SonarrClient, SonarrSearchOutcomeUnknown
from app.clients.tmdb_client import TMDBClient
from app.core.database import get_session
from app.services.cache_service import CacheService
from app.services.series_service import SeriesAddError, SeriesManagementError, SeriesService
from app.services.settings_service import SettingsService
from app.web.routes import templates

logger = logging.getLogger(__name__)
router = APIRouter()

ManagementResult = Literal["saved", "queued", "complete"]
_MANAGEMENT_MESSAGES = {
    "saved": "Monitoring preferences saved.",
    "queued": "Search queued in Sonarr.",
    "complete": "There are no missing aired episodes in this season.",
}


def get_series_service(session: Session = Depends(get_session)) -> SeriesService | None:
    settings = SettingsService(session)
    resolved = settings.resolve()
    if not resolved.tmdb_api_key:
        return None
    sonarr_settings = settings.resolve_sonarr()
    sonarr = None
    if sonarr_settings.base_url and sonarr_settings.api_key:
        sonarr = SonarrClient(sonarr_settings.base_url, sonarr_settings.api_key)
    return SeriesService(
        TMDBClient(resolved.tmdb_api_key),
        cache=CacheService(session),
        sonarr=sonarr,
        root_folder=sonarr_settings.default_root_folder,
        quality_profile_id=sonarr_settings.default_quality_profile_id,
    )


@router.get("/series", response_class=HTMLResponse)
def browse_series(
    request: Request,
    page: int = Query(1, ge=1),
    query: str = Query("", max_length=200),
    service: SeriesService | None = Depends(get_series_service),
) -> HTMLResponse:
    query = query.strip()
    partial = (
        request.headers.get("HX-Request") == "true"
        and request.headers.get("HX-History-Restore-Request") != "true"
    )
    append = partial and page > 1
    page_data = None
    error = None
    if service is None:
        error = "TMDB API key is not configured."
    else:
        try:
            page_data = service.search(query, page) if query else service.popular(page)
        except (httpx.HTTPError, JSONDecodeError, ValidationError) as exc:
            logger.warning(
                "Series %s request failed (%s, page=%s)",
                "search" if query else "browse", type(exc).__name__, page,
            )
            error = (
                "Series search is temporarily unavailable." if query
                else "Popular series are temporarily unavailable."
            )

    next_page = None
    if error and append:
        next_page = page
    elif page_data and page_data.has_more:
        next_page = page_data.page + 1

    template = "series.html"
    headers = {"Vary": "HX-Request, HX-History-Restore-Request"}
    if append:
        template = "partials/series_results.html"
    elif partial:
        template = "partials/series_grid.html"
        headers["HX-Replace-Url"] = f"/series?{urlencode({'query': query})}" if query else "/series"

    return templates.TemplateResponse(
        request,
        template,
        {
            "app_name": "Blip",
            "series": page_data.series if page_data else [],
            "error": error,
            "append": append,
            "next_page": next_page,
            "query": query,
        },
        headers=headers,
    )


@router.get("/series/{series_id}", response_class=HTMLResponse)
def series_detail(
    request: Request,
    series_id: int = Path(gt=0),
    query: str = Query("", max_length=200),
    result: str = Query(""),
    service: SeriesService | None = Depends(get_series_service),
) -> HTMLResponse:
    return _render_detail(request, series_id, query, service, management_notice=_MANAGEMENT_MESSAGES.get(result))


@router.post("/series/{series_id}/add", response_class=HTMLResponse, response_model=None)
def add_series(
    request: Request,
    series_id: int = Path(gt=0),
    query: str = Query("", max_length=200),
    seasons: list[int] = Form(default_factory=list),
    future: bool = Form(False),
    action: Literal["add", "search"] = Form("add"),
    quality_profile_id: int | None = Form(None),
    service: SeriesService | None = Depends(get_series_service),
) -> HTMLResponse | RedirectResponse:
    selected = set(seasons)
    status_code = 400
    if service is None:
        add_error = "TMDB API key is not configured."
        status_code = 503
    else:
        try:
            service.add(
                series_id, seasons=selected, future=future, search=action == "search",
                quality_profile_id=quality_profile_id,
            )
        except SeriesAddError as exc:
            add_error = str(exc)
        except (httpx.HTTPError, JSONDecodeError, ValidationError) as exc:
            logger.warning("Series add failed (%s, series_id=%s)", type(exc).__name__, series_id)
            add_error = "Could not add this series. Check your Sonarr settings or try again."
            status_code = 502
        else:
            return _detail_redirect(series_id, query)

    return _render_detail(
        request, series_id, query, service,
        selected=selected, future=future, quality_profile_id=quality_profile_id,
        add_error=add_error, status_code=status_code,
    )


@router.post("/series/{series_id}/manage", response_class=HTMLResponse, response_model=None)
def manage_series(
    request: Request,
    series_id: int = Path(gt=0),
    query: str = Query("", max_length=200),
    action: Literal["monitor", "unmonitor", "monitor-future", "unmonitor-future", "search"] = Form(),
    season_number: int | None = Form(None, ge=0),
    service: SeriesService | None = Depends(get_series_service),
) -> HTMLResponse | RedirectResponse:
    if service is None:
        return _render_detail(request, series_id, query, service)
    status_code = 400
    try:
        if action in {"monitor-future", "unmonitor-future"}:
            service.save_monitoring(series_id, season_number=None, enabled=action == "monitor-future")
            result = "saved"
        elif season_number is None:
            raise SeriesManagementError("Select a season first.")
        elif action == "search":
            result = "queued" if service.search_season(series_id, season_number) else "complete"
        else:
            service.save_monitoring(series_id, season_number=season_number, enabled=action == "monitor")
            result = "saved"
    except SeriesManagementError as exc:
        management_error = str(exc)
    except SonarrSearchOutcomeUnknown:
        management_error = "Sonarr did not confirm the season search. Check Sonarr’s search activity."
        status_code = 502
    except (httpx.HTTPError, JSONDecodeError, ValidationError) as exc:
        logger.warning("Sonarr season %s failed (%s, series_id=%s)", action, type(exc).__name__, series_id)
        management_error = (
            "Could not start the season search in Sonarr. Try again."
            if action == "search" else "Could not save monitoring preferences in Sonarr. Try again."
        )
        status_code = 502
    else:
        return _detail_redirect(series_id, query, result=result)

    return _render_detail(
        request, series_id, query, service, management_error=management_error, status_code=status_code,
    )


def _detail_redirect(series_id: int, query: str, *, result: ManagementResult | None = None) -> RedirectResponse:
    params = {}
    if query.strip():
        params["query"] = query.strip()
    if result:
        params["result"] = result
    suffix = f"?{urlencode(params)}" if params else ""
    return RedirectResponse(f"/series/{series_id}{suffix}", status_code=303)


def _render_detail(
    request: Request,
    series_id: int,
    query: str,
    service: SeriesService | None,
    *,
    selected: set[int] | None = None,
    future: bool = False,
    quality_profile_id: int | None = None,
    add_error: str | None = None,
    management_error: str | None = None,
    management_notice: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    detail = None
    error = None
    if service is None:
        error = "TMDB API key is not configured."
        status_code = 503
    else:
        try:
            detail = service.details(series_id)
        except (httpx.HTTPError, JSONDecodeError, ValidationError) as exc:
            logger.warning("Series details failed (%s, series_id=%s)", type(exc).__name__, series_id)
            if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 404:
                error = "TMDB could not find this series."
                status_code = 404
            else:
                error = "Series details are temporarily unavailable."
                status_code = 502

    can_add = bool(detail and (
        detail.library_status == "matched" or (add_error and detail.library_status != "in_library")
    ))
    profiles = []
    profiles_error = None
    default_profile_id = None
    if service is not None and can_add:
        default_profile_id = service.default_quality_profile_id
        if quality_profile_id is None:
            quality_profile_id = default_profile_id
        try:
            profiles = service.quality_profiles()
        except (httpx.HTTPError, JSONDecodeError, ValidationError) as exc:
            logger.warning("Sonarr quality profiles failed (%s)", type(exc).__name__)
            profiles_error = "Could not load TV quality profiles from Sonarr."

    return templates.TemplateResponse(
        request,
        "series_detail.html",
        {
            "app_name": "Blip",
            "detail": detail,
            "error": error,
            "query": query.strip(),
            "selected": selected or set(),
            "future": future,
            "add_error": add_error,
            "management_error": management_error,
            "management_notice": management_notice,
            "can_add": can_add,
            "profiles": profiles,
            "profiles_error": profiles_error,
            "default_profile_id": default_profile_id,
            "quality_profile_id": quality_profile_id,
        },
        status_code=status_code,
    )
