from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    data_dir: Path = Path("data")
    host: str = "0.0.0.0"
    port: int = 8080
    front_dpi: int = Field(default=600, ge=50, le=4800)
    back_dpi: int = Field(default=300, ge=50, le=2400)
    raw_jpeg_quality: int = Field(default=98, ge=80, le=100)
    crop_jpeg_quality: int = Field(default=98, ge=80, le=100)
    back_jpeg_quality: int = Field(default=92, ge=70, le=100)
    device_name: str = ""

    model_config = SettingsConfigDict(
        env_prefix="PHOTO_ARCHIVE_",
        env_file=".env",
        extra="ignore",
    )

    @property
    def db_path(self) -> Path:
        return self.data_dir / "factory.db"

    @property
    def batches_dir(self) -> Path:
        return self.data_dir / "batches"


@lru_cache
def get_settings() -> Settings:
    return Settings()
