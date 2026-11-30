import httpx


class RadarrClient:
    """Thin HTTP wrapper around the Radarr v3 API.

    This client only performs HTTP calls and returns the raw decoded JSON.
    Mapping into Blip's internal schema and any business logic live in the
    service layer (see ``app/services``). The API key is sent as the
    ``X-Api-Key`` header so it never appears in a URL or log line.
    """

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
        # Injectable for tests (e.g. httpx.MockTransport); None uses the default.
        self._transport = transport

    def movies(self) -> list[dict]:
        """Return all movies currently in the Radarr library."""
        return self._get("/api/v3/movie")

    def movie(self, movie_id: int) -> object:
        return self._get(f"/api/v3/movie/{movie_id}")

    @property
    def instance_url(self) -> str:
        return self._base_url

    def remove_release(self, queue_id: int) -> None:
        with self._client() as client:
            response = client.delete(
                f"/api/v3/queue/{queue_id}",
                params={"removeFromClient": True, "blocklist": True, "skipRedownload": True},
            )
            response.raise_for_status()
            if response.status_code not in {200, 204}:
                raise ValueError("Radarr did not acknowledge queue removal")

    def grab_history_page(self, download_id: str, page: int) -> object:
        with self._client() as client:
            response = client.get(
                "/api/v3/history",
                params={"downloadId": download_id, "eventType": 1, "page": page, "pageSize": 100},
            )
            response.raise_for_status()
            return response.json()

    def queue_page(self, page: int, *, page_size: int = 100) -> dict:
        """Read one page of Activity, including releases unmatched to a movie."""
        with self._client() as client:
            response = client.get(
                "/api/v3/queue",
                params={
                    "page": page,
                    "pageSize": page_size,
                    "sortKey": "added",
                    "sortDirection": "ascending",
                    "includeUnknownMovieItems": "true",
                },
            )
            response.raise_for_status()
            return response.json()

    def system_status(self) -> object:
        """Return Radarr's system status (used to test a connection)."""
        return self._get("/api/v3/system/status")

    def quality_profiles(self) -> list[dict]:
        """Return the configured Radarr quality profiles."""
        return self._get("/api/v3/qualityprofile")

    def root_folders(self) -> list[dict]:
        """Return the configured Radarr root folders."""
        return self._get("/api/v3/rootfolder")

    def lookup_by_tmdb(self, tmdb_id: int) -> dict:
        """Look up a single movie by TMDB id.

        Returns the full Radarr movie payload (title, year, images, etc.) which
        is then augmented and posted back to add the movie.
        """
        with self._client() as client:
            response = client.get(
                "/api/v3/movie/lookup/tmdb", params={"tmdbId": tmdb_id}
            )
            response.raise_for_status()
            return response.json()

    def add_movie(self, payload: dict) -> dict:
        """Add a movie to the Radarr library and return the created record."""
        with self._client() as client:
            response = client.post("/api/v3/movie", json=payload)
            response.raise_for_status()
            return response.json()

    def search_movies(self, movie_ids: list[int]) -> dict:
        """Tell Radarr to search for specific movies by their IDs.

        Wraps ``POST /api/v3/command`` with ``name: MoviesSearch``. Radarr's
        own UI uses this endpoint (not ``MissingMoviesSearch``) for filtered
        searches because the latter ignores unknown filter fields.
        """
        with self._client() as client:
            response = client.post(
                "/api/v3/command",
                json={"name": "MoviesSearch", "movieIds": movie_ids},
            )
            response.raise_for_status()
            return response.json()

    def get_missing_available_movies(self) -> list[dict]:
        """Return library movies that are monitored, missing, and available.

        A movie is *available* when Radarr considers it downloadable (its
        release date has passed). ``hasFile == False`` ensures we skip
        already-downloaded titles.
        """
        return [
            m
            for m in self.movies()
            if m.get("monitored") is True
            and m.get("hasFile") is False
            and m.get("isAvailable") is True
        ]

    def command(self, name: str) -> dict:
        """Trigger a Radarr command and return the queued command record.

        Radarr's ``POST /api/v3/command`` starts a named background task.
        Unknown fields are silently ignored by the server, so we only send
        the ``name``.
        """
        with self._client() as client:
            response = client.post("/api/v3/command", json={"name": name})
            response.raise_for_status()
            return response.json()

    def _get(self, path: str) -> list[dict]:
        with self._client() as client:
            response = client.get(path)
            response.raise_for_status()
            return response.json()

    def _client(self) -> httpx.Client:
        return httpx.Client(
            base_url=self._base_url,
            timeout=self._timeout,
            transport=self._transport,
            headers={"X-Api-Key": self._api_key},
        )
