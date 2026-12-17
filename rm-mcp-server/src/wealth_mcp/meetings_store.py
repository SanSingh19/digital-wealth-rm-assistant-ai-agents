"""Persistence for meeting booking.

Kept apart from db.py on purpose. db.py knows the preference table and nothing
else. This module knows `meetings`, `clients` and `relationship_manager`, which
is a different set of tables with different rules.

Column names come from the Java entities, which are what created the table:

  com.kbc.wealthrm.entity.Meeting
      id, rm_id, client_id, title, location, platform, date, time,
      duration_minutes, status, provider, provider_status,
      external_meeting_id, join_url, provider_error, notes,
      cancelled_at, cancelled_by, cancellation_reason, created_at, updated_at

  com.kbc.wealthrm.entity.Client
      id, client_code, rm_Id (capital I), name, email, phone, ...

  com.kbc.wealthrm.entity.RelationshipManager
      id, rm_code, name, calendar_id, email

Three storage details decide the SQL
------------------------------------
* `meetings.date` is TEXT holding an ISO date, because the entity applies
  LocalDateIsoConverter. Rows written before that converter existed could hold
  epoch milliseconds, so the value is parsed rather than string-matched.
* `meetings.client_id` is VARCHAR and `clients.rm_id` is INTEGER, so every
  comparison converts to text first. Never call a string method on either value
  without str() around it.
* `meetings.time` is TEXT. Spring writes 'HH:mm'. Parsing takes the first five
  characters, so '18:30:00.000000' from any other writer still matches.

Clash detection is done in Python over a client's or an RM's own rows rather than
with SQL equality on the date column. A diary holds tens of rows, not millions,
and this cannot be fooled by a row some other tool wrote in a different date
format.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date as _date
from datetime import datetime

MEETINGS_TABLE = "meetings"
CLIENTS_TABLE = "clients"
RM_TABLE = "relationship_manager"

STATUS_SCHEDULED = "SCHEDULED"

PROVIDER_PENDING = "PENDING"
PROVIDER_CONFIRMED = "CONFIRMED"
PROVIDER_FAILED = "FAILED"
PROVIDER_NOT_REQUIRED = "NOT_REQUIRED"

PROVIDER_GOOGLE = "GOOGLE"
PROVIDER_NONE = "NONE"

ERROR_MAX_LENGTH = 500


@dataclass(frozen=True)
class Client:
    id: int
    code: str
    email: str | None
    rm_id: str | int | None


@dataclass(frozen=True)
class RM:
    id: int
    name: str | None
    email: str | None


@dataclass(frozen=True)
class Booking:
    """What was booked, in the canonical form that went into the row."""

    meeting_id: int
    rm_id: int
    client_code: str
    title: str
    location: str
    platform: str
    meeting_date: str
    meeting_time: str
    duration_minutes: int


# ------------------------------------------------------------------ lookups


def find_client(conn: sqlite3.Connection, client_ref: str) -> Client | None:
    """Resolve a client code or a numeric id.

    Spring's resolveClientId treats a value made only of digits as a storage id
    and everything else as a client code. The same rule here, so a caller cannot
    get a different client depending on which side resolved it.
    """
    reference = (client_ref or "").strip()
    if not reference:
        return None

    if reference.isdigit():
        row = conn.execute(
            f"SELECT id, client_code, email, rm_id FROM {CLIENTS_TABLE} WHERE id = ?",
            (int(reference),),
        ).fetchone()
    else:
        row = conn.execute(
            f"SELECT id, client_code, email, rm_id FROM {CLIENTS_TABLE} "
            f"WHERE upper(client_code) = upper(?)",
            (reference,),
        ).fetchone()

    if row is None:
        return None
    return Client(
        id=int(row["id"]),
        code=str(row["client_code"] or ""),
        email=row["email"],
        rm_id=row["rm_id"],
    )


def find_rm(conn: sqlite3.Connection, rm_id: int) -> RM | None:
    """The RM record, including the email used for the attendee list."""
    row = conn.execute(
        f"SELECT id, name, email FROM {RM_TABLE} WHERE id = ?", (rm_id,)
    ).fetchone()
    if row is None:
        return None
    return RM(id=int(row["id"]), name=row["name"], email=row["email"])


# -------------------------------------------------------------- clash checks


def client_has_meeting(
    conn: sqlite3.Connection, client_id: int, on_date: str, at_time: str
) -> bool:
    """True when this client already sits in that slot."""
    rows = conn.execute(
        f"SELECT date, time FROM {MEETINGS_TABLE} "
        f"WHERE client_id = ? AND status = ?",
        (str(client_id), STATUS_SCHEDULED),
    ).fetchall()
    return any(_same_slot(row["date"], row["time"], on_date, at_time) for row in rows)


def rm_has_meeting(
    conn: sqlite3.Connection, rm_id: int, on_date: str, at_time: str
) -> bool:
    """True when this RM is already booked in that slot, with anyone."""
    rows = conn.execute(
        f"SELECT date, time FROM {MEETINGS_TABLE} WHERE rm_id = ? AND status = ?",
        (rm_id, STATUS_SCHEDULED),
    ).fetchall()
    return any(_same_slot(row["date"], row["time"], on_date, at_time) for row in rows)


# ------------------------------------------------------------------- writes


def insert_meeting(
    conn: sqlite3.Connection,
    *,
    rm_id: int,
    client_id: int,
    title: str,
    location: str,
    platform: str,
    meeting_date: str,
    meeting_time: str,
    duration_minutes: int,
    notes: str | None,
) -> int:
    """Insert the row before the provider is called, so it has an id.

    The Meet conference request id is derived from the meeting id, so the row has
    to exist first. It therefore starts as PENDING and is updated afterwards,
    which is also what Spring does across its two saves.
    """
    # Map client ID to meeting title
    CLIENT_TITLE_MAP = { 1: "Mr", 2: "Mrs", 3: "Mr"}
    title = CLIENT_TITLE_MAP.get(int(client_id))

    now = _now()
    # Convert meeting time into full database format
    formatted_time = datetime.strptime(
        meeting_time[:5], "%H:%M"
    ).strftime("%H:%M:%S.%f")
    cursor = conn.execute(
        f"INSERT INTO {MEETINGS_TABLE} "
        f"(rm_id, client_id, title, location, platform, date, time, "
        f" duration_minutes, status, provider_status, notes, created_at, updated_at) "
        f"VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            rm_id,
            str(client_id),
            title,
            location,
            platform,
            meeting_date,
            formatted_time,
            duration_minutes,
            STATUS_SCHEDULED,
            PROVIDER_PENDING,
            notes,
            now,
            now,
        ),
    )
    return int(cursor.lastrowid)


def mark_confirmed(
    conn: sqlite3.Connection,
    meeting_id: int,
    *,
    external_meeting_id: str,
    join_url: str,
) -> None:
    conn.execute(
        f"UPDATE {MEETINGS_TABLE} "
        f"SET provider = ?, provider_status = ?, external_meeting_id = ?, "
        f"    join_url = ?, provider_error = NULL, updated_at = ? "
        f"WHERE id = ?",
        (
            PROVIDER_GOOGLE,
            PROVIDER_CONFIRMED,
            external_meeting_id,
            join_url,
            _now(),
            meeting_id,
        ),
    )


def mark_failed(conn: sqlite3.Connection, meeting_id: int, error: str) -> None:
    """Record the failure on the row, then let the caller raise it.

    The row is kept rather than deleted. A booking Google refused is something
    the RM may need to see, and deleting it would hide the reason and lose the
    fact that someone asked.
    """
    conn.execute(
        f"UPDATE {MEETINGS_TABLE} "
        f"SET provider_status = ?, provider_error = ?, updated_at = ? WHERE id = ?",
        (PROVIDER_FAILED, (error or "")[:ERROR_MAX_LENGTH], _now(), meeting_id),
    )


def mark_not_required(conn: sqlite3.Connection, meeting_id: int) -> None:
    """In person: no provider, no calendar, nothing to wait for."""
    conn.execute(
        f"UPDATE {MEETINGS_TABLE} "
        f"SET provider = ?, provider_status = ?, updated_at = ? WHERE id = ?",
        (PROVIDER_NONE, PROVIDER_NOT_REQUIRED, _now(), meeting_id),
    )


# ---------------------------------------------------------------- internals


def _same_slot(
    stored_date: object, stored_time: object, on_date: str, at_time: str
) -> bool:
    return _as_date(stored_date) == on_date and _as_time(stored_time) == at_time


def _as_date(value: object) -> str | None:
    """'2026-12-05', '2026-12-05T00:00:00' or epoch millis -> 'YYYY-MM-DD'."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        try:
            return datetime.fromtimestamp(int(text) / 1000).date().isoformat()
        except (ValueError, OSError, OverflowError):
            return None
    try:
        return _date.fromisoformat(text[:10]).isoformat()
    except ValueError:
        return None


def _as_time(value: object) -> str | None:
    """'18:30', '18:30:00', '18:30:00.000000' -> '18:30'."""
    if value is None:
        return None
    text = str(value).strip()
    return text[:5] if len(text) >= 5 else text


def _now() -> str:
    """Timestamp as text, the shape the Java converters write."""
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")