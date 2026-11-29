from typing import Literal

from sqlalchemy import JSON, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

ReplacementStage = Literal[
    "deleting", "delete_rejected", "delete_unknown", "removed", "file_present",
    "file_check_failed", "searching", "search_failed", "search_unknown", "search_queued",
]


class ReleaseReplacement(Base):
    __tablename__ = "release_replacement"
    __table_args__ = (UniqueConstraint("provider", "instance", "download_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    provider: Mapped[str]
    instance: Mapped[str]
    download_id: Mapped[str]
    confirmation: Mapped[str] = mapped_column(unique=True)
    queue_id: Mapped[int]
    release_title: Mapped[str]
    target_ids: Mapped[list[int]] = mapped_column(JSON)
    target_title: Mapped[str]
    stage: Mapped[ReplacementStage] = mapped_column(String)
    attempt: Mapped[int]
