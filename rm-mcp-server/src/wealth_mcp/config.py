"""Environment-driven configuration.

Read once at startup and passed down. Tools never touch os.environ, so a test can
build a Settings object and nothing else has to change.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

PREFIX = "WEALTH_MCP_"


class ConfigError(RuntimeError):
    """Misconfiguration. Raised at startup and fatal by design."""


def _text(name: str, default: str) -> str:
    raw = os.getenv(PREFIX + name)
    return raw.strip() if raw and raw.strip() else default


def _number(name: str, default: float, *, minimum: float, cast=float):
    raw = os.getenv(PREFIX + name)
    if raw is None or not raw.strip():
        return default
    try:
        value = cast(raw.strip())
    except ValueError as exc:
        raise ConfigError(f"{PREFIX}{name} must be a number, got {raw!r}") from exc
    if value < minimum:
        raise ConfigError(f"{PREFIX}{name} must be >= {minimum}, got {value}")
    return value


def _flag(name: str, default: bool) -> bool:
    raw = os.getenv(PREFIX + name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    server_name: str = "wealth-advisor"
    backend_base_url: str = "http://localhost:9090"
    sqlite_path: str = ""
    google_client_id: str = ""
    google_client_secret: str = ""
    google_refresh_token: str = ""
    google_calendar_id: str = ""
    google_send_invites: bool = False
    google_timeout: float = 20.0
    meeting_provider: str = "google"
    connect_timeout_seconds: float = 3.0
    read_timeout_seconds: float = 15.0
    max_attempts: int = 2
    retry_backoff_seconds: float = 0.5
    default_meeting_location: str = "Zoom Meet"
    default_meeting_title: str = "Client meeting"
    default_meeting_platform: str = "Video Call"
    default_rm_id: str = ""
    log_level: str = "INFO"
    mask_error_details: bool = True

    @property
    def http_timeout(self) -> tuple[float, float]:
        return (self.connect_timeout_seconds, self.read_timeout_seconds)

    @classmethod
    def from_env(cls) -> "Settings":
        settings = cls(
            server_name=_text("SERVER_NAME", cls.server_name),
            backend_base_url=_text("BACKEND_BASE_URL", cls.backend_base_url).rstrip("/"),
            sqlite_path=_text("SQLITE_PATH", cls.sqlite_path),
            google_client_id=_text("GOOGLE_CLIENT_ID", cls.google_client_id),
            google_client_secret=_text("GOOGLE_CLIENT_SECRET", cls.google_client_secret),
            google_refresh_token=_text("GOOGLE_REFRESH_TOKEN", cls.google_refresh_token),
            google_calendar_id=_text("GOOGLE_CALENDAR_ID", cls.google_calendar_id),
            google_send_invites=_flag("GOOGLE_SEND_INVITES", cls.google_send_invites),
            google_timeout=_number("GOOGLE_TIMEOUT", cls.google_timeout, minimum=1.0),
            meeting_provider=_text("MEETING_PROVIDER", cls.meeting_provider),
            connect_timeout_seconds=_number(
                "CONNECT_TIMEOUT_SECONDS", cls.connect_timeout_seconds, minimum=0.1
            ),
            read_timeout_seconds=_number(
                "READ_TIMEOUT_SECONDS", cls.read_timeout_seconds, minimum=0.1
            ),
            max_attempts=_number("MAX_ATTEMPTS", cls.max_attempts, minimum=1, cast=int),
            retry_backoff_seconds=_number(
                "RETRY_BACKOFF_SECONDS", cls.retry_backoff_seconds, minimum=0.0
            ),
            default_meeting_location=_text(
                "DEFAULT_MEETING_LOCATION", cls.default_meeting_location
            ),
            default_meeting_title=_text("DEFAULT_MEETING_TITLE", cls.default_meeting_title),
            default_meeting_platform=_text(
                "DEFAULT_MEETING_PLATFORM", cls.default_meeting_platform
            ),
            default_rm_id=_text("RM_ID", cls.default_rm_id),
            log_level=_text("LOG_LEVEL", cls.log_level).upper(),
            mask_error_details=_flag("MASK_ERROR_DETAILS", cls.mask_error_details),
        )
        if not settings.backend_base_url.startswith(("http://", "https://")):
            raise ConfigError(
                f"{PREFIX}BACKEND_BASE_URL must start with http:// or https://, "
                f"got {settings.backend_base_url!r}"
            )
        return settings
