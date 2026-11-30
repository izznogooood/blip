"""Tests for the responsive top navigation (ADR-017, revised by ADR-032).

One header serves every screen size (no mobile drawer), the Movies toolbar is
visible on phones, and the page is installable as a home-screen app.
"""

from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.core.database import Base, get_session
from app.main import app
from app.services.movie_service import MOVIE_LISTS, MovieService
from app.services.settings_service import SettingsService
from app.web.routes import get_movie_service
from app.web.settings_routes import get_settings_service


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

class _GenreStub:
    """Minimal TMDB client stub — only genres() is needed for nav tests."""

    def genres(self) -> dict:
        return {"genres": [{"id": 28, "name": "Action"}, {"id": 53, "name": "Thriller"}]}

    # Other TMDBClient methods — not called during GET / but must exist.
    def now_playing(self, page: int = 1) -> dict:
        return {"results": [], "page": 1, "total_pages": 1}

    def upcoming(self, page: int = 1) -> dict:
        return {"results": [], "page": 1, "total_pages": 1}

    def discover(self, page: int = 1, params: dict | None = None) -> dict:
        return {"results": [], "page": 1, "total_pages": 1}

    def movie_details(self, movie_id: int) -> dict:
        return {}


_CLEAN_ENV = Settings(
    _env_file=None,
    tmdb_api_key=None,
    radarr_base_url=None,
    radarr_api_key=None,
    radarr_default_root_folder=None,
    radarr_default_quality_profile_id=None,
    radarr_default_minimum_availability="released",
)


