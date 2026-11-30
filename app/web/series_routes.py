import logging
from json import JSONDecodeError
from typing import Literal
from urllib.parse import quote, urlencode

import httpx
from fastapi import APIRouter, Depends, Form, Path, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.clients.sonarr_client import SonarrClient, SonarrSearchOutcomeUnknown
from app.clients.tmdb_client import TMDBClient
from app.core.database import get_session
from app.schemas.movie import Genre
from app.services.cache_service import CacheService
from app.services.series_service import (
    LIBRARY_SORTS, SERIES_LISTS, SeriesAddError, SeriesManagementError, SeriesService, SonarrNotConfigured,
)
from app.services.settings_service import SettingsService
from app.web.routes import templates

logger = logging.getLogger(__name__)
router = APIRouter()

ManagementResult = Literal["saved", "queued", "complete", "profile"]
_MANAGEMENT_MESSAGES = {
    "saved": "Monitoring preferences saved.",
    "profile": "Quality profile saved.",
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


_LIST_IDS = [list_id for list_id, _ in SERIES_LISTS]
_LIST_LABELS = dict(SERIES_LISTS)
_LIST_ERRORS = {
    "trending": "Trending series are temporarily unavailable.",
    "on_the_air": "Shows on the air are temporarily unavailable.",
    "new": "New series are temporarily unavailable.",
    "top_rated": "Top rated series are temporarily unavailable.",
}


def _parse_genre(genre_id: str) -> int | None:
    """A positive genre id, or None for a blank or invalid value."""
    if genre_id.isascii() and genre_id.isdigit() and int(genre_id) > 0:
        return int(genre_id)
    return None


def _list_params(query: str, category: str, sort: str, genre_id: int | None = None) -> dict[str, str]:
    """URL parameters identifying a series list. Defaults and unknown values are left out.

    A search within In Sonarr filters the library; any other search covers all of TMDB.
    A genre replaces the TMDB tabs, and Trending (the default tab) is never written out.
    """
    if category == "sonarr":
        params = {"category": category}
        if sort in LIBRARY_SORTS[1:]:
            params["sort"] = sort
        if query:
            params["query"] = query
        return params
    if query:
        return {"query": query}
    if genre_id:
        return {"genre_id": str(genre_id)}
    if category in _LIST_IDS[1:]:
        return {"category": category}
    return {}


def _list_qs(params: dict[str, str]) -> str:
    return urlencode(params, quote_via=quote)


def _detail_list_params(
    query: str = Query("", max_length=200),
    category: str = Query("", max_length=20),
    sort: str = Query("", max_length=20),
    genre_id: str = Query("", max_length=10),
) -> dict[str, str]:
    """The list a detail page was opened from, so it can link back to it."""
    return _list_params(query.strip(), category, sort, _parse_genre(genre_id))


def _genre_caption(genres: list[Genre], genre_id: int) -> str:
    name = next((genre.name for genre in genres if genre.id == genre_id), None)
    return f"{name} — top rated series" if name else "Top rated series in this genre"


@router.get("/series", response_class=HTMLResponse)
def browse_series(
    request: Request,
    page: int = Query(1, ge=1),
    query: str = Query("", max_length=200),
    category: str = Query("", max_length=20),
    sort: str = Query("", max_length=20),
    genre_id: str = Query("", max_length=10),
    service: SeriesService | None = Depends(get_series_service),
) -> HTMLResponse:
    query = query.strip()
    list_params = _list_params(query, category, sort, _parse_genre(genre_id))
    category = list_params.get("category", _LIST_IDS[0])
    sort = list_params.get("sort", LIBRARY_SORTS[0])
    genre = int(list_params["genre_id"]) if "genre_id" in list_params else None
    partial = (
        request.headers.get("HX-Request") == "true"
        and request.headers.get("HX-History-Restore-Request") != "true"
    )
    append = partial and page > 1
    page_data = None
    error = None
    notice = None
    caption = None
    genres: list[Genre] = []
    if service is not None and not append and (genre or not partial):
        try:
            genres = service.genres()
        except (httpx.HTTPError, JSONDecodeError, ValidationError) as exc:
            logger.warning("Series genres request failed (%s)", type(exc).__name__)
    if service is None:
        error = "TMDB API key is not configured."
    elif category == "sonarr":
        try:
            page_data = service.library(page, sort, query)
        except SonarrNotConfigured:
            notice = "sonarr_unconfigured"
        except (httpx.HTTPError, JSONDecodeError, UnicodeDecodeError, ValidationError) as exc:
            logger.warning("Series sonarr category request failed (%s, page=%s)", type(exc).__name__, page)
            error = "Could not load shows from Sonarr. Try again later."
    else:
        if query:
            kind, fetch = "search", lambda: service.search(query, page)
            failure = "Series search is temporarily unavailable."
        elif genre:
            kind, fetch = "genre", lambda: service.genre_series(genre, page)
            failure = "Series in this genre are temporarily unavailable."
            caption = _genre_caption(genres, genre)
        else:
            kind, fetch = category, lambda: service.list_page(category, page)
            failure = _LIST_ERRORS[category]
        try:
            page_data = fetch()
        except (httpx.HTTPError, JSONDecodeError, ValidationError) as exc:
            logger.warning("Series %s request failed (%s, page=%s)", kind, type(exc).__name__, page)
            error = failure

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
        headers["HX-Replace-Url"] = f"/series?{urlencode(list_params)}" if list_params else "/series"

    return templates.TemplateResponse(
        request,
        template,
        {
            "app_name": "Blip",
            "series": page_data.series if page_data else [],
            "error": error,
            "notice": notice,
            "append": append,
            "page": page,
            "next_page": next_page,
            "query": query,
            "category": category,
            "sort": sort,
            "series_lists": SERIES_LISTS,
            "list_label": "In Sonarr" if category == "sonarr" else _LIST_LABELS[category],
            "series_genres": genres,
            "genre_id": genre,
            "caption": caption,
            "list_qs": _list_qs(list_params),
        },
        headers=headers,
    )


@router.get("/series/{series_id}", response_class=HTMLResponse)
def series_detail(
    request: Request,
    series_id: int = Path(gt=0),
    list_params: dict[str, str] = Depends(_detail_list_params),
    result: str = Query(""),
    service: SeriesService | None = Depends(get_series_service),
) -> HTMLResponse:
    return _render_detail(request, series_id, list_params, service, management_notice=_MANAGEMENT_MESSAGES.get(result))


@router.post("/series/{series_id}/add", response_class=HTMLResponse, response_model=None)
def add_series(
    request: Request,
    series_id: int = Path(gt=0),
    list_params: dict[str, str] = Depends(_detail_list_params),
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
            return _detail_redirect(series_id, list_params)

    return _render_detail(
        request, series_id, list_params, service,
        selected=selected, future=future, quality_profile_id=quality_profile_id,
        add_error=add_error, status_code=status_code,
    )


@router.post("/series/{series_id}/manage", response_class=HTMLResponse, response_model=None)
def manage_series(
    request: Request,
    series_id: int = Path(gt=0),
    list_params: dict[str, str] = Depends(_detail_list_params),
    action: Literal[
        "monitor", "unmonitor", "monitor-future", "unmonitor-future", "search", "quality-profile",
    ] = Form(),
    season_number: int | None = Form(None, ge=0),
    quality_profile_id: int | None = Form(None),
    service: SeriesService | None = Depends(get_series_service),
) -> HTMLResponse | RedirectResponse:
    if service is None:
        return _render_detail(request, series_id, list_params, service)
    status_code = 400
    try:
        if action == "quality-profile":
            service.save_quality_profile(series_id, quality_profile_id)
            result = "profile"
        elif action in {"monitor-future", "unmonitor-future"}:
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
        management_error = {
            "search": "Could not start the season search in Sonarr. Try again.",
            "quality-profile": "Could not save the quality profile in Sonarr. Try again.",
        }.get(action, "Could not save monitoring preferences in Sonarr. Try again.")
        status_code = 502
    else:
        return _detail_redirect(series_id, list_params, result=result)

    return _render_detail(
        request, series_id, list_params, service, management_error=management_error, status_code=status_code,
    )


def _detail_redirect(
    series_id: int, list_params: dict[str, str], *, result: ManagementResult | None = None,
) -> RedirectResponse:
    params = dict(list_params)
    if result:
        params["result"] = result
    suffix = f"?{urlencode(params)}" if params else ""
    return RedirectResponse(f"/series/{series_id}{suffix}", status_code=303)


def _render_detail(
    request: Request,
    series_id: int,
    list_params: dict[str, str],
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
    in_library = bool(detail and detail.library_status == "in_library")
    if service is not None and (can_add or in_library):
        default_profile_id = service.default_quality_profile_id
        if can_add and quality_profile_id is None:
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
            "query": list_params.get("query", ""),
            "list_qs": _list_qs(list_params),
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
