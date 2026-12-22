"""Hub settings from the environment, for `a2a-hub`."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from a2a_protocol.auth import AgentKey
from a2a_protocol.server.hub import HubConfig


@dataclass(frozen=True)
class Settings:
    hub_url: str
    database_url: str
    signing_key_file: Path
    signing_key_id: str
    file_secret_file: Path
    file_dir: Path
    host: str = "127.0.0.1"
    port: int = 8080
    rate_per_minute: int = 120
    rate_burst: int = 60
    trusted_proxies: str = "127.0.0.1"
    vapid_key_file: Path | None = None
    """ES256 key for Web Push; default vapid.pem next to the signing key."""

    @property
    def vapid_path(self) -> Path:
        return self.vapid_key_file or self.signing_key_file.parent / "vapid.pem"

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> Settings:
        """A2A_HUB_URL is required; everything else defaults to files under A2A_DATA_DIR."""
        if not env.get("A2A_HUB_URL"):
            raise SystemExit(
                "a2a-hub: set A2A_HUB_URL to the URL clients use, for example https://hub.example"
            )
        data = Path(env.get("A2A_DATA_DIR", "a2a-hub-data"))
        return cls(
            hub_url=env["A2A_HUB_URL"].rstrip("/"),
            database_url=env.get("A2A_DATABASE_URL") or f"sqlite+aiosqlite:///{data / 'hub.db'}",
            signing_key_file=Path(env.get("A2A_SIGNING_KEY_FILE") or data / "hub-signing.pem"),
            signing_key_id=env.get("A2A_SIGNING_KEY_ID", "hub-1"),
            file_secret_file=Path(env.get("A2A_FILE_SECRET_FILE") or data / "file-secret"),
            file_dir=Path(env.get("A2A_FILE_DIR") or data / "files"),
            host=env.get("A2A_HOST", "127.0.0.1"),
            port=int(env.get("A2A_PORT", "8080")),
            rate_per_minute=int(env.get("A2A_RATE_PER_MINUTE", "120")),
            rate_burst=int(env.get("A2A_RATE_BURST", "60")),
            trusted_proxies=env.get("A2A_TRUSTED_PROXIES", "127.0.0.1"),
            vapid_key_file=Path(env["A2A_VAPID_KEY_FILE"]) if env.get("A2A_VAPID_KEY_FILE") else None,
        )

    def hub_config(self) -> HubConfig:
        return HubConfig(
            url=self.hub_url,
            signing_key=AgentKey.load(self.signing_key_file, self.signing_key_id),
            file_dir=self.file_dir,
            file_secret=self.file_secret_file.read_bytes().strip(),
            vapid_key=AgentKey.load(self.vapid_path, "vapid") if self.vapid_path.exists() else None,
            name="a2a hub",
            rate_per_minute=self.rate_per_minute,
            rate_burst=self.rate_burst,
        )
