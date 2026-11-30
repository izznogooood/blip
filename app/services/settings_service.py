from collections.abc import Callable

import httpx
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from app.clients.radarr_client import RadarrClient
from app.clients.sonarr_client import SonarrClient
from app.core.config import Settings
from app.core.config import settings as env_settings
from app.models.settings import SETTINGS_ROW_ID, AppSettings
from app.models.sonarr_settings import SonarrSettings
from app.schemas.settings import ResolvedSettings, ResolvedSonarrSettings

# Fields that are both stored in the DB row and present on the env config, in
# the order they map onto :class:`ResolvedSettings`.
_FIELDS: tuple[str, ...] = (
    "tmdb_api_key",
    "radarr_base_url",
    "radarr_api_key",
    "radarr_default_root_folder",
    "radarr_default_quality_profile_id",
    "radarr_default_minimum_availability",
)


class SonarrAPIKeyRequired(ValueError):
    def __init__(self) -> None:
        super().__init__("Enter a Sonarr API key when changing the scheme, host, or port.")


class InvalidSonarrURL(ValueError):
    pass


class SettingsService:
    """Read/write app settings, with environment variables as the fallback.

    A database value takes precedence; when it is unset (``None`` or empty),
    the corresponding environment variable is used (PRD §12 / ADR-004). The
    single settings row is created lazily on first save.
    """

    def __init__(self, session: Session, *, env: Settings = env_settings) -> None:
        self._session = session
        self._env = env

    def get_row(self) -> AppSettings | None:
        """Return the stored settings row, or ``None`` if never saved."""
        return self._session.get(AppSettings, SETTINGS_ROW_ID)

    def resolve(self) -> ResolvedSettings:
        """Return the effective settings (DB row overlaid on env config)."""
        row = self.get_row()
        values: dict[str, object] = {}
        for field in _FIELDS:
            stored = getattr(row, field, None) if row is not None else None
            values[field] = stored if stored not in (None, "") else getattr(
                self._env, field
            )
        return ResolvedSettings(**values)

    def save(self, values: dict[str, object]) -> AppSettings:
        """Upsert the settings row from ``values``.

        Only keys in ``_FIELDS`` are applied. Empty strings are stored as
        ``None`` so the value transparently falls back to the environment.
        """
        row = self.get_row()
        if row is None:
            row = AppSettings(id=SETTINGS_ROW_ID)
            self._session.add(row)
        for field in _FIELDS:
            if field not in values:
                continue
            value = values[field]
            if isinstance(value, str):
                value = value.strip() or None
            setattr(row, field, value)
        self._session.commit()
        return row

    def get_sonarr_row(self) -> SonarrSettings | None:
        return self._session.get(SonarrSettings, SETTINGS_ROW_ID)

    def resolve_sonarr(self) -> ResolvedSonarrSettings:
        row = self.get_sonarr_row()
        base_url = (row.base_url if row else None) or self._env.sonarr_base_url
        if base_url and _url_error(base_url):
            base_url = None
        api_key = row.api_key if row else None
        if not api_key and _origin(base_url) == _origin(self._env.sonarr_base_url):
            api_key = self._env.sonarr_api_key
        return ResolvedSonarrSettings(
            base_url=base_url,
            api_key=api_key,
            default_root_folder=(
                (row.default_root_folder if row else None) or self._env.sonarr_default_root_folder
            ),
            default_quality_profile_id=(
                row.default_quality_profile_id if row and row.default_quality_profile_id is not None
                else self._env.sonarr_default_quality_profile_id
            ),
        )

    def save_sonarr_settings(
        self,
        base_url: str,
        api_key: str,
        *,
        defaults: tuple[str, int | None] | None = None,
    ) -> None:
        base_url = base_url.strip()
        destination = base_url or self._env.sonarr_base_url
        if destination and (error := _url_error(destination)):
            raise InvalidSonarrURL(error)
        values: dict[str, str | int | None] = {"base_url": base_url or None}
        key = api_key.strip()
        same_configured_url = None
        if key:
            values["api_key"] = key
        else:
            row = self.get_sonarr_row()
            stored_url = row.base_url if row else None
            configured_url = stored_url or self._env.sonarr_base_url
            if _origin(destination) != _origin(configured_url):
                raise SonarrAPIKeyRequired()
            # A concurrent save must not move a newly stored key to this URL.
            same_configured_url = SonarrSettings.base_url.is_(stored_url)
        if defaults is not None:
            root_folder, quality_profile_id = defaults
            values["default_root_folder"] = root_folder or None
            values["default_quality_profile_id"] = quality_profile_id
        statement = (
            insert(SonarrSettings)
            .values(id=SETTINGS_ROW_ID, **values)
            .on_conflict_do_update(index_elements=["id"], set_=values, where=same_configured_url)
            .returning(SonarrSettings)
        )
        saved = self._session.scalars(statement, execution_options={"populate_existing": True}).one_or_none()
        if saved is None:
            self._session.rollback()
            raise SonarrAPIKeyRequired()
        self._session.commit()

    def sonarr_options(self, base_url: str = "", api_key: str = "") -> dict[str, object]:
        context: dict[str, object] = {
            "env_root_folder": self._env.sonarr_default_root_folder,
            "env_profile_id": self._env.sonarr_default_quality_profile_id,
            "root_folders": [],
            "profiles": {},
        }
        resolved = self.resolve_sonarr()
        base_url = base_url.strip() or resolved.base_url
        api_key = api_key.strip()
        if not api_key:
            if _origin(base_url) != _origin(resolved.base_url):
                return {**context, "error": str(SonarrAPIKeyRequired())}
            api_key = resolved.api_key
        if not base_url or not api_key:
            return {**context, "error": "Enter a Sonarr URL and API key, then load the options."}

        try:
            if error := _url_error(base_url):
                return {**context, "error": error}
            client = SonarrClient(base_url, api_key)
            return {
                **context,
                "root_folders": [folder.path for folder in client.root_folders()],
                "profiles": {profile.id: profile.name for profile in client.quality_profiles()},
            }
        except (httpx.HTTPError, httpx.InvalidURL, ValueError):
            return {
                **context,
                "error": "Could not load options from Sonarr. Check the connection and try again.",
            }

    def test_sonarr_connection(self, base_url: str, api_key: str) -> str:
        resolved = self.resolve_sonarr()
        return _test_connection(
            "Sonarr", SonarrClient, base_url, api_key, resolved.base_url, resolved.api_key
        )

    def test_radarr_connection(self, base_url: str, api_key: str) -> str:
        resolved = self.resolve()
        return _test_connection(
            "Radarr", RadarrClient, base_url, api_key,
            resolved.radarr_base_url, resolved.radarr_api_key,
        )


