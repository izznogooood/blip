import asyncio
import json
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.clients.radarr_client import RadarrClient
from app.clients.sonarr_client import SonarrClient
from app import main
from app.core import database
from app.main import create_app, refresh_download_issue_count
from app.models.release_replacement import ReleaseReplacement
from app.schemas.settings import ResolvedSettings, ResolvedSonarrSettings
from app.services import downloads_service
from app.web import downloads_routes, routes

RADARR_KEY = "fixture-api-key"
SONARR_KEY = "fixture-sonarr-api-key"


@pytest.fixture
def downloads_client(monkeypatch: pytest.MonkeyPatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'blip.db'}")
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "SessionLocal", sessionmaker(bind=engine, expire_on_commit=False))

    def make_client(
        handler: Callable[[httpx.Request], httpx.Response], *, configured: bool = True,
        sonarr_handler: Callable[[httpx.Request], httpx.Response] | None = None,
        radarr_url: str = "http://radarr",
    ) -> TestClient:
        app = create_app()
        resolved = ResolvedSettings(
            radarr_base_url=radarr_url,  # A URL alone is insufficient.
            radarr_api_key=RADARR_KEY if configured else None,
        )

        class SettingsStub:
            def resolve(self) -> ResolvedSettings:
                return resolved

            def resolve_sonarr(self) -> ResolvedSonarrSettings:
                return ResolvedSonarrSettings(
                    base_url="http://sonarr", api_key=SONARR_KEY if sonarr_handler else None,
                )

        app.dependency_overrides[downloads_routes.get_settings_service] = SettingsStub
        app.dependency_overrides[routes.get_movie_service] = lambda: None

        class MockRadarrClient(RadarrClient):
            def __init__(self, base_url: str, api_key: str) -> None:
                super().__init__(base_url, api_key, transport=httpx.MockTransport(handler))

        monkeypatch.setattr(downloads_service, "RadarrClient", MockRadarrClient)
        if sonarr_handler is not None:
            class MockSonarrClient(SonarrClient):
                def __init__(self, base_url: str, api_key: str) -> None:
                    super().__init__(base_url, api_key, transport=httpx.MockTransport(sonarr_handler))

            monkeypatch.setattr(downloads_service, "SonarrClient", MockSonarrClient)
        return TestClient(app)

    yield make_client
    engine.dispose()


def test_downloads_shows_only_completed_import_issues_across_pages(downloads_client):
    common = {"status": "completed", "trackedDownloadState": "importPending"}
    pages = {
        1: [
            {**common, "title": "Healthy import", "trackedDownloadStatus": "ok"},
            {
                **common,
                "title": "Generic warning",
                "trackedDownloadStatus": "warning",
                "statusMessages": [
                    {"title": "Import <details>", "messages": ["No files are eligible <retry>"]}
                ],
            },
            {**common, "title": "Still downloading", "status": "downloading", "errorMessage": "Wait"},
        ],
        2: [
            {
                **common,
                "title": "Release <second page>",
                "trackedDownloadState": "importBlocked",
                "statusMessages": [{"title": None, "messages": ["Blocked file <sample.exe>"]}],
                "errorMessage": "Import failed <details>",
            },
            {**common, "title": "Already imported", "trackedDownloadState": "imported", "trackedDownloadStatus": "error"},
            {**common, "title": "Warning without details", "trackedDownloadStatus": "warning"},
        ],
    }
    requested = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/api/v3/queue"
        assert request.url.params["includeUnknownMovieItems"] == "true"
        assert request.headers["X-Api-Key"] == RADARR_KEY
        assert RADARR_KEY not in str(request.url)
        page = int(request.url.params["page"])
        requested.append(page)
        return httpx.Response(200, json={"totalRecords": 6, "records": pages[page]})

    with downloads_client(handler) as client:
        response = client.get("/downloads")

    assert requested == [1, 2]
    assert response.status_code == 200
    assert "<title>Import Issues · Blip</title>" in response.text
    assert ">Import Issues</h1>" in response.text
    assert response.text.count('href="/downloads" aria-current="page"') == 2
    assert 'id="search-input-mobile"' not in response.text
    assert "Healthy import" not in response.text
    assert "Still downloading" not in response.text
    assert "Already imported" not in response.text
    assert "Warning without details" in response.text
    assert "Release &lt;second page&gt;" in response.text
    assert "Import blocked" in response.text
    assert "Blocked file &lt;sample.exe&gt;" in response.text
    assert "Import failed &lt;details&gt;" in response.text
    assert "<sample.exe>" not in response.text
    assert response.text.count(".exe") == 1
    assert "Generic warning" in response.text
    assert "Import pending" in response.text
    assert "Import &lt;details&gt;" in response.text
    assert "No files are eligible &lt;retry&gt;" in response.text
    assert RADARR_KEY not in response.text


def test_downloads_distinguishes_an_empty_queue(downloads_client):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["page"] == "1"
        return httpx.Response(200, json={"totalRecords": 4, "records": []})

    with downloads_client(handler) as client:
        response = client.get("/downloads")
    assert response.status_code == 200
    assert "No Radarr import issues." in response.text


