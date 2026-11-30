import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Literal, Self

import httpx
from pydantic import BaseModel, Field

from app.clients.radarr_client import RadarrClient
from app.clients.sonarr_client import SonarrClient
from app.services.settings_service import SettingsService

logger = logging.getLogger(__name__)

Provider = Literal["radarr", "sonarr"]

# Suffixes Sonarr v4's Parser.RemoveFileExtension can remove from queue titles.
_SONARR_QUEUE_EXTENSIONS = frozenset({
    "3gp", "asf", "asx", "avc", "avi", "bin", "bivx", "dat", "divx", "dv", "fli", "flv",
    "ifo", "img", "iso", "m2ts", "m2v", "m3u", "m4v", "mkv", "mov", "mp4", "mpeg", "mpg",
    "nrg", "nsv", "nuv", "nzb", "ogm", "ogv", "par2", "pva", "qt", "rm", "rmvb", "strm",
    "svq3", "ts", "ty", "viv", "vob", "vp3", "webm", "wmv", "wpl", "wtv", "xvid",
})


def _sonarr_queue_title(source_title: str) -> str:
    title, _, extension = source_title.rpartition(".")
    return title if extension.lower() in _SONARR_QUEUE_EXTENSIONS else source_title


class _StatusMessage(BaseModel):
    title: str | None = None
    messages: list[str] | None = None


class _QueueRecord(BaseModel):
    id: int | None = None
    download_id: str | None = Field(None, alias="downloadId")
    download_client: str | None = Field(None, alias="downloadClient")
    added: str | None = None
    title: str | None = None
    status: str | None = None
    import_state: str | None = Field(None, alias="trackedDownloadState")
    severity: str | None = Field(None, alias="trackedDownloadStatus")
    status_messages: list[_StatusMessage] | None = Field(None, alias="statusMessages")
    error_message: str | None = Field(None, alias="errorMessage")

    def needs_attention(self) -> bool:
        return (
            self.status == "completed"
            and self.import_state in {"importPending", "importBlocked"}
            and (
                self.severity in {"warning", "error"}
                or bool((self.error_message or "").strip())
                or any(
                    message.strip()
                    for group in self.status_messages or []
                    for message in group.messages or []
                )
            )
        )

    def reasons(self) -> list[str]:
        reasons = []
        for group in self.status_messages or []:
            reasons.extend([group.title, *(group.messages or [])])
        reasons.append(self.error_message)
        return [reason.strip() for reason in reasons if reason and reason.strip()]


class _Movie(BaseModel):
    id: int
    title: str


class _RadarrQueueRecord(_QueueRecord):
    movie_id: int | None = Field(None, alias="movieId")

    @property
    def review_snapshot(self) -> str:
        return _review_snapshot([self])


class _Episode(BaseModel):
    season_number: int = Field(alias="seasonNumber")
    episode_number: int = Field(alias="episodeNumber")


class _Series(BaseModel):
    title: str | None = None


class _SonarrQueueRecord(_QueueRecord):
    series_id: int | None = Field(None, alias="seriesId")
    episode_id: int | None = Field(None, alias="episodeId")
    series: _Series | None = None
    episode: _Episode | None = None


class _Grab(BaseModel):
    id: int | None = Field(None, gt=0)
    download_id: str = Field(alias="downloadId")
    event_type: str = Field(alias="eventType")
    source_title: str = Field(alias="sourceTitle")
    movie_id: int | None = Field(None, alias="movieId")
    series_id: int | None = Field(None, alias="seriesId")
    episode_id: int | None = Field(None, alias="episodeId")
    data: dict[str, str | None] = Field(default_factory=dict)

    @property
    def download_client_name(self) -> str | None:
        return self.data.get("downloadClientName") or self.data.get("DownloadClientName")


class _Page[Record: BaseModel](BaseModel):
    page: int | None = None
    total_records: int = Field(alias="totalRecords", ge=0)
    records: list[Record]


def _review_snapshot(records: Sequence[_QueueRecord]) -> str:
    # Compare identities and targets, ignoring mutable warning text and queue order.
    fields = {"id", "download_id", "download_client", "added", "title", "movie_id", "series_id", "episode_id"}
    return sha256("\n".join(sorted(record.model_dump_json(include=fields) for record in records)).encode()).hexdigest()


@dataclass
class SonarrRelease:
    title: str | None
    series_title: str | None
    episodes: list[str]
    import_state: str | None
    reasons: list[str]
    review_id: int | None
    review_snapshot: str


@dataclass(frozen=True)
class ReviewedMovie:
    download_id: str
    movie_id: int


@dataclass(frozen=True)
class ReviewedPack:
    download_id: str
    series_id: int
    episode_ids: list[int]


@dataclass
class ReleaseReview:
    title: str | None = None
    reasons: list[str] = field(default_factory=list)
    target_title: str | None = None
    episodes: list[str] = field(default_factory=list)
    ineligible_reason: str | None = None
    movie: ReviewedMovie | None = None
    pack: ReviewedPack | None = None


