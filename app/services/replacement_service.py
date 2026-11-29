from hashlib import sha256
from json import dumps

import httpx
from pydantic import BaseModel, Field, StrictBool
from sqlalchemy import select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from app.clients.radarr_client import RadarrClient
from app.clients.sonarr_client import SonarrClient
from app.models.release_replacement import ReleaseReplacement, ReplacementStage
from app.services.downloads_service import DownloadsService, Provider, ReleaseReview, ReviewedMovie

RETRYABLE_STAGES = ("file_check_failed", "search_failed")
# An unexpected status or transport error can arrive after the provider applied the request.
REJECTION_STATUSES = {400, 401, 403, 404, 405, 422}


class _MovieFileStatus(BaseModel):
    id: int
    has_file: StrictBool = Field(alias="hasFile")


class ReleaseReplacementService:
    def __init__(self, session: Session, downloads: DownloadsService) -> None:
        self._session = session
        self._downloads = downloads

    def confirmation(
        self, provider: Provider, queue_id: int, snapshot: str, review: ReleaseReview | None = None,
    ) -> str | None:
        client = self._downloads.client_for(provider)
        if client is None:
            return None
        if provider == "radarr":
            # Preserve confirmations from earlier versions.
            return sha256(f"{client.instance_url}\n{queue_id}\n{snapshot}".encode()).hexdigest()
        if review is None or review.pack is None:
            return None
        pack = review.pack
        scope = dumps([
            provider, client.instance_url, queue_id, snapshot, pack.download_id,
            pack.series_id, pack.episode_ids, review.target_title, review.episodes,
        ])
        return sha256(scope.encode()).hexdigest()

    def previous(self, provider: Provider, queue_id: int, confirmation: str) -> ReleaseReplacement | None:
        client = self._downloads.client_for(provider)
        if client is None:
            return None
        return self._session.scalar(
            select(ReleaseReplacement).where(
                ReleaseReplacement.confirmation == confirmation,
                ReleaseReplacement.provider == provider,
                ReleaseReplacement.instance == client.instance_url,
                ReleaseReplacement.queue_id == queue_id,
            )
        )

    def get(self, replacement_id: int) -> ReleaseReplacement | None:
        return self._session.get(ReleaseReplacement, replacement_id)

    def can_retry(self, replacement: ReleaseReplacement) -> bool:
        client = self._downloads.client_for(replacement.provider)
        return client is not None and replacement.instance == client.instance_url and replacement.stage in RETRYABLE_STAGES

    def confirm(
        self, provider: Provider, queue_id: int, snapshot: str, confirmation: str,
    ) -> ReleaseReplacement | ReleaseReview:
        client = self._downloads.client_for(provider)
        if client is None or (provider == "radarr" and confirmation != self.confirmation(provider, queue_id, snapshot)):
            name = "Radarr" if provider == "radarr" else "Sonarr"
            return ReleaseReview(ineligible_reason=f"The {name} connection changed. Review the release again.")
        if previous := self.previous(provider, queue_id, confirmation):
            return previous

        review = self._downloads.review_release(provider, queue_id, snapshot)
        target = review.movie if provider == "radarr" else review.pack
        if target is None:
            # A concurrent confirmation may have removed the queue entry during revalidation.
            return self.previous(provider, queue_id, confirmation) or review
        if confirmation != self.confirmation(provider, queue_id, snapshot, review):
            review.ineligible_reason = "The pack or its episode list changed. Review the release again."
            return review

        target_ids = [target.movie_id] if isinstance(target, ReviewedMovie) else target.episode_ids
        identity = (
            ReleaseReplacement.provider == provider,
            ReleaseReplacement.instance == client.instance_url,
            ReleaseReplacement.download_id == target.download_id,
        )
        replacement = self._session.scalar(
            insert(ReleaseReplacement).values(
                provider=provider, instance=client.instance_url, download_id=target.download_id,
                confirmation=confirmation, queue_id=queue_id, release_title=review.title,
                target_ids=target_ids, target_title=review.target_title,
                stage="deleting", attempt=0,
            ).on_conflict_do_nothing().returning(ReleaseReplacement)
        )
        self._session.commit()
        if replacement is None:
            return self._session.scalars(select(ReleaseReplacement).where(*identity)).one()

        try:
            client.remove_release(replacement.queue_id)
        except httpx.HTTPStatusError as exc:
            self._set_stage(
                replacement, "delete_rejected" if exc.response.status_code in REJECTION_STATUSES else "delete_unknown",
            )
        except (httpx.HTTPError, httpx.InvalidURL, ValueError):
            self._set_stage(replacement, "delete_unknown")
        else:
            self._set_stage(replacement, "removed")
            self._search_if_missing(replacement, client)
        return replacement

    def retry_search(self, replacement: ReleaseReplacement, attempt: int) -> None:
        client = self._downloads.client_for(replacement.provider)
        if client is None or replacement.instance != client.instance_url or replacement.stage not in RETRYABLE_STAGES:
            return
        claimed = self._session.scalar(
            update(ReleaseReplacement)
            .where(
                ReleaseReplacement.id == replacement.id,
                ReleaseReplacement.stage.in_(RETRYABLE_STAGES),
                ReleaseReplacement.attempt == attempt,
            )
            .values(stage="removed", attempt=attempt + 1)
            .returning(ReleaseReplacement.id)
        )
        self._session.commit()
        if claimed is not None:
            self._search_if_missing(replacement, client)

    @staticmethod
    def _missing_ids(client: RadarrClient | SonarrClient, target_ids: list[int]) -> list[int]:
        if isinstance(client, RadarrClient):
            (movie_id,) = target_ids
            movie = _MovieFileStatus.model_validate(client.movie(movie_id))
            if movie.id != movie_id:
                raise ValueError("Radarr returned a different movie")
            return [] if movie.has_file else target_ids

        episodes = client.episodes_by_ids(target_ids)
        if (
            len(episodes) != len(target_ids) or {episode.id for episode in episodes} != set(target_ids)
            or len({episode.series_id for episode in episodes}) != 1
        ):
            raise ValueError("Sonarr returned different episodes")
        return sorted(episode.id for episode in episodes if not episode.on_disk)

    def _search_if_missing(self, replacement: ReleaseReplacement, client: RadarrClient | SonarrClient) -> None:
        try:
            missing_ids = self._missing_ids(client, replacement.target_ids)
        except (httpx.HTTPError, httpx.InvalidURL, ValueError):
            self._set_stage(replacement, "file_check_failed")
            return
        if not missing_ids:
            self._set_stage(replacement, "file_present")
            return

        self._set_stage(replacement, "searching")
        try:
            if isinstance(client, RadarrClient):
                command = client.search_movies(missing_ids)
                command_id = command.get("id") if isinstance(command, dict) else None
                if type(command_id) is not int or command_id <= 0:
                    raise ValueError("Radarr did not return a command ID")
            else:
                client.search_episodes(missing_ids)
        except httpx.HTTPStatusError as exc:
            self._set_stage(
                replacement, "search_failed" if exc.response.status_code in REJECTION_STATUSES else "search_unknown",
            )
        except (httpx.HTTPError, httpx.InvalidURL, ValueError):
            self._set_stage(replacement, "search_unknown")
        else:
            self._set_stage(replacement, "search_queued")

    def _set_stage(self, replacement: ReleaseReplacement, stage: ReplacementStage) -> None:
        replacement.stage = stage
        self._session.commit()
