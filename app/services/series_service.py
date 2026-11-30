import logging
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from json import JSONDecodeError
from math import ceil
from threading import Lock

import httpx
from pydantic import ValidationError

from app.clients.sonarr_client import Episode, LibrarySeries, QualityProfile, SeriesLookup, SonarrClient
from app.clients.tmdb_client import TMDBClient
from app.schemas.movie import Genre
from app.schemas.series import (
    EpisodeCounts, LibraryStatus, NextEpisode, Series, SeriesDetail, SeriesPage, SeriesSeason,
)
from app.schemas.tmdb import parse_year, trailer_url
from app.services.cache_service import DETAILS_CACHE_TTL, LIST_CACHE_TTL, CacheService

logger = logging.getLogger(__name__)
_series_edit_lock = Lock()

# TMDB lists on the Series page, in tab order: (list id, label). The first one is the default.
SERIES_LISTS: list[tuple[str, str]] = [
    ("trending", "Trending"),
    ("on_the_air", "On The Air"),
    ("new", "New Series"),
    ("top_rated", "Top Rated"),
]
# New Series: shows that premiered (or will premiere) within this many days of today.
_NEW_SERIES_WINDOW_DAYS = 30
# Minimum votes for a show to appear in a genre sorted by score.
_GENRE_MIN_VOTES = 200
# Minimum votes for the all-genre Top Rated tab. Higher than a genre's, so shows with
# few but enthusiastic votes (often niche or anime titles) don't crowd the chart.
_TOP_RATED_MIN_VOTES = 1000

LIBRARY_PAGE_SIZE = 20
LIBRARY_SORTS = ("alpha", "next")  # The first one is the default.
# A failed TMDB lookup for one library card falls back to Sonarr's data.
_CARD_ERRORS = (httpx.HTTPError, JSONDecodeError, UnicodeDecodeError, ValidationError, KeyError)


class SonarrNotConfigured(Exception):
    pass


class SeriesAddError(Exception):
    pass


class SeriesManagementError(Exception):
    pass


