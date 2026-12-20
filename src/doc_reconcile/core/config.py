from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    database_url: str
    model_profile: str = "local"
    ollama_base_url: str = "http://127.0.0.1:11434/v1"
    local_model: str = "qwen3.5-rana:9b"
    frontier_api_key: str = ""
    frontier_model: str = ""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()
