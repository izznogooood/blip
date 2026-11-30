from collections.abc import Callable, Iterator
from copy import deepcopy
from datetime import date, timedelta
from json import loads
import re

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.clients.sonarr_client import SonarrClient
from app.clients.tmdb_client import TMDBClient
from app.core.database import Base
from app.main import app
from app.services.cache_service import CacheService
from app.services.movie_service import MovieService
from app.services.series_service import SeriesService
from app.web.series_routes import get_series_service

_HX = {"HX-Request": "true"}
_FAKE_KEY = "test-tmdb-key"
_SONARR_KEY = "test-sonarr-key"
_SONARR_PROFILES = [{"id": 7, "name": "HD"}, {"id": 8, "name": "Ultra HD"}]
_TV_GENRES = [{"id": 18, "name": "Drama"}, {"id": 10765, "name": "Sci-Fi & Fantasy"}]


@pytest.fixture
def cache() -> Iterator[CacheService]:
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield CacheService(session)
    engine.dispose()


@pytest.fixture
def browse(cache: CacheService) -> Iterator[Callable]:
    def make_client(
        handler: Callable[[httpx.Request], httpx.Response],
        sonarr_handler: Callable[[httpx.Request], httpx.Response] | None = None,
        *,
        root_folder: str | None = "/tv",
        quality_profile_id: int | None = 7,
        genres: list[dict] | None = _TV_GENRES,
        profiles: list[dict] | None = _SONARR_PROFILES,
    ) -> TestClient:
        def tmdb_handler(request: httpx.Request) -> httpx.Response:
            # The Series page loads the TV genre list; pass genres=None to let the handler answer it.
            if genres is not None and request.url.path == "/3/genre/tv/list":
                return httpx.Response(200, json={"genres": genres})
            return handler(request)

        tmdb = TMDBClient(_FAKE_KEY, transport=httpx.MockTransport(tmdb_handler))
        sonarr = None
        if sonarr_handler is not None:
            def sonarr_wrapper(request: httpx.Request) -> httpx.Response:
                # Detail pages load quality profiles; pass profiles=None to let the handler answer.
                if profiles is not None and request.url.path == "/api/v3/qualityprofile":
                    return httpx.Response(200, json=profiles)
                return sonarr_handler(request)

            sonarr = SonarrClient(
                "http://sonarr.test", _SONARR_KEY, transport=httpx.MockTransport(sonarr_wrapper)
            )
        app.dependency_overrides[get_series_service] = lambda: SeriesService(
            tmdb, cache=cache, sonarr=sonarr, root_folder=root_folder,
            quality_profile_id=quality_profile_id,
        )
        return TestClient(app)

    yield make_client
    app.dependency_overrides.pop(get_series_service, None)


def test_browse_two_pages_and_return_link(browse: Callable) -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/3/trending/tv/week"
        page = int(request.url.params["page"])
        requests.append(page)
        shows = {
            1: {"id": 42, "name": "First Show", "first_air_date": "2024-05-12",
                "poster_path": "/first.jpg", "vote_average": 8.24},
            2: {"id": 43, "original_name": "Second Show"},
        }
        return httpx.Response(200, json={"page": page, "total_pages": 2, "results": [shows[page]]})

    client = browse(handler)
    first = client.get("/series")
    assert first.status_code == 200
    assert 'aria-pressed="true"' in _button(first.text, "trending")
    assert '<h1 class="sr-only">Trending</h1>' in first.text
    assert 'id="series-card-42"' in first.text
    assert "First Show" in first.text
    assert "2024" in first.text
    assert "8.2" in first.text
    assert "https://image.tmdb.org/t/p/w500/first.jpg" in first.text
    assert first.text.count('href="/series" aria-current="page"') == 1
    assert first.text.count("Movies") == 1
    assert 'href="/series?page=2"' in first.text
    assert 'hx-get="/series?page=2"' in first.text
    assert 'hx-target="#series-pagination"' in first.text
    assert _FAKE_KEY not in first.text

    second = client.get("/series?page=2", headers=_HX)
    assert second.status_code == 200
    assert "HX-Request" in second.headers["vary"]
    assert "Second Show" in second.text
    assert "No poster" in second.text
    assert "First Show" not in second.text
    assert "Load More" not in second.text
    assert "<html" not in second.text

    direct = client.get("/series?page=2")
    assert 'aria-pressed="true"' in _button(direct.text, "trending")
    assert "Second Show" in direct.text
    assert requests == [1, 2]


def test_empty_series(browse: Callable) -> None:
    client = browse(lambda request: httpx.Response(200, json={"results": [], "total_pages": 0}))
    response = client.get("/series")
    assert "No series to show." in response.text
    assert "Load More" not in response.text


