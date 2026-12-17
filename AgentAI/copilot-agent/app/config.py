"""Configuration, read once at startup and passed down.

Everything has a default that works on a laptop, so the service starts with no
setup at all. Reality, in a deployment, comes from the environment:

    COPILOT_GATE_SECRET      must match Spring Boot's copilot.gate-secret
    COPILOT_SHARED_SECRET    must match Spring Boot's copilot.shared-secret
    COPILOT_BACKEND_BASE_URL http://localhost:8080
    COPILOT_TOOLS_BASE_URL   where the MCP tool layer listens, if separate
    ANTHROPIC_API_KEY        optional: without it a deterministic planner runs

One rule this module enforces rather than hopes for: a missing or short gate
secret stops the process. A service that boots with a weak signing key is worse
than one that does not boot, because the failure is silent.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

PREFIX = "COPILOT_"


class ConfigError(RuntimeError):
    """Misconfiguration. Raised at startup and fatal by design."""


def _text(name: str, default: str = "") -> str:
    raw = os.getenv(PREFIX + name)
    return raw.strip() if raw and raw.strip() else default


def _number(name: str, default: float, minimum: float = 0.0) -> float:
    raw = os.getenv(PREFIX + name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw.strip())
    except ValueError as exc:
        raise ConfigError(f"{PREFIX}{name} must be a number, got {raw!r}") from exc
    if value < minimum:
        raise ConfigError(f"{PREFIX}{name} must be >= {minimum}, got {value}")
    return value


@dataclass(frozen=True)
class Settings:
    # --- where the two other tiers live ---
    backend_base_url: str = "http://localhost:8080"
    tools_base_url: str = ""          # empty means "same process as the tools"

    # --- secrets, shared with Spring Boot ---
    gate_secret: bytes = b""
    shared_secret: str = ""

    # --- timeouts, nested: inner shorter than outer ---
    backend_timeout_seconds: float = 15.0
    model_timeout_seconds: float = 30.0

    # --- gate ---
    proposal_ttl_seconds: int = 300

    # --- limits ---
    max_tool_calls_per_turn: int = 4
    max_holdings: int = 5

    # --- model ---
    model_key: str = ""
    model_name: str = "claude-sonnet-4-5"
    model_max_tokens: int = 4000

    latency_log: bool = field(default=True, kw_only=True)

    @classmethod
    def from_env(cls) -> "Settings":
        gate = _text("GATE_SECRET")
        if not gate:
            raise ConfigError(
                "COPILOT_GATE_SECRET is not set. It must be the same value as "
                "Spring Boot's copilot.gate-secret, or every Confirm will be "
                "refused as a bad signature."
            )
        if len(gate) < 24:
            raise ConfigError(
                f"COPILOT_GATE_SECRET must be at least 24 characters, got {len(gate)}."
            )

        return cls(
            backend_base_url=_text("BACKEND_BASE_URL", "http://localhost:8080").rstrip("/"),
            tools_base_url=_text("TOOLS_BASE_URL", "").rstrip("/"),
            gate_secret=gate.encode(),
            shared_secret=_text("SHARED_SECRET"),
            backend_timeout_seconds=_number("BACKEND_TIMEOUT", 15.0, 1.0),
            model_timeout_seconds=_number("MODEL_TIMEOUT", 30.0, 1.0),
            max_tool_calls_per_turn=int(_number("MAX_TOOL_CALLS", 4, 1)),
            max_holdings=int(_number("MAX_HOLDINGS", 5, 1)),
            # Read the key from the environment under either name, so you can
            # reuse the variable the pipeline repo already has.
            model_key=(_text("MODEL_KEY") or os.getenv("ANTHROPIC_API_KEY", "").strip()),
            model_name=_text("MODEL", "claude-sonnet-5-5"),
            model_max_tokens=int(_number("MODEL_MAX_TOKENS", 700, 64)),
        )


def load_settings() -> Settings:
    return Settings.from_env()
