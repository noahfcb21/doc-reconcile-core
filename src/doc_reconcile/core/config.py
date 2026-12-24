import os
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


def resolve_project_root() -> Path:
    env_root = os.environ.get("DOC_RECONCILE_ROOT", "").strip()
    if env_root:
        return Path(env_root).expanduser().resolve()

    source_root = Path(__file__).resolve().parents[3]
    if (source_root / "migrations").is_dir():
        return source_root

    cwd = Path.cwd()
    if (cwd / "migrations").is_dir():
        return cwd

    return source_root


PROJECT_ROOT = resolve_project_root()


class Settings(BaseSettings):
    database_url: str
    model_profile: str = "local"
    ollama_base_url: str = "http://127.0.0.1:11434/v1"
    local_model: str = "abliterant/qwen3.5-rana:9b"
    frontier_api_key: str = ""
    frontier_model: str = ""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()
