from typing import Literal

from pydantic import AwareDatetime, BaseModel

from app.clients.sonarr_client import LibrarySeries
from app.schemas.tmdb import normalize_rating, parse_year, poster_url


class Series(BaseModel):
    id: int | None = None  # None means no TMDB match, so there's no page to link to.
    title: str
    year: int | None = None
    rating: float | None = None
    poster_url: str | None = None

    @classmethod
    def from_tmdb(cls, data: dict) -> "Series":
        return cls(
            id=data["id"],
            title=data.get("name") or data.get("original_name") or "Untitled",
            year=parse_year(data.get("first_air_date")),
            rating=normalize_rating(data.get("vote_average")),
            poster_url=poster_url(data.get("poster_path")),
        )

    @classmethod
    def from_sonarr(cls, show: LibrarySeries, tmdb_id: int | None) -> "Series":
        # Only use remote artwork: Sonarr's local /MediaCover URLs need the API key.
        return cls(
            id=tmdb_id,
            title=show.title or "Untitled",
            year=show.year or None,
            poster_url=next((image.remote_url for image in show.images if image.cover_type == "poster"), None),
        )


class SeriesPage(BaseModel):
    series: list[Series]
    page: int
    total_pages: int

    @property
    def has_more(self) -> bool:
        return self.page < self.total_pages

    @classmethod
    def from_tmdb(cls, payload: dict, *, page: int) -> "SeriesPage":
        return cls(
            series=[Series.from_tmdb(item) for item in (payload.get("results") or [])],
            page=payload.get("page") or page,
            total_pages=payload.get("total_pages") or 0,
        )


class EpisodeCounts(BaseModel):
    total: int
    monitored: int | None
    on_disk: int
    missing_aired: int
    unaired: int


class NextEpisode(BaseModel):
    season_number: int
    episode_number: int | None = None
    air_date_utc: AwareDatetime


class SeriesSeason(BaseModel):
    number: int
    name: str
    year: int | None = None
    episode_count: int | None = None
    monitored: bool | None = None
    sonarr_counts: EpisodeCounts | None = None


LibraryStatus = Literal[
    "in_library", "matched", "no_match", "no_mapping", "mapping_unavailable",
    "sonarr_unavailable", "sonarr_unconfigured",
]


class SeriesDetail(BaseModel):
    series: Series
    overview: str
    trailer_url: str | None = None
    seasons: list[SeriesSeason]
    library_status: LibraryStatus
    sonarr_monitored: bool | None = None
    monitor_new_items: str | None = None
    quality_profile_id: int | None = None
    next_episode: NextEpisode | None = None