@dataclass
class ProviderDownloads[Issue]:
    state: Literal["ready", "offline", "unconfigured"]
    issues: list[Issue] = field(default_factory=list)


class DownloadIssueCount(BaseModel):
    state: Literal["ready", "partial", "unavailable"]
    count: int | None


@dataclass
class DownloadIssues:
    radarr: ProviderDownloads[_RadarrQueueRecord]
    sonarr: ProviderDownloads[SonarrRelease]

    def summary(self) -> DownloadIssueCount:
        states = {self.radarr.state, self.sonarr.state}
        if "ready" not in states:
            return DownloadIssueCount(state="unavailable", count=None)
        return DownloadIssueCount(
            state="partial" if "offline" in states else "ready",
            count=len(self.radarr.issues) + len(self.sonarr.issues),
        )


class DownloadsService:
    def __init__(self, radarr: RadarrClient | None, sonarr: SonarrClient | None = None) -> None:
        self._radarr = radarr
        self._sonarr = sonarr

    @classmethod
    def from_settings(cls, settings: SettingsService) -> Self:
        movie_settings = settings.resolve()
        series_settings = settings.resolve_sonarr()
        radarr = None
        sonarr = None
        if movie_settings.radarr_base_url and movie_settings.radarr_api_key:
            radarr = RadarrClient(movie_settings.radarr_base_url, movie_settings.radarr_api_key)
        if series_settings.base_url and series_settings.api_key:
            sonarr = SonarrClient(series_settings.base_url, series_settings.api_key)
        return cls(radarr, sonarr)

    def client_for(self, provider: str) -> RadarrClient | SonarrClient | None:
        if provider == "radarr":
            return self._radarr
        if provider == "sonarr":
            return self._sonarr
        return None

    def import_issues(self) -> DownloadIssues:
        return DownloadIssues(self.radarr_import_issues(), self.sonarr_import_issues())

    def radarr_import_issues(self) -> ProviderDownloads[_RadarrQueueRecord]:
        if self._radarr is None:
            return ProviderDownloads("unconfigured")
        records = self._read_pages(self._radarr.queue_page, _Page[_RadarrQueueRecord], "Radarr queue")
        if records is None:
            return ProviderDownloads("offline")
        return ProviderDownloads("ready", [record for record in records if record.needs_attention()])

    def sonarr_import_issues(self) -> ProviderDownloads[SonarrRelease]:
        if self._sonarr is None:
            return ProviderDownloads("unconfigured")
        records = self._read_pages(self._sonarr.queue_page, _Page[_SonarrQueueRecord], "Sonarr queue")
        if records is None:
            return ProviderDownloads("offline")

        # Sonarr has its own groups, even when Radarr reports the same download ID.
        groups: dict[tuple[str, str | int], list[_SonarrQueueRecord]] = {}
        for index, record in enumerate(records):
            if download_id := (record.download_id or "").strip():
                key = ("download", download_id)
            elif record.id is not None:
                key = ("row", record.id)
            else:
                key = ("position", index)
            groups.setdefault(key, []).append(record)

        issues = []
        for group in groups.values():
            affected = [record for record in group if record.needs_attention()]
            if not affected:
                continue
            episode_numbers = {
                (record.episode.season_number, record.episode.episode_number)
                for record in group if record.episode is not None
            }
            issues.append(SonarrRelease(
                title=next((record.title for record in group if record.title), None),
                series_title=next((record.series.title for record in group if record.series and record.series.title), None),
                episodes=[f"S{season:02d}E{episode:02d}" for season, episode in sorted(episode_numbers)],
                import_state=(
                    "importBlocked" if any(record.import_state == "importBlocked" for record in affected)
                    else "importPending"
                ),
                reasons=list(dict.fromkeys(reason for record in affected for reason in record.reasons())),
                review_id=next((record.id for record in affected if record.id is not None), None),
                review_snapshot=_review_snapshot(group),
            ))
        return ProviderDownloads("ready", issues)

    def review_release(self, provider: Provider, queue_id: int, snapshot: str) -> ReleaseReview:
        client = self.client_for(provider)
        if client is None:
            return ReleaseReview(ineligible_reason="The service is no longer configured.")
        page_model = _Page[_RadarrQueueRecord] if provider == "radarr" else _Page[_SonarrQueueRecord]
        records = self._read_pages(client.queue_page, page_model, f"{provider} queue", require_complete=True)
        if records is None:
            return ReleaseReview(ineligible_reason="Could not verify the current queue. Try again.")
        selected = [record for record in records if record.id == queue_id]
        if len(selected) != 1:
            return ReleaseReview(ineligible_reason="This release changed or left the queue. Return to Import Issues.")

        anchor = selected[0]
        download_id = (anchor.download_id or "").strip()
        group = selected
        if download_id:
            group = [record for record in records if (record.download_id or "").strip() == download_id]
        snapshot_group = selected if provider == "radarr" else group
        affected = [record for record in group if record.needs_attention()]
        if _review_snapshot(snapshot_group) != snapshot or not affected:
            return ReleaseReview(ineligible_reason="This release changed or left the queue. Return to Import Issues.")

        review = ReleaseReview(
            title=anchor.title,
            reasons=list(dict.fromkeys(reason for record in affected for reason in record.reasons())),
        )
        if (
            not download_id or not anchor.title or len({record.id for record in group}) != len(group)
            or any(
                record.id is None or record.title != anchor.title
                or record.download_client != anchor.download_client or record.status != "completed"
                for record in group
            )
        ):
            review.ineligible_reason = "Could not verify the identity of the whole download."
            return review

        grabs = self._read_pages(
            lambda page: client.grab_history_page(download_id, page),
            _Page[_Grab], f"{provider} grab history", require_complete=True,
        )
        if not grabs or any(
            grab.download_id != download_id or grab.event_type != "grabbed"
            or (grab.source_title != anchor.title
                and (provider != "sonarr" or _sonarr_queue_title(grab.source_title) != anchor.title))
            or (anchor.download_client and grab.download_client_name
                and grab.download_client_name != anchor.download_client)
            for grab in grabs
        ):
            review.ineligible_reason = "Could not match this download to its grab history."
            return review

        try:
            if isinstance(client, SonarrClient):
                self._review_pack(client, group, grabs, review, download_id)
            else:
                self._review_movie(client, anchor, group, grabs, review, download_id)
        except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
            logger.warning("%s release targets could not be verified: %s", provider, type(exc).__name__)
            review.ineligible_reason = "Could not verify all library targets for the download."
        return review

    @staticmethod
    def _review_movie(
        client: RadarrClient, anchor: _QueueRecord, group: Sequence[_QueueRecord],
        grabs: list[_Grab], review: ReleaseReview, download_id: str,
    ) -> None:
        if (
            not isinstance(anchor, _RadarrQueueRecord) or len(group) != 1
            or anchor.movie_id is None or anchor.movie_id <= 0
            or {grab.movie_id for grab in grabs} != {anchor.movie_id}
        ):
            raise ValueError("Unverified movie")
        movie = _Movie.model_validate(client.movie(anchor.movie_id))
        if movie.id != anchor.movie_id or not movie.title.strip():
            raise ValueError("Unverified movie target")
        review.target_title = movie.title
        review.movie = ReviewedMovie(download_id, movie.id)

    @staticmethod
    def _review_pack(
        client: SonarrClient, group: Sequence[_QueueRecord], grabs: list[_Grab], review: ReleaseReview,
        download_id: str,
    ) -> None:
        series_id = grabs[0].series_id
        grab_ids = {grab.id for grab in grabs}
        episode_ids = {grab.episode_id for grab in grabs}
        if (
            None in grab_ids or len(grab_ids) != len(grabs)
            or series_id is None or series_id <= 0 or {grab.series_id for grab in grabs} != {series_id}
            or any(episode_id is None or episode_id <= 0 for episode_id in episode_ids)
            or any(
                not isinstance(record, _SonarrQueueRecord) or record.series_id != series_id
                or record.episode_id not in episode_ids
                for record in group
            )
        ):
            raise ValueError("Unverified pack")

        series = client.series(series_id)
        episodes = [episode for episode in client.episodes(series_id) if episode.id in episode_ids]
        episode_numbers = sorted(
            (episode.season_number, episode.episode_number)
            for episode in episodes if episode.episode_number is not None
        )
        if (
            series.id != series_id or not (series.title or "").strip()
            or {episode.id for episode in episodes if episode.series_id == series_id} != episode_ids
            or len(episodes) != len(episode_ids)
            or len(set(episode_numbers)) != len(episode_ids)
        ):
            raise ValueError("Unverified pack targets")
        review.target_title = series.title
        review.episodes = [
            f"S{season:02d}E{episode:02d}" for season, episode in episode_numbers
        ]
        review.pack = ReviewedPack(download_id, series_id, sorted(episode.id for episode in episodes))

    @staticmethod
    def _read_pages[Record: BaseModel](
        fetch: Callable[[int], object], page_model: type[_Page[Record]], source: str,
        *, require_complete: bool = False,
    ) -> list[Record] | None:
        records = []
        page_number = 1
        expected_total = None
        try:
            while True:
                page = page_model.model_validate(fetch(page_number))
                records.extend(page.records)
                if expected_total is None:
                    expected_total = page.total_records
                if require_complete and (
                    page.page not in (None, page_number) or page.total_records != expected_total
                    or len(records) > expected_total or (not page.records and len(records) < expected_total)
                ):
                    raise ValueError("Incomplete paginated response")
                if not page.records or len(records) >= page.total_records:
                    return records
                page_number += 1
        except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
            logger.warning("%s lookup failed: %s", source, type(exc).__name__)
            return None
