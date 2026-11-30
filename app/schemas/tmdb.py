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


def _trailer_key(videos: dict | None) -> str | None:
    """Return the YouTube key of the best trailer in a TMDB videos block.

    Prefers an official "Trailer", then any "Trailer", then any "Teaser";
    only YouTube-hosted videos are considered (PRD §10). Returns ``None`` when
    no usable trailer is present.
    """
    results = (videos or {}).get("results") or []
    youtube = [v for v in results if v.get("site") == "YouTube" and v.get("key")]

    def pick(predicate) -> str | None:
        for video in youtube:
            if predicate(video):
                return video["key"]
        return None

    return (
        pick(lambda v: v.get("type") == "Trailer" and v.get("official"))
        or pick(lambda v: v.get("type") == "Trailer")
        or pick(lambda v: v.get("type") == "Teaser")
    )


def trailer_url(videos: dict | None) -> str | None:
    """Return the YouTube watch URL of the best trailer, or ``None``."""
    key = _trailer_key(videos)
    return f"https://www.youtube.com/watch?v={key}" if key else None