class SeriesService:
    def __init__(
        self,
        client: TMDBClient,
        *,
        cache: CacheService,
        sonarr: SonarrClient | None = None,
        root_folder: str | None = None,
        quality_profile_id: int | None = None,
    ) -> None:
        self._client = client
        self._cache = cache
        self._sonarr = sonarr
        self._root_folder = root_folder
        self.default_quality_profile_id = quality_profile_id

    def trending(self, page: int = 1) -> SeriesPage:
        return self._list("tmdb:tv:list:trending", page, lambda: self._client.trending_series(page=page))

    def on_the_air(self, page: int = 1) -> SeriesPage:
        return self._list("tmdb:tv:list:on_the_air", page, lambda: self._client.on_the_air_series(page=page))

    def new_series(self, page: int = 1) -> SeriesPage:
        today = date.today()
        window = timedelta(days=_NEW_SERIES_WINDOW_DAYS)
        params = {
            "first_air_date.gte": (today - window).isoformat(),
            "first_air_date.lte": (today + window).isoformat(),
            "sort_by": "popularity.desc",
        }
        return self._list("tmdb:tv:list:new", page, lambda: self._client.discover_series(page, params))

    def top_rated(self, page: int = 1) -> SeriesPage:
        """All-time top rated: the highest-scored shows with enough votes, like Movies' Top Rated."""
        params = {"sort_by": "vote_average.desc", "vote_count.gte": _TOP_RATED_MIN_VOTES}
        return self._list(
            f"tmdb:tv:list:top_rated{_TOP_RATED_MIN_VOTES}", page, lambda: self._client.discover_series(page, params)
        )

    def list_page(self, list_id: str, page: int = 1) -> SeriesPage:
        """One page of a list from :data:`SERIES_LISTS`."""
        fetch = {
            "trending": self.trending,
            "on_the_air": self.on_the_air,
            "new": self.new_series,
            "top_rated": self.top_rated,
        }[list_id]
        return fetch(page)

    def genre_series(self, genre_id: int, page: int = 1) -> SeriesPage:
        """All-time shows in a genre, best score first, among shows with enough votes."""
        params = {
            "with_genres": str(genre_id),
            "sort_by": "vote_average.desc",
            "vote_count.gte": _GENRE_MIN_VOTES,
        }
        return self._list(
            f"tmdb:tv:genre:{genre_id}:rating{_GENRE_MIN_VOTES}", page,
            lambda: self._client.discover_series(page, params),
        )

    def genres(self) -> list[Genre]:
        payload = self._cache.get_or_fetch("tmdb:tv:genres", self._client.tv_genres, DETAILS_CACHE_TTL)
        return [Genre.from_tmdb(genre) for genre in payload.get("genres") or []]

    def _list(self, key: str, page: int, fetch: Callable[[], dict]) -> SeriesPage:
        payload = self._cache.get_or_fetch(f"{key}:{page}", fetch, LIST_CACHE_TTL)
        return SeriesPage.from_tmdb(payload, page=page)

    def search(self, query: str, page: int = 1) -> SeriesPage:
        payload = self._cache.get_or_fetch(
            f"tmdb:tv:search:{query.lower()}:{page}",
            lambda: self._client.search_series(query, page=page),
            LIST_CACHE_TTL,
        )
        return SeriesPage.from_tmdb(payload, page=page)

    def library(self, page: int = 1, sort: str = LIBRARY_SORTS[0], query: str = "") -> SeriesPage:
        if self._sonarr is None:
            raise SonarrNotConfigured

        def alpha_key(show: LibrarySeries) -> str:
            return (show.sort_title or show.title or "").casefold()

        def next_airing_key(show: LibrarySeries) -> tuple[bool, datetime, str]:
            airs = show.next_airing
            return airs is None, airs or datetime.max.replace(tzinfo=UTC), alpha_key(show)

        shows = self._sonarr.all_series()
        if needle := query.casefold():
            shows = [show for show in shows if needle in (show.title or "").casefold()]
        shows = sorted(shows, key=next_airing_key if sort == "next" else alpha_key)
        start = (page - 1) * LIBRARY_PAGE_SIZE
        return SeriesPage(
            series=[self._library_card(show) for show in shows[start:start + LIBRARY_PAGE_SIZE]],
            page=page,
            total_pages=ceil(len(shows) / LIBRARY_PAGE_SIZE),
        )

    def _library_card(self, show: LibrarySeries) -> Series:
        tmdb_id = show.tmdb_id if show.tmdb_id and show.tmdb_id > 0 else None
        if tmdb_id is None:
            tmdb_id = self._tmdb_id_for_tvdb(show.tvdb_id)
        if tmdb_id is None:
            return Series.from_sonarr(show, None)
        try:
            return Series.from_tmdb(self._details_payload(tmdb_id))
        except _CARD_ERRORS as exc:
            logger.warning(
                "Series card details failed (%s, series_id=%s, tvdb_id=%s)",
                type(exc).__name__, tmdb_id, show.tvdb_id,
            )
            return Series.from_sonarr(show, tmdb_id)

    def _tmdb_id_for_tvdb(self, tvdb_id: int) -> int | None:
        try:
            payload = self._cache.get_or_fetch(
                f"tmdb:tv:find-tvdb:{tvdb_id}",
                lambda: self._client.find_by_tvdb(tvdb_id),
                DETAILS_CACHE_TTL,
            )
            results = payload.get("tv_results") or []
            tmdb_id = results[0]["id"] if results else None
        except _CARD_ERRORS as exc:
            logger.warning("Series TVDB lookup failed (%s, tvdb_id=%s)", type(exc).__name__, tvdb_id)
            return None
        return tmdb_id if type(tmdb_id) is int and tmdb_id > 0 else None

    def _details_payload(self, series_id: int) -> dict:
        # v2: payloads include ``videos``; older cached ones do not.
        return self._cache.get_or_fetch(
            f"tmdb:tv:detail:v2:{series_id}",
            lambda: self._client.series_details(series_id),
            DETAILS_CACHE_TTL,
        )

    def details(self, series_id: int) -> SeriesDetail:
        payload = self._details_payload(series_id)
        library_status, library_show = self._library_status(series_id)
        next_episode = None
        seasons = {
            season["season_number"]: SeriesSeason(
                number=season["season_number"],
                name=season.get("name") or f'Season {season["season_number"]}',
                year=parse_year(season.get("air_date")),
                episode_count=season.get("episode_count"),
            )
            for season in (payload.get("seasons") or [])
        }
        if library_show is not None:
            episodes_by_season = self._episodes_by_season(library_show.id) if library_show.seasons else None
            now = datetime.now(UTC)
            if episodes_by_season is not None:
                next_episode = self._next_episode(episodes_by_season, now)
            for saved in library_show.seasons:
                season = seasons.setdefault(saved.number, SeriesSeason(
                    number=saved.number, name=f"Season {saved.number}" if saved.number else "Specials",
                ))
                season.monitored = saved.monitored
                if episodes_by_season is not None:
                    episodes = episodes_by_season.get(saved.number, [])
                    season.sonarr_counts = EpisodeCounts(
                        total=len(episodes),
                        monitored=(
                            None if any(episode.monitored is None for episode in episodes)
                            else sum(episode.monitored is True for episode in episodes)
                        ),
                        on_disk=sum(episode.on_disk for episode in episodes),
                        missing_aired=sum(not episode.on_disk and episode.has_aired(now) for episode in episodes),
                        unaired=sum(not episode.on_disk and not episode.has_aired(now) for episode in episodes),
                    )
        return SeriesDetail(
            series=Series.from_tmdb(payload),
            overview=payload.get("overview") or "",
            trailer_url=trailer_url(payload.get("videos")),
            seasons=sorted(seasons.values(), key=lambda season: season.number, reverse=True),
            library_status=library_status,
            sonarr_monitored=library_show.monitored if library_show else None,
            monitor_new_items=library_show.monitor_new_items if library_show else None,
            quality_profile_id=library_show.quality_profile_id if library_show else None,
            next_episode=next_episode,
        )

    @staticmethod
    def _next_episode(episodes_by_season: dict[int, list[Episode]], now: datetime) -> NextEpisode | None:
        upcoming = [
            (episode.air_date_utc, episode.season_number, episode.episode_number)
            for season_number, episodes in episodes_by_season.items() if season_number > 0
            for episode in episodes
            if episode.air_date_utc is not None and not episode.has_aired(now)
        ]
        if not upcoming:
            return None
        # Several episodes can share an air time, so show the first of them.
        air_date, season_number, episode_number = min(
            upcoming, key=lambda item: (item[0], item[1], item[2] or 0),
        )
        return NextEpisode(season_number=season_number, episode_number=episode_number, air_date_utc=air_date)

    def _episodes_by_season(self, sonarr_id: int | None) -> dict[int, list[Episode]] | None:
        if self._sonarr is None or sonarr_id is None:
            return None
        try:
            episodes = self._sonarr.episodes(sonarr_id)
        except (httpx.HTTPError, JSONDecodeError, ValidationError) as exc:
            logger.warning("Sonarr episode counts unavailable (%s, sonarr_id=%s)", type(exc).__name__, sonarr_id)
            return None
        by_season: dict[int, list[Episode]] = defaultdict(list)
        for episode in episodes:
            if episode.series_id == sonarr_id:
                by_season[episode.season_number].append(episode)
        return by_season

    def quality_profiles(self) -> list[QualityProfile]:
        return self._sonarr.quality_profiles() if self._sonarr else []

    def add(
        self,
        series_id: int,
        *,
        seasons: set[int],
        future: bool,
        search: bool,
        quality_profile_id: int | None = None,
    ) -> None:
        sonarr = self._sonarr
        if sonarr is None:
            raise SeriesAddError("Connect Sonarr in Settings before adding a series.")
        tvdb_id = self._tvdb_id(series_id)
        if tvdb_id is None:
            raise SeriesAddError("TMDB has no TVDB ID for this series.")
        if self._library_match(sonarr, tvdb_id) is not None:
            return
        if not self._root_folder:
            raise SeriesAddError("Set a Sonarr root folder in Settings first.")
        if quality_profile_id is None:
            quality_profile_id = self.default_quality_profile_id
        if quality_profile_id is None or quality_profile_id <= 0:
            raise SeriesAddError("Select a TV quality profile or set a default in Settings.")
        if not seasons and not future:
            raise SeriesAddError("Select at least one season or enable future seasons.")

        match = self._lookup(sonarr, tvdb_id)
        if match is None:
            raise SeriesAddError("Sonarr has no matching series for this TVDB ID.")
        available = {season.number for season in match.seasons}
        if not available or not seasons <= available:
            raise SeriesAddError("Sonarr does not list all the requested seasons yet.")

        payload = {
            "tvdbId": tvdb_id,
            "title": match.title,
            "rootFolderPath": self._root_folder,
            "qualityProfileId": quality_profile_id,
            "seasonFolder": True,
            "monitored": True,
            "monitorNewItems": "all" if future else "none",
            "seasons": [
                {"seasonNumber": number, "monitored": number in seasons}
                for number in sorted(available)
            ],
            "addOptions": {"monitor": "skip", "searchForMissingEpisodes": search},
        }
        if match.series_type is not None:
            payload["seriesType"] = match.series_type
        try:
            sonarr.add_series(payload)
        except httpx.HTTPStatusError as exc:
            # Sonarr can reject the POST if another request added the series first.
            if exc.response.status_code not in {400, 409} or self._library_match(sonarr, tvdb_id) is None:
                raise

    def save_monitoring(self, series_id: int, *, season_number: int | None, enabled: bool) -> None:
        with _series_edit_lock:
            sonarr, sonarr_id, show = self._managed_show(series_id)
            if season_number is None:
                preference = "all" if enabled else "none"
                if show.monitor_new_items == preference:
                    return
                show.monitor_new_items = preference
            else:
                season = next((season for season in show.seasons if season.number == season_number), None)
                if season is None:
                    raise SeriesManagementError("Sonarr does not list this season for the series.")
                if season.monitored == enabled:
                    return
                season.monitored = enabled
            sonarr.update_series(sonarr_id, show)

    def save_quality_profile(self, series_id: int, quality_profile_id: int | None) -> None:
        """Change the quality profile of a show in Sonarr. Existing files are not touched."""
        with _series_edit_lock:
            sonarr, sonarr_id, show = self._managed_show(series_id)
            if quality_profile_id not in {profile.id for profile in sonarr.quality_profiles()}:
                raise SeriesManagementError("Choose a TV quality profile.")
            if show.quality_profile_id == quality_profile_id:
                return
            show.quality_profile_id = quality_profile_id
            sonarr.update_series(sonarr_id, show)

    def search_season(self, series_id: int, season_number: int) -> bool:
        sonarr, sonarr_id, show = self._managed_show(series_id)
        if not any(season.number == season_number for season in show.seasons):
            raise SeriesManagementError("Sonarr does not list this season for the series.")

        episodes = sonarr.episodes(sonarr_id, season_number=season_number)
        now = datetime.now(UTC)
        missing = sorted({
            episode.id for episode in episodes
            if episode.series_id == sonarr_id and episode.season_number == season_number
            and not episode.on_disk and episode.has_aired(now)
        })
        if missing:
            sonarr.search_episodes(missing)
        return bool(missing)

    def _tvdb_id(self, series_id: int) -> int | None:
        external_ids = self._cache.get_or_fetch(
            f"tmdb:tv:external-ids:{series_id}",
            lambda: self._client.series_external_ids(series_id),
            DETAILS_CACHE_TTL,
        )
        tvdb_id = external_ids.get("tvdb_id")
        return tvdb_id if type(tvdb_id) is int and tvdb_id > 0 else None

    @staticmethod
    def _library_match(sonarr: SonarrClient, tvdb_id: int) -> LibrarySeries | None:
        return next((show for show in sonarr.library_series(tvdb_id) if show.tvdb_id == tvdb_id), None)

    def _managed_show(self, series_id: int) -> tuple[SonarrClient, int, LibrarySeries]:
        sonarr = self._sonarr
        if sonarr is None:
            raise SeriesManagementError("Connect Sonarr in Settings before managing seasons.")
        tvdb_id = self._tvdb_id(series_id)
        match = self._library_match(sonarr, tvdb_id) if tvdb_id is not None else None
        if match is None or match.id is None:
            raise SeriesManagementError("This series is not available in your Sonarr library.")
        show = sonarr.series(match.id)
        if show.id != match.id or show.tvdb_id != tvdb_id:
            raise SeriesManagementError("Sonarr returned a different series. Reload the page and try again.")
        return sonarr, match.id, show

    @staticmethod
    def _lookup(sonarr: SonarrClient, tvdb_id: int) -> SeriesLookup | None:
        return next((show for show in sonarr.lookup_series(tvdb_id) if show.tvdb_id == tvdb_id), None)

    def _library_status(self, series_id: int) -> tuple[LibraryStatus, LibrarySeries | None]:
        try:
            tvdb_id = self._tvdb_id(series_id)
        except (httpx.HTTPError, JSONDecodeError) as exc:
            logger.warning("Series external IDs failed (%s, series_id=%s)", type(exc).__name__, series_id)
            return "mapping_unavailable", None

        if tvdb_id is None:
            return "no_mapping", None
        if self._sonarr is None:
            return "sonarr_unconfigured", None

        try:
            show = self._library_match(self._sonarr, tvdb_id)
            if show is not None:
                return "in_library", show
            if self._lookup(self._sonarr, tvdb_id) is not None:
                return "matched", None
        except (httpx.HTTPError, JSONDecodeError, ValidationError) as exc:
            logger.warning("Sonarr series check failed (%s, series_id=%s)", type(exc).__name__, series_id)
            return "sonarr_unavailable", None
        return "no_match", None
