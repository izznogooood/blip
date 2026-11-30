from datetime import datetime
from json import JSONDecodeError

import httpx
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, TypeAdapter


class RootFolder(BaseModel):
    path: str


class QualityProfile(BaseModel):
    id: int
    name: str


class SeriesIdentity(BaseModel):
    tvdb_id: int = Field(alias="tvdbId")


class Season(BaseModel):
    number: int = Field(alias="seasonNumber")


class LibrarySeason(Season):
    model_config = ConfigDict(extra="allow")

    monitored: bool | None = None


class SeriesImage(BaseModel):
    # Keep unmodelled fields so updating a series sends them back to Sonarr.
    model_config = ConfigDict(extra="allow")

    cover_type: str = Field(alias="coverType")
    remote_url: str | None = Field(None, alias="remoteUrl")


class LibrarySeries(SeriesIdentity):
    model_config = ConfigDict(extra="allow")

    id: int | None = Field(None, gt=0)
    title: str | None = None
    monitored: bool | None = None
    monitor_new_items: str | None = Field(None, alias="monitorNewItems")
    quality_profile_id: int | None = Field(None, alias="qualityProfileId")
    seasons: list[LibrarySeason] = Field(default_factory=list)
    tmdb_id: int | None = Field(None, alias="tmdbId")
    sort_title: str | None = Field(None, alias="sortTitle")
    year: int | None = None
    next_airing: AwareDatetime | None = Field(None, alias="nextAiring")
    images: list[SeriesImage] = Field(default_factory=list)


class Episode(BaseModel):
    id: int = Field(gt=0)
    series_id: int = Field(alias="seriesId")
    season_number: int = Field(alias="seasonNumber")
    episode_number: int | None = Field(None, alias="episodeNumber")
    has_file: bool = Field(alias="hasFile")
    file_id: int = Field(0, alias="episodeFileId")
    air_date_utc: AwareDatetime | None = Field(None, alias="airDateUtc")
    monitored: bool | None = None

    @property
    def on_disk(self) -> bool:
        return self.has_file or self.file_id > 0

    def has_aired(self, now: datetime) -> bool:
        return self.air_date_utc is not None and self.air_date_utc <= now


class SeriesLookup(SeriesIdentity):
    title: str = ""
    series_type: str | None = Field(None, alias="seriesType")
    seasons: list[Season] = Field(default_factory=list)


class SonarrSearchOutcomeUnknown(ValueError):
    pass


class SonarrClient:
    """HTTP wrapper for the Sonarr v3 API."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout: float = 10.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._timeout = timeout
        self._transport = transport

    def system_status(self) -> object:
        return self._get("system/status")

    def root_folders(self) -> list[RootFolder]:
        return TypeAdapter(list[RootFolder]).validate_python(self._get("rootfolder"))

    def quality_profiles(self) -> list[QualityProfile]:
        return TypeAdapter(list[QualityProfile]).validate_python(self._get("qualityprofile"))

    def all_series(self) -> list[LibrarySeries]:
        return TypeAdapter(list[LibrarySeries]).validate_python(self._get("series"))

    def library_series(self, tvdb_id: int) -> list[LibrarySeries]:
        payload = self._get("series", params={"tvdbId": tvdb_id})
        return TypeAdapter(list[LibrarySeries]).validate_python(payload)

    def series(self, series_id: int) -> LibrarySeries:
        return LibrarySeries.model_validate(self._get(f"series/{series_id}"))

    def update_series(self, series_id: int, series: LibrarySeries) -> None:
        with self._http_client() as client:
            client.put(
                f"/api/v3/series/{series_id}",
                params={"moveFiles": "false"},
                json=series.model_dump(mode="json", by_alias=True, exclude_unset=True),
            ).raise_for_status()

    def episodes(self, series_id: int, *, season_number: int | None = None) -> list[Episode]:
        params = {"seriesId": series_id}
        if season_number is not None:
            params["seasonNumber"] = season_number
        payload = self._get("episode", params=params)
        return TypeAdapter(list[Episode]).validate_python(payload)

    def episodes_by_ids(self, episode_ids: list[int]) -> list[Episode]:
        payload = self._get("episode", params={"episodeIds": episode_ids})
        return TypeAdapter(list[Episode]).validate_python(payload)

    def search_episodes(self, episode_ids: list[int]) -> None:
        with self._http_client() as client:
            response = client.post("/api/v3/command", json={
                "name": "EpisodeSearch", "episodeIds": episode_ids,
            }).raise_for_status()
        try:
            command = response.json()
        except (JSONDecodeError, UnicodeDecodeError) as exc:
            raise SonarrSearchOutcomeUnknown from exc
        command_id = command.get("id") if isinstance(command, dict) else None
        if type(command_id) is not int or command_id <= 0:
            raise SonarrSearchOutcomeUnknown

    def lookup_series(self, tvdb_id: int) -> list[SeriesLookup]:
        payload = self._get("series/lookup", params={"term": f"tvdb:{tvdb_id}"})
        return TypeAdapter(list[SeriesLookup]).validate_python(payload)

    def add_series(self, payload: dict) -> None:
        # A successful POST can return only a Location header.
        with self._http_client() as client:
            client.post("/api/v3/series", json=payload).raise_for_status()

    def queue_page(self, page: int, *, page_size: int = 100) -> object:
        return self._get("queue", params={
            "page": page,
            "pageSize": page_size,
            "sortKey": "added",
            "sortDirection": "ascending",
            "includeUnknownSeriesItems": True,
            "includeSeries": True,
            "includeEpisode": True,
        })

    @property
    def instance_url(self) -> str:
        return self._base_url

    def remove_release(self, queue_id: int) -> None:
        with self._http_client() as client:
            response = client.delete(
                f"/api/v3/queue/{queue_id}",
                params={"removeFromClient": True, "blocklist": True, "skipRedownload": True},
            )
            response.raise_for_status()
            if response.status_code not in {200, 204}:
                raise ValueError("Sonarr did not acknowledge queue removal")

    def grab_history_page(self, download_id: str, page: int) -> object:
        return self._get("history", params={
            "downloadId": download_id, "eventType": 1, "page": page, "pageSize": 100,
        })

    def _get(self, endpoint: str, *, params: dict[str, str | int | bool | list[int]] | None = None) -> object:
        with self._http_client() as client:
            response = client.get(f"/api/v3/{endpoint}", params=params)
            response.raise_for_status()
            return response.json()

    def _http_client(self) -> httpx.Client:
        return httpx.Client(
            base_url=self._base_url,
            headers={"X-Api-Key": self._api_key},
            timeout=self._timeout,
            transport=self._transport,
        )
