"""Process-level configuration loaded from environment variables.

Anything a user may want to change at runtime lives in the database-backed
settings store (see ``services/settings_store.py``). This module only holds
values needed to boot the process: paths, secrets and service endpoints.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

VERSION = "0.1.0"


class Config(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="LUMI_", env_file=".env", extra="ignore")

    data_dir: Path = Path("/data")
    secret_key: str = Field(default="", description="Used to sign sessions and encrypt stored credentials")
    admin_password: str = Field(default="", description="Initial admin password (hashed on first boot)")
    public_url: str = "http://localhost:8080"
    log_level: str = "INFO"

    # Services
    voice_engine_url: str = "http://voice-engine:8200"
    ollama_url: str = "http://host.docker.internal:11434"
    ollama_model: str = "llama3.1:8b"
    ollama_api_key: str = ""

    # Spotify Web API (catalog search / remote start). Optional.
    spotify_client_id: str = ""

    # Contact URL/email sent in the User-Agent to Wikimedia (their API policy requires one).
    # Defaults to public_url.
    wikimedia_contact: str = ""

    # Pre-fetch YouTube recommendations for the search screen at startup.
    discover_warm: bool = True

    # Local media
    local_music_dir: Path = Path("/music")

    # HTTP
    cors_origins: list[str] = []
    session_ttl_hours: int = 24 * 14

    @property
    def db_path(self) -> Path:
        return self.data_dir / "lumi.db"

    @property
    def wallpaper_dir(self) -> Path:
        return self.data_dir / "wallpapers"

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"


@lru_cache
def get_config() -> Config:
    cfg = Config()
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.wallpaper_dir.mkdir(parents=True, exist_ok=True)
    (cfg.wallpaper_dir / "videos").mkdir(parents=True, exist_ok=True)
    cfg.cache_dir.mkdir(parents=True, exist_ok=True)
    return cfg
