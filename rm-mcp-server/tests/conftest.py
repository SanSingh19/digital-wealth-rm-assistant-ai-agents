from __future__ import annotations

from typing import Any

import pytest

import sqlite3
from dataclasses import replace

from wealth_mcp.config import Settings


@pytest.fixture
def settings() -> Settings:
    """Fast, quiet settings so tests never sleep or hit a real host."""
    return Settings(
        server_name="test-wealth-advisor",
        backend_base_url="http://backend.test",
        connect_timeout_seconds=0.1,
        read_timeout_seconds=0.1,
        max_attempts=2,
        retry_backoff_seconds=0.0,
        default_meeting_location="Zoom Meet",
        log_level="CRITICAL",
        mask_error_details=True,
    )


class FakeBackendClient:
    """Stands in for BackendClient. Records every call it receives."""

    def __init__(self, reply: Any = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self._reply = reply if reply is not None else {"status": "ok"}

    def post(self, path, params=None, json_body=None):
        self.calls.append({"method": "POST", "path": path, "params": params, "json": json_body})
        return self._reply

    def put(self, path, params=None, json_body=None):
        self.calls.append({"method": "PUT", "path": path, "params": params, "json": json_body})
        return self._reply

    def get(self, path, params=None):
        self.calls.append({"method": "GET", "path": path, "params": params, "json": None})
        return self._reply

@pytest.fixture
def db_settings(settings, tmp_path):
    """Use a temporary SQLite database for preference tests."""
    path = tmp_path / "preferences.db"

    with sqlite3.connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE clients (
                id INTEGER PRIMARY KEY,
                client_code TEXT NOT NULL,
                rm_id INTEGER NOT NULL
            );

            INSERT INTO clients (id, client_code, rm_id)
            VALUES (12, '12', 1001);

            CREATE TABLE client_preferences (
                id INTEGER PRIMARY KEY,
                client_id TEXT NOT NULL,
                security_type TEXT NOT NULL,
                bandwidth_min REAL,
                bandwidth_max REAL
            );
            """
        )

    return replace(settings, sqlite_path=str(path))

def preference_rows(settings):
    """What the database actually holds, ordered, for assertions."""
    conn = sqlite3.connect(settings.sqlite_path)
    try:
        return conn.execute(
            "SELECT security_type, bandwidth_min, bandwidth_max "
            "FROM client_preferences ORDER BY security_type"
        ).fetchall()
    finally:
        conn.close()




@pytest.fixture
def fake_client() -> FakeBackendClient:
    return FakeBackendClient()