def _test_connection(
    app: str,
    client_factory: Callable[[str, str], RadarrClient | SonarrClient],
    base_url: str,
    api_key: str,
    saved_url: str | None,
    saved_key: str | None,
) -> str:
    """Call the app's system/status endpoint and describe the outcome.

    Blank fields fall back to the saved values, but the saved key is only
    reused for the saved scheme/host/port so it can't be sent elsewhere.
    """
    base_url = base_url.strip() or (saved_url or "")
    api_key = api_key.strip()
    if not api_key:
        if _origin(base_url) != _origin(saved_url):
            return f"Enter a {app} API key when changing the scheme, host, or port."
        api_key = saved_key or ""
    if not base_url or not api_key:
        return f"Enter a {app} URL and API key to test the connection."

    try:
        if error := _url_error(base_url, app):
            return error
        status = client_factory(base_url, api_key).system_status()
    except httpx.TimeoutException:
        return f"The {app} connection timed out."
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (401, 403):
            return f"{app} rejected the API key."
        return f"{app} returned an HTTP error. Check the base URL."
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        return f"Could not connect to {app}. Check the base URL and API key."

    if not isinstance(status, dict) or status.get("appName") != app:
        return f"The server did not return a {app} status response."
    return f"Connected to {app}."


def _url_error(base_url: str, app: str = "Sonarr") -> str | None:
    try:
        url = httpx.URL(base_url)
    except (httpx.InvalidURL, ValueError):
        return f"Enter a valid HTTP or HTTPS base URL for {app}."
    if url.scheme not in ("http", "https") or not url.host:
        return f"Enter an HTTP or HTTPS base URL for {app}."
    if url.userinfo or url.query or url.fragment:
        return f"Enter the {app} base URL without credentials, query parameters, or a fragment."
    return None


def _origin(base_url: str | None) -> tuple[str, str, int] | None:
    if not base_url:
        return None
    try:
        url = httpx.URL(base_url)
    except (httpx.InvalidURL, ValueError):
        return None
    if url.scheme not in ("http", "https") or not url.host:
        return None
    port = url.port if url.port is not None else (443 if url.scheme == "https" else 80)
    return url.scheme, url.host, port
