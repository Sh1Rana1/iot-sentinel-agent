from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    app_name: str = "IoT Sentinel Agent"
    app_version: str = "1.0.0"
    database_url: str = f"sqlite:///{(BASE_DIR / 'data' / 'iot_sentinel.db').as_posix()}"
    checkpoint_db_path: str = str(BASE_DIR / "data" / "langgraph_checkpoints.db")

    llm_provider: Literal["openai", "deepseek"] = "openai"

    openai_api_key: str = ""
    openai_model: str = "gpt-5.6-terra"
    openai_reasoning_effort: str = "low"
    openai_embedding_model: str = "text-embedding-3-small"

    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-v4-flash"
    deepseek_thinking: bool = False
    deepseek_reasoning_effort: str = "high"

    rag_provider: str = "lexical"
    rag_top_k: int = 4
    manual_dir: Path = BASE_DIR / "docs" / "device_docs"

    monitoring_enabled: bool = True
    monitoring_use_llm: bool = True
    telemetry_interval_seconds: int = 10
    incident_poll_seconds: int = 2
    detector_window_size: int = 3

    api_host: str = "0.0.0.0"
    api_port: int = 8000
    api_base_url: str = "http://127.0.0.1:8000"
    cors_origins: str = "http://localhost:8501,http://127.0.0.1:8501"
    log_level: str = "INFO"

    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def llm_enabled(self) -> bool:
        return bool(self.active_api_key)

    @property
    def active_api_key(self) -> str:
        key = self.deepseek_api_key if self.llm_provider == "deepseek" else self.openai_api_key
        return key.strip()

    @property
    def active_model(self) -> str:
        return self.deepseek_model if self.llm_provider == "deepseek" else self.openai_model

    @property
    def llm_disabled_reason(self) -> str:
        key_name = "DEEPSEEK_API_KEY" if self.llm_provider == "deepseek" else "OPENAI_API_KEY"
        return f"当前供应商为 {self.llm_provider}，但未配置 {key_name}"

    @property
    def cors_origin_list(self) -> list[str]:
        return [item.strip() for item in self.cors_origins.split(",") if item.strip()]

    def ensure_directories(self) -> None:
        (BASE_DIR / "data").mkdir(parents=True, exist_ok=True)
        Path(self.checkpoint_db_path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.ensure_directories()
    return settings
