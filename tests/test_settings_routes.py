import re

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.clients.radarr_client import RadarrClient
from app.clients.sonarr_client import SonarrClient
from app.core.config import Settings
from app.core.database import Base, get_session
from app.main import app
from app.models.search_schedule import SearchSchedule  # noqa: F401  registers table
from app.models.settings import AppSettings  # noqa: F401  registers the table
from app.models.sonarr_settings import SonarrSettings
from app.services.search_schedule_service import SearchScheduleService
from app.services.settings_service import SettingsService
from app.web.settings_routes import get_schedule_service, get_settings_service

# A clean env config (no .env read) so tests don't depend on the developer's
# ambient TMDB/Radarr environment variables.
_CLEAN_ENV = Settings(
    _env_file=None,
    tmdb_api_key=None,
    radarr_base_url=None,
    radarr_api_key=None,
    radarr_default_root_folder=None,
    radarr_default_quality_profile_id=None,
    radarr_default_minimum_availability="released",
    sonarr_base_url=None,
    sonarr_api_key=None,
    sonarr_default_root_folder=None,
    sonarr_default_quality_profile_id=None,
)


@pytest.fixture
def client():
    """A TestClient backed by an isolated in-memory database and clean env."""
    # StaticPool keeps a single shared connection so every session sees the
    # same in-memory database across requests.
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    def override_session():
        with factory() as s:
            yield s

    def override_settings_service():
        with factory() as s:
            yield SettingsService(s, env=_CLEAN_ENV)

    def override_schedule_service():
        with factory() as s:
            yield SearchScheduleService(s)

    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[get_settings_service] = override_settings_service
    app.dependency_overrides[get_schedule_service] = override_schedule_service
    try:
        with TestClient(app) as test_client:
            test_client._factory = factory  # expose for assertions
            yield test_client
    finally:
        app.dependency_overrides.clear()


def test_settings_page_renders(client: TestClient) -> None:
    resp = client.get("/settings")
    assert resp.status_code == 200
    assert "Settings" in resp.text
    assert 'name="tmdb_api_key"' in resp.text
    assert 'name="radarr_default_minimum_availability"' in resp.text
    assert resp.text.count('"/settings/radarr-options"') == 1
    assert 'hx-post="/settings/radarr-options"' in resp.text
    visible_text = " ".join(re.sub(r"<[^>]+>", "", resp.text).split())
    assert (
        "About This application uses TMDB and the TMDB APIs but is not endorsed, "
        "certified, or otherwise approved by TMDB."
    ) in visible_text
    assert 'hx-include="[name=\'radarr_base_url\'],[name=\'radarr_api_key\']"' in resp.text
    assert 'hx-params="radarr_base_url,radarr_api_key"' in resp.text
    assert 'hx-trigger="load"' not in resp.text


