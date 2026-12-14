"""Meeting tools.

The booking is made here now: the row goes into `meetings` and the calendar
event is created by google_calendar.py. Spring is not called.

Order matters, and is not arbitrary
-----------------------------------
1. Validate and normalise everything before a connection is opened, so bad input
   never takes a write lock.
2. One short transaction: resolve the client and the RM, check ownership, check
   the two clashes, insert the row as PENDING. The Meet conference request id is
   derived from the meeting id, so the row must exist first.
3. Release the lock, then call Google. Holding a write lock across an HTTP call
   to a third party would block Spring and the UI for up to the timeout.
4. One short transaction to record the outcome: the join link on success, FAILED
   with the reason otherwise. The row is kept either way.

Between steps 3 and 4 another writer could touch the row. Accepted: the update
carries the meeting id and no check-and-set, which is the same guarantee Spring's
two saves give. Revisit only if cancellation is added.

Deliberate differences from the Java
------------------------------------
* `meeting_title` defaults to the configured title rather than to an empty
  string. Spring's DEFAULT_TITLE is commented out, so a titleless booking stores
  "", which reads badly in the UI and in this tool's own message.
* No `rmEmail` parameter. The address comes from the relationship_manager row and
  never from the caller, which is the conclusion Spring reached too, but via a
  parameter it then had to validate.

Output contract
---------------
`ScheduleMeetingResult` is flat and stable. It reports what the system decided,
not what the caller typed: canonical date and time, the normalised platform, the
meeting id, and the join link when one was created. `message` is a factual
sentence the agent can relay unchanged.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, TypedDict

from .. import db, meetings_store
from ..config import Settings
from ..errors import ProviderFailed, ValidationError, tool_guard
from ..google_calendar import build_provider
from ..http_client import BackendClient
from ..normalizers import (
    normalize_identifier,
    normalize_meeting_date,
    normalize_meeting_platform,
    normalize_meeting_time,
    normalize_positive_int,
    normalize_text,
)

from ._shared import owned_client, rm_id

TITLE_MAX_LENGTH = 120
AGENDA_MAX_LENGTH = 2000
DEFAULT_DURATION_MINUTES = 30


class ScheduleMeetingResult(TypedDict):
    """What `schedule_meeting` returns, and what the agent reads.

    Keep the key set stable: a test asserts it, and the tool description depends
    on it. A new fact belongs here only with a matching line in the description
    telling the agent to report it.
    """

    status: str
    meeting_id: int | None
    calendar_event_id: str | None
    join_url: str | None
    rm_id: int
    client_id: str
    meeting_title: str
    meeting_date: str
    meeting_time: str
    meeting_location: str
    meeting_platform: str
    meeting_agenda: str | None
    message: str


def schedule_meeting(
    client: BackendClient,          # unused: the booking is local now. Kept for callers.
    settings: Settings,
    rm_id: int | None,
    client_id: str | None,
    meeting_date: str | None,
    meeting_time: str | None,
    meeting_location: str | None = None,
    meeting_title: str | None = None,
    meeting_platform: str | None = None,
    meeting_agenda: str | None = None,
) -> ScheduleMeetingResult:
    """Validate, book, then create the calendar event."""
    clean_rm_id = normalize_positive_int(rm_id, "rm_id")
    clean_client_ref = normalize_identifier(client_id, "client_id")
    clean_date = normalize_meeting_date(meeting_date)
    clean_time = normalize_meeting_time(meeting_time)
    clean_location = normalize_text(
        meeting_location,
        "meeting_location",
        max_length=120,
        default=settings.default_meeting_location,
    )
    clean_title = normalize_text(
        meeting_title,
        "meeting_title",
        max_length=TITLE_MAX_LENGTH,
        default=settings.default_meeting_title,
    )
    clean_platform = normalize_meeting_platform(
        meeting_platform, settings.default_meeting_platform
    )
    clean_agenda = _clean_agenda(meeting_agenda)

    # ---- one short transaction: resolve, check, insert
    with db.connect(settings) as conn:
        found_client = meetings_store.find_client(conn, clean_client_ref)
        if found_client is None:
            raise ValidationError(f"Unknown client: {clean_client_ref}")

        rm = meetings_store.find_rm(conn, clean_rm_id)
        if rm is None:
            raise ValidationError(f"Unknown relationship manager: {clean_rm_id}")

        # rm_id is INTEGER in the deployed file and TEXT in the fixture, so
        # compare as text on both sides rather than calling .strip() on the raw
        # value.
        raw_owner = found_client.rm_id
        owning_rm = "" if raw_owner is None else str(raw_owner).strip()
        if owning_rm and owning_rm != str(clean_rm_id):

            raise ValidationError(
                f"Client {found_client.code} is not managed by RM {clean_rm_id}"
            )

        if meetings_store.client_has_meeting(
            conn, found_client.id, clean_date, clean_time
        ):
            raise ValidationError(
                f"Client {found_client.code} already has a meeting on "
                f"{_human_date(clean_date)} at {clean_time}"
            )

        if meetings_store.rm_has_meeting(conn, clean_rm_id, clean_date, clean_time):
            raise ValidationError(
                f"RM {clean_rm_id} already has a meeting on "
                f"{_human_date(clean_date)} at {clean_time}"
            )

        # Attendees are resolved before the row exists. A missing address must not
        # leave a PENDING booking behind: the insert commits inside this
        # transaction, so raising afterwards would strand a row that looks like a
        # booking still in progress and that nothing will ever finish.
        attendees: list[str] = []
        if clean_platform == "Video Call":
            attendees = _attendees(rm=rm, client_email=found_client.email)

        meeting_id = meetings_store.insert_meeting(
            conn,
            rm_id=clean_rm_id,
            client_id=found_client.id,
            title=clean_title,
            location=clean_location,
            platform=clean_platform,
            meeting_date=clean_date,
            meeting_time=clean_time,
            duration_minutes=DEFAULT_DURATION_MINUTES,
            notes=clean_agenda,
        )

    booking = meetings_store.Booking(
        meeting_id=meeting_id,
        rm_id=clean_rm_id,
        client_code=found_client.code,
        title=clean_title,
        location=clean_location,
        platform=clean_platform,
        meeting_date=clean_date,
        meeting_time=clean_time,
        duration_minutes=DEFAULT_DURATION_MINUTES,
    )

    # ---- in person: no provider, no calendar, nothing to wait for
    if clean_platform != "Video Call":
        with db.connect(settings) as conn:
            meetings_store.mark_not_required(conn, meeting_id)
        return _result(booking, agenda=clean_agenda, join_url=None, event_id=None)

    # ---- video call: the network call happens outside any transaction.
    # `attendees` was resolved inside the transaction, before the insert.
    start = datetime.fromisoformat(f"{clean_date}T{clean_time}:00")

    try:
        outcome = build_provider(settings).create_event(
            meeting_id=meeting_id,
            title=clean_title,
            start=start,
            duration_minutes=DEFAULT_DURATION_MINUTES,
            attendees=attendees,
        )
    except ProviderFailed as exc:
        # The row stays, marked FAILED with the reason. Raising before the update
        # would leave a PENDING row that looks like a booking still in progress.
        with db.connect(settings) as conn:
            meetings_store.mark_failed(conn, meeting_id, str(exc))
        raise

    with db.connect(settings) as conn:
        meetings_store.mark_confirmed(
            conn,
            meeting_id,
            external_meeting_id=outcome.external_meeting_id,
            join_url=outcome.join_url,
        )

    return _result(
        booking,
        agenda=clean_agenda,
        join_url=outcome.join_url,
        event_id=outcome.external_meeting_id,
    )


# ----------------------------------------------------------------- internals


def _attendees(*, rm: meetings_store.RM, client_email: str | None) -> list[str]:
    """The RM owns the calendar; the client is invited by email.

    Both addresses come from our own records. An address from the request would
    be an unchecked calendar invite, which is exactly what Spring's rmEmail
    parameter existed to prevent.
    """
    rm_email = (rm.email or "").strip()
    guest = (client_email or "").strip()

    if not rm_email:
        raise ValidationError(
            "RM email is missing. Set relationship_manager.email before booking a "
            "video call, or book it in person."
        )
    if not guest:
        raise ValidationError(
            "Client email is missing. Set clients.email before booking a video "
            "call, or book it in person."
        )
    return [rm_email, guest]


def _clean_agenda(value: str | None) -> str | None:
    """Optional free text. Missing or blank means 'no agenda', not an error."""
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    if len(text) > AGENDA_MAX_LENGTH:
        raise ValidationError(
            f"meeting_agenda must be {AGENDA_MAX_LENGTH} characters or fewer"
        )
    return text


def _human_date(iso_date: str) -> str:
    """'2026-12-05' -> '5 December 2026'. Falls back to the raw string.

    strftime('%-d') is not portable to Windows, hence day() and %B %Y.
    """
    try:
        parsed = date.fromisoformat(iso_date)
    except (TypeError, ValueError):
        return str(iso_date)
    return f"{parsed.day} {parsed.strftime('%B %Y')}"


def _result(
    booking: meetings_store.Booking,
    *,
    agenda: str | None,
    join_url: str | None,
    event_id: str | None,
) -> ScheduleMeetingResult:
    return {
        "status": "scheduled",
        "meeting_id": booking.meeting_id,
        "calendar_event_id": event_id,
        "join_url": join_url,
        "rm_id": booking.rm_id,
        "client_id": booking.client_code,
        "meeting_title": booking.title,
        "meeting_date": booking.meeting_date,
        "meeting_time": booking.meeting_time,
        "meeting_location": booking.location,
        "meeting_platform": booking.platform,
        "meeting_agenda": agenda,
        "message": _build_message(
            title=booking.title,
            iso_date=booking.meeting_date,
            time=booking.meeting_time,
            platform=booking.platform,
            location=booking.location,
            join_url=join_url,
        ),
    }


def _build_message(
    *,
    title: str,
    iso_date: str,
    time: str,
    platform: str,
    location: str,
    join_url: str | None,
) -> str:
    """One factual sentence. Never an instruction to the assistant."""
    mode = "as a video call" if platform == "Video Call" else "in person"
    sentence = (
        f"Meeting '{title}' is confirmed for {_human_date(iso_date)} "
        f"at {time} IST {mode}"
    )
    if location:
        sentence += f", at {location}"
    sentence += "."

    if join_url:
        sentence += f" Join link: {join_url}"
    elif platform == "Video Call":
        sentence += " No join link was created yet."

    return sentence


def get_upcoming_meetings(
    client: BackendClient,
    settings: Settings,
    client_id: str | None,
) -> dict[str, Any]:

    rm = rm_id(settings)

    with db.connect(settings) as conn:

        numeric_id, code, name = owned_client(
            conn,
            client_id,
            rm
        )

        rows = conn.execute(
            """
            SELECT
                id,
                title,
                date,
                time,
                location,
                platform
            FROM meetings
            WHERE client_id = ?
              AND datetime(date || ' ' || time) >= datetime('now', 'localtime')
            ORDER BY date ASC, time ASC
            """,
            (numeric_id,)
        ).fetchall()

    return {
        "status": "ok",
        "client_code": code,
        "name": name,
        "upcoming_meetings": [
            {
                "meeting_id": row[0],
                "title": row[1],
                "date": row[2],
                "time": row[3],
                "location": row[4],
                "platform": row[5]
            }
            for row in rows
        ]
    }

def register(mcp: Any, client: BackendClient, settings: Settings) -> None:
    @mcp.tool(
        name="schedule_meeting",
        description=(
            "Book a client meeting for a relationship manager, and create the "
            "calendar event with a video join link. Use this whenever the user "
            "asks to schedule, book or set up a meeting with a client.\n\n"
            "meeting_date takes an ISO date (2026-12-05). meeting_time takes "
            "HH:mm or 6pm / 6:30pm / 6:00 PM. meeting_platform takes 'In person' "
            "or 'Video Call', and also reads zoom, teams, online, virtual as "
            "Video Call, and office, onsite, face to face as In person. "
            "meeting_title defaults to 'Client meeting', meeting_location to a "
            "configured default, meeting_agenda is free text about what will be "
            "discussed. If the user gives a relative date such as 'next Friday', "
            "resolve it and state the resolved date before calling.\n\n"
            "This writes a real meeting and may email the attendees, so call it "
            "once per meeting.\n\n"
            "After calling, tell the user: the confirmed date and time, the "
            "title, whether it is in person or a video call, the location, and "
            "the join link if one was returned. Present the date readably (5 "
            "December 2026, not 2026-12-05). If the call fails, give the error "
            "message as it was returned and say what needs to change. Do not "
            "retry with a different date, time or client on your own."
        ),
        tags={"meetings"},
    )
    @tool_guard
    def schedule_meeting_tool(
        rm_id: int,
        client_id: str,
        meeting_date: str,
        meeting_time: str,
        meeting_location: str | None = None,
        meeting_title: str | None = None,
        meeting_platform: str | None = None,
        meeting_agenda: str | None = None,
    ) -> ScheduleMeetingResult:
        return schedule_meeting(
            client,
            settings,
            rm_id,
            client_id,
            meeting_date,
            meeting_time,
            meeting_location,
            meeting_title,
            meeting_platform,
            meeting_agenda,
        )
    
    @mcp.tool(
        name="get_upcoming_meetings",
        description=(
            "Retrieve upcoming meetings for a specific client. "
            "Use this when the relationship manager asks about "
            "the client's next meeting, upcoming appointments, "
            "meeting dates, times, locations, or platforms. "
            "client_id is the business client code, "
            "for example CD901234."
        ),
        tags={"meetings", "read"},
    )
    @tool_guard
    def get_upcoming_meetings_tool(
        client_id: str,
    ) -> dict[str, Any]:
        return get_upcoming_meetings(
            client,
            settings,
            client_id,
        )