def test_live_series_search_replaces_grid_and_can_clear(browse: Callable) -> None:
    def tmdb(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/3/trending/tv/week":
            show = {"id": 42, "name": "Trending Show"}
        else:
            assert request.url.path == "/3/search/tv"
            assert request.url.params["query"] == "North & South"
            show = {"id": 43, "name": "North & South"}
        return httpx.Response(200, json={"results": [show], "total_pages": 1})

    client = browse(tmdb)
    page = client.get("/series")
    assert 'hx-target="#series-discovery"' in page.text
    assert 'hx-indicator="#series-loading"' in page.text
    assert 'id="series-loading" role="status"' in page.text
    assert "htmx-indicator fixed inset-0" in page.text
    assert 'id="series-trending-button" type="submit"' in page.text
    assert 'aria-pressed="true"' in page.text

    search = client.get("/series", params={"query": "North & South"}, headers=_HX)
    assert search.status_code == 200
    assert search.headers["HX-Replace-Url"] == "/series?query=North+%26+South"
    assert "Series Search" in search.text
    assert 'id="series-card-43"' in search.text
    assert 'id="series-search-form"' not in search.text
    assert 'id="series-loading"' not in search.text
    assert "<html" not in search.text

    cleared = client.get("/series", headers=_HX)
    assert cleared.headers["HX-Replace-Url"] == "/series"
    assert "Series Search" not in cleared.text
    assert 'id="series-card-42"' in cleared.text

    restored = client.get(
        "/series", params={"query": "North & South"},
        headers={**_HX, "HX-History-Restore-Request": "true"},
    )
    assert "<html" in restored.text
    assert 'value="North &amp; South"' in restored.text
    assert 'aria-pressed="false"' in restored.text
    assert "HX-Replace-Url" not in restored.headers


def test_unavailable_series_and_retry(browse: Callable, caplog: pytest.LogCaptureFixture) -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts <= 2:
            return httpx.Response(503)
        return httpx.Response(200, json={"page": 2, "total_pages": 2, "results": [{"id": 7, "name": "Recovered"}]})

    client = browse(handler)
    first = client.get("/series")
    assert first.status_code == 200
    assert "Trending series are temporarily unavailable." in first.text
    second = client.get("/series?page=2", headers=_HX)
    assert second.status_code == 200
    assert "Trending series are temporarily unavailable." in second.text
    assert 'hx-get="/series?page=2"' in second.text
    assert "Retry" in second.text
    assert "<html" not in second.text
    assert _FAKE_KEY not in first.text + second.text + caplog.text
    assert "Recovered" in client.get("/series?page=2", headers=_HX).text


def test_series_without_tmdb_key() -> None:
    app.dependency_overrides[get_series_service] = lambda: None
    try:
        response = TestClient(app).get("/series")
    finally:
        app.dependency_overrides.pop(get_series_service)
    assert response.status_code == 200
    assert "TMDB API key is not configured." in response.text


def test_movie_and_series_cache_entries_with_same_tmdb_id(cache: CacheService) -> None:
    paths = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        paths.append(path)
        if path == "/3/movie/42":
            return httpx.Response(200, json={"id": 42, "title": "Movie 42"})
        assert path == "/3/trending/tv/week"
        return httpx.Response(200, json={"results": [{"id": 42, "name": "Show 42"}]})

    tmdb = TMDBClient(_FAKE_KEY, transport=httpx.MockTransport(handler))
    movies = MovieService(tmdb, cache=cache)
    series = SeriesService(tmdb, cache=cache)
    for _ in range(2):
        assert movies.details(42).title == "Movie 42"
        show = series.trending().series[0]
        assert (show.id, show.title) == (42, "Show 42")
    assert paths == ["/3/movie/42", "/3/trending/tv/week"]
    assert cache.get("tmdb:movie:detail:42")["title"] == "Movie 42"
    assert cache.get("tmdb:tv:list:trending:1")["results"][0]["name"] == "Show 42"


def test_search_remakes_match_only_by_tvdb_id(browse: Callable, caplog: pytest.LogCaptureFixture) -> None:
    title = "North & South"
    original = {"id": 42, "name": title, "first_air_date": "1985-11-03"}
    remake = {"id": 43, "name": title, "first_air_date": "2004-11-14"}
    sonarr_requests = []

    def tmdb(request: httpx.Request) -> httpx.Response:
        match request.url.path:
            case "/3/search/tv":
                assert request.url.params["query"] == title
                page = int(request.url.params["page"])
                return httpx.Response(200, json={
                    "page": page, "total_pages": 2, "results": [original if page == 1 else remake],
                })
            case "/3/tv/42":
                return httpx.Response(200, json={
                    **original, "overview": "The original synopsis.",
                    "seasons": [
                        {"season_number": 1, "name": "Book One", "episode_count": 6},
                        {"season_number": 0, "name": "Specials", "episode_count": 1},
                    ],
                })
            case "/3/tv/43":
                return httpx.Response(200, json={**remake, "overview": "The remake synopsis."})
            case "/3/tv/42/external_ids":
                return httpx.Response(200, json={"tvdb_id": 100})
            case "/3/tv/43/external_ids":
                return httpx.Response(200, json={"tvdb_id": 200})
        pytest.fail(f"Unexpected TMDB endpoint {request.url.path}")

    def sonarr(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-Api-Key"] == _SONARR_KEY
        sonarr_requests.append((request.url.path, dict(request.url.params)))
        # Even if the library endpoint returns the original for both queries,
        # the remake must fall through to its own exact lookup.
        if request.url.path == "/api/v3/series":
            return httpx.Response(200, json=[{"id": 5, "title": title, "tvdbId": 100}])
        if request.url.path == "/api/v3/qualityprofile":
            return httpx.Response(200, json=_SONARR_PROFILES)
        assert request.url.path == "/api/v3/series/lookup"
        return httpx.Response(200, json=[{"title": title, "tvdbId": 100}, {"tvdbId": 200}])

    client = browse(tmdb, sonarr, profiles=None)
    first = client.get("/series", params={"query": f"  {title}  "})
    assert first.status_code == 200
    assert "Series Search" in first.text
    assert "1985" in first.text
    assert 'href="/series/42?query=North%20%26%20South"' in first.text
    assert 'hx-get="/series?page=2&amp;query=North%20%26%20South"' in first.text
    next_page = client.get("/series", params={"query": title, "page": 2}, headers=_HX)
    assert "2004" in next_page.text
    assert 'href="/series/43?query=North%20%26%20South"' in next_page.text
    assert "<html" not in next_page.text
    assert not sonarr_requests

    original_page = client.get("/series/42", params={"query": title})
    assert original_page.status_code == 200
    assert "(1985)" in original_page.text
    assert "The original synopsis." in original_page.text
    assert "In your Sonarr library" in original_page.text
    assert original_page.text.index("Book One") < original_page.text.index("Specials")
    assert "1 episode</span>" in original_page.text
    assert "6 episodes</span>" in original_page.text
    assert 'href="/series?query=North%20%26%20South"' in original_page.text

    remake_page = client.get("/series/43", params={"query": title})
    assert remake_page.status_code == 200
    assert "(2004)" in remake_page.text
    assert "The remake synopsis." in remake_page.text
    assert "Found in Sonarr and available to add" in remake_page.text
    assert "In your Sonarr library" not in remake_page.text
    assert sonarr_requests == [
        ("/api/v3/series", {"tvdbId": "100"}),
        ("/api/v3/qualityprofile", {}),
        ("/api/v3/series", {"tvdbId": "200"}),
        ("/api/v3/series/lookup", {"term": "tvdb:200"}),
        ("/api/v3/qualityprofile", {}),
    ]
    for key in (_FAKE_KEY, _SONARR_KEY):
        assert key not in first.text + next_page.text + original_page.text + remake_page.text + caplog.text


@pytest.mark.parametrize(
    ("tvdb_id", "sonarr_result", "expected"),
    [
        (None, "unused", "TMDB has no TVDB ID for this series"),
        (200, "wrong_id", "Sonarr has no matching series for this TVDB ID."),
        (200, "offline", "Library status is unknown."),
        (200, "unconfigured", "Connect Sonarr in Settings to check library status."),
        (200, "mapping_unavailable", "TVDB mapping is temporarily unavailable"),
    ],
)
def test_series_detail_with_unresolved_library_status(
    browse: Callable, caplog: pytest.LogCaptureFixture, tvdb_id: int | None,
    sonarr_result: str, expected: str,
) -> None:
    def tmdb(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/3/tv/43":
            return httpx.Response(200, json={"id": 43, "name": "A Series", "overview": "The synopsis."})
        assert request.url.path == "/3/tv/43/external_ids"
        if sonarr_result == "mapping_unavailable":
            return httpx.Response(503)
        return httpx.Response(200, json={"tvdb_id": tvdb_id})

    def sonarr(request: httpx.Request) -> httpx.Response:
        assert sonarr_result in {"offline", "wrong_id"}
        if sonarr_result == "offline":
            raise httpx.ConnectError(f"Unavailable {_SONARR_KEY}", request=request)
        if request.url.path == "/api/v3/series":
            return httpx.Response(200, json=[])
        assert request.url.path == "/api/v3/series/lookup"
        assert request.url.params["term"] == "tvdb:200"
        return httpx.Response(200, json=[{"title": "A Series", "tvdbId": 400}])

    client = browse(tmdb, None if sonarr_result == "unconfigured" else sonarr)
    response = client.get("/series/43")
    assert response.status_code == 200
    assert "The synopsis." in response.text
    assert expected in response.text
    assert _SONARR_KEY not in response.text + caplog.text
    assert _FAKE_KEY not in response.text + caplog.text


def _season_tmdb(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/3/tv/43/external_ids":
        return httpx.Response(200, json={"tvdb_id": 200})
    assert request.url.path == "/3/tv/43"
    return httpx.Response(200, json={
        "id": 43, "name": "A Series",
        "seasons": [
            {"season_number": 0, "name": "Specials"},
            {"season_number": 1},
            {"season_number": 4, "air_date": "2025-07-15"},
        ],
    })


@pytest.mark.parametrize("series_type", ["daily", "standard", None])
@pytest.mark.parametrize(
    ("action", "future", "selected", "default_profile_id", "profile_id"),
    [
        ("add", False, [4], 7, None),
        ("search", False, [4], 7, None),
        ("search", True, [4], 7, 8),
        ("add", True, [], None, 8),
    ],
)
def test_add_series_seasons(
    browse: Callable, action: str, future: bool, selected: list[int],
    default_profile_id: int | None, profile_id: int | None, series_type: str | None,
) -> None:
    calls = []
    library = []
    type_field = {"seriesType": series_type} if series_type is not None else {}

    def sonarr(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-Api-Key"] == _SONARR_KEY
        calls.append(request.method + " " + request.url.path)
        if request.method == "POST":
            assert request.url.path == "/api/v3/series"
            payload = loads(request.content)
            assert payload == {
                "tvdbId": 200, "title": "Exact Show", "rootFolderPath": "/tv",
                **type_field,
                "qualityProfileId": profile_id or default_profile_id, "seasonFolder": True, "monitored": True,
                "monitorNewItems": "all" if future else "none",
                "seasons": [
                    {"seasonNumber": 0, "monitored": False},
                    {"seasonNumber": 1, "monitored": False},
                    {"seasonNumber": 4, "monitored": bool(selected)},
                ],
                "addOptions": {"monitor": "skip", "searchForMissingEpisodes": action == "search"},
            }
            library.append({"id": 9, **payload})
            return httpx.Response(201, headers={"Location": "/api/v3/series/9"})
        if request.url.path == "/api/v3/series":
            assert request.url.params["tvdbId"] == "200"
            return httpx.Response(200, json=library)
        if request.url.path == "/api/v3/episode":
            assert dict(request.url.params) == {"seriesId": "9"}
            return httpx.Response(200, json=[])
        if request.url.path == "/api/v3/qualityprofile":
            return httpx.Response(200, json=_SONARR_PROFILES)
        assert request.url.path == "/api/v3/series/lookup"
        assert request.url.params["term"] == "tvdb:200"
        exact = {
            "tvdbId": 200, "title": "Exact Show",
            **type_field,
            "seasons": [{"seasonNumber": number, "monitored": True} for number in (1, 0, 4)],
        }
        return httpx.Response(200, json=[
            {"tvdbId": 100, "title": "Wrong Show", "seriesType": "anime"}, exact,
        ])

    client = browse(_season_tmdb, sonarr, quality_profile_id=default_profile_id, profiles=None)
    detail = client.get("/series/43?query=exact")
    assert detail.text.index("Season 4") < detail.text.index("Season 1") < detail.text.index("Specials")
    assert "(2025)" in detail.text
    assert 'name="seasons" value="4" />' in detail.text
    assert 'name="future" value="true" />' in detail.text
    assert ">Add</button>" in detail.text and ">Add + Search</button>" in detail.text
    assert '<option value="8">Ultra HD</option>' in detail.text
    if default_profile_id is None:
        assert '<option value="" disabled selected>Choose a TV quality profile</option>' in detail.text
    else:
        assert '<option value="7" selected>HD (default)</option>' in detail.text

    form = {"seasons": selected, "future": str(future), "action": action}
    if profile_id is not None:
        form["quality_profile_id"] = str(profile_id)
    result = client.post("/series/43/add?query=exact", data=form, follow_redirects=False)
    assert result.status_code == 303
    assert result.headers["location"] == "/series/43?query=exact"
    saved = client.get(result.headers["location"])
    assert "In your Sonarr library" in saved.text
    assert 'name="seasons"' not in saved.text
    assert 'id="series-quality-profile"' not in saved.text
    chosen = profile_id or default_profile_id
    assert f'<option value="{chosen}" selected>' in _library_profile_select(saved.text)
    assert [season["seasonNumber"] for season in library[0]["seasons"] if season["monitored"]] == selected

    duplicate = client.post("/series/43/add?query=exact", data=form, follow_redirects=False)
    assert duplicate.status_code == 303
    assert calls == [
        "GET /api/v3/series", "GET /api/v3/series/lookup", "GET /api/v3/qualityprofile",
        "GET /api/v3/series", "GET /api/v3/series/lookup", "POST /api/v3/series",
        "GET /api/v3/series", "GET /api/v3/episode", "GET /api/v3/qualityprofile", "GET /api/v3/series",
    ]


@pytest.mark.parametrize(
    ("root_folder", "lookup_seasons", "post_status", "status", "error"),
    [
        (None, [4], 201, 400, "Set a Sonarr root folder"),
        ("/tv", [1], 201, 400, "Sonarr does not list all the requested seasons"),
        ("/tv", [4], 400, 502, "Could not add this series"),
        ("/tv", [4], 503, 502, "Could not add this series"),
        ("/tv", [4], 409, 303, ""),
    ],
)
def test_add_series_preserves_choices_on_error(
    browse: Callable, caplog: pytest.LogCaptureFixture,
    root_folder: str | None, lookup_seasons: list[int], post_status: int, status: int, error: str,
) -> None:
    posted = False

    def sonarr(request: httpx.Request) -> httpx.Response:
        nonlocal posted
        if request.method == "POST":
            assert not posted
            posted = True
            assert loads(request.content)["qualityProfileId"] == 8
            return httpx.Response(post_status, json={"message": _SONARR_KEY})
        if request.url.path == "/api/v3/series":
            if posted and post_status == 503:
                return httpx.Response(503)
            return httpx.Response(200, json=[{"tvdbId": 200}] if posted and post_status == 409 else [])
        if request.url.path == "/api/v3/qualityprofile":
            if post_status == 503:
                raise httpx.ConnectError(f"Unavailable {_SONARR_KEY}", request=request)
            return httpx.Response(200, json=_SONARR_PROFILES)
        return httpx.Response(200, json=[{
            "tvdbId": 200, "title": "Exact Show",
            "seasons": [{"seasonNumber": number} for number in lookup_seasons],
        }])

    client = browse(_season_tmdb, sonarr, root_folder=root_folder, profiles=None)
    result = client.post(
        "/series/43/add",
        data={"seasons": [4], "future": "true", "action": "search", "quality_profile_id": "8"},
        follow_redirects=False,
    )
    assert result.status_code == status
    assert posted == (post_status != 201)
    if error:
        assert error in result.text
        assert 'name="seasons" value="4" checked' in result.text
        assert 'name="future" value="true" checked' in result.text
        if post_status == 503:
            assert '<option value="8" selected>Profile #8</option>' in result.text
            assert "Could not load TV quality profiles from Sonarr." in result.text
        else:
            assert '<option value="8" selected>Ultra HD</option>' in result.text
        assert _SONARR_KEY not in result.text + caplog.text


def _library_profile_select(html: str) -> str:
    return re.search(r'<select id="series-library-quality-profile".*?</select>', html, re.DOTALL).group()


@pytest.fixture
def library_show() -> dict:
    return {
        "id": 9, "tvdbId": 200, "path": "/tv/Exact Show", "qualityProfileId": 8,
        "tags": [3], "monitored": True, "monitorNewItems": "none",
        "seasons": [
            {"seasonNumber": 0, "monitored": False, "statistics": {"episodeFileCount": 0}},
            {"seasonNumber": 1, "monitored": True, "statistics": {"episodeFileCount": 3}},
            {"seasonNumber": 4, "monitored": False, "statistics": {"episodeFileCount": 1, "sizeOnDisk": 2048}},
            {"seasonNumber": 5, "monitored": True, "statistics": {"episodeFileCount": 0}},
        ],
    }


def _assert_season_monitoring(html: str, season_name: str, number: int, monitored: bool) -> None:
    row = next(row for row in html.split("<li ")[1:] if f'name="season_number" value="{number}"' in row)
    row = row.split("</li>")[0]
    state = "Season monitored" if monitored else "Season unmonitored"
    label = "Stop monitoring" if monitored else "Monitor"
    action = "unmonitor" if monitored else "monitor"
    assert f">{state}</span>" in row
    button = re.search(rf'<button [^>]*value="{action}"[^>]*>([^<]*)</button>', row)
    assert button is not None
    assert f'aria-label="{label} {season_name}"' in button.group(0)
    assert button.group(1) == label
    assert "aria-pressed" not in row


def _season_row(html: str, number: int) -> str:
    row = next(row for row in html.split("<li ")[1:] if f'name="season_number" value="{number}"' in row)
    return row.split("</li>")[0]


def _search_disabled(html: str, number: int) -> bool:
    button = re.search(r'<button [^>]*value="search"[^>]*>', _season_row(html, number))
    assert button is not None
    return re.search(r"\sdisabled\s", button.group(0)) is not None


@pytest.mark.parametrize(("upcoming", "expected", "fallback"), [
    # Earliest across seasons, even when unmonitored. Specials and undated episodes are ignored.
    ([
        (0, 1, "2998-01-01T00:00:00Z", True),
        (5, 1, "2999-03-01T00:00:00Z", True),
        (4, 8, "2999-02-05T02:00:00Z", False),
        (4, 9, None, True),
    ], "S04E08", "Tue 5 Feb 2999"),
    # A season released at once shows its first episode.
    ([(4, 3, "2999-02-05T02:00:00Z", True), (4, 2, "2999-02-05T02:00:00Z", True)], "S04E02", "Tue 5 Feb 2999"),
    ([(4, None, "2999-02-05T02:00:00Z", True)], "Season 4", "Tue 5 Feb 2999"),
    ([(4, 1, "2000-01-01T00:00:00Z", True), (4, 2, None, True), (0, 1, "2999-01-01T00:00:00Z", True)], None, None),
])
def test_series_detail_next_episode(
    browse: Callable, library_show: dict,
    upcoming: list[tuple], expected: str | None, fallback: str | None,
) -> None:
    episodes = [
        {
            "id": index, "seriesId": 9, "seasonNumber": season, "episodeNumber": number,
            "airDateUtc": air_date, "monitored": monitored, "hasFile": False,
        }
        for index, (season, number, air_date, monitored) in enumerate(upcoming, start=1)
    ]

    def sonarr(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v3/series":
            return httpx.Response(200, json=[library_show])
        return httpx.Response(200, json=episodes)

    response = browse(_season_tmdb, sonarr).get("/series/43")
    assert response.status_code == 200
    if expected is None:
        assert "Next episode:" not in response.text
    else:
        line = response.text.split("Next episode:")[1].split("</p>")[0]
        assert line.split()[0:2] == (expected.split() if " " in expected else [expected, "on"])
        assert 'datetime="2999-02-05T02:00:00+00:00" data-local-date' in line
        assert f">{fallback}</time>" in line


def _trailer_tmdb(videos: dict | None) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/3/tv/43/external_ids":
            return httpx.Response(200, json={"tvdb_id": 200})
        assert request.url.path == "/3/tv/43"
        assert request.url.params["append_to_response"] == "videos"
        payload = {"id": 43, "name": "A Series", "overview": "The synopsis."}
        if videos is not None:
            payload["videos"] = videos
        return httpx.Response(200, json=payload)

    return handler


@pytest.mark.parametrize("in_library", [False, True])
def test_series_detail_shows_trailer(browse: Callable, library_show: dict, in_library: bool) -> None:
    videos = {"results": [
        {"site": "YouTube", "type": "Teaser", "key": "teaser1", "official": True},
        {"site": "YouTube", "type": "Trailer", "key": "trailer1", "official": True},
    ]}

    def sonarr(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v3/series":
            return httpx.Response(200, json=[library_show])
        return httpx.Response(200, json=[])

    response = browse(_trailer_tmdb(videos), sonarr if in_library else None).get("/series/43")
    assert response.status_code == 200
    link = response.text.split('href="https://www.youtube.com/watch?v=trailer1"')[1].split("</a>")[0]
    assert 'target="_blank"' in link
    assert 'rel="noopener noreferrer"' in link
    assert "▶ Trailer" in link
    assert "teaser1" not in response.text
    if in_library:
        assert "Season 1" in response.text


@pytest.mark.parametrize("videos", [
    None,
    {"results": []},
    {"results": [{"site": "Vimeo", "type": "Trailer", "key": "v1"}]},
])
def test_series_detail_without_usable_trailer(browse: Callable, videos: dict | None) -> None:
    response = browse(_trailer_tmdb(videos)).get("/series/43")
    assert response.status_code == 200
    assert "▶ Trailer" not in response.text
    assert "youtube.com" not in response.text
    assert "The synopsis." in response.text
    assert "Connect Sonarr in Settings to check library status." in response.text


@pytest.mark.parametrize("status", [200, 503])
def test_series_detail_episode_counts(
    browse: Callable, library_show: dict, status: int, caplog: pytest.LogCaptureFixture,
) -> None:
    episode_requests = []
    episodes = [
        {
            "id": number, "seriesId": 9, "seasonNumber": 4, "monitored": True,
            "hasFile": number <= 7, "episodeFileId": 101 if number <= 7 else 0,
            "airDateUtc": "2000-01-01T00:00:00Z" if number <= 7 else "2999-01-01T00:00:00Z",
        }
        for number in range(1, 11)
    ]
    episodes.extend([
        {**episodes[0], "id": 11, "seasonNumber": 1, "hasFile": False},
        {**episodes[0], "id": 12, "seasonNumber": 1, "monitored": False, "hasFile": False, "episodeFileId": 0},
        {**episodes[0], "id": 13, "seriesId": 8},
    ])

    def sonarr(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v3/series":
            return httpx.Response(200, json=[library_show])
        assert request.url.path == "/api/v3/episode"
        episode_requests.append(dict(request.url.params))
        body = episodes if status == 200 else {"message": _SONARR_KEY}
        return httpx.Response(status, json=body)

    library_show["monitored"] = False
    client = browse(_season_tmdb, sonarr)
    response = client.get("/series/43")
    assert response.status_code == 200
    assert episode_requests == [{"seriesId": "9"}]
    assert "Series monitoring is paused in Sonarr." in response.text
    _assert_season_monitoring(response.text, "Season 4", 4, False)
    assert 'aria-label="Search Season 4 for missing episodes"' in response.text
    if status == 200:
        assert "10/10 episodes monitored" in response.text
        assert "7/10 episodes on disk" in response.text
        assert "1/2 episodes monitored" in response.text
        assert "1/2 episodes on disk" in response.text
        assert "No episodes listed in Sonarr" in response.text
        # Season 4 only lacks unaired episodes, Season 1 lacks aired ones, the others are empty.
        assert "3 not aired yet" in _season_row(response.text, 4)
        assert "not aired yet" not in _season_row(response.text, 1).lower()
        assert [_search_disabled(response.text, number) for number in (4, 1, 5, 0)] == [True, False, True, True]
    else:
        assert not any(_search_disabled(response.text, number) for number in (4, 1, 5, 0))
        assert "Episode counts unavailable" in response.text
        assert "No episodes listed in Sonarr" not in response.text
        assert _SONARR_KEY not in response.text + caplog.text


@pytest.mark.parametrize(
    ("action", "season_number"), [
        ("monitor", 4), ("unmonitor", 0), ("monitor-future", None), ("unmonitor-future", None),
    ],
)
def test_save_series_monitoring_merges_fresh_sonarr_settings(
    browse: Callable, library_show: dict, action: str, season_number: int | None,
) -> None:
    if action == "unmonitor-future":
        library_show["monitorNewItems"] = "all"
    if season_number == 0:
        library_show["seasons"][0]["monitored"] = True
    opened_show = deepcopy(library_show)
    puts = []
    calls = []

    def sonarr(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.url.path == "/api/v3/episode":
            return httpx.Response(200, json=[])
        if request.url.path == "/api/v3/series":
            assert request.url.params["tvdbId"] == "200"
            summary = library_show if puts else opened_show
            return httpx.Response(200, json=[{"id": 8, "tvdbId": 100}, summary])
        assert request.url.path == "/api/v3/series/9"
        if request.method == "PUT":
            assert calls[-2] == ("GET", "/api/v3/series/9")
            assert request.url.params["moveFiles"] == "false"
            payload = loads(request.content)
            puts.append(payload)
            library_show.update(payload)
            return httpx.Response(202)
        assert request.method == "GET"
        return httpx.Response(200, json=library_show)

    client = browse(_season_tmdb, sonarr, root_folder=None, quality_profile_id=None)
    opened = client.get("/series/43?query=exact")
    initial_future = "monitored" if action == "unmonitor-future" else "unmonitored"
    assert f"Future seasons {initial_future}" in opened.text
    _assert_season_monitoring(opened.text, "Season 4", 4, False)
    assert 'aria-label="Search Season 5 for missing episodes"' in opened.text
    _assert_season_monitoring(opened.text, "Season 1", 1, True)

    # Changes in Sonarr after Blip rendered the page. The list response is still stale.
    library_show["path"] = "/other/Exact Show"
    library_show["qualityProfileId"] = 11
    library_show["tags"] = [7]
    library_show["seasons"][1]["monitored"] = False
    library_show["seasons"][0]["monitored"] = True
    if season_number is not None:
        library_show["monitorNewItems"] = "all"
    expected = deepcopy(library_show)
    if season_number is None:
        expected["monitorNewItems"] = "all" if action == "monitor-future" else "none"
    else:
        season = next(season for season in expected["seasons"] if season["seasonNumber"] == season_number)
        season["monitored"] = action == "monitor"

    form = {"action": action}
    if season_number is not None:
        form["season_number"] = str(season_number)
    response = client.post("/series/43/manage?query=exact", data=form, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/series/43?query=exact&result=saved"
    assert puts == [expected]

    reopened = client.get(response.headers["location"])
    assert "Monitoring preferences saved." in reopened.text
    saved_future = "monitored" if expected["monitorNewItems"] == "all" else "unmonitored"
    assert f"Future seasons {saved_future}" in reopened.text
    _assert_season_monitoring(reopened.text, "Season 1", 1, False)
    if season_number == 4:
        _assert_season_monitoring(reopened.text, "Season 4", 4, True)
    if season_number == 0:
        _assert_season_monitoring(reopened.text, "Specials", 0, False)
    assert client.post("/series/43/manage", data=form, follow_redirects=False).status_code == 303
    assert len(puts) == 1


def test_failed_monitoring_save_shows_actual_flags(
    browse: Callable, library_show: dict, caplog: pytest.LogCaptureFixture,
) -> None:
    def sonarr(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v3/episode":
            return httpx.Response(200, json=[])
        if request.url.path == "/api/v3/series":
            return httpx.Response(200, json=[library_show])
        assert request.url.path == "/api/v3/series/9"
        if request.method == "PUT":
            assert loads(request.content)["seasons"][2]["monitored"] is True
            return httpx.Response(503, json={"message": _SONARR_KEY})
        return httpx.Response(200, json=library_show)

    client = browse(_season_tmdb, sonarr)
    response = client.post("/series/43/manage", data={"action": "monitor", "season_number": 4})
    assert response.status_code == 502
    assert "Could not save monitoring preferences in Sonarr" in response.text
    _assert_season_monitoring(response.text, "Season 4", 4, False)
    assert "Monitoring preferences saved." not in response.text
    assert _SONARR_KEY not in response.text + caplog.text


@pytest.mark.parametrize(("has_missing", "command_result"), [
    (False, "valid"), (True, "valid"), (True, "html"), (True, "invalid_id"),
])
def test_season_search_only_sends_missing_aired_episode_ids(
    browse: Callable, library_show: dict, has_missing: bool, command_result: str,
) -> None:
    posts = []
    episode = {"seriesId": 9, "seasonNumber": 4, "hasFile": False, "airDateUtc": "2000-04-01T12:00:00Z"}

    def sonarr(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v3/series":
            return httpx.Response(200, json=[library_show])
        if request.url.path == "/api/v3/series/9":
            assert request.method == "GET"
            return httpx.Response(200, json=library_show)
        if request.url.path == "/api/v3/episode":
            if "seasonNumber" not in request.url.params:
                return httpx.Response(200, json=[])
            assert dict(request.url.params) == {"seriesId": "9", "seasonNumber": "4"}
            return httpx.Response(200, json=[
                {**episode, "id": 1, "hasFile": True},
                {**episode, "id": 2, "episodeFileId": 102},
                {**episode, "id": 3, "airDateUtc": "2999-01-01T00:00:00Z"},
                {**episode, "id": 4, "airDateUtc": None},
                {**episode, "id": 5, "seasonNumber": 1},
                {**episode, "id": 6, "seriesId": 8},
                {**episode, "id": 7, "hasFile": not has_missing, "monitored": False},
            ])
        assert request.method == "POST" and request.url.path == "/api/v3/command"
        posts.append(loads(request.content))
        if command_result == "html":
            return httpx.Response(200, text="<html>Maintenance</html>")
        return httpx.Response(201, json={"id": True if command_result == "invalid_id" else 42})

    client = browse(_season_tmdb, sonarr)
    response = client.post("/series/43/manage", data={"action": "search", "season_number": 4})
    if has_missing:
        assert posts == [{"name": "EpisodeSearch", "episodeIds": [7]}]
        if command_result == "valid":
            assert response.status_code == 200
            assert "Search queued in Sonarr." in response.text
        else:
            assert response.status_code == 502
            assert "Sonarr did not confirm the season search" in response.text
            assert "Search queued in Sonarr." not in response.text
    else:
        assert response.status_code == 200
        assert posts == []
        assert "There are no missing aired episodes in this season." in response.text
    _assert_season_monitoring(response.text, "Season 4", 4, False)


def _library_show(tvdb_id: int, title: str, **fields: object) -> dict:
    return {"id": tvdb_id, "tvdbId": tvdb_id, "tmdbId": tvdb_id + 1000, "title": title,
            "sortTitle": title.lower(), **fields}


def _library_sonarr(shows: list[dict]) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v3/series"
        assert not request.url.params
        return httpx.Response(200, json=shows)

    return handler


def _library_tmdb(request: httpx.Request) -> httpx.Response:
    tmdb_id = int(request.url.path.removeprefix("/3/tv/"))
    return httpx.Response(200, json={"id": tmdb_id, "name": f"TMDB {tmdb_id}", "poster_path": f"/{tmdb_id}.jpg"})


def _card_ids(html: str) -> list[str]:
    return re.findall(r'id="series-card-([^"]+)"', html)


def _results_area(html: str) -> str:
    """The series results, without the page chrome (the nav has its own amber badge)."""
    return html.split('<div id="series-discovery">', 1)[1].split('<div id="series-loading"', 1)[0]


def _button(html: str, name: str) -> str:
    return re.search(rf'<button id="series-{name}-button".*?>', html, re.DOTALL).group()


_SORT_SHOWS = [
    _library_show(1, "charlie", sortTitle="Charlie", nextAiring="2030-03-01T20:00:00Z"),
    _library_show(2, "The Alpha", sortTitle="alpha"),
    _library_show(3, "Bravo", sortTitle="BRAVO", nextAiring="2030-01-01T20:00:00Z"),
    _library_show(4, "Delta"),
]


@pytest.mark.parametrize(
    ("sort", "expected"),
    [
        ("", ["1002", "1003", "1001", "1004"]),
        ("bogus", ["1002", "1003", "1001", "1004"]),
        ("next", ["1003", "1001", "1002", "1004"]),
    ],
)
def test_sonarr_category_sorting(browse: Callable, sort: str, expected: list[str]) -> None:
    client = browse(_library_tmdb, _library_sonarr(_SORT_SHOWS))
    response = client.get("/series", params={"category": "sonarr", "sort": sort})
    assert response.status_code == 200
    assert _card_ids(response.text) == expected
    suffix = "category=sonarr&amp;sort=next" if sort == "next" else "category=sonarr"
    assert f'href="/series/{expected[0]}?{suffix}"' in response.text
    assert f"https://image.tmdb.org/t/p/w500/{expected[0]}.jpg" in response.text
    assert 'aria-pressed="true"' in _button(response.text, "sonarr")
    assert 'aria-pressed="false"' in _button(response.text, "top_rated")
    selected = "next" if sort == "next" else "alpha"
    assert f'<option value="{selected}" selected>' in response.text
    assert "x-cloak>" not in response.text
    assert "No TMDB match" not in response.text


@pytest.mark.parametrize("tmdb_id", [0, None])
def test_sonarr_category_resolves_missing_tmdb_id_once(browse: Callable, tmdb_id: int | None) -> None:
    finds = []

    def tmdb(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/3/find/200":
            assert request.url.params["external_source"] == "tvdb_id"
            finds.append(request.url.path)
            return httpx.Response(200, json={"tv_results": [{"id": 43}]})
        return _library_tmdb(request)

    client = browse(tmdb, _library_sonarr([_library_show(200, "Found", tmdbId=tmdb_id)]))
    for _ in range(2):
        response = client.get("/series?category=sonarr")
        assert 'href="/series/43?category=sonarr"' in response.text
    assert finds == ["/3/find/200"]


@pytest.mark.parametrize(
    "find_response",
    [
        httpx.Response(200, json={"tv_results": []}),
        httpx.Response(500),
        httpx.Response(200, content=b"not json"),
        httpx.Response(200, json={"tv_results": [{}]}),
    ],
)
def test_sonarr_category_unmatched_show_is_not_linked(
    browse: Callable, caplog: pytest.LogCaptureFixture, find_response: httpx.Response,
) -> None:
    images = [
        {"coverType": "fanart", "remoteUrl": "https://artworks.test/fanart.jpg"},
        {"coverType": "poster", "url": "/MediaCover/1/poster.jpg",
         "remoteUrl": "https://artworks.test/poster.jpg"},
    ]
    shows = [
        _library_show(200, "Unmatched", tmdbId=0, year=2019, images=images),
        _library_show(201, "Bare", tmdbId=0, year=0, images=[{"coverType": "poster", "url": "/MediaCover/2/p.jpg"}]),
    ]
    client = browse(lambda request: find_response, _library_sonarr(shows))
    response = client.get("/series?category=sonarr")
    assert response.status_code == 200
    assert _card_ids(response.text) == ["sonarr-1-1", "sonarr-1-2"]
    assert response.text.count("No TMDB match") == 2
    assert 'href="/series/' not in response.text
    assert "Unmatched" in response.text and "2019" in response.text
    assert 'src="https://artworks.test/poster.jpg"' in response.text
    assert "No poster" in response.text
    assert "fanart.jpg" not in response.text and "MediaCover" not in response.text
    for key in (_FAKE_KEY, _SONARR_KEY):
        assert key not in response.text + caplog.text


@pytest.mark.parametrize(
    "failure",
    [
        httpx.Response(500),
        httpx.Response(200, content=b"not json"),
        httpx.Response(200, content=b'{"name": "\x81"}'),
        httpx.Response(200, json={"name": "No ID"}),
        httpx.Response(200, json={"id": "not a number"}),
    ],
)
def test_sonarr_category_tmdb_failure_only_affects_one_card(
    browse: Callable, caplog: pytest.LogCaptureFixture, failure: httpx.Response,
) -> None:
    def tmdb(request: httpx.Request) -> httpx.Response:
        return failure if request.url.path == "/3/tv/1001" else _library_tmdb(request)

    shows = [_library_show(1, "Broken"), _library_show(2, "Works")]
    client = browse(tmdb, _library_sonarr(shows))
    response = client.get("/series?category=sonarr")
    assert response.status_code == 200
    assert 'href="/series/1001?category=sonarr"' in response.text
    assert "Broken</h2>" in response.text
    assert "TMDB 1002" in response.text
    assert "No TMDB match" not in response.text
    assert "Could not load shows" not in response.text
    for key in (_FAKE_KEY, _SONARR_KEY):
        assert key not in response.text + caplog.text


def test_sonarr_category_without_sonarr(browse: Callable) -> None:
    client = browse(lambda request: pytest.fail("TMDB should not be called"))
    response = client.get("/series?category=sonarr")
    assert response.status_code == 200
    assert 'Connect Sonarr in <a href="/settings" class="underline">Settings</a> to see your shows.' in response.text
    assert "amber" not in _results_area(response.text)
    assert "There are no shows" not in response.text
    assert 'id="series-sonarr-button"' in response.text


@pytest.mark.parametrize(
    "failure",
    [
        httpx.Response(500),
        httpx.Response(401),
        httpx.Response(200, content=b"not json"),
        httpx.Response(200, content=b'["\x81"]'),
        httpx.Response(200, json={"unexpected": "shape"}),
        None,
    ],
)
def test_sonarr_category_unreachable_and_retry(
    browse: Callable, caplog: pytest.LogCaptureFixture, failure: httpx.Response | None,
) -> None:
    def sonarr(request: httpx.Request) -> httpx.Response:
        if failure is None:
            raise httpx.ConnectError(f"Unavailable {_SONARR_KEY}", request=request)
        return failure

    client = browse(lambda request: pytest.fail("TMDB should not be called"), sonarr)
    first = client.get("/series?category=sonarr")
    appended = client.get("/series?page=2&category=sonarr&sort=next", headers=_HX)
    for response in (first, appended):
        assert response.status_code == 200
        assert "Could not load shows from Sonarr. Try again later." in response.text
        assert "border-amber-700/50" in response.text
        assert "There are no shows" not in response.text
    assert "Retry" not in first.text
    assert "Retry" in appended.text
    assert 'hx-get="/series?page=2&amp;category=sonarr&amp;sort=next"' in appended.text
    assert "<html" not in appended.text
    assert _SONARR_KEY not in first.text + appended.text + caplog.text


def test_sonarr_category_empty_library(browse: Callable) -> None:
    client = browse(_library_tmdb, _library_sonarr([]))
    response = client.get("/series?category=sonarr")
    assert "There are no shows in your Sonarr library yet." in response.text
    assert "amber" not in _results_area(response.text)
    assert "Load More" not in response.text


@pytest.mark.parametrize("sort", ["", "next"])
def test_sonarr_category_paging(browse: Callable, sort: str) -> None:
    tmdb_calls = []

    def tmdb(request: httpx.Request) -> httpx.Response:
        tmdb_calls.append(request.url.path)
        return _library_tmdb(request)

    shows = [_library_show(number, f"Show {number:02}") for number in range(1, 26)]
    client = browse(tmdb, _library_sonarr(shows))
    suffix = "category=sonarr&amp;sort=next" if sort else "category=sonarr"
    first = client.get("/series", params={"category": "sonarr", "sort": sort})
    assert _card_ids(first.text) == [str(number) for number in range(1001, 1021)]
    assert len(tmdb_calls) == 20
    assert f'hx-get="/series?page=2&amp;{suffix}"' in first.text
    assert "Load More" in first.text

    second = client.get("/series", params={"category": "sonarr", "sort": sort, "page": 2}, headers=_HX)
    assert _card_ids(second.text) == [str(number) for number in range(1021, 1026)]
    assert len(tmdb_calls) == 25
    assert "Load More" not in second.text
    assert "<html" not in second.text
    assert "HX-Replace-Url" not in second.headers

    # A page past the end must not claim the whole library is empty.
    past_end = client.get("/series?category=sonarr&page=3")
    assert "No more series on this page." in past_end.text
    assert "There are no shows" not in past_end.text


@pytest.mark.parametrize(
    ("params", "replace_url"),
    [
        ({"category": "sonarr"}, "/series?category=sonarr"),
        ({"category": "sonarr", "sort": "alpha"}, "/series?category=sonarr"),
        ({"category": "sonarr", "sort": "next"}, "/series?category=sonarr&sort=next"),
        ({"category": "sonarr", "sort": "bogus"}, "/series?category=sonarr"),
        ({"category": "sonarr", "sort": "next", "query": ""}, "/series?category=sonarr&sort=next"),
        ({"category": "", "sort": "next", "query": ""}, "/series"),
        ({"category": "bogus", "sort": "next"}, "/series"),
        ({"category": "sonarr", "sort": "next", "query": "x"}, "/series?category=sonarr&sort=next&query=x"),
        ({"category": "bogus", "sort": "next", "query": "x"}, "/series?query=x"),
        ({"category": "trending"}, "/series"),
        ({"category": "popular"}, "/series"),
        ({"category": "on_the_air"}, "/series?category=on_the_air"),
        ({"category": "new", "sort": "next"}, "/series?category=new"),
        ({"category": "top_rated", "query": "x"}, "/series?query=x"),
        ({"genre_id": "18"}, "/series?genre_id=18"),
        ({"genre_id": "18", "category": "top_rated"}, "/series?genre_id=18"),
        ({"genre_id": "18", "query": "x"}, "/series?query=x"),
        ({"genre_id": "18", "category": "sonarr"}, "/series?category=sonarr"),
        ({"genre_id": ""}, "/series"),
        ({"genre_id": "abc"}, "/series"),
        ({"genre_id": "0"}, "/series"),
    ],
)
def test_series_list_url_state(browse: Callable, params: dict, replace_url: str) -> None:
    client = browse(
        lambda request: httpx.Response(200, json={"results": [], "total_pages": 0}),
        _library_sonarr([]),
    )
    response = client.get("/series", params=params, headers=_HX)
    assert response.status_code == 200
    assert response.headers["HX-Replace-Url"] == replace_url


def test_unknown_category_falls_back_to_trending(browse: Callable) -> None:
    def tmdb(request: httpx.Request) -> httpx.Response:
        assert request.url.path in {"/3/trending/tv/week", "/3/search/tv"}
        return httpx.Response(200, json={"results": [{"id": 42, "name": "From TMDB"}], "total_pages": 1})

    client = browse(tmdb, lambda request: pytest.fail("Sonarr should not be called"))
    trending = client.get("/series?category=bogus")
    assert 'href="/series/42"' in trending.text
    assert 'aria-pressed="true"' in _button(trending.text, "trending")
    assert 'aria-pressed="false"' in _button(trending.text, "sonarr")
    assert "x-cloak>" in trending.text

    search = client.get("/series?query=x")
    assert 'href="/series/42?query=x"' in search.text
    for name in ("trending", "top_rated", "sonarr"):
        assert 'aria-pressed="false"' in _button(search.text, name)
    assert "x-cloak>" in search.text
    assert 'placeholder="Search series…"' in search.text


@pytest.mark.parametrize(("sort", "expected"), [("", ["1002", "1001"]), ("next", ["1001", "1002"])])
def test_sonarr_category_search_filters_library(browse: Callable, sort: str, expected: list[str]) -> None:
    shows = [
        _library_show(1, "The Office", nextAiring="2030-01-01T20:00:00Z"),
        _library_show(2, "Office Space", sortTitle="aaa"),
        _library_show(3, "Severance"),
    ]
    client = browse(_library_tmdb, _library_sonarr(shows))
    response = client.get("/series", params={"category": "sonarr", "sort": sort, "query": " OFFICE "})
    assert response.status_code == 200
    assert _card_ids(response.text) == expected
    suffix = "category=sonarr&amp;sort=next&amp;query=OFFICE" if sort else "category=sonarr&amp;query=OFFICE"
    assert f'href="/series/{expected[0]}?{suffix}"' in response.text
    assert 'aria-pressed="true"' in _button(response.text, "sonarr")
    assert 'aria-pressed="false"' in _button(response.text, "top_rated")
    assert 'placeholder="Search in Sonarr…"' in response.text
    assert "x-cloak>" not in response.text

    none = client.get("/series?category=sonarr&query=zzz")
    assert "No shows in your Sonarr library match “zzz”." in none.text
    assert "There are no shows" not in none.text


@pytest.mark.parametrize(
    ("params", "back_url", "label"),
    [
        ("category=sonarr&sort=next", "/series?category=sonarr&amp;sort=next", "Back to Series"),
        ("category=sonarr&sort=bogus", "/series?category=sonarr", "Back to Series"),
        ("category=bogus", "/series", "Back to Series"),
        ("category=trending", "/series", "Back to Series"),
        ("category=new", "/series?category=new", "Back to Series"),
        ("genre_id=18", "/series?genre_id=18", "Back to Series"),
        ("genre_id=18&category=on_the_air", "/series?genre_id=18", "Back to Series"),
        ("query=x&genre_id=18", "/series?query=x", "Back to search"),
        ("query=x&category=sonarr", "/series?category=sonarr&amp;query=x", "Back to search"),
        ("query=x&category=bogus", "/series?query=x", "Back to search"),
    ],
)
def test_series_detail_keeps_list_state(browse: Callable, params: str, back_url: str, label: str) -> None:
    def sonarr(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v3/series/lookup":
            return httpx.Response(200, json=[{"title": "A Series", "tvdbId": 200}])
        if request.url.path == "/api/v3/qualityprofile":
            return httpx.Response(200, json=_SONARR_PROFILES)
        return httpx.Response(200, json=[])

    client = browse(_season_tmdb, sonarr)
    response = client.get(f"/series/43?{params}")
    assert f'<a href="{back_url}"' in response.text
    assert f"← {label}" in response.text
    action = back_url.replace("/series", "/series/43/add", 1)
    assert f'action="{action}"' in response.text


@pytest.mark.parametrize("path", ["add", "manage"])
def test_series_form_redirects_keep_list_state(browse: Callable, path: str) -> None:
    def sonarr(request: httpx.Request) -> httpx.Response:
        show = {"id": 9, "tvdbId": 200, "monitorNewItems": "none", "seasons": []}
        if request.url.path == "/api/v3/series":
            return httpx.Response(200, json=[show])
        assert request.url.path == "/api/v3/series/9"
        return httpx.Response(200, json=show)

    client = browse(_season_tmdb, sonarr)
    form = {"action": "add"} if path == "add" else {"action": "unmonitor-future"}
    response = client.post(
        f"/series/43/{path}?category=sonarr&sort=next", data=form, follow_redirects=False,
    )
    assert response.status_code == 303
    result = "&result=saved" if path == "manage" else ""
    assert response.headers["location"] == f"/series/43?category=sonarr&sort=next{result}"


def test_saving_monitoring_keeps_sonarr_series_fields(browse: Callable) -> None:
    show = {
        "id": 9, "tvdbId": 200, "tmdbId": 43, "title": "A Series", "sortTitle": "series", "year": 2020,
        "nextAiring": "2030-01-01T20:00:00Z", "monitorNewItems": "none", "seasons": [],
        "images": [{"coverType": "poster", "url": "/MediaCover/9/poster.jpg", "remoteUrl": "https://a.test/p.jpg"}],
    }
    saved = []

    def sonarr(request: httpx.Request) -> httpx.Response:
        if request.method == "PUT":
            saved.append(loads(request.content))
            return httpx.Response(202)
        return httpx.Response(200, json=[show] if request.url.path == "/api/v3/series" else show)

    client = browse(_season_tmdb, sonarr)
    client.post("/series/43/manage", data={"action": "monitor-future"}, follow_redirects=False)
    assert saved == [{**show, "monitorNewItems": "all"}]


def _offset(days: int) -> str:
    return (date.today() + timedelta(days=days)).isoformat()


_TAB_REQUESTS = {
    "trending": ("/3/trending/tv/week", {}),
    "on_the_air": ("/3/tv/on_the_air", {}),
    "new": ("/3/discover/tv", {
        "first_air_date.gte": _offset(-30), "first_air_date.lte": _offset(30), "sort_by": "popularity.desc",
    }),
    "top_rated": ("/3/discover/tv", {"sort_by": "vote_average.desc", "vote_count.gte": "1000"}),
}


@pytest.mark.parametrize("category", ["", *_TAB_REQUESTS])
def test_series_tabs_call_tmdb(browse: Callable, category: str) -> None:
    tab = category or "trending"
    path, params = _TAB_REQUESTS[tab]
    requests = []

    def tmdb(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        assert request.url.path == path
        assert {k: v for k, v in request.url.params.items() if k not in {"api_key", "page"}} == params
        page = int(request.url.params["page"])
        return httpx.Response(200, json={"page": page, "total_pages": 2, "results": [{"id": 40 + page, "name": "S"}]})

    client = browse(tmdb)
    qs = "" if tab == "trending" else f"category={tab}"
    full = client.get("/series", params={"category": category} if category else {})
    assert full.status_code == 200
    for name in _TAB_REQUESTS:
        assert f'aria-pressed="{str(name == tab).lower()}"' in _button(full.text, name)
    assert 'aria-pressed="false"' in _button(full.text, "sonarr")
    assert 'href="/series/41' + (f"?{qs}" if qs else "") + '"' in full.text
    assert 'hx-get="/series?page=2' + (f"&amp;{qs}" if qs else "") + '"' in full.text
    assert '<option value="18">Drama</option>' in full.text
    assert "Sci-Fi &amp; Fantasy" in full.text
    # Phones: categories and genre share one swipe row; search gets a full-width row.
    swipe = full.text.split('class="swipe-row ', 1)[1].split('<form id="series-search-form"', 1)[0]
    assert 'id="series-genre"' in swipe and 'id="series-sonarr-button"' in swipe
    assert 'class="w-full md:ml-auto md:w-auto md:flex-none"' in full.text
    # The Movies toolbar must not appear on the Series page.
    assert 'id="genre-select"' not in full.text
    assert 'id="search-input"' not in full.text

    partial = client.get("/series", params={"category": category} if category else {}, headers=_HX)
    assert "<html" not in partial.text
    assert 'id="series-genre"' not in partial.text
    assert partial.headers["HX-Replace-Url"] == (f"/series?{qs}" if qs else "/series")

    appended = client.get("/series", params={"category": category, "page": 2}, headers=_HX)
    assert 'id="series-card-42"' in appended.text
    assert "Load More" not in appended.text
    # The partial render of page 1 came from the cache.
    assert len(requests) == 2


def test_genre_series_are_all_time_top_rated(browse: Callable) -> None:
    def tmdb(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/3/discover/tv"
        params = dict(request.url.params)
        assert params.pop("api_key") == _FAKE_KEY
        page = int(params.pop("page"))
        assert params == {"with_genres": "18", "sort_by": "vote_average.desc", "vote_count.gte": "200"}
        return httpx.Response(200, json={"page": page, "total_pages": 2, "results": [{"id": 50 + page, "name": "G"}]})

    client = browse(tmdb)
    full = client.get("/series?genre_id=18&category=top_rated")
    assert full.status_code == 200
    assert "Drama — top rated series" in full.text
    assert '<option value="18" selected>Drama</option>' in full.text
    for name in (*_TAB_REQUESTS, "sonarr"):
        assert 'aria-pressed="false"' in _button(full.text, name)
    assert 'href="/series/51?genre_id=18"' in full.text
    assert 'hx-get="/series?page=2&amp;genre_id=18"' in full.text

    partial = client.get("/series?genre_id=18", headers=_HX)
    assert partial.headers["HX-Replace-Url"] == "/series?genre_id=18"
    assert "Drama — top rated series" in partial.text
    assert "<html" not in partial.text

    appended = client.get("/series?genre_id=18&page=2", headers=_HX)
    assert 'id="series-card-52"' in appended.text
    assert "top rated series" not in appended.text


def test_genre_list_failure_hides_dropdown(browse: Callable) -> None:
    def tmdb(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/3/genre/tv/list":
            return httpx.Response(503)
        return httpx.Response(200, json={"results": [{"id": 42, "name": "S"}], "total_pages": 1})

    client = browse(tmdb, genres=None)
    trending = client.get("/series")
    assert 'id="series-card-42"' in trending.text
    assert 'id="series-genre"' not in trending.text
    genre = client.get("/series?genre_id=18")
    assert 'id="series-card-42"' in genre.text
    assert "Top rated series in this genre" in genre.text


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({}, "Trending series are temporarily unavailable."),
        ({"category": "on_the_air"}, "Shows on the air are temporarily unavailable."),
        ({"category": "new"}, "New series are temporarily unavailable."),
        ({"category": "top_rated"}, "Top rated series are temporarily unavailable."),
        ({"genre_id": "18"}, "Series in this genre are temporarily unavailable."),
    ],
)
def test_series_tab_failure_and_retry(browse: Callable, params: dict, message: str) -> None:
    client = browse(lambda request: httpx.Response(503))
    full = client.get("/series", params=params)
    assert full.status_code == 200
    assert message in full.text
    assert "Retry" not in full.text

    retry = client.get("/series", params={**params, "page": 2}, headers=_HX)
    assert message in retry.text
    qs = "".join(f"&amp;{k}={v}" for k, v in params.items())
    assert f'hx-get="/series?page=2{qs}"' in retry.text
    assert "Retry" in retry.text


def _profile_sonarr(
    library_show: dict, puts: list[dict], *, put_status: int = 202, profiles_status: int = 200,
) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        match request.url.path:
            case "/api/v3/series":
                return httpx.Response(200, json=[library_show])
            case "/api/v3/episode":
                return httpx.Response(200, json=[])
            case "/api/v3/qualityprofile":
                return httpx.Response(profiles_status, json=_SONARR_PROFILES)
        assert request.url.path == "/api/v3/series/9"
        if request.method == "PUT":
            assert request.url.params["moveFiles"] == "false"
            puts.append(loads(request.content))
            if put_status < 300:
                library_show.update(puts[-1])
            return httpx.Response(put_status)
        return httpx.Response(200, json=library_show)

    return handler


def test_library_series_shows_quality_profile(browse: Callable, library_show: dict) -> None:
    client = browse(_season_tmdb, _profile_sonarr(library_show, []))
    page = client.get("/series/43")
    select = _library_profile_select(page.text)
    assert '<option value="8" selected>Ultra HD</option>' in select
    assert '<option value="7">HD (default)</option>' in select
    assert 'name="action" value="quality-profile"' in page.text
    assert "Save profile</button>" in page.text
    assert 'id="series-quality-profile"' not in page.text
    assert ">Add + Search</button>" not in page.text


def test_save_quality_profile_merges_fresh_sonarr_settings(browse: Callable, library_show: dict) -> None:
    puts: list[dict] = []
    client = browse(_season_tmdb, _profile_sonarr(library_show, puts))
    client.get("/series/43")
    # Changed in Sonarr after Blip rendered the page.
    library_show["path"] = "/other/Exact Show"
    library_show["monitorNewItems"] = "all"

    form = {"action": "quality-profile", "quality_profile_id": "7"}
    result = client.post("/series/43/manage?category=sonarr&sort=next", data=form, follow_redirects=False)
    assert result.status_code == 303
    assert result.headers["location"] == "/series/43?category=sonarr&sort=next&result=profile"
    assert len(puts) == 1
    assert puts[0]["qualityProfileId"] == 7
    assert puts[0]["path"] == "/other/Exact Show"
    assert puts[0]["monitorNewItems"] == "all"
    assert puts[0]["tags"] == [3]
    assert [season["seasonNumber"] for season in puts[0]["seasons"]] == [
        season["seasonNumber"] for season in library_show["seasons"]
    ]

    saved = client.get(result.headers["location"])
    assert "Quality profile saved." in saved.text
    assert '<option value="7" selected>HD (default)</option>' in _library_profile_select(saved.text)

    unchanged = client.post("/series/43/manage", data=form, follow_redirects=False)
    assert unchanged.status_code == 303
    assert len(puts) == 1


@pytest.mark.parametrize(
    ("profile_id", "put_status", "status", "message"),
    [
        ("99", 202, 400, "Choose a TV quality profile."),
        ("", 202, 400, "Choose a TV quality profile."),
        ("7", 503, 502, "Could not save the quality profile in Sonarr. Try again."),
    ],
)
def test_save_quality_profile_errors(
    browse: Callable, library_show: dict, caplog: pytest.LogCaptureFixture,
    profile_id: str, put_status: int, status: int, message: str,
) -> None:
    puts: list[dict] = []
    client = browse(_season_tmdb, _profile_sonarr(library_show, puts, put_status=put_status))
    response = client.post(
        "/series/43/manage", data={"action": "quality-profile", "quality_profile_id": profile_id},
    )
    assert response.status_code == status
    assert message in response.text
    assert len(puts) == (1 if put_status >= 300 else 0)
    assert '<option value="8" selected>Ultra HD</option>' in _library_profile_select(response.text)
    assert _SONARR_KEY not in response.text + caplog.text


def test_library_quality_profiles_unavailable(browse: Callable, library_show: dict) -> None:
    client = browse(_season_tmdb, _profile_sonarr(library_show, [], profiles_status=503), profiles=None)
    page = client.get("/series/43")
    assert page.status_code == 200
    assert "In your Sonarr library" in page.text
    assert '<option value="8" selected>Profile #8</option>' in _library_profile_select(page.text)
    assert "Could not load TV quality profiles from Sonarr." in page.text
    assert re.search(r'value="quality-profile" disabled', page.text)
