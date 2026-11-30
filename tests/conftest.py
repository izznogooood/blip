import pytest

from app import main


@pytest.fixture(autouse=True)
def isolate_background_queue_reads(monkeypatch):
    """Keep route tests independent of the providers in the local .env."""

    async def skip_refresh(app):
        pass

    monkeypatch.setattr(main, "refresh_download_issue_count", skip_refresh)
