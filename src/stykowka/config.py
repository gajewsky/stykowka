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
    orient_model_path: str = ""
    orient_min_confidence: float = Field(default=0.65, ge=0.25, le=0.99)

    model_config = SettingsConfigDict(
        env_prefix="STYKOWKA_",
        env_file=".env",
        extra="ignore",
    )

    @property
    def db_path(self) -> Path:
        return self.data_dir / "factory.db"

    @property
    def batches_dir(self) -> Path:
        return self.data_dir / "batches"

    @property
    def resolved_orient_model_path(self) -> Path | None:
        candidates: list[Path] = []
        if self.orient_model_path:
            candidates.append(Path(self.orient_model_path))
        candidates.extend(
            [
                Path("/app/models/orientation_model_v2_0.9882.onnx"),
                self.data_dir / "models" / "orientation_model_v2_0.9882.onnx",
            ]
        )
        for path in candidates:
            if path.is_file():
                return path
        return candidates[0] if candidates else None


@lru_cache
def get_settings() -> Settings:
    return Settings()