def test_radarr_options_reload_uses_form_credentials_without_echoing_them(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def radarr_response(request: httpx.Request) -> httpx.Response:
        assert request.url.host == expected_host
        assert request.headers["X-Api-Key"] == expected_key
        payloads = {
            "/api/v3/rootfolder": [{"id": 1, "path": "/movies"}],
            "/api/v3/qualityprofile": [{"id": 4, "name": "HD"}],
        }
        return httpx.Response(200, json=payloads[request.url.path])

    transport = httpx.MockTransport(radarr_response)
    monkeypatch.setattr(
        "app.web.settings_routes.RadarrClient",
        lambda url, key: RadarrClient(url, key, transport=transport),
    )
    client.post(
        "/settings",
        data={"radarr_base_url": "http://radarr.test", "radarr_api_key": "saved-key"},
        follow_redirects=False,
    )
    assert client.get("/settings/radarr-options").status_code == 405

    expected_host, expected_key = "radarr.test", "saved-key"
    page = client.get("/settings")
    assert page.status_code == 200
    assert 'value="/movies"' in page.text
    assert 'value="4"' in page.text
    assert "saved-key" not in page.text

    for form_url, form_key, expected_host, expected_key in [
        (" http://reload.test ", " new-key ", "reload.test", "new-key"),
        (" ", " ", "radarr.test", "saved-key"),
    ]:
        response = client.post(
            "/settings/radarr-options",
            data={"radarr_base_url": form_url, "radarr_api_key": form_key},
        )
        assert response.status_code == 200
        assert 'value="/movies"' in response.text
        assert 'value="4"' in response.text
        assert "new-key" not in response.text
        assert "saved-key" not in response.text


def test_save_persists_and_redirects(client: TestClient) -> None:
    resp = client.post(
        "/settings",
        data={
            "radarr_base_url": "http://db:7878",
            "radarr_api_key": "secret-key",
            "radarr_default_root_folder": "/movies",
            "radarr_default_quality_profile_id": "4",
            "radarr_default_minimum_availability": "announced",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/settings?saved=true"

    with client._factory() as s:
        resolved = SettingsService(s).resolve()
    assert resolved.radarr_base_url == "http://db:7878"
    assert resolved.radarr_default_quality_profile_id == 4
    assert resolved.radarr_default_minimum_availability == "announced"


def test_secret_is_never_echoed_back(client: TestClient) -> None:
    client.post(
        "/settings",
        data={"radarr_api_key": "top-secret", "radarr_base_url": "http://db:7878"},
        follow_redirects=False,
    )
    page = client.get("/settings").text
    assert "top-secret" not in page


def test_sonarr_save_reopen_and_test_keeps_movie_settings(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def sonarr_response(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.host == "sonarr.test"
        assert request.headers["X-Api-Key"] == "sonarr-secret"
        payloads = {
            "/tv/api/v3/system/status": {"appName": "Sonarr", "version": "4.0"},
            "/tv/api/v3/rootfolder": [],
            "/tv/api/v3/qualityprofile": [],
        }
        return httpx.Response(200, json=payloads[request.url.path])

    transport = httpx.MockTransport(sonarr_response)
    monkeypatch.setattr(
        "app.services.settings_service.SonarrClient",
        lambda url, key: SonarrClient(url, key, transport=transport),
    )
    client.post(
        "/settings",
        data={"tmdb_api_key": "tmdb-secret", "radarr_default_quality_profile_id": "4"},
        follow_redirects=False,
    )
    for key in ("sonarr-secret", ""):
        response = client.post(
            "/settings/sonarr",
            data={"sonarr_base_url": "http://sonarr.test/tv/", "sonarr_api_key": key},
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert response.headers["location"] == "/settings?sonarr_saved=true#sonarr"

    page = client.get("/settings")
    assert 'action="/settings/sonarr"' in page.text
    assert 'hx-post="/settings/sonarr/test"' in page.text
    assert 'hx-post="/settings/sonarr/options"' in page.text
    assert 'hx-params="sonarr_base_url,sonarr_api_key"' in page.text
    assert page.text.count('type="submit"') == 3  # TMDB & Radarr, Sonarr, schedule
    assert 'name="sonarr_defaults_included" value="true"' in page.text
    assert 'value="http://sonarr.test/tv/"' in page.text
    assert 'name="sonarr_api_key"' in page.text
    assert "saved — leave blank to keep" in page.text
    assert "sonarr-secret" not in page.text

    response = client.post("/settings/sonarr/test", data={"sonarr_api_key": ""})
    assert response.status_code == 200
    assert response.text == "Connected to Sonarr."
    with client._factory() as session:
        resolved = SettingsService(session).resolve()
        assert resolved.tmdb_api_key == "tmdb-secret"
        assert resolved.radarr_default_quality_profile_id == 4


@pytest.mark.parametrize("url", [
    "http://dummy-user:dummy-password@sonarr.test/tv",
    "http://sonarr.test/tv?token=dummy-password",
    "http://sonarr.test/tv#dummy-password",
])
def test_sonarr_save_rejects_unsafe_url(client: TestClient, url: str) -> None:
    form = {"sonarr_base_url": url, "sonarr_api_key": "dummy-key"}
    response = client.post("/settings/sonarr", data=form)
    assert response.status_code == 400
    assert response.text == client.post("/settings/sonarr/test", data=form).text
    assert "without credentials" in response.text
    assert "dummy-" not in response.text + client.get("/settings").text
    with client._factory() as session:
        assert SettingsService(session).get_sonarr_row() is None


@pytest.mark.parametrize("source", ["database", "environment"])
def test_settings_hides_existing_unsafe_sonarr_url(client, monkeypatch, source):
    url = "http://dummy-user:dummy-password@sonarr.test/tv"
    if source == "database":
        with client._factory() as session:
            session.add(SonarrSettings(id=1, base_url=url, api_key="dummy-key"))
            session.commit()
    else:
        monkeypatch.setattr(_CLEAN_ENV, "sonarr_base_url", url)
        monkeypatch.setattr(_CLEAN_ENV, "sonarr_api_key", "dummy-key")

    page = client.get("/settings")
    assert page.status_code == 200
    assert 'name="sonarr_base_url"' in page.text
    assert "dummy-" not in page.text


@pytest.mark.parametrize(
    ("status_code", "message"),
    [
        (None, "The Sonarr connection timed out."),
        (401, "Sonarr rejected the API key."),
        (403, "Sonarr rejected the API key."),
        (200, "The server did not return a Sonarr status response."),
    ],
)
def test_sonarr_test_reports_upstream_failure_without_saving(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, status_code, message
) -> None:
    def sonarr_response(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-Api-Key"] == "unsaved-secret"
        if status_code is None:
            raise httpx.ReadTimeout("unsaved-secret", request=request)
        return httpx.Response(status_code, json={"appName": "Radarr", "detail": "unsaved-secret"})

    transport = httpx.MockTransport(sonarr_response)
    monkeypatch.setattr(
        "app.services.settings_service.SonarrClient",
        lambda url, key: SonarrClient(url, key, transport=transport),
    )
    response = client.post(
        "/settings/sonarr/test",
        data={"sonarr_base_url": "http://sonarr.test", "sonarr_api_key": "unsaved-secret"},
    )
    assert response.status_code == 200
    assert response.text == message
    with client._factory() as session:
        assert SettingsService(session).get_sonarr_row() is None


def test_sonarr_options_reload_and_combined_save(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    expected_host, expected_key = "preview.test", "preview-secret"
    calls = []

    def sonarr_response(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.host == expected_host
        assert request.headers["X-Api-Key"] == expected_key
        calls.append(request.url.path)
        payloads = {
            "/tv/api/v3/rootfolder": [{"path": "/series"}, {"path": "/anime"}],
            "/tv/api/v3/qualityprofile": [{"id": 6, "name": "TV HD"}, {"id": 7, "name": "TV UHD"}],
        }
        return httpx.Response(200, json=payloads[request.url.path])

    transport = httpx.MockTransport(sonarr_response)
    monkeypatch.setattr(
        "app.services.settings_service.SonarrClient",
        lambda url, key: SonarrClient(url, key, transport=transport),
    )
    assert client.get("/settings/sonarr/options").status_code == 405
    reload = client.post(
        "/settings/sonarr/options",
        data={"sonarr_base_url": " http://preview.test/tv/ ", "sonarr_api_key": " preview-secret "},
    )
    assert reload.status_code == 200
    assert calls == ["/tv/api/v3/rootfolder", "/tv/api/v3/qualityprofile"]
    assert '<option value="/series">/series</option>' in reload.text
    assert '<option value="6">TV HD</option>' in reload.text
    assert "preview-secret" not in reload.text

    with client._factory() as session:
        service = SettingsService(session, env=_CLEAN_ENV)
        assert service.get_sonarr_row() is None
        service.save({"radarr_default_root_folder": "/movies", "radarr_default_quality_profile_id": 3})

    response = client.post(
        "/settings/sonarr",
        data={
            "sonarr_base_url": "http://saved.test/tv/",
            "sonarr_api_key": "saved-secret",
            "sonarr_defaults_included": "true",
            "sonarr_default_root_folder": "/series",
            "sonarr_default_quality_profile_id": "6",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    expected_host, expected_key = "saved.test", "saved-secret"
    page = client.get(response.headers["location"])
    assert '<option value="/series" selected>/series</option>' in page.text
    assert '<option value="6" selected>TV HD</option>' in page.text
    assert "saved-secret" not in page.text
    assert "Sonarr settings saved." in page.text
    assert client.post("/settings/sonarr/defaults").status_code == 404
    with client._factory() as session:
        service = SettingsService(session, env=_CLEAN_ENV)
        assert service.resolve().radarr_default_root_folder == "/movies"
        assert service.resolve().radarr_default_quality_profile_id == 3
        assert service.resolve_sonarr().api_key == "saved-secret"

    for data, expected in [
        ({}, ("/series", 6)),
        (
            {
                "sonarr_defaults_included": "true",
                "sonarr_default_root_folder": "",
                "sonarr_default_quality_profile_id": "",
            },
            (None, None),
        ),
    ]:
        response = client.post(
            "/settings/sonarr",
            data={"sonarr_base_url": "http://saved.test/tv/", "sonarr_api_key": "", **data},
            follow_redirects=False,
        )
        assert response.status_code == 303
        with client._factory() as session:
            saved = SettingsService(session, env=_CLEAN_ENV).resolve_sonarr()
            assert (saved.default_root_folder, saved.default_quality_profile_id) == expected
            assert saved.api_key == "saved-secret"


@pytest.mark.parametrize("failure", ["timeout", "invalid payload", "empty options"])
def test_sonarr_options_preserve_saved_and_unsaved_choices(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    def sonarr_response(request: httpx.Request) -> httpx.Response:
        if failure == "timeout":
            raise httpx.ReadTimeout("saved-secret", request=request)
        return httpx.Response(200, json=({"error": "saved-secret"} if failure == "invalid payload" else []))

    transport = httpx.MockTransport(sonarr_response)
    monkeypatch.setattr(
        "app.services.settings_service.SonarrClient",
        lambda url, key: SonarrClient(url, key, transport=transport),
    )
    with client._factory() as session:
        service = SettingsService(session, env=_CLEAN_ENV)
        service.save_sonarr_settings("http://saved.test", "saved-secret", defaults=("/series", 6))

    page = client.get("/settings")
    assert '<option value="/series" selected>/series (unavailable)</option>' in page.text
    assert '<option value="6" selected>Profile 6 (unavailable)</option>' in page.text
    reload = client.post(
        "/settings/sonarr/options",
        data={
            "keep_selection": "true",
            "sonarr_default_root_folder": "/anime",
            "sonarr_default_quality_profile_id": "",
        },
    )
    assert reload.status_code == 200
    assert ("Could not load options from Sonarr" in reload.text) == (failure != "empty options")
    assert '<option value="/anime" selected>/anime (unavailable)</option>' in reload.text
    assert 'value="6"' not in reload.text
    assert "saved-secret" not in reload.text
    with client._factory() as session:
        saved = SettingsService(session, env=_CLEAN_ENV).resolve_sonarr()
        assert (saved.default_root_folder, saved.default_quality_profile_id) == ("/series", 6)


def test_blank_secret_keeps_existing_value(client: TestClient) -> None:
    client.post("/settings", data={"tmdb_api_key": "keep-me"}, follow_redirects=False)
    # Re-save with the secret field left blank — it must not be wiped.
    client.post(
        "/settings",
        data={"tmdb_api_key": "", "radarr_default_minimum_availability": "released"},
        follow_redirects=False,
    )
    with client._factory() as s:
        assert SettingsService(s).resolve().tmdb_api_key == "keep-me"


def test_radarr_options_error_preserves_defaults_as_hidden_inputs(
    client: TestClient,
) -> None:
    # No Radarr credentials configured → options can't load; saved defaults must
    # survive as hidden inputs so saving the form doesn't wipe them.
    resp = client.post("/settings/radarr-options")
    assert resp.status_code == 200
    assert 'type="hidden"' in resp.text
    assert 'name="radarr_default_root_folder"' in resp.text


def test_settings_page_renders_schedule_selector(client: TestClient) -> None:
    page = client.get("/settings").text
    assert 'name="radarr_search_schedule"' in page
    assert "Scheduled backlog search" in page
    assert "Run search now" in page


def test_save_persists_schedule(client: TestClient) -> None:
    client.post(
        "/settings",
        data={"radarr_search_schedule": "weekly"},
        follow_redirects=False,
    )
    with client._factory() as s:
        row = SearchScheduleService(s).get()
    assert row.schedule == "weekly"
    assert row.next_run_at is not None


def test_run_search_now_reports_unconfigured(client: TestClient) -> None:
    # Clean env → no Radarr configured → the manual run fails soft.
    resp = client.post("/settings/run-search-now")
    assert resp.status_code == 200
    assert "not configured" in resp.text.lower()


def test_run_search_now_triggers_when_configured(
    client: TestClient, monkeypatch
) -> None:
    from app.schemas.settings import ResolvedSettings
    from app.services.radarr_service import RadarrService

    monkeypatch.setattr(
        SettingsService,
        "resolve",
        lambda self: ResolvedSettings(
            radarr_base_url="http://radarr", radarr_api_key="key"
        ),
    )
    called: list[bool] = []
    monkeypatch.setattr(
        RadarrService, "search_missing", lambda self: called.append(True)
    )

    resp = client.post("/settings/run-search-now")
    assert resp.status_code == 200
    assert "triggered" in resp.text.lower()
    assert called == [True]
    with client._factory() as s:
        assert SearchScheduleService(s).get().last_result == "ok"


@pytest.mark.parametrize("destination", [
    "https://sonarr.test",
    "http://other.test",
    "http://sonarr.test:8989",
])
def test_sonarr_origin_change_requires_an_explicit_key(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, destination: str
) -> None:
    def sonarr_response(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "sonarr.test"
        assert request.url.port is None
        assert request.url.scheme == "http"
        assert request.headers["X-Api-Key"] == "dummy-key"
        if request.url.path.endswith("/system/status"):
            return httpx.Response(200, json={"appName": "Sonarr"})
        return httpx.Response(200, json=[])

    transport = httpx.MockTransport(sonarr_response)
    monkeypatch.setattr(
        "app.services.settings_service.SonarrClient",
        lambda url, key: SonarrClient(url, key, transport=transport),
    )
    save_path = "/settings/sonarr"
    assert client.post(save_path, data={
        "sonarr_base_url": "http://sonarr.test",
        "sonarr_api_key": "dummy-key",
    }, follow_redirects=False).status_code == 303

    for path, status in [(save_path, 400), (f"{save_path}/test", 200), (f"{save_path}/options", 200)]:
        response = client.post(path, data={"sonarr_base_url": destination, "sonarr_api_key": " "})
        assert response.status_code == status
        assert "Enter a Sonarr API key when changing the scheme, host, or port." in response.text
        assert "dummy-key" not in response.text

    same_origin = {"sonarr_base_url": "http://SONARR.test:80/tv"}
    assert client.post(f"{save_path}/test", data=same_origin).text == "Connected to Sonarr."
    assert "Enter a Sonarr API key" not in client.post(f"{save_path}/options", data=same_origin).text
    assert client.post(save_path, data=same_origin, follow_redirects=False).status_code == 303

    assert client.post(save_path, data={
        "sonarr_base_url": destination,
        "sonarr_api_key": "replacement-key",
    }, follow_redirects=False).status_code == 303
    with client._factory() as session:
        resolved = SettingsService(session).resolve_sonarr()
        assert resolved.base_url == destination
        assert resolved.api_key == "replacement-key"


def _mock_radarr(monkeypatch: pytest.MonkeyPatch, handler) -> None:
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        "app.services.settings_service.RadarrClient",
        lambda url, key: RadarrClient(url, key, transport=transport),
    )


def test_settings_page_groups_connections_before_backlog_search(client: TestClient) -> None:
    page = client.get("/settings").text
    order = [page.index(marker) for marker in (
        'id="connections-heading"', 'name="tmdb_api_key"', 'hx-post="/settings/radarr/test"',
        'hx-post="/settings/sonarr/test"', 'id="backlog-heading"',
    )]
    assert order == sorted(order)
    assert re.search(r'name="radarr_search_schedule"\s+form="settings-form"', page)


def test_schedule_saved_with_main_form(client: TestClient) -> None:
    response = client.post(
        "/settings",
        data={"radarr_base_url": "http://radarr.test", "radarr_search_schedule": "weekly"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert re.search(r'value="weekly"\s+selected', client.get("/settings").text)


def test_radarr_test_uses_saved_key_for_saved_url(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    client.post("/settings", data={
        "radarr_base_url": "http://radarr.test", "radarr_api_key": "saved-secret",
    })

    def radarr_response(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v3/system/status"
        assert request.headers["X-Api-Key"] == "saved-secret"
        return httpx.Response(200, json={"appName": "Radarr"})

    _mock_radarr(monkeypatch, radarr_response)
    response = client.post("/settings/radarr/test", data={"radarr_api_key": ""})
    assert response.text == "Connected to Radarr."
    # A different host must not receive the saved key.
    response = client.post(
        "/settings/radarr/test", data={"radarr_base_url": "http://elsewhere.test"}
    )
    assert response.text == "Enter a Radarr API key when changing the scheme, host, or port."


@pytest.mark.parametrize(
    ("status_code", "message"),
    [
        (None, "The Radarr connection timed out."),
        (401, "Radarr rejected the API key."),
        (500, "Radarr returned an HTTP error. Check the base URL."),
        (200, "The server did not return a Radarr status response."),
    ],
)
def test_radarr_test_reports_upstream_failure_without_saving(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, status_code, message
) -> None:
    def radarr_response(request: httpx.Request) -> httpx.Response:
        if status_code is None:
            raise httpx.ReadTimeout("unsaved-secret", request=request)
        return httpx.Response(status_code, json={"appName": "Sonarr", "detail": "unsaved-secret"})

    _mock_radarr(monkeypatch, radarr_response)
    response = client.post(
        "/settings/radarr/test",
        data={"radarr_base_url": "http://radarr.test", "radarr_api_key": "unsaved-secret"},
    )
    assert response.text == message
    with client._factory() as session:
        assert SettingsService(session).get_row() is None


def test_radarr_test_without_credentials(client: TestClient) -> None:
    response = client.post("/settings/radarr/test", data={})
    assert response.text == "Enter a Radarr URL and API key to test the connection."
