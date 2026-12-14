"""Direct SQLite access. One table, no ORM, deliberately nothing else.

This module exists because the preference write was asked to happen inside the
MCP server instead of over HTTP. Keeping it to a single table keeps the coupling
visible: it knows the shape of `client_preferences` and two columns on `clients`,
and it knows nothing about meetings, portfolios or entitlement.

The column names below are read from the shared SQLAlchemy models, not guessed:

    ClientPreference.__tablename__ = "client_preferences"
    client_id / security_type / bandwidth_min / bandwidth_max
    Client.__tablename__ = "clients"        id / client_code

One oddity that matters: `client_preferences.client_id` is declared String but
holds the numeric `clients.id`, as a text value. Comparisons here convert the id
to text for that reason.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from typing import Iterator

from .config import ConfigError, Settings

PREFERENCE_TABLE = "client_preferences"

CLIENT_TABLE = "clients"
CLIENT_ID_COLUMN = "id"
CLIENT_CODE_COLUMN = "client_code"


def database_path(settings: Settings) -> str:
    """Absolute path to the shared database, or a fatal ConfigError.

    sqlite3.connect() creates a missing file without complaint, which would give
    you a working tool writing into an empty database next to the real one. The
    existence check turns that into a startup failure instead of a silent
    "preferences updated" that changed nothing.
    """
    raw = (settings.sqlite_path or "").strip()
    if not raw:
        raise ConfigError(
            "WEALTH_MCP_SQLITE_PATH is not set. Point it at the same test.db "
            "that Spring Boot and agentic-ai use."
        )
    path = os.path.abspath(raw)
    if not os.path.isfile(path):
        raise ConfigError(f"WEALTH_MCP_SQLITE_PATH does not exist: {path}")
    return path


@contextmanager
def connect(settings: Settings) -> Iterator[sqlite3.Connection]:
    """One transaction, and a writer that waits instead of failing.

    isolation_level=None puts the driver in autocommit mode so the explicit
    BEGIN IMMEDIATE is the only transaction in play. IMMEDIATE takes the write
    lock up front: Spring and agentic-ai both hold connections to this file, and
    without it a read-then-write here can lose to a writer that slipped in.

    journal_mode is deliberately NOT touched. It is a persistent property of the
    file, Spring is already using it, and changing it from here would be a
    surprise mutation of a database this server does not own.
    """
    conn = sqlite3.connect(database_path(settings), timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout = 10000")
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except Exception:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
    finally:
        conn.close()


def client_numeric_id(conn: sqlite3.Connection, client_code: str) -> int | None:
    """Resolve AB345678 to the numeric id the preference rows key on."""
    row = conn.execute(
        f"SELECT {CLIENT_ID_COLUMN} FROM {CLIENT_TABLE} "
        f"WHERE upper({CLIENT_CODE_COLUMN}) = upper(?)",
        (client_code,),
    ).fetchone()
    return int(row[CLIENT_ID_COLUMN]) if row else None


def load_preferences(
    conn: sqlite3.Connection, numeric_client_id: int
) -> dict[str, tuple[float, float]]:
    """Existing bands for this client, keyed by upper-case security type."""
    rows = conn.execute(
        f"SELECT security_type, bandwidth_min, bandwidth_max "
        f"FROM {PREFERENCE_TABLE} WHERE client_id = ?",
        (str(numeric_client_id),),
    ).fetchall()
    return {
        str(row["security_type"]).upper(): (
            float(row["bandwidth_min"] or 0),
            float(row["bandwidth_max"] or 0),
        )
        for row in rows
    }


def upsert_preference(
    conn: sqlite3.Connection,
    numeric_client_id: int,
    security_type: str,
    bandwidth_min: float,
    bandwidth_max: float,
) -> int:
    """Update the rows for this asset class, or insert one if there are none.

    There is no unique constraint on (client_id, security_type) in the shared
    models, so this updates every match rather than assuming exactly one. The
    returned row count lets a caller notice pre-existing duplicates.
    """
    cursor = conn.execute(
        f"UPDATE {PREFERENCE_TABLE} "
        f"SET bandwidth_min = ?, bandwidth_max = ? "
        f"WHERE client_id = ? AND security_type = ?",
        (bandwidth_min, bandwidth_max, str(numeric_client_id), security_type),
    )
    if cursor.rowcount == 0:
        conn.execute(
            f"INSERT INTO {PREFERENCE_TABLE} "
            f"(client_id, security_type, bandwidth_min, bandwidth_max) "
            f"VALUES (?, ?, ?, ?)",
            (str(numeric_client_id), security_type, bandwidth_min, bandwidth_max),
        )
        return 1
    return cursor.rowcount