@pytest.mark.parametrize("failure", ["unreachable", "http_error", "invalid_queue"])
def test_downloads_distinguishes_an_offline_queue(downloads_client, caplog, failure):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params["page"] == "1":
            return httpx.Response(200, json={"totalRecords": 2, "records": [{
                "title": "Partial result", "status": "completed",
                "trackedDownloadState": "importBlocked", "trackedDownloadStatus": "error",
            }]})
        if failure == "unreachable":
            raise httpx.ConnectError(RADARR_KEY, request=request)
        if failure == "http_error":
            return httpx.Response(503, text=RADARR_KEY)
        return httpx.Response(200, json={"records": RADARR_KEY})

    with downloads_client(handler) as client:
        response = client.get("/downloads")
    assert response.status_code == 200
    assert "Could not load the Radarr queue." in response.text
    assert "Partial result" not in response.text
    assert RADARR_KEY not in response.text
    assert RADARR_KEY not in caplog.text


def test_downloads_distinguishes_unconfigured_radarr(downloads_client):
    def handler(request: httpx.Request) -> httpx.Response:
        pytest.fail("No Radarr request should be made without credentials.")

    with downloads_client(handler, configured=False) as client:
        response = client.get("/downloads")
    assert response.status_code == 200
    # With neither service configured, the site-wide setup banner replaces the per-section messages (#25).
    assert "data-setup-notice" in response.text
    assert "Radarr is not configured." not in response.text


def test_sonarr_season_pack_groups_episodes_and_reasons_across_pages(downloads_client):
    pack = {
        "title": "Season pack <release>", "downloadId": "shared-torrent", "status": "completed",
        "series": {"title": "Example <series>"},
        "statusMessages": [{"title": "Import warning", "messages": ["No eligible files <retry>"]}],
    }
    pages = {
        1: [{**pack, "id": 10, "trackedDownloadState": "importPending",
             "episode": {"seasonNumber": 1, "episodeNumber": 2}}],
        2: [
            {**pack, "id": 11, "trackedDownloadState": "importBlocked",
             "episode": {"seasonNumber": 1, "episodeNumber": 1}, "errorMessage": "File missing"},
            {**pack, "id": 12, "trackedDownloadState": "imported", "statusMessages": [],
             "episode": {"seasonNumber": 1, "episodeNumber": 3}},
        ],
    }
    requested = []

    def sonarr(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/api/v3/queue"
        assert request.url.params["includeEpisode"] == "true"
        assert request.url.params["includeSeries"] == "true"
        assert request.url.params["includeUnknownSeriesItems"] == "true"
        assert request.headers["X-Api-Key"] == SONARR_KEY
        assert SONARR_KEY not in str(request.url)
        page = int(request.url.params["page"])
        requested.append(page)
        return httpx.Response(200, json={"totalRecords": 3, "records": pages[page]})

    def radarr(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"totalRecords": 1, "records": [{
            "title": "Movie sharing the download ID", "downloadId": "shared-torrent", "status": "completed",
            "trackedDownloadState": "importPending", "trackedDownloadStatus": "warning",
        }]})

    with downloads_client(radarr, sonarr_handler=sonarr) as client:
        response = client.get("/downloads")

    assert response.status_code == 200
    assert requested == [1, 2]
    assert response.text.count('<span aria-hidden="true">2</span>') == 2
    assert response.text.count("Season pack &lt;release&gt;") == 1
    assert "Movie sharing the download ID" in response.text
    assert "Example &lt;series&gt;" in response.text
    assert "S01E01, S01E02, S01E03" in response.text
    assert response.text.count("Import warning") == 1
    assert response.text.count("No eligible files &lt;retry&gt;") == 1
    assert "File missing" in response.text
    assert "Import blocked" in response.text
    assert SONARR_KEY not in response.text


def test_sonarr_uses_row_identity_without_a_download_id(downloads_client):
    issue = {
        "title": "Same release title", "status": "completed",
        "trackedDownloadState": "importBlocked", "trackedDownloadStatus": "warning",
    }

    def sonarr(request: httpx.Request) -> httpx.Response:
        records = [
            {**issue, "id": 71, "episode": {"seasonNumber": 0, "episodeNumber": 1}},
            {**issue, "id": 71, "downloadId": " "},
            {**issue, "id": 72, "downloadId": None},
            {**issue, "downloadId": ""},
            {**issue},
        ]
        return httpx.Response(200, json={"totalRecords": len(records), "records": records})

    with downloads_client(lambda request: pytest.fail("Radarr is unconfigured"),
                          configured=False, sonarr_handler=sonarr) as client:
        response = client.get("/downloads")

    assert response.status_code == 200
    assert response.text.count("Same release title") == 4
    assert response.text.count("S00E01") == 1


