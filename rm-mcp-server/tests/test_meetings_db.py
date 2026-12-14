"""The booking path, against a throwaway database and the stub provider.

No network and no Google credentials: WEALTH_MCP_MEETING_PROVIDER=stub makes
build_provider return StubCalendar, mirroring Spring's StubMeetingProvider.

The temp schema is the real one, taken from the JPA entities, including the
text-typed columns. A test that passes against a tidier schema than production
proves less than it appears to.
"""

from __future__ import annotations

import asyncio
import sqlite3
from dataclasses import replace

import pytest

from wealth_mcp.config import Settings
from wealth_mcp.errors import ProviderFailed, ValidationError
from wealth_mcp.server import create_app
from wealth_mcp.tools.meetings import schedule_meeting


@pytest.fixture
def settings(tmp_path):
    path = tmp_path / "meetings.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE clients (
            id INTEGER PRIMARY KEY,
            client_code TEXT NOT NULL,
            rm_id TEXT,
            name TEXT,
            email TEXT
        );
        INSERT INTO clients (id, client_code, rm_id, name, email) VALUES
            (1, 'AB345678', '1001', 'Arjun Mehta', 'ab345678@demo.com'),
            (2, 'CD901234', '1001', 'Priya Sharma', 'cd901234@demo.com'),
            (3, 'EF567890', '1002', 'Rahul Gupta', 'ef567890@demo.com'),
            (4, 'GH000001', '1001', 'No Email Client', NULL);

        CREATE TABLE relationship_manager (
            id INTEGER PRIMARY KEY,
            rm_code TEXT,
            name TEXT,
            calendar_id TEXT,
            email TEXT
        );
        INSERT INTO relationship_manager (id, rm_code, name, calendar_id, email) VALUES
            (1001, 'RM001', 'John Smith', NULL, 'john.smith@demo.com'),
            (1002, 'RM002', 'Sarah Lee', NULL, 'sarah.lee@demo.com');

        CREATE TABLE meetings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            rm_id INTEGER,
            client_id TEXT,
            title TEXT,
            location TEXT,
            platform TEXT,
            date TEXT,
            time TEXT,
            duration_minutes INTEGER,
            status TEXT,
            provider TEXT,
            provider_status TEXT,
            external_meeting_id TEXT,
            join_url TEXT,
            provider_error TEXT,
            notes TEXT,
            cancelled_at TEXT,
            cancelled_by TEXT,
            cancellation_reason TEXT,
            created_at TEXT,
            updated_at TEXT
        );
        """
    )
    conn.commit()
    conn.close()

    return replace(
        Settings(sqlite_path=str(path)),
        default_meeting_location="Zoom Meet",
        default_meeting_title="Client meeting",
        default_meeting_platform="Video Call",
        meeting_provider="stub",
    )


def rows(settings):
    conn = sqlite3.connect(settings.sqlite_path)
    conn.row_factory = sqlite3.Row
    found = conn.execute("SELECT * FROM meetings ORDER BY id").fetchall()
    conn.close()
    return found


def only_row(settings):
    found = rows(settings)
    assert len(found) == 1, f"expected exactly one meeting, found {len(found)}"
    return found[0]


# --------------------------------------------------------------- bookings


def test_in_person_booking_needs_no_calendar(settings):
    result = schedule_meeting(
        None, settings, 1001, "AB345678", "2026-12-10", "10:00", None, None, "in person"
    )

    row = only_row(settings)
    assert row["platform"] == "In person"
    assert row["provider"] == "NONE"
    assert row["provider_status"] == "NOT_REQUIRED"
    assert row["join_url"] is None
    assert result["join_url"] is None
    assert result["meeting_date"] == "2026-12-10"


def test_video_call_creates_the_link_and_stores_it(settings):
    result = schedule_meeting(
        None, settings, 1001, "AB345678", "2026-12-10", "6:30pm", None, None, "zoom"
    )

    row = only_row(settings)
    assert row["platform"] == "Video Call"
    assert row["provider"] == "GOOGLE"
    assert row["provider_status"] == "CONFIRMED"
    assert row["join_url"] == f"https://meet.google.com/stub-{row['id']}"
    assert result["calendar_event_id"] == f"stub-event-{row['id']}"
    assert "Join link: https://meet.google.com/stub-" in result["message"]


def test_stored_values_are_canonical(settings):
    """The row, not the request, is what the next reader sees."""
    schedule_meeting(
        None, settings, 1001, "AB345678", "10-12-2026", "1830", None, None, "office"
    )

    row = only_row(settings)
    assert row["date"] == "2026-12-10"
    assert row["time"] == "18:30"
    assert row["client_id"] == "1", "client_id stores the numeric id, as Spring does"
    assert row["rm_id"] == 1001
    assert row["duration_minutes"] == 30
    assert row["status"] == "SCHEDULED"


def test_a_client_code_and_a_numeric_id_resolve_to_the_same_client(settings):
    schedule_meeting(
        None, settings, 1001, "AB345678", "2026-12-10", "10:00", None, None, "office"
    )
    schedule_meeting(
        None, settings, 1001, "1", "2026-12-11", "10:00", None, None, "office"
    )

    found = rows(settings)
    assert len(found) == 2
    assert {row["client_id"] for row in found} == {"1"}


# ---------------------------------------------------------------- refusals


def test_unknown_client_is_refused_and_nothing_is_written(settings):
    with pytest.raises(ValidationError) as caught:
        schedule_meeting(
            None, settings, 1001, "ZZ000000", "2026-12-10", "10:00", None, None, "office"
        )

    assert "Unknown client" in str(caught.value)
    assert rows(settings) == []


def test_another_rms_client_is_refused(settings):
    """EF567890 belongs to RM 1002. Booking it as 1001 must fail."""
    with pytest.raises(ValidationError) as caught:
        schedule_meeting(
            None, settings, 1001, "EF567890", "2026-12-10", "10:00", None, None, "office"
        )

    assert "not managed by RM" in str(caught.value)
    assert rows(settings) == []


def test_client_already_booked_at_that_time_is_refused(settings):
    schedule_meeting(
        None, settings, 1001, "AB345678", "2026-12-10", "10:00", None, None, "office"
    )

    with pytest.raises(ValidationError) as caught:
        schedule_meeting(
            None, settings, 1001, "AB345678", "2026-12-10", "10:00", None, None, "office"
        )

    assert "already has a meeting" in str(caught.value)
    assert len(rows(settings)) == 1


def test_rm_double_booking_a_different_client_is_refused(settings):
    """The same RM cannot be in two places, even with two different clients."""
    schedule_meeting(
        None, settings, 1001, "AB345678", "2026-12-10", "10:00", None, None, "office"
    )

    with pytest.raises(ValidationError) as caught:
        schedule_meeting(
            None, settings, 1001, "CD901234", "2026-12-10", "10:00", None, None, "office"
        )

    assert "RM 1001 already has a meeting" in str(caught.value)
    assert len(rows(settings)) == 1


def test_a_video_call_without_a_client_email_is_refused(settings):
    with pytest.raises(ValidationError) as caught:
        schedule_meeting(
            None, settings, 1001, "GH000001", "2026-12-10", "10:00", None, None, "zoom"
        )

    assert "Client email is missing" in str(caught.value)
    assert rows(settings) == []


# ----------------------------------------------------------- provider failure


def test_provider_failure_keeps_the_row_and_records_the_reason(settings, monkeypatch):
    class Failing:
        def create_event(self, **kwargs):
            raise ProviderFailed("Google denied access to calendar test.")

    monkeypatch.setattr(
        "wealth_mcp.tools.meetings.build_provider", lambda _settings: Failing()
    )

    with pytest.raises(ProviderFailed):
        schedule_meeting(
            None, settings, 1001, "AB345678", "2026-12-10", "10:00", None, None, "zoom"
        )

    row = only_row(settings)
    assert row["provider_status"] == "FAILED"
    assert "Google denied access" in row["provider_error"]
    assert row["join_url"] is None


# ------------------------------------------------------------ MCP wiring


def test_a_booking_reaches_the_database_through_the_mcp_layer(settings, fake_client):
    """The tool is reachable by name and writes a row, not just the function."""
    app = create_app(settings=settings, client=fake_client)

    asyncio.run(
        app.call_tool(
            "schedule_meeting",
            {
                "rm_id": 1001,
                "client_id": "AB345678",
                "meeting_date": "2026-12-10",
                "meeting_time": "6pm",
                "meeting_platform": "office",
            },
        )
    )

    row = only_row(settings)
    assert row["time"] == "18:00"
    assert row["platform"] == "In person"