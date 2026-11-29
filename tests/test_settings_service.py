import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import Session, sessionmaker

from app.core import database
from app.core.config import Settings
from app.core.database import Base
from app.main import app
from app.models.settings import AppSettings  # noqa: F401  registers the table
from app.models.sonarr_settings import SonarrSettings
from app.services.settings_service import SettingsService, SonarrAPIKeyRequired


@pytest.fixture
def session() -> Session:
    """An isolated in-memory SQLite session with the settings table created."""
    engine = create_engine("sqlite://")
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as s:
        yield s


def _env(**overrides) -> Settings:
    """An env-config instance with no .env file read, plus optional overrides."""
    base = dict(
        tmdb_api_key=None,
        radarr_base_url=None,
        radarr_api_key=None,
        radarr_default_root_folder=None,
        radarr_default_quality_profile_id=None,
        radarr_default_minimum_availability="released",
    )
    base.update(overrides)
    return Settings(_env_file=None, **base)


def test_resolve_uses_env_when_no_row(session: Session) -> None:
    env = _env(tmdb_api_key="env-key", radarr_base_url="http://env:7878")
    service = SettingsService(session, env=env)

    resolved = service.resolve()

    assert resolved.tmdb_api_key == "env-key"
    assert resolved.radarr_base_url == "http://env:7878"
    assert resolved.radarr_default_minimum_availability == "released"


def test_db_value_overrides_env(session: Session) -> None:
    env = _env(tmdb_api_key="env-key")
    service = SettingsService(session, env=env)

    service.save({"tmdb_api_key": "db-key"})

    assert service.resolve().tmdb_api_key == "db-key"


def test_empty_db_value_falls_back_to_env(session: Session) -> None:
    env = _env(radarr_base_url="http://env:7878")
    service = SettingsService(session, env=env)

    # An empty string is stored as None and must not shadow the env value.
    service.save({"radarr_base_url": "   "})

    row = service.get_row()
    assert row.radarr_base_url is None
    assert service.resolve().radarr_base_url == "http://env:7878"


def test_save_is_an_upsert(session: Session) -> None:
    service = SettingsService(session, env=_env())

    service.save({"radarr_default_quality_profile_id": 3})
    service.save({"radarr_default_root_folder": "/movies"})

    resolved = service.resolve()
    assert resolved.radarr_default_quality_profile_id == 3
    assert resolved.radarr_default_root_folder == "/movies"
    # Only one settings row ever exists.
    assert session.query(AppSettings).count() == 1


def test_save_ignores_unknown_keys(session: Session) -> None:
    service = SettingsService(session, env=_env())

    service.save({"radarr_base_url": "http://db:7878", "bogus": "x"})

    row = service.get_row()
    assert row.radarr_base_url == "http://db:7878"
    assert not hasattr(row, "bogus")


def test_radarr_configured_requires_both_url_and_key(session: Session) -> None:
    service = SettingsService(session, env=_env(radarr_base_url="http://env:7878"))
    assert service.resolve().radarr_configured is False

    service.save({"radarr_api_key": "k"})
    assert service.resolve().radarr_configured is True


def test_sonarr_connection_uses_database_then_environment(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SONARR_BASE_URL", "http://env:8989")
    monkeypatch.setenv("SONARR_API_KEY", "env-key")
    service = SettingsService(session, env=_env())

    assert service.resolve_sonarr().base_url == "http://env:8989"
    assert service.resolve_sonarr().api_key == "env-key"

    with pytest.raises(SonarrAPIKeyRequired):
        service.save_sonarr_settings(" http://stored:8989 ", " ")
    assert service.resolve_sonarr().base_url == "http://env:8989"
    assert service.resolve_sonarr().api_key == "env-key"

    service.save_sonarr_settings("http://stored:8989", " stored-key ", defaults=("/tv", 4))
    row = service.get_sonarr_row()
    with pytest.raises(SonarrAPIKeyRequired):
        service.save_sonarr_settings(" ", " ")
    service.save_sonarr_settings(" http://STORED:8989/tv ", " ")

    resolved = service.resolve_sonarr()
    assert resolved.base_url == "http://STORED:8989/tv"
    assert resolved.api_key == "stored-key"
    assert resolved.default_root_folder == "/tv"
    assert resolved.default_quality_profile_id == 4
    assert session.scalars(select(SonarrSettings)).all() == [row]


def test_sonarr_environment_key_stays_at_environment_origin(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SONARR_BASE_URL", "http://env:8989")
    monkeypatch.setenv("SONARR_API_KEY", "dummy-env-key")
    session.add(SonarrSettings(id=1, base_url="http://old:8989"))
    session.commit()
    service = SettingsService(session, env=_env())

    assert service.resolve_sonarr().api_key is None

    row = service.get_sonarr_row()
    assert row is not None
    row.base_url = "http://ENV:8989/tv"
    session.commit()

    assert service.resolve_sonarr().api_key == "dummy-env-key"


def test_sonarr_defaults_override_environment_until_cleared(session: Session, monkeypatch) -> None:
    monkeypatch.setenv("SONARR_DEFAULT_ROOT_FOLDER", "/env-tv")
    monkeypatch.setenv("SONARR_DEFAULT_QUALITY_PROFILE_ID", "2")
    service = SettingsService(session, env=_env())

    resolved = service.resolve_sonarr()
    assert (resolved.default_root_folder, resolved.default_quality_profile_id) == ("/env-tv", 2)

    service.save_sonarr_settings("http://stored:8989", "stored-key", defaults=("/stored-tv", 7))
    resolved = service.resolve_sonarr()
    assert (resolved.default_root_folder, resolved.default_quality_profile_id) == ("/stored-tv", 7)

    service.save_sonarr_settings("http://stored:8989", "", defaults=("", None))
    resolved = service.resolve_sonarr()
    assert (resolved.default_root_folder, resolved.default_quality_profile_id) == ("/env-tv", 2)
    assert resolved.base_url == "http://stored:8989"
    assert resolved.api_key == "stored-key"


def test_startup_upgrades_movie_only_database_twice(tmp_path, monkeypatch) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'old-blip.db'}")
    Base.metadata.create_all(
        engine, tables=[table for table in Base.metadata.sorted_tables if table.name != "sonarr_settings"]
    )
    with Session(engine) as session:
        session.add(AppSettings(radarr_base_url="http://radarr.test"))
        session.commit()
    assert not inspect(engine).has_table("sonarr_settings")

    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database.settings, "scheduler_enabled", False)
    for _ in range(2):
        with TestClient(app) as client:
            assert client.get("/health").status_code == 200
        columns = {column["name"]: column for column in inspect(engine).get_columns("sonarr_settings")}
        assert set(columns) == {"id", "base_url", "api_key", "default_root_folder", "default_quality_profile_id"}
        assert all(column["nullable"] for name, column in columns.items() if name != "id")
        with Session(engine) as session:
            assert session.get(AppSettings, 1).radarr_base_url == "http://radarr.test"
            assert session.get(SonarrSettings, 1) is None
