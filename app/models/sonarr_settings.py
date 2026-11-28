from sqlalchemy import Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class SonarrSettings(Base):
    """Optional Sonarr configuration stored independently of movie settings."""

    __tablename__ = "sonarr_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    base_url: Mapped[str | None] = mapped_column(String)
    api_key: Mapped[str | None] = mapped_column(String)
    default_root_folder: Mapped[str | None] = mapped_column(String)
    default_quality_profile_id: Mapped[int | None] = mapped_column(Integer)
