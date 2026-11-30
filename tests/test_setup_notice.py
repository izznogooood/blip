"""The setup banner (#25): shown only when neither Radarr nor Sonarr is configured."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.core.database import Base, get_session
from app.main import app
from app.services.settings_service import SettingsService
from app.web.routes import get_movie_service, get_radarr_service
from app.web.series_routes import get_series_service
from app.web.settings_routes import get_settings_service

BANNER = "data-setup-notice"
TMDB_MESSAGE = "TMDB API key is not configured."


def _client(**env: str) -> TestClient:
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    blank = dict.fromkeys(
        ["tmdb_api_key", "radarr_base_url", "radarr_api_key", "sonarr_base_url", "sonarr_api_key"]
    )
    clean_env = Settings(_env_file=None, **(blank | env))

    def override_session():
        with factory() as s:
            yield s

    def override_settings_service():
        with factory() as s:
            yield SettingsService(s, env=clean_env)

    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[get_settings_service] = override_settings_service
    # No TMDB, so nothing reaches the network.
    app.dependency_overrides[get_movie_service] = lambda: None
    app.dependency_overrides[get_radarr_service] = lambda: None
    app.dependency_overrides[get_series_service] = lambda: None
    return TestClient(app)


@pytest.fixture(autouse=True)
def _clear_overrides():
    yield
    app.dependency_overrides.clear()


def test_banner_shows_when_neither_radarr_nor_sonarr_is_configured() -> None:
    with _client(tmdb_api_key="tmdb") as client:
        resp = client.get("/settings")
    assert resp.status_code == 200
    assert resp.text.count(BANNER) == 1
    assert "Connect Radarr or Sonarr in" in resp.text


@pytest.mark.parametrize(
    "env",
    [
        {"radarr_base_url": "http://radarr:7878", "radarr_api_key": "r"},
        {"sonarr_base_url": "http://sonarr:8989", "sonarr_api_key": "s"},
    ],
    ids=["radarr-only", "sonarr-only"],
)
def test_no_banner_with_radarr_or_sonarr(env: dict[str, str]) -> None:
    with _client(tmdb_api_key="tmdb", **env) as client:
        resp = client.get("/settings")
    assert resp.status_code == 200
    assert BANNER not in resp.text


def test_url_without_api_key_is_not_configured() -> None:
    with _client(tmdb_api_key="tmdb", radarr_base_url="http://radarr:7878") as client:
        resp = client.get("/settings")
    assert BANNER in resp.text


def test_missing_tmdb_shows_one_message_in_place_and_does_not_crash() -> None:
    with _client() as client:
        index = client.get("/")
        movies = client.get("/movies?list=in_theaters")
        series = client.get("/series")
    assert index.status_code == 200
    assert index.text.count(BANNER) == 1
    assert movies.status_code == 200
    assert movies.text.count(TMDB_MESSAGE) == 1
    assert series.status_code == 200
    assert series.text.count(TMDB_MESSAGE) == 1
    assert series.text.count(BANNER) == 1
    for resp in (index, series):
        start = resp.text.index(BANNER)
        assert "TMDB" not in resp.text[start:resp.text.index("</div>", start)]


def test_import_issues_relies_on_banner_when_neither_is_configured() -> None:
    with _client(tmdb_api_key="tmdb") as client:
        resp = client.get("/downloads")
    assert resp.status_code == 200
    assert resp.text.count(BANNER) == 1
    assert "is not configured" not in resp.text
