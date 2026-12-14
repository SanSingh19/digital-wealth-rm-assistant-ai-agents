"""Input normalisation, pure functions only.

Kept out of the tools so the formats are testable without a server, a session
or a backend. Everything returns the canonical form the backend stores.

Time is parsed with explicit patterns rather than a list of strptime formats.
The reason is a real bug: `datetime.strptime("13pm", "%I%M%p")` succeeds and
gives 13:03, because %I takes the "1", %M takes the "3" and %p takes "pm". An
hour of 13 with an am/pm marker is nonsense, so the range is checked by hand.
"""

from __future__ import annotations

import re
from datetime import datetime

from .errors import ValidationError
from .errors import ToolError


# Order matters: ISO first, because that is what the backend and the DB use.
DATE_FORMATS = ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d-%m-%y", "%d/%m/%y")

CANONICAL_DATE = "%Y-%m-%d"

# Where the meeting happens, as the UI and the seed data name it. Anything the
# agent or the RM types is folded onto one of these two, so the column stays
# queryable.
ALLOWED_PLATFORMS = ("In person", "Video Call")

PLATFORM_ALIASES = {
    "in person": "In person",
    "in-person": "In person",
    "inperson": "In person",
    "in_person": "In person",
    "onsite": "In person",
    "on site": "In person",
    "office": "In person",
    "face to face": "In person",
    "face-to-face": "In person",
    "video call": "Video Call",
    "videocall": "Video Call",
    "video": "Video Call",
    "call": "Video Call",
    "virtual": "Video Call",
    "online": "Video Call",
    "remote": "Video Call",
    "zoom": "Video Call",
    "zoom meet": "Video Call",
    "teams": "Video Call",
    "microsoft teams": "Video Call",
}

# 6pm, 6 pm, 6:30pm, 6:30 PM, 09:15 am
_AMPM = re.compile(r"^(\d{1,2})(?::?(\d{2}))?(AM|PM)$")
# 18:00, 9:05, 18:00:00
_CLOCK = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$")
# 1830
_COMPACT_CLOCK = re.compile(r"^(\d{2})(\d{2})$")


def normalize_meeting_date(value: str | None) -> str:
    """Any accepted date form -> 'YYYY-MM-DD'."""
    raw = (value or "").strip()
    if not raw:
        raise ValidationError("meeting_date is required.")
    for fmt in DATE_FORMATS:
        try:
            parsed = datetime.strptime(raw, fmt)
        except ValueError:
            continue
        return parsed.strftime(CANONICAL_DATE)
    raise ValidationError(
        f"Unsupported meeting_date {value!r}. Send YYYY-MM-DD (preferred) or DD-MM-YYYY."
    )


def normalize_meeting_time(value: str | None) -> str:
    """Any accepted time form -> 'HH:MM' on a 24 hour clock."""
    raw = (value or "").strip()
    if not raw:
        raise ValidationError("meeting_time is required.")

    compact = raw.replace(" ", "").upper()

    match = _AMPM.match(compact)
    if match:
        hour, minute, meridiem = int(match.group(1)), int(match.group(2) or 0), match.group(3)
        if 1 <= hour <= 12 and 0 <= minute <= 59:
            hour = hour % 12 + (12 if meridiem == "PM" else 0)
            return f"{hour:02d}:{minute:02d}"

    match = _CLOCK.match(compact)
    if match:
        hours, minutes, seconds = (
            int(match.group(1)),
            int(match.group(2)),
            int(match.group(3) or 0),
        )
        if 0 <= hours <= 23 and 0 <= minutes <= 59 and 0 <= seconds <= 59:
            return f"{hours:02d}:{minutes:02d}"

    match = _COMPACT_CLOCK.match(compact)
    if match:
        hours, minutes = int(match.group(1)), int(match.group(2))
        if 0 <= hours <= 23 and 0 <= minutes <= 59:
            return f"{hours:02d}:{minutes:02d}"

    raise ValidationError(
        f"Unsupported meeting_time {value!r}. Send 24 hour HH:MM (preferred), "
        f"or 6pm, 6:30pm, 6:00 PM, 1830."
    )


def normalize_meeting_platform(value: str | None, default: str = "Video Call") -> str:
    """Fold 'zoom', 'in-person', 'teams', 'office' onto the two stored values."""
    raw = (value or "").strip()
    if not raw:
        return default
    key = " ".join(raw.lower().replace("_", " ").split())
    if key in PLATFORM_ALIASES:
        return PLATFORM_ALIASES[key]
    allowed = " or ".join(ALLOWED_PLATFORMS)
    raise ValidationError(
        f"Unsupported meeting_platform {value!r}. Use {allowed}. "
        f"zoom, teams and online are read as Video Call; office and onsite as In person."
    )


def normalize_identifier(value: str | int | None, field: str) -> str:
    """Trim and reject blank ids so they never reach a URL as 'None'."""
    raw = "" if value is None else str(value).strip()
    if not raw:
        raise ValidationError(f"{field} is required.")
    if len(raw) > 64:
        raise ValidationError(f"{field} is too long.")
    return raw


def normalize_positive_int(value: int | None, field: str) -> int:
    if value is None:
        raise ValidationError(f"{field} is required.")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{field} must be a whole number.") from exc
    if number <= 0:
        raise ValidationError(f"{field} must be greater than zero.")
    return number


CLIENT_CODE_PATTERN = re.compile(r"^[A-Z]{2}\d{6}$")


def normalize_client_code(value: Any, field: str = "client_id") -> str:
    """Accept a client code (AB345678) or a numeric id, and return it as text.

    The agent sends the code, because that is what the RM typed. Spring Boot
    resolves it to the numeric id. A number is passed through unchanged so
    existing callers do not break.
    """
    if value is None:
        raise ToolError(f"{field} is required")

    text = str(value).strip().upper()
    if not text:
        raise ToolError(f"{field} is required")

    if CLIENT_CODE_PATTERN.match(text):
        return text
    if text.isdigit():
        return text

    raise ToolError(f"{field} must be a client code such as AB345678, got {value!r}")



def normalize_text(
    value: str | None, field: str, *, max_length: int, default: str | None = None
) -> str:
    raw = (value or "").strip() or (default or "").strip()
    if not raw:
        raise ValidationError(f"{field} is required.")
    if len(raw) > max_length:
        raise ValidationError(f"{field} must be at most {max_length} characters.")
    return raw
