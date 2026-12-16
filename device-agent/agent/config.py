"""Agent configuration from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _env(key: str, default: str = "") -> str:
    return os.environ.get(key, default).strip()


@dataclass
class AgentConfig:
    server_url: str = field(default_factory=lambda: _env("LUMI_SERVER_URL", "http://localhost:8080"))
    token: str = field(default_factory=lambda: _env("LUMI_DEVICE_TOKEN"))
    spotify_engine_url: str = field(default_factory=lambda: _env("LUMI_SPOTIFY_ENGINE_URL", "http://127.0.0.1:8300"))
    models_dir: Path = field(default_factory=lambda: Path(_env("LUMI_AGENT_MODELS", str(Path.home() / ".local/share/lumi/models"))))
    enable_voice: bool = field(default_factory=lambda: _env("LUMI_ENABLE_VOICE", "1") == "1")
    enable_mpv: bool = field(default_factory=lambda: _env("LUMI_ENABLE_MPV", "1") == "1")
    mpv_binary: str = field(default_factory=lambda: _env("LUMI_MPV_BINARY", "mpv"))
    backlight_dir: str = field(default_factory=lambda: _env("LUMI_BACKLIGHT", ""))
    allow_restart: bool = field(default_factory=lambda: _env("LUMI_ALLOW_RESTART", "1") == "1")

    @property
    def ws_url(self) -> str:
        base = self.server_url.rstrip("/")
        base = base.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
        return f"{base}/ws/agent?token={self.token}"

    @property
    def http_url(self) -> str:
        return self.server_url.rstrip("/")