@pytest.mark.parametrize("offline_provider", ["Radarr", "Sonarr"])
def test_downloads_keeps_the_other_provider_available(downloads_client, caplog, offline_provider):
    def handler(request: httpx.Request) -> httpx.Response:
        provider = request.url.host.capitalize()
        if provider == offline_provider:
            raise httpx.ConnectError(request.headers["X-Api-Key"], request=request)
        return httpx.Response(200, json={"totalRecords": 1, "records": [{
            "title": f"{provider} release", "status": "completed",
            "trackedDownloadState": "importBlocked", "trackedDownloadStatus": "error",
        }]})

    with downloads_client(handler, sonarr_handler=handler) as client:
        response = client.get("/downloads")

    other_provider = "Radarr" if offline_provider == "Sonarr" else "Sonarr"
    assert response.status_code == 200
    assert f"Could not load the {offline_provider} queue." in response.text
    assert f"{other_provider} release" in response.text
    assert response.text.count('<span aria-hidden="true">1+</span>') == 2
    for key in (RADARR_KEY, SONARR_KEY):
        assert key not in response.text
        assert key not in caplog.text


@pytest.mark.parametrize(
    ("configured", "offline", "display"),
    [(False, False, "?"), (True, True, "?"), (True, False, "0")],
)
def test_download_count_distinguishes_unavailable_from_empty(downloads_client, configured, offline, display):
    def radarr(request: httpx.Request) -> httpx.Response:
        assert configured
        if offline:
            raise httpx.ConnectError("Queue unavailable", request=request)
        return httpx.Response(200, json={"totalRecords": 0, "records": []})

    with downloads_client(radarr, configured=configured) as client:
        response = client.get("/downloads")

    assert response.status_code == 200
    assert response.text.count(f'<span aria-hidden="true">{display}</span>') == 2


