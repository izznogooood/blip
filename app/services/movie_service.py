from collections.abc import Callable
from datetime import date, timedelta

from app.clients.tmdb_client import TMDBClient
from app.schemas.movie import Genre, MovieDetail, MoviePage
from app.services.cache_service import (
    DETAILS_CACHE_TTL,
    LIST_CACHE_TTL,
    CacheService,
)

# "Top Rated" maps directly to TMDB's own `/movie/top_rated` chart (see
# ADR-008) — a weighted all-time rating, not scoped to current releases.
TOP_RATED_LIST_ID = "top_rated"

# v1 movie lists, in tab display order: (list id, human label).
# The id is used in URLs and dispatch; the label is shown in the tab bar.
MOVIE_LISTS: list[tuple[str, str]] = [
    ("in_theaters", "In Theaters"),
    ("upcoming_theatrical", "Upcoming Theatrical"),
    ("new_at_home", "New at Home"),
    ("upcoming_at_home", "Upcoming at Home"),
    (TOP_RATED_LIST_ID, "Top Rated"),
]

VALID_LIST_IDS = {list_id for list_id, _ in MOVIE_LISTS}

# TMDB release types: 4 = digital, 5 = physical. "At home" availability is
# approximated as a digital or physical release (see ADR-008).
_HOME_RELEASE_TYPES = "4|5"
# How far back a digital/physical release still counts as "new at home".
_NEW_AT_HOME_WINDOW_DAYS = 90
# How far back to look when browsing movies by genre.
_GENRE_WINDOW_DAYS = 180
# Minimum votes for a movie to appear when a genre is sorted by score, so a
# handful of perfect votes can't outrank well-known films.
_GENRE_MIN_VOTES = 50
# How far ahead to look for announced home releases.
_UPCOMING_AT_HOME_WINDOW_DAYS = 180

# Short captions shown above a list's grid. Only lists with non-obvious
# behaviour need one; lists without an entry render no caption.
LIST_DESCRIPTIONS: dict[str, str] = {
    TOP_RATED_LIST_ID: (
        "TMDB's all-time top-rated chart — spans any release year, not "
        "just current releases."
    ),
}


class UnknownListError(ValueError):
    """Raised when a requested list id is not a known v1 list."""


