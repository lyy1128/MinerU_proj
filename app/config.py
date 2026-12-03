from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration, read from environment variables prefixed with MINERU_."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="MINERU_",
        extra="ignore",
        case_sensitive=False,
    )

    base_url: str = "https://mineru.net"
    token: str | None = None
    mode: Literal["auto", "standard", "agent"] = "auto"

    data_dir: Path = Path("data")
    upload_max_mb: int = 200
    agent_max_mb: int = 10
    max_batch_files: int = 200

    # MinerU rejects files over 200 pages for the vlm model, so large PDFs are
    # split locally into chunks before submission.
    auto_split_pdf: bool = True
    split_pages: int = 200

    poll_interval: float = 5.0
    request_timeout: float = 300.0

    mock: bool = False
    mock_delay: float = 2.0

    cors_origins: str = "*"
    default_model: Literal["pipeline", "vlm"] = "vlm"
    default_language: str = "ch"

    # ---- RAGFlow ---------------------------------------------------------
    ragflow_base_url: str = Field(
        "http://127.0.0.1:9380",
        validation_alias=AliasChoices("RAGFLOW_BASE_URL", "MINERU_RAGFLOW_BASE_URL"),
    )
    ragflow_api_key: str | None = Field(
        None, validation_alias=AliasChoices("RAGFLOW_API_KEY", "MINERU_RAGFLOW_API_KEY")
    )
    ragflow_dataset_id: str | None = Field(
        None, validation_alias=AliasChoices("RAGFLOW_DATASET_ID", "MINERU_RAGFLOW_DATASET_ID")
    )
    ragflow_auto_parse: bool = Field(
        True, validation_alias=AliasChoices("RAGFLOW_AUTO_PARSE", "MINERU_RAGFLOW_AUTO_PARSE")
    )
    ragflow_auto_push: bool = Field(
        False, validation_alias=AliasChoices("RAGFLOW_AUTO_PUSH", "MINERU_RAGFLOW_AUTO_PUSH")
    )
    ragflow_timeout: float = Field(
        120.0, validation_alias=AliasChoices("RAGFLOW_TIMEOUT", "MINERU_RAGFLOW_TIMEOUT")
    )
    ragflow_mock: bool = Field(
        False, validation_alias=AliasChoices("RAGFLOW_MOCK", "MINERU_RAGFLOW_MOCK")
    )

    # ---- derived helpers -------------------------------------------------
    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "mineru.db"

    @property
    def cors_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    def ensure_dirs(self) -> None:
        self.uploads_dir.mkdir(parents=True, exist_ok=True)

    def resolved_mode(self) -> Literal["standard", "agent"]:
        """Resolve ``auto`` into a concrete provider."""
        if self.mode != "auto":
            return self.mode
        if self.mock or self.token:
            return "standard"
        return "agent"


settings = Settings()
