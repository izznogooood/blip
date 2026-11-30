import asyncio
import hashlib
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.staticfiles import StaticFiles

from app.core import database
from app.core.config import settings
from app.core.database import init_db
from app.services.downloads_service import DownloadIssueCount, DownloadsService
from app.services.scheduler import run_scheduler
from app.services.settings_service import SettingsService
from app.web.downloads_routes import router as downloads_router
from app.web.routes import router
from app.web.series_routes import router as series_router
from app.web.settings_routes import load_setup_status
from app.web.settings_routes import router as settings_router

STATIC_DIR = Path(__file__).resolve().parent / "static"
DOWNLOAD_COUNT_INTERVAL = 60
logger = logging.getLogger(__name__)


def read_download_issue_count() -> DownloadIssueCount:
    with database.SessionLocal() as session:
        service = DownloadsService.from_settings(SettingsService(session))
    return service.import_issues().summary()


async def refresh_download_issue_count(app: FastAPI) -> None:
    while True:
        try:
            app.state.download_issue_count = await asyncio.to_thread(read_download_issue_count)
        except Exception as exc:
            logger.warning("Could not refresh import issue count: %s", type(exc).__name__)
            app.state.download_issue_count = DownloadIssueCount(state="unavailable", count=None)
        await asyncio.sleep(DOWNLOAD_COUNT_INTERVAL)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    tasks = [asyncio.create_task(refresh_download_issue_count(app))]
    if settings.scheduler_enabled:
        tasks.append(asyncio.create_task(run_scheduler()))
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def asset_version() -> str:
    """Short hash of the CSS and JS, appended to their URLs so browsers and
    home-screen apps fetch the new files after an update instead of a cached copy."""
    digest = hashlib.sha256()
    for name in ("app.css", "app.js"):
        digest.update((STATIC_DIR / name).read_bytes())
    return digest.hexdigest()[:10]


def create_app() -> FastAPI:
    app = FastAPI(title="Blip", lifespan=lifespan)
    app.state.download_issue_count = None
    app.state.asset_version = asset_version()
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    for r in (router, settings_router, downloads_router, series_router):
        app.include_router(r, dependencies=[Depends(load_setup_status)])
    return app


app = create_app()
