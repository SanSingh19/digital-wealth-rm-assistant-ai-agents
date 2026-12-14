"""The preference write, against a throwaway database. No Spring, no network."""

from __future__ import annotations

import sqlite3

import pytest

from wealth_mcp.config import Settings
from wealth_mcp.errors import ValidationError
from wealth_mcp.tools.preferences import update_preferences


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "test.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE clients (
            id INTEGER PRIMARY KEY,
            client_code TEXT,
            rm_id INTEGER,
            name TEXT
        );
        INSERT INTO clients (id, client_code, rm_id, name)
        VALUES (1, 'AB345678', 1001, 'Arjun Mehta');

        CREATE TABLE client_preferences (
            id INTEGER PRIMARY KEY,
            client_id TEXT,
            security_type TEXT,
            bandwidth_min REAL,
            bandwidth_max REAL
        );
        INSERT INTO client_preferences
            (client_id, security_type, bandwidth_min, bandwidth_max)
        VALUES ('1', 'FIXED_INCOME', 15.0, 30.0);
        """
    )
    conn.commit()
    conn.close()
    return str(path)


def rows(path):
    conn = sqlite3.connect(path)
    found = conn.execute(
        "SELECT security_type, bandwidth_min, bandwidth_max "
        "FROM client_preferences ORDER BY security_type"
    ).fetchall()
    conn.close()
    return found


def test_writes_one_row_and_leaves_the_others(db_path):
    settings = Settings(sqlite_path=db_path)
    update_preferences(None, settings, "AB345678", [
        {"security_type": "EQUITY", "bandwidth_min": 55, "bandwidth_max": 65},
    ])
    assert rows(db_path) == [
        ("EQUITY", 55.0, 65.0),
        ("FIXED_INCOME", 15.0, 30.0),
    ]


def test_second_call_updates_instead_of_duplicating(db_path):
    settings = Settings(sqlite_path=db_path)
    for low, high in ((55, 65), (50, 60)):
        update_preferences(None, settings, "AB345678", [
            {"security_type": "EQUITY", "bandwidth_min": low, "bandwidth_max": high},
        ])
    assert rows(db_path)[0] == ("EQUITY", 50.0, 60.0)


def test_stored_client_id_stays_text(db_path):
    """The column is VARCHAR in the shared models. Writing an int would still
    match in SQLite, but Spring's own queries read it as text."""
    settings = Settings(sqlite_path=db_path)
    update_preferences(None, settings, "AB345678", [
        {"security_type": "LIQUIDITY", "bandwidth_min": 2, "bandwidth_max": 8},
    ])
    conn = sqlite3.connect(db_path)
    types = {row[0] for row in conn.execute(
        "SELECT typeof(client_id) FROM client_preferences"
    )}
    conn.close()
    assert types == {"text"}


def test_unknown_client_is_refused(db_path):
    settings = Settings(sqlite_path=db_path)
    with pytest.raises(ValidationError):
        update_preferences(None, settings, "ZZ000000", [
            {"security_type": "EQUITY", "bandwidth_min": 55, "bandwidth_max": 65},
        ])


def test_minimums_over_100_are_refused(db_path):
    """95 plus the stored 15 for fixed income is 110. The request alone is valid,
    so this only fails if the merge is working."""
    settings = Settings(sqlite_path=db_path)
    with pytest.raises(ValidationError):
        update_preferences(None, settings, "AB345678", [
            {"security_type": "EQUITY", "bandwidth_min": 95, "bandwidth_max": 99},
        ])


def test_missing_path_fails_loudly(tmp_path):
    settings = Settings(sqlite_path=str(tmp_path / "does-not-exist.db"))
    with pytest.raises(Exception) as caught:
        update_preferences(None, settings, "AB345678", [
            {"security_type": "EQUITY", "bandwidth_min": 55, "bandwidth_max": 65},
        ])
    assert "does not exist" in str(caught.value)