def test_movies_renders_the_background_count_in_both_navigation_layouts(downloads_client, monkeypatch):
    requests = []
    release_queue = Event()

    def radarr(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        assert release_queue.wait(timeout=5)
        return httpx.Response(200, json={"totalRecords": 1, "records": [{
            "status": "completed", "trackedDownloadState": "importBlocked",
            "trackedDownloadStatus": "error",
        }]})

    client = downloads_client(radarr)
    settings_stub = client.app.dependency_overrides[downloads_routes.get_settings_service]
    monkeypatch.setattr(main, "SettingsService", lambda session: settings_stub())
    monkeypatch.setattr(main, "refresh_download_issue_count", refresh_download_issue_count)

    async def wait_for_count():
        async with asyncio.timeout(2):
            while client.app.state.download_issue_count is None:
                await asyncio.sleep(0.001)

    with client:
        try:
            cold_count = client.get("/downloads/count")
            assert cold_count.json() == {"state": "unavailable", "count": None}
            assert cold_count.headers["Retry-After"] == "2"
            cold_page = client.get("/")
            assert '<span aria-hidden="true">?</span>' in cold_page.text
            assert "data-downloads-pending" in cold_page.text
        finally:
            release_queue.set()
        client.portal.call(wait_for_count)
        response = client.get("/")
        count = client.get("/downloads/count")

    assert response.status_code == 200
    assert requests == ["/api/v3/queue"]
    assert count.json() == {"state": "ready", "count": 1}
    assert count.headers["Cache-Control"] == "no-store"
    desktop, mobile = response.text.split("</nav>", maxsplit=1)
    for layout in (desktop, mobile):
        assert layout.count('href="/downloads"') == 1
        assert layout.count("data-downloads-badge") == 1
        assert "Import Issues<span data-downloads-badge" in layout
        assert '<span aria-hidden="true">1</span>' in layout
    assert "data-downloads-pending" not in response.text
    assert response.text.count("/static/app.js") == 1


def review_link(response: httpx.Response, provider: str) -> str:
    match = re.search(r'href="(/downloads/review/' + provider + r'/[^"]+)"', response.text)
    assert match is not None
    return match[1]


@pytest.mark.parametrize(("grab_title", "eligible"), [
    ("Example <release>", True),
    ("Example <release>.MKV", True),
    ("Example <release>.nzb", True),
    ("Example <release>.other", False),
    ("Different <release>.mkv", False),
])
def test_review_pack_uses_queue_and_grab_history_across_pages(downloads_client, grab_title, eligible):
    pack = {
        "downloadId": "pack-hash", "title": "Example <release>", "status": "completed",
        "trackedDownloadState": "importBlocked", "seriesId": 7,
        "errorMessage": "Original reason",
    }
    requested = []

    def sonarr(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.headers["X-Api-Key"] == SONARR_KEY
        path = request.url.path
        page = int(request.url.params.get("page", 0))
        requested.append((path, page))
        if path == "/api/v3/queue":
            episode_number = page + 1
            return httpx.Response(200, json={"totalRecords": 2, "page": page, "records": [{
                **pack, "id": page, "episodeId": episode_number,
                "errorMessage": "File missing <details>" if len(requested) > 2 else pack["errorMessage"],
                "episode": {"seasonNumber": 1, "episodeNumber": episode_number},
            }]})
        if path == "/api/v3/history":
            assert request.url.params["downloadId"] == "pack-hash"
            assert request.url.params["eventType"] == "1"
            return httpx.Response(200, json={"totalRecords": 3, "page": page, "records": [{
                "downloadId": "pack-hash", "sourceTitle": grab_title if page == 2 else pack["title"],
                "eventType": "grabbed",
                "id": page, "seriesId": 7, "episodeId": page,
            }]})
        if path == "/api/v3/series/7":
            return httpx.Response(200, json={"id": 7, "tvdbId": 70, "title": "Example <series>"})
        assert path == "/api/v3/episode"
        assert request.url.params["seriesId"] == "7"
        return httpx.Response(200, json=[
            {"id": n, "seriesId": 7, "seasonNumber": 1, "episodeNumber": n, "hasFile": n == 1}
            for n in (4, 3, 1, 2)
        ])

    with downloads_client(lambda request: pytest.fail("Unexpected Radarr call"),
                          configured=False, sonarr_handler=sonarr) as client:
        issues = client.get("/downloads")
        assert "S01E02, S01E03" in issues.text
        assert "S01E01" not in issues.text
        review = client.get(review_link(issues, "sonarr"))
        assert review.status_code == 200
        assert review.headers["Cache-Control"] == "no-store"
        if not eligible:
            assert "Could not match this download to its grab history" in review.text
            assert "Confirm replacement" not in review.text
            assert requested[-1] == ("/api/v3/history", 3)
            return
        assert "Example &lt;series&gt;" in review.text
        assert "S01E01, S01E02, S01E03" in review.text
        assert "S01E04" not in review.text
        assert "File missing &lt;details&gt;" in review.text
        assert "Original reason" not in review.text
        assert "entire download" in review.text
        assert "Ineligible for replacement" not in review.text
        assert "Confirm replacement" in review.text
        assert SONARR_KEY not in review.text
        assert 'href="/downloads">Back to Import Issues' in review.text
    assert requested == [
        ("/api/v3/queue", 1), ("/api/v3/queue", 2),
        ("/api/v3/queue", 1), ("/api/v3/queue", 2),
        ("/api/v3/history", 1), ("/api/v3/history", 2), ("/api/v3/history", 3),
        ("/api/v3/series/7", 0), ("/api/v3/episode", 0),
    ]


@pytest.mark.parametrize("case", ["verified", "missing history", "changed download", "changed target", "wrong target"])
def test_review_movie_checks_identity_history_and_target(downloads_client, case):
    issue = {
        "id": 34, "downloadId": "original-download", "movieId": 5, "title": "Movie release",
        "status": "completed", "trackedDownloadState": "importBlocked", "errorMessage": "No eligible files",
    }
    paths = []

    def radarr(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        path = request.url.path
        paths.append(path)
        if path == "/api/v3/queue":
            return httpx.Response(200, json={"totalRecords": 1, "records": [issue]})
        if path == "/api/v3/history":
            assert request.url.params["downloadId"] == "original-download"
            assert request.url.params["eventType"] == "1"
            records = [] if case == "missing history" else [{
                "downloadId": "original-download", "movieId": 5,
                "sourceTitle": "Movie release", "eventType": "grabbed",
            }]
            return httpx.Response(200, json={"totalRecords": len(records), "records": records})
        assert path == "/api/v3/movie/5"
        return httpx.Response(200, json={"id": 8 if case == "wrong target" else 5, "title": "Library movie"})

    with downloads_client(radarr) as client:
        link = review_link(client.get("/downloads"), "radarr")
        if case == "changed download":
            issue["downloadId"] = "replacement-download"
        if case == "changed target":
            issue["movieId"] = 9
        response = client.get(link)
    assert response.status_code == 200
    assert paths[:2] == ["/api/v3/queue", "/api/v3/queue"]
    if case in {"changed download", "changed target"}:
        assert len(paths) == 2
        assert "This release changed or left the queue." in response.text
    elif case == "missing history":
        assert paths[2:] == ["/api/v3/history"]
        assert "Could not match this download to its grab history." in response.text
    elif case == "wrong target":
        assert paths[2:] == ["/api/v3/history", "/api/v3/movie/5"]
        assert "Could not verify all library targets" in response.text
    else:
        assert paths[2:] == ["/api/v3/history", "/api/v3/movie/5"]
        assert "Library movie" in response.text
        assert "No eligible files" in response.text
        assert "entire download" in response.text
    assert ("Ineligible for replacement" in response.text) == (case != "verified")
    assert ("Confirm replacement" in response.text) == (case == "verified")
    assert RADARR_KEY not in response.text


QUEUE = "/api/v3/queue"
HISTORY = "/api/v3/history"
MOVIE = "/api/v3/movie/5"
REMOVE = "/api/v3/queue/34"
COMMAND = "/api/v3/command"
REVALIDATE = [("GET", QUEUE), ("GET", HISTORY), ("GET", MOVIE)]


class MovieReplacementFixture:
    def __init__(self):
        self.calls = []
        self.issue = {
            "id": 34, "downloadId": "movie-download", "movieId": 5, "title": "Movie release",
            "status": "completed", "trackedDownloadState": "importBlocked", "errorMessage": "No eligible files",
        }
        self.delete = lambda request: httpx.Response(200)
        self.search = lambda request: httpx.Response(201, json={"id": 42})
        self.has_file = False
        self.removed = False
        self.extra_queue_rows = []
        self.grab_client = "Client A"
        self.issue["downloadClient"] = "Client A"

    def __call__(self, request: httpx.Request) -> httpx.Response:
        method, path = request.method, request.url.path
        self.calls.append((method, path))
        assert request.headers["X-Api-Key"] == RADARR_KEY
        if (method, path) == ("GET", QUEUE):
            records = ([] if self.removed else [self.issue]) + self.extra_queue_rows
            return httpx.Response(200, json={"totalRecords": len(records), "records": records})
        if (method, path) == ("GET", HISTORY):
            assert request.url.params["downloadId"] == self.issue["downloadId"]
            return httpx.Response(200, json={"totalRecords": 1, "records": [{
                "downloadId": self.issue["downloadId"], "movieId": 5,
                "sourceTitle": "Movie release", "eventType": "grabbed",
                "data": {"downloadClientName": self.grab_client},
            }]})
        if (method, path) == ("GET", MOVIE):
            return httpx.Response(200, json={"id": 5, "title": "Library movie", "hasFile": self.has_file})
        if (method, path) == ("DELETE", f"{QUEUE}/{self.issue['id']}"):
            assert dict(request.url.params) == {
                "removeFromClient": "true", "blocklist": "true", "skipRedownload": "true",
            }
            return self.delete(request)
        assert (method, path) == ("POST", COMMAND)
        assert json.loads(request.content) == {"name": "MoviesSearch", "movieIds": [5]}
        return self.search(request)


def form_fields(response: httpx.Response, *names: str) -> dict[str, str]:
    fields = {}
    for name in names:
        match = re.search(rf'name="{name}" value="([^"]+)"', response.text)
        assert match is not None
        fields[name] = match[1]
    return fields


def preview_movie_replacement(client, fixture):
    link = review_link(client.get("/downloads"), "radarr")
    review = client.get(link)
    assert "Confirm replacement" in review.text
    fixture.calls.clear()
    return link, form_fields(review, "snapshot", "confirmation")


class PackReplacementFixture:
    series_path = "/api/v3/series/7"
    episode_path = "/api/v3/episode"
    replace_path = "/downloads/replace/sonarr/21"
    queue_path = "/api/v3/queue/21"

    def __init__(self):
        self.calls = []
        self.searches = []
        self.removed = False
        self.grab_ids = [1, 2, 3, 4]
        self.overlap_history = False
        self.grab_client = "Client A"
        self.files = {1}
        self.files_after_removal = {1, 2}
        self.search_status = 201
        self.search_json = {"id": 42}
        self.omit_after_removal = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        method, path = request.method, request.url.path
        page = int(request.url.params.get("page", 0))
        self.calls.append((method, path, page))
        assert request.headers["X-Api-Key"] == SONARR_KEY
        if (method, path) == ("GET", QUEUE):
            if self.removed:
                return httpx.Response(200, json={"totalRecords": 0, "page": page, "records": []})
            return httpx.Response(200, json={"totalRecords": 2, "page": page, "records": [{
                "id": 20 + page, "episodeId": page + 1, "seriesId": 7,
                "downloadId": "pack-hash", "title": "Example pack", "status": "completed",
                "downloadClient": "Client A",
                "trackedDownloadState": "importBlocked", "errorMessage": "No eligible files",
            }]})
        if (method, path) == ("GET", HISTORY):
            assert request.url.params["downloadId"] == "pack-hash"
            return httpx.Response(200, json={"totalRecords": len(self.grab_ids), "page": page, "records": [{
                "downloadId": "pack-hash", "sourceTitle": "Example pack", "eventType": "grabbed",
                "seriesId": 7, "episodeId": self.grab_ids[page - 1],
                "id": page - 1 if self.overlap_history and page > 1 else page,
                "data": {"downloadClientName": self.grab_client if page == 2 else "Client A"},
            }]})
        if (method, path) == ("GET", self.series_path):
            return httpx.Response(200, json={"id": 7, "tvdbId": 70, "title": "Example series"})
        if (method, path) == ("GET", self.episode_path):
            if self.removed:
                ids = [int(value) for value in request.url.params.get_list("episodeIds")]
                assert ids == [1, 2, 3, 4]
            else:
                assert request.url.params["seriesId"] == "7"
                ids = [1, 2, 3, 4, 5]
            return httpx.Response(200, json=[
                {"id": n, "seriesId": 7, "seasonNumber": 1, "episodeNumber": n, "hasFile": n in self.files}
                for n in reversed(ids) if not self.removed or n != self.omit_after_removal
            ])
        if (method, path) == ("DELETE", self.queue_path):
            assert not self.removed
            assert dict(request.url.params) == {
                "removeFromClient": "true", "blocklist": "true", "skipRedownload": "true",
            }
            self.removed = True
            self.files = self.files_after_removal.copy()
            return httpx.Response(204)
        assert (method, path) == ("POST", COMMAND)
        self.searches.append(json.loads(request.content))
        if self.search_json is None:
            return httpx.Response(self.search_status, text="<html>Maintenance</html>")
        return httpx.Response(self.search_status, json=self.search_json)

    def client(self, downloads_client):
        return downloads_client(lambda request: pytest.fail("Unexpected Radarr call"),
                                configured=False, sonarr_handler=self)

    def preview(self, client):
        review = client.get(review_link(client.get("/downloads"), "sonarr"))
        assert "Confirm replacement" in review.text
        assert "S01E01, S01E02, S01E03, S01E04" in review.text
        self.calls.clear()
        return form_fields(review, "snapshot", "confirmation")


@pytest.mark.parametrize("provider", ["radarr", "sonarr"])
def test_replacement_blocks_mismatched_download_client(downloads_client, provider):
    if provider == "radarr":
        fixture = MovieReplacementFixture()
        context = downloads_client(fixture)
        replace_path = "/downloads/replace/radarr/34"
    else:
        fixture = PackReplacementFixture()
        context = fixture.client(downloads_client)
        replace_path = fixture.replace_path

    with context as client:
        link = review_link(client.get("/downloads"), provider)
        form = form_fields(client.get(link), "snapshot", "confirmation")
        fixture.grab_client = "Client B"
        fixture.calls.clear()

        review = client.get(link)
        assert "Could not match this download to its grab history" in review.text
        assert "Confirm replacement" not in review.text
        result = client.post(replace_path, data=form)
        assert result.status_code == 409
        assert all(call[0] == "GET" for call in fixture.calls)


@pytest.mark.parametrize("all_present", [False, True])
def test_pack_replacement_searches_only_missing_episodes_after_one_removal(downloads_client, all_present):
    fixture = PackReplacementFixture()
    if all_present:
        fixture.files_after_removal = {1, 2, 3, 4}
    with fixture.client(downloads_client) as client:
        form = fixture.preview(client)
        result = client.post(fixture.replace_path, data=form)
        assert result.status_code == 200
        message = (
            "All affected episodes already have files" if all_present else "accepted the search for the missing episodes"
        )
        assert message in result.text
        after_removal = [("DELETE", fixture.queue_path, 0), ("GET", fixture.episode_path, 0)]
        if not all_present:
            after_removal.append(("POST", COMMAND, 0))
        assert fixture.calls == [
            ("GET", QUEUE, 1), ("GET", QUEUE, 2),
            *(("GET", HISTORY, page) for page in range(1, 5)),
            ("GET", fixture.series_path, 0), ("GET", fixture.episode_path, 0),
            *after_removal,
        ]
        assert fixture.searches == ([] if all_present else [{"name": "EpisodeSearch", "episodeIds": [3, 4]}])
        fixture.calls.clear()
        assert client.post(fixture.replace_path, data=form).url == result.url
        assert client.get(result.url.path).status_code == 200
        assert fixture.calls == []


def test_pack_replacement_rejects_changed_history_scope(downloads_client):
    fixture = PackReplacementFixture()
    with fixture.client(downloads_client) as client:
        form = fixture.preview(client)
        fixture.grab_ids[-1] = 5
        result = client.post(fixture.replace_path, data=form)
        assert result.status_code == 409
        assert "pack or its episode list changed" in result.text
        assert all(method == "GET" for method, _, _ in fixture.calls)


def test_pack_replacement_rejects_overlapping_history_pages(downloads_client):
    fixture = PackReplacementFixture()
    fixture.grab_ids.insert(0, 1)
    with fixture.client(downloads_client) as client:
        # Distinct history events can identify the same episode.
        form = fixture.preview(client)
        fixture.overlap_history = True
        review = client.get(review_link(client.get("/downloads"), "sonarr"))
        assert "Confirm replacement" not in review.text
        assert "Could not verify all library targets" in review.text
        result = client.post(fixture.replace_path, data=form)
        assert result.status_code == 409
        assert all(method == "GET" for method, _, _ in fixture.calls)


def test_pack_replacement_retries_only_search_after_restart(downloads_client):
    fixture = PackReplacementFixture()
    fixture.search_status = 400
    with fixture.client(downloads_client) as client:
        form = fixture.preview(client)
        result = client.post(fixture.replace_path, data=form)
        assert "Sonarr removed and blocklisted the release, then rejected the search request" in result.text
        assert "Retry search" in result.text
        retry_form = form_fields(result, "attempt", "confirmation")
    fixture.calls.clear()
    fixture.files.add(3)
    fixture.search_status = 201
    with fixture.client(downloads_client) as restarted:
        retry_path = f"{result.url.path}/retry"
        outcome = restarted.post(retry_path, data=retry_form)
        assert "accepted the search for the missing episodes" in outcome.text
        assert "Retry search" not in outcome.text
        assert restarted.post(retry_path, data=retry_form).url == result.url
        assert fixture.calls == [("GET", fixture.episode_path, 0), ("POST", COMMAND, 0)]
        assert fixture.searches == [
            {"name": "EpisodeSearch", "episodeIds": [3, 4]},
            {"name": "EpisodeSearch", "episodeIds": [4]},
        ]


def test_pack_replacement_stops_if_post_removal_episode_status_is_incomplete(downloads_client):
    fixture = PackReplacementFixture()
    fixture.omit_after_removal = 4
    with fixture.client(downloads_client) as client:
        form = fixture.preview(client)
        result = client.post(fixture.replace_path, data=form)
        assert "could not verify which affected episodes have files" in result.text
        assert "Retry search" in result.text
        assert fixture.removed
        assert fixture.searches == []


@pytest.mark.parametrize(("status", "body"), [(500, {"id": 42}), (200, None), (201, {"id": 0})])
def test_pack_replacement_reports_unknown_search_without_retry(downloads_client, status, body):
    fixture = PackReplacementFixture()
    fixture.search_status = status
    fixture.search_json = body
    with fixture.client(downloads_client) as client:
        form = fixture.preview(client)
        result = client.post(fixture.replace_path, data=form)
        assert "Outcome unknown" in result.text
        assert "Sonarr’s search activity" in result.text
        assert "Retry search" not in result.text
        assert client.post(fixture.replace_path, data=form).url == result.url
        assert fixture.searches == [{"name": "EpisodeSearch", "episodeIds": [3, 4]}]


@pytest.mark.parametrize("file_after_removal", [False, True])
def test_movie_replacement_confirms_once_and_checks_file_after_removal(downloads_client, file_after_removal):
    fixture = MovieReplacementFixture()

    def delete(request):
        fixture.removed = True
        fixture.has_file = file_after_removal
        return httpx.Response(200)

    fixture.delete = delete
    with downloads_client(fixture) as client:
        link, form = preview_movie_replacement(client, fixture)
        path = "/downloads/replace/radarr/34"
        first = client.post(path, data=form, follow_redirects=False)
        assert first.status_code == 303
        location = first.headers["location"]
        expected = "already has a file" if file_after_removal else "accepted the search"
        for response in (client.get(location), client.get(link), client.post(path, data=form)):
            assert expected in response.text
            assert "Retry search" not in response.text
        assert fixture.calls == REVALIDATE + [("DELETE", REMOVE), ("GET", MOVIE)] + (
            [] if file_after_removal else [("POST", COMMAND)]
        )


@pytest.mark.parametrize("change", ["queue_identity", "removal_scope", "instance"])
def test_movie_replacement_rejects_stale_confirmation(downloads_client, change):
    fixture = MovieReplacementFixture()
    with downloads_client(fixture) as client:
        _, form = preview_movie_replacement(client, fixture)
        if change == "queue_identity":
            fixture.issue["downloadId"] = "different-download"
        elif change == "removal_scope":
            fixture.extra_queue_rows.append({**fixture.issue, "id": 35, "movieId": 6})
        if change == "instance":
            with downloads_client(fixture, radarr_url="http://other-radarr") as other:
                response = other.post("/downloads/replace/radarr/34", data=form)
        else:
            response = client.post("/downloads/replace/radarr/34", data=form)
        assert response.status_code == 409
        assert "Ineligible for replacement" in response.text
        assert "Confirm replacement" not in response.text
        assert all(method == "GET" for method, _ in fixture.calls)
    with database.SessionLocal() as session:
        assert session.scalar(select(ReleaseReplacement)) is None


def test_movie_replacement_claims_download_across_confirmations(downloads_client):
    fixture = MovieReplacementFixture()
    deleting = Event()
    finish_delete = Event()

    def delete(request):
        deleting.set()
        assert finish_delete.wait(5)
        return httpx.Response(200)

    fixture.delete = delete
    with downloads_client(fixture) as client:
        _, original_form = preview_movie_replacement(client, fixture)
        with ThreadPoolExecutor() as pool:
            first = pool.submit(client.post, "/downloads/replace/radarr/34", data=original_form, follow_redirects=False)
            try:
                assert deleting.wait(5)
                assert fixture.calls == REVALIDATE + [("DELETE", REMOVE)]
                fixture.issue["id"] = 35
                _, second_form = preview_movie_replacement(client, fixture)
                repeat = client.post("/downloads/replace/radarr/35", data=second_form, follow_redirects=False)
                assert repeat.status_code == 303
                assert "Outcome unknown" in client.get(repeat.headers["location"]).text
                assert fixture.calls == REVALIDATE
            finally:
                finish_delete.set()
            assert first.result(timeout=5).headers["location"] == repeat.headers["location"]
        assert fixture.calls == REVALIDATE + [("GET", MOVIE), ("POST", COMMAND)]
    with database.SessionLocal() as session:
        records = session.scalars(select(ReleaseReplacement)).all()
        assert [(row.queue_id, row.stage) for row in records] == [(34, "search_queued")]


@pytest.mark.parametrize("step", ["delete", "search"])
@pytest.mark.parametrize("failure", ["timeout", "server_error", "unacknowledged"])
def test_movie_replacement_ambiguous_result_disables_retry(downloads_client, step, failure):
    fixture = MovieReplacementFixture()

    def fail(request):
        if failure == "timeout":
            raise httpx.ReadTimeout("fixture timed out", request=request)
        if failure == "server_error":
            return httpx.Response(502)
        return httpx.Response(202, json={})

    setattr(fixture, step, fail)
    with downloads_client(fixture) as client:
        _, form = preview_movie_replacement(client, fixture)
        path = "/downloads/replace/radarr/34"
        outcome = client.post(path, data=form)
        repeat = client.post(path, data=form)
        assert "Outcome unknown" in outcome.text
        assert "Retry search" not in outcome.text
        assert repeat.url == outcome.url
        retry = client.post(f"{outcome.url.path}/retry", data={"attempt": 0, "confirmation": form["confirmation"]})
        assert "Outcome unknown" in retry.text
    calls = REVALIDATE + [("DELETE", REMOVE)]
    if step == "search":
        calls += [("GET", MOVIE), ("POST", COMMAND)]
    assert fixture.calls == calls


class InterruptedReplacement(Exception):
    pass


@pytest.mark.parametrize("stage", ["deleting", "removed", "searching"])
def test_movie_replacement_interruption_is_reported_after_restart(downloads_client, stage):
    fixture = MovieReplacementFixture()

    def interrupt(request):
        raise InterruptedReplacement

    if stage == "deleting":
        fixture.delete = interrupt
    elif stage == "removed":
        def interrupt_file_check(request):
            fixture.removed = True
            return httpx.Response(200)

        fixture.delete = interrupt_file_check
    else:
        fixture.search = interrupt

    def handler(request):
        if stage == "removed" and fixture.removed and request.url.path == MOVIE:
            interrupt(request)
        return fixture(request)

    with downloads_client(handler) as client:
        link, form = preview_movie_replacement(client, fixture)
        with pytest.raises(InterruptedReplacement):
            client.post("/downloads/replace/radarr/34", data=form)
    with database.SessionLocal() as session:
        assert session.scalar(select(ReleaseReplacement)).stage == stage
    fixture.calls.clear()
    with downloads_client(handler) as restarted:
        result = restarted.get(link)
        assert "Outcome unknown" in result.text
        assert "Retry search" not in result.text
        assert restarted.post("/downloads/replace/radarr/34", data=form).url == result.url
        assert fixture.calls == []


def test_movie_replacement_retries_only_search_after_rejection_and_restart(downloads_client):
    fixture = MovieReplacementFixture()
    fixture.search = lambda request: httpx.Response(400)
    with downloads_client(fixture) as client:
        _, form = preview_movie_replacement(client, fixture)
        result = client.post("/downloads/replace/radarr/34", data=form)
        assert "rejected the search request" in result.text
        retry_path = f"{result.url.path}/retry"
        retry_form = form_fields(result, "attempt", "confirmation")
        assert "Retry search" in result.text
        assert fixture.calls == REVALIDATE + [("DELETE", REMOVE), ("GET", MOVIE), ("POST", COMMAND)]
    fixture.calls.clear()
    with downloads_client(fixture) as restarted:
        assert "rejected the search request" in restarted.get(result.url.path).text
        still_failed = restarted.post(retry_path, data=retry_form)
        assert "rejected the search request" in still_failed.text
        assert fixture.calls == [("GET", MOVIE), ("POST", COMMAND)]
        second_form = form_fields(still_failed, "attempt", "confirmation")
        assert second_form["attempt"] == "1"
        fixture.search = lambda request: httpx.Response(201, json={"id": 43})
        restarted.post(retry_path, data=retry_form)
        assert fixture.calls == [("GET", MOVIE), ("POST", COMMAND)]
        outcome = restarted.post(retry_path, data=second_form)
        assert "accepted the search" in outcome.text
        assert "Retry search" not in outcome.text
        assert fixture.calls == [("GET", MOVIE), ("POST", COMMAND)] * 2


def test_movie_replacement_does_not_search_without_verified_file_status(downloads_client):
    fixture = MovieReplacementFixture()
    fixture.has_file = None
    with downloads_client(fixture) as client:
        _, form = preview_movie_replacement(client, fixture)
        result = client.post("/downloads/replace/radarr/34", data=form)
        assert "could not verify whether the movie has a file" in result.text
        assert fixture.calls == REVALIDATE + [("DELETE", REMOVE), ("GET", MOVIE)]
        retry_form = form_fields(result, "attempt", "confirmation")
    fixture.calls.clear()
    with downloads_client(fixture, radarr_url="http://other-radarr") as changed:
        assert "Retry search" not in changed.get(result.url.path).text
        changed.post(f"{result.url.path}/retry", data=retry_form)
        assert fixture.calls == []
    with downloads_client(fixture) as restarted:
        fixture.has_file = True
        outcome = restarted.post(f"{result.url.path}/retry", data=retry_form)
        assert "already has a file" in outcome.text
        assert fixture.calls == [("GET", MOVIE)]


def test_movie_replacement_stops_when_radarr_rejects_removal(downloads_client):
    fixture = MovieReplacementFixture()
    fixture.delete = lambda request: httpx.Response(404)
    with downloads_client(fixture) as client:
        _, form = preview_movie_replacement(client, fixture)
        result = client.post("/downloads/replace/radarr/34", data=form)
        assert "Radarr rejected the removal request" in result.text
        assert "Retry search" not in result.text
        assert fixture.calls == REVALIDATE + [("DELETE", REMOVE)]
