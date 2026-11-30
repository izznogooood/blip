from pydantic import BaseModel

from app.schemas.radarr import RadarrStatus
from app.schemas.tmdb import normalize_rating, parse_year, poster_url, trailer_url


class Movie(BaseModel):
    """Blip's internal representation of a movie, decoupled from TMDB's shape."""

    id: int
    title: str
    year: int | None = None
    rating: float | None = None
    poster_url: str | None = None
    overview: str = ""
    # Set by RadarrService.annotate() when the movie exists in Radarr; None
    # means it is not in the library (and is therefore addable).
    radarr_status: RadarrStatus | None = None

    @property
    def in_radarr(self) -> bool:
        return self.radarr_status is not None

    @classmethod
    def from_tmdb(cls, data: dict) -> "Movie":
        """Map a single TMDB movie result into a :class:`Movie`.

        Tolerant of missing/partial fields so that incomplete TMDB entries do
        not break rendering.
        """
        return cls(
            id=data["id"],
            title=data.get("title") or data.get("original_title") or "Untitled",
            year=parse_year(data.get("release_date")),
            rating=normalize_rating(data.get("vote_average")),
            poster_url=poster_url(data.get("poster_path")),
            overview=data.get("overview") or "",
        )


class MovieDetail(BaseModel):
    """Detailed movie info for the synopsis modal (PRD §10)."""

    id: int
    title: str
    year: int | None = None
    rating: float | None = None
    poster_url: str | None = None
    overview: str = ""
    release_date: str | None = None
    trailer_url: str | None = None

    @classmethod
    def from_tmdb(cls, data: dict) -> "MovieDetail":
        """Map a TMDB ``/movie/{id}?append_to_response=videos`` payload."""
        release_date = data.get("release_date") or None
        return cls(
            id=data["id"],
            title=data.get("title") or data.get("original_title") or "Untitled",
            year=parse_year(release_date),
            rating=normalize_rating(data.get("vote_average")),
            poster_url=poster_url(data.get("poster_path")),
            overview=data.get("overview") or "",
            release_date=release_date,
            trailer_url=trailer_url(data.get("videos")),
        )


class MoviePage(BaseModel):
    """A single page of mapped movies plus TMDB pagination metadata."""

    movies: list[Movie]
    page: int = 1
    total_pages: int = 1

    @property
    def has_more(self) -> bool:
        return self.page < self.total_pages

    @classmethod
    def from_tmdb(cls, payload: dict) -> "MoviePage":
        results = payload.get("results") or []
        return cls(
            movies=[Movie.from_tmdb(item) for item in results],
            page=payload.get("page") or 1,
            total_pages=payload.get("total_pages") or 1,
        )


class Genre(BaseModel):
    """A TMDB movie or TV genre."""

    id: int
    name: str

    @classmethod
    def from_tmdb(cls, data: dict) -> "Genre":
        return cls(id=data["id"], name=data.get("name", ""))
