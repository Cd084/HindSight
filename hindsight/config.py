"""Settings, all from environment variables (see README)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _secret(name: str) -> str:
    """NAME, or the contents of the file named by NAME_FILE (Docker secrets)."""
    path = _env(f"{name}_FILE")
    if path:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    return _env(name)


@dataclass
class Config:
    plex_url: str = field(default_factory=lambda: _env("PLEX_URL").rstrip("/"))
    plex_token: str = field(default_factory=lambda: _secret("PLEX_TOKEN"))
    tautulli_url: str = field(default_factory=lambda: _env("TAUTULLI_URL").rstrip("/"))
    tautulli_api_key: str = field(default_factory=lambda: _secret("TAUTULLI_API_KEY"))
    ollama_url: str = field(default_factory=lambda: _env("OLLAMA_URL", "http://localhost:11434").rstrip("/"))
    ollama_model: str = field(default_factory=lambda: _env("OLLAMA_MODEL", "qwen3.5:9b"))
    llm_timeout: float = field(default_factory=lambda: float(_env("LLM_TIMEOUT", "600")))

    watch_title: str = field(default_factory=lambda: _env("WATCH_PLAYLIST", "HindSight Recommendations: Watch"))
    # One Listen playlist per audio library; {library} becomes its name, e.g. "Music"
    listen_title: str = field(default_factory=lambda: _env("LISTEN_PLAYLIST", "HindSight Recommendations: {library}"))
    watch_size: int = field(default_factory=lambda: int(_env("WATCH_SIZE", "20")))
    listen_size: int = field(default_factory=lambda: int(_env("LISTEN_SIZE", "15")))
    tracks_per_album: int = field(default_factory=lambda: int(_env("TRACKS_PER_ALBUM", "3")))

    active_days: int = field(default_factory=lambda: int(_env("ACTIVE_DAYS", "60")))
    history_length: int = field(default_factory=lambda: int(_env("HISTORY_LENGTH", "1000")))
    run_at: str = field(default_factory=lambda: _env("RUN_AT", "03:00"))  # local time, "" = no schedule
    run_days: str = field(default_factory=lambda: _env("RUN_DAYS", "daily"))  # daily | weekdays | sun | mon,thu
    refresh_text: str = "every night"  # how often lists change, in words for users (set by the runner)
    exclude_users: set[str] = field(
        default_factory=lambda: {u.strip().lower() for u in _env("EXCLUDE_USERS").split(",") if u.strip()}
    )
    exclude_libraries: set[str] = field(  # library names never read or recommended from
        default_factory=lambda: {x.strip().lower() for x in _env("EXCLUDE_LIBRARIES").split(",") if x.strip()}
    )
    data_dir: str = field(default_factory=lambda: _env("DATA_DIR", "/data"))
    admin_password: str = field(default_factory=lambda: _secret("ADMIN_PASSWORD"))
    port: int = field(default_factory=lambda: int(_env("PORT", "8484")))

    def missing(self) -> list[str]:
        need = {
            "PLEX_URL": self.plex_url, "PLEX_TOKEN": self.plex_token,
            "TAUTULLI_URL": self.tautulli_url, "TAUTULLI_API_KEY": self.tautulli_api_key,
        }
        return [k for k, v in need.items() if not v]
