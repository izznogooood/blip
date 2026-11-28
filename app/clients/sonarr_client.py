import httpx
from pydantic import BaseModel, TypeAdapter


class RootFolder(BaseModel):
    path: str


class QualityProfile(BaseModel):
    id: int
    name: str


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

    def _get(self, endpoint: str) -> object:
        with httpx.Client(
            base_url=self._base_url,
            headers={"X-Api-Key": self._api_key},
            timeout=self._timeout,
            transport=self._transport,
        ) as client:
            response = client.get(f"/api/v3/{endpoint}")
            response.raise_for_status()
            return response.json()