@pytest.fixture
def settings_client() -> Generator[TestClient, None, None]:
    """TestClient backed by an isolated in-memory database for settings tests."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    def override_session() -> Generator[Session, None, None]:
        with factory() as s:
            yield s

    def override_settings_service() -> Generator[SettingsService, None, None]:
        with factory() as s:
            yield SettingsService(s, env=_CLEAN_ENV)

    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[get_settings_service] = override_settings_service
    try:
        with TestClient(app) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# Desktop nav (visible at md+)
# ---------------------------------------------------------------------------

def test_desktop_nav_renders_all_tabs() -> None:
    """Desktop tab bar contains all five list labels."""
    with TestClient(app) as client:
        resp = client.get("/")
    assert resp.status_code == 200
    for _, label in MOVIE_LISTS:
        assert label in resp.text


def test_movies_toolbar_is_visible_on_every_screen_size() -> None:
    """The Movies toolbar is no longer hidden below ``md``."""
    with TestClient(app) as client:
        resp = client.get("/")
    assert '<nav aria-label="Movie lists"' in resp.text
    assert 'hidden md:flex flex-wrap' not in resp.text


def test_desktop_nav_tabs_have_htmx_attributes() -> None:
    """Desktop tab buttons carry hx-get pointing at the correct list."""
    with TestClient(app) as client:
        resp = client.get("/")
    for list_id, _ in MOVIE_LISTS:
        assert f'hx-get="/movies?list={list_id}"' in resp.text
    assert 'hx-target="#movie-list"' in resp.text


def test_desktop_nav_includes_tmdb_logo() -> None:
    """Desktop header includes the TMDB-powered-by logo."""
    with TestClient(app) as client:
        resp = client.get("/")
    assert 'blue_square.svg' in resp.text
    assert 'The Movie Database (TMDB)' in resp.text
    assert 'target="_blank"' in resp.text


def test_desktop_nav_includes_settings_link() -> None:
    """Desktop header includes a Settings link."""
    with TestClient(app) as client:
        resp = client.get("/")
    assert 'href="/settings"' in resp.text
    assert "Settings" in resp.text


# ---------------------------------------------------------------------------
# Single header: no hamburger or drawer
# ---------------------------------------------------------------------------

def test_header_has_no_drawer_or_duplicate_controls() -> None:
    """Phones use the same header and toolbar as desktop, so nothing is duplicated."""
    app.dependency_overrides[get_movie_service] = lambda: MovieService(_GenreStub())
    try:
        with TestClient(app) as client:
            resp = client.get("/")
    finally:
        app.dependency_overrides.clear()
    assert "navOpen" not in resp.text
    assert 'aria-label="Toggle navigation"' not in resp.text
    assert 'id="genre-select-mobile"' not in resp.text
    assert 'id="search-input-mobile"' not in resp.text
    assert resp.text.count('id="genre-select"') == 1
    assert resp.text.count('id="search-input"') == 1


def test_header_links_have_short_phone_labels() -> None:
    """Import Issues shortens to Issues and Settings becomes an icon on phones."""
    with TestClient(app) as client:
        resp = client.get("/")
    header = resp.text.split("</header>", maxsplit=1)[0]
    for path in ("/", "/series", "/downloads", "/settings"):
        assert header.count(f'href="{path}"') >= 1
    assert '<span class="md:hidden">Issues</span><span class="hidden md:inline">Import Issues</span>' in header
    assert '<span class="sr-only md:hidden">Settings</span>' in header


def test_settings_link_is_current_on_settings_page(settings_client: TestClient) -> None:
    """The Settings link is highlighted with aria-current like the other links."""
    resp = settings_client.get("/settings")
    assert 'href="/settings" aria-current="page"' in resp.text


def test_tmdb_attribution_in_phone_footer() -> None:
    """TMDB attribution moves to a footer on phones."""
    with TestClient(app) as client:
        resp = client.get("/")
    footer = resp.text.split("<footer", maxsplit=1)[1]
    assert "md:hidden" in footer.split(">", maxsplit=1)[0]
    assert "themoviedb.org" in footer


# ---------------------------------------------------------------------------
# Home-screen app (manifest + icons)
# ---------------------------------------------------------------------------

def test_page_links_manifest_and_icons() -> None:
    """Every page carries the manifest and the iOS home-screen tags."""
    with TestClient(app) as client:
        resp = client.get("/")
    assert '/static/manifest.json" />' in resp.text.split('<link rel="manifest" href="', 1)[1][:60]
    assert '/static/apple-touch-icon.png" />' in resp.text.split('<link rel="apple-touch-icon" href="', 1)[1][:60]
    assert '<meta name="apple-mobile-web-app-capable" content="yes"' in resp.text
    assert '<meta name="theme-color" content="#0f172a"' in resp.text


def test_manifest_is_installable_and_icons_are_served() -> None:
    """The manifest opens Blip standalone and every icon it names exists."""
    with TestClient(app) as client:
        manifest = client.get("/static/manifest.json").json()
        assert manifest["display"] == "standalone"
        assert manifest["start_url"] == "/"
        sizes = {icon["sizes"] for icon in manifest["icons"]}
        assert {"192x192", "512x512"} <= sizes
        for src in {icon["src"] for icon in manifest["icons"]} | {"/static/apple-touch-icon.png"}:
            assert client.get(src).status_code == 200, src


# ---------------------------------------------------------------------------
# Genre controls (rendered only when genres are available)
# ---------------------------------------------------------------------------

def test_desktop_genre_select_filters_empty_value() -> None:
    """Desktop genre select does not fire when 'All Genres' is selected."""
    app.dependency_overrides[get_movie_service] = lambda: MovieService(_GenreStub())
    try:
        with TestClient(app) as client:
            resp = client.get("/")
        assert 'hx-trigger="change[this.value != \'\']"' in resp.text
    finally:
        app.dependency_overrides.clear()


def test_desktop_genre_select_has_htmx_attributes() -> None:
    """Desktop genre <select> carries its own HTMX attributes (no from:)."""
    app.dependency_overrides[get_movie_service] = lambda: MovieService(_GenreStub())
    try:
        with TestClient(app) as client:
            resp = client.get("/")
        assert 'id="genre-select"' in resp.text
        assert 'hx-get="/movies"' in resp.text
        assert 'hx-target="#movie-list"' in resp.text
        assert 'hx-trigger="change[this.value != \'\']"' in resp.text
        assert 'hx-include="#genre-select, #sort-checkbox"' in resp.text
    finally:
        app.dependency_overrides.clear()


def test_desktop_sort_checkbox_has_htmx_attributes() -> None:
    """Desktop sort checkbox carries its own HTMX attributes (no from:)."""
    app.dependency_overrides[get_movie_service] = lambda: MovieService(_GenreStub())
    try:
        with TestClient(app) as client:
            resp = client.get("/")
        assert 'id="sort-checkbox"' in resp.text
        assert 'hx-get="/movies"' in resp.text
        assert 'hx-target="#movie-list"' in resp.text
        assert 'hx-trigger="change"' in resp.text
        assert 'hx-include="#genre-select, #sort-checkbox"' in resp.text
    finally:
        app.dependency_overrides.clear()


def test_genre_select_not_present_when_service_unconfigured() -> None:
    """Genre dropdown is absent when the movie service is None."""
    app.dependency_overrides[get_movie_service] = lambda: None
    try:
        with TestClient(app) as client:
            resp = client.get("/")
        assert 'id="genre-select"' not in resp.text
    finally:
        app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# Alpine <body> state
# ---------------------------------------------------------------------------

def test_body_has_alpine_x_data() -> None:
    """<body> includes x-data with the Movies toolbar state keys."""
    with TestClient(app) as client:
        resp = client.get("/")
    assert 'x-data="{ activeTab:' in resp.text
    assert "activeGenre" in resp.text
    assert "sortByRating" in resp.text


# ---------------------------------------------------------------------------
# `/x-cloak` in CSS prevents Alpine flicker
# ---------------------------------------------------------------------------

def test_x_cloak_css_loaded() -> None:
    """The app CSS includes the [x-cloak] rule."""
    with TestClient(app) as client:
        resp = client.get("/static/app.css")
    assert "[x-cloak]" in resp.text
    assert "display: none" in resp.text


# ---------------------------------------------------------------------------
# Settings page renders WITHOUT list tabs (regression guard,
# see PR #10 review finding #1)
# ---------------------------------------------------------------------------

def test_settings_page_has_no_list_tabs(settings_client: TestClient) -> None:
    """Settings page does NOT render list tabs.

    The settings page provides no ``lists`` template variable, so the
    ``{% if lists %}`` block in base.html is skipped.
    """
    resp = settings_client.get("/settings")
    assert resp.status_code == 200
    # List labels must not appear in the page HTML.
    for _, label in MOVIE_LISTS:
        assert label not in resp.text


def test_settings_page_still_has_settings_link(settings_client: TestClient) -> None:
    """Settings page drawer still shows the Settings link (outside ``{% if lists %}``)."""
    resp = settings_client.get("/settings")
    assert resp.status_code == 200
    assert 'href="/settings"' in resp.text
    assert "Settings" in resp.text


def test_settings_page_still_has_tmdb(settings_client: TestClient) -> None:
    """Settings page drawer still shows the TMDB attribution (outside ``{% if lists %}``)."""
    resp = settings_client.get("/settings")
    assert resp.status_code == 200
    assert "themoviedb.org" in resp.text


def test_settings_page_still_has_back_link(settings_client: TestClient) -> None:
    """Settings page includes the ``← Back`` link to the main page."""
    resp = settings_client.get("/settings")
    assert resp.status_code == 200
    assert "Back" in resp.text or "back" in resp.text


# ---------------------------------------------------------------------------
# Phone toolbar: one swipe row, then a full-width search (ADR-032)
# ---------------------------------------------------------------------------

_SWIPE_ROW = 'class="swipe-row relative -mx-4 flex items-center gap-2 overflow-x-auto overscroll-x-contain px-4 md:contents"'


def test_movies_toolbar_has_one_swipe_row_and_full_width_search() -> None:
    """Tabs and genre share one swipe row; the search sits on its own row after it."""
    app.dependency_overrides[get_movie_service] = lambda: MovieService(_GenreStub())
    try:
        with TestClient(app) as client:
            resp = client.get("/")
    finally:
        app.dependency_overrides.clear()
    toolbar = resp.text.split('<nav aria-label="Movie lists"', 1)[1].split("</nav>", 1)[0]
    assert toolbar.count("swipe-row") == 1
    swipe, search = toolbar.split(_SWIPE_ROW, 1)[1].rsplit('<div class="w-full md:ml-auto md:w-auto">', 1)
    assert 'id="genre-select"' in swipe
    assert 'hx-get="/movies?list=in_theaters"' in swipe
    assert 'id="search-input"' in search


def test_css_and_js_urls_carry_a_content_version() -> None:
    """A content hash on the asset URLs stops phones from keeping a stale copy."""
    from app.main import asset_version

    with TestClient(app) as client:
        resp = client.get("/")
    version = asset_version()
    assert len(version) == 10
    assert f"/static/app.css?v={version}" in resp.text
    assert f"/static/app.js?v={version}" in resp.text
