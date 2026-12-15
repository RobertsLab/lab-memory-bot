"""Application configuration via environment variables."""

from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    anthropic_api_key: str = ""
    github_token: str = ""
    slack_bot_token: str = ""
    slack_app_token: str = ""
    database_url: str = "postgresql://labmemory:changeme_on_raven@localhost:5433/labmemory"
    lab_memory_api_key: str = ""

    claude_query_model: str = "claude-sonnet-4-6"
    claude_enrich_model: str = "claude-haiku-4-5-20251001"
    embedding_model: str = "BAAI/bge-base-en-v1.5"

    repo_cache_dir: Path = Path("./data/repos")
    sources_file: Path = Path("./sources.yaml")

    chunk_target_chars: int = 1800
    chunk_overlap_chars: int = 200
    max_chunks_per_doc: int = 80


def get_settings() -> Settings:
    return Settings()
