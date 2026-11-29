TMDB_IMAGE_BASE_URL = "https://image.tmdb.org/t/p/w500"


def poster_url(path: str | None) -> str | None:
    return f"{TMDB_IMAGE_BASE_URL}{path}" if path else None


def parse_year(release_date: str | None) -> int | None:
    if not release_date:
        return None
    try:
        return int(release_date.split("-", 1)[0])
    except ValueError:
        return None


def normalize_rating(vote_average: float | int | None) -> float | None:
    return round(float(vote_average), 1) if vote_average else None