class MovieService:
    """Business logic for fetching and shaping movie lists.

    Calls the TMDB client and maps raw responses into Blip's internal
    :class:`MoviePage` schema. Future milestones will merge Radarr status here.
    """

    def __init__(self, client: TMDBClient, *, cache: CacheService | None = None) -> None:
        self._client = client
        self._cache = cache

    def movies(
        self, list_id: str, page: int = 1, *, force_refresh: bool = False
    ) -> MoviePage:
        """Fetch one page of the given list, mapped to a :class:`MoviePage`.

        Responses are served from the cache when available; ``force_refresh``
        bypasses the cache and refreshes the stored payload (used by the manual
        per-list refresh action).
        """
        payload = self._fetch_list(list_id, page, force_refresh=force_refresh)
        return MoviePage.from_tmdb(payload)

    def genres(self, *, force_refresh: bool = False) -> list[Genre]:
        """Return the full list of TMDB movie genres.

        Cached for 24 hours since the genre taxonomy rarely changes.
        """
        payload = self._cached(
            "tmdb:movie:genres",
            lambda: self._client.genres(),
            force_refresh,
            ttl=DETAILS_CACHE_TTL,
        )
        return [Genre.from_tmdb(g) for g in (payload.get("genres") or [])]

    def genre_map(self, *, force_refresh: bool = False) -> dict[int, str]:
        """Return a lookup dict mapping genre ID → genre name.

        Reuses the cached genre list so no additional API calls are made.
        """
        return {g.id: g.name for g in self.genres(force_refresh=force_refresh)}

    def genre_movies(
        self, genre_id: int, page: int = 1, *, sort_by_rating: bool = False, force_refresh: bool = False
    ) -> MoviePage:
        """Fetch one page of movies for ``genre_id`` released in the last 180 days."""
        cache_key = f"tmdb:movie:genre:{genre_id}:{page}:{f'rating{_GENRE_MIN_VOTES}' if sort_by_rating else 'date'}"
        payload = self._cached(
            cache_key,
            lambda: self._client.discover(
                page=page, params=self._genre_params(genre_id, sort_by_rating=sort_by_rating)
            ),
            force_refresh,
        )
        return MoviePage.from_tmdb(payload)

    def search(
        self, query: str, page: int = 1, *, force_refresh: bool = False
    ) -> MoviePage:
        """Fetch one page of TMDB search results for a title query.

        Cached per (normalised query, page) so paging back and forth and
        repeated searches don't re-hit TMDB.
        """
        normalized = query.strip()
        cache_key = f"tmdb:movie:search:{normalized.lower()}:{page}"
        payload = self._cached(
            cache_key,
            lambda: self._client.search(normalized, page=page),
            force_refresh,
        )
        return MoviePage.from_tmdb(payload)

    def details(self, movie_id: int, *, force_refresh: bool = False) -> MovieDetail:
        """Fetch a movie's details (overview, trailer) for the synopsis modal.

        Cached for 24 hours (PRD §13) under a ``tmdb:movie:detail:{id}`` key.
        """
        payload = self._cached(
            f"tmdb:movie:detail:{movie_id}",
            lambda: self._client.movie_details(movie_id),
            force_refresh,
            ttl=DETAILS_CACHE_TTL,
        )
        return MovieDetail.from_tmdb(payload)

    def _fetch_list(self, list_id: str, page: int, *, force_refresh: bool) -> dict:
        """Return the raw TMDB payload for a list, via the cache."""
        if list_id == "in_theaters":
            fetch: Callable[[], dict] = lambda: self._client.now_playing(page=page)
        elif list_id == "upcoming_theatrical":
            fetch = lambda: self._client.upcoming(page=page)
        elif list_id == "new_at_home":
            fetch = lambda: self._client.discover(
                page=page, params=self._new_at_home_params()
            )
        elif list_id == "upcoming_at_home":
            fetch = lambda: self._client.discover(
                page=page, params=self._upcoming_at_home_params()
            )
        elif list_id == "top_rated":
            fetch = lambda: self._client.top_rated(page=page)
        else:
            raise UnknownListError(list_id)
        return self._cached(f"tmdb:movie:list:{list_id}:{page}", fetch, force_refresh)

    def _cached(
        self,
        key: str,
        fetch: Callable[[], dict],
        force_refresh: bool,
        *,
        ttl: int = LIST_CACHE_TTL,
    ) -> dict:
        """Return ``fetch()``'s result, reading/writing the cache if present."""
        if self._cache is None:
            return fetch()
        return self._cache.get_or_fetch(key, fetch, ttl, force_refresh=force_refresh)

    @staticmethod
    def _new_at_home_params() -> dict:
        today = date.today()
        start = today - timedelta(days=_NEW_AT_HOME_WINDOW_DAYS)
        return {
            "with_release_type": _HOME_RELEASE_TYPES,
            "release_date.gte": start.isoformat(),
            "release_date.lte": today.isoformat(),
            "sort_by": "primary_release_date.desc",
        }

    @staticmethod
    def _genre_params(genre_id: int, *, sort_by_rating: bool = False) -> dict:
        today = date.today()
        start = today - timedelta(days=_GENRE_WINDOW_DAYS)
        params = {
            "with_genres": str(genre_id),
            "release_date.gte": start.isoformat(),
            "release_date.lte": today.isoformat(),
            "sort_by": "vote_average.desc" if sort_by_rating else "primary_release_date.desc",
        }
        if sort_by_rating:
            params["vote_count.gte"] = _GENRE_MIN_VOTES
        return params

    @staticmethod
    def _upcoming_at_home_params() -> dict:
        today = date.today()
        end = today + timedelta(days=_UPCOMING_AT_HOME_WINDOW_DAYS)
        return {
            "with_release_type": _HOME_RELEASE_TYPES,
            "release_date.gte": today.isoformat(),
            "release_date.lte": end.isoformat(),
            "sort_by": "primary_release_date.asc",
        }
