"""Google Calendar, in one file: the access token and the event that carries it.

Ported from Spring's GoogleTokenService and GoogleCalendarProvider so the two
sides behave identically: same endpoints, same request body, same sentences when
something is refused. An RM should not be able to tell which side created an
event from the message alone.

Decisions inherited from the Java, kept rather than improved
------------------------------------------------------------
* The calendar is the single id in configuration, not each RM's own calendar.
  Spring's per-RM resolveCalendarId exists but its call site is commented out
  (`// String target = resolveCalendar(...)`), so honouring it here would invent
  behaviour the system does not have today.
* A response without a hangoutLink is a failure, not a success with a missing
  link. The event id is logged so the orphan can be cleaned up by hand.
* The zone is fixed to Asia/Kolkata, as in the Java. Making it configurable would
  let one side store 10:00 and the other create 04:30 for the same booking.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Sequence
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests

from .config import Settings
from .errors import ProviderFailed

logger = logging.getLogger(__name__)

BASE = "https://www.googleapis.com/calendar/v3"
TOKEN_URL = "https://oauth2.googleapis.com/token"

ZONE = ZoneInfo("Asia/Kolkata")

# Refresh this long before the token actually expires, so a request never
# travels with a token that expires while it is in flight.
EXPIRY_SKEW_SECONDS = 120


@dataclass(frozen=True)
class ProviderResult:
    external_meeting_id: str
    join_url: str
    status: str


class GoogleCalendar:
    """A small client: thread safe on the token, stateless everywhere else."""

    def __init__(self, settings: Settings, session: requests.Session | None = None) -> None:
        self._settings = settings
        self._session = session or requests.Session()
        self._token: str | None = None
        self._expires_at: float = 0.0
        self._lock = threading.Lock()

    # ----------------------------------------------------------------- token

    def access_token(self) -> str:
        """A valid token, refreshed only when it is close to expiring."""
        with self._lock:
            if self._token and time.monotonic() < self._expires_at - EXPIRY_SKEW_SECONDS:
                return self._token
            return self._refresh()

    def _refresh(self) -> str:
        settings = self._settings
        if not settings.google_refresh_token:
            raise ProviderFailed(
                "Google refresh token is missing. Set WEALTH_MCP_GOOGLE_REFRESH_TOKEN "
                "and restart the MCP server."
            )

        try:
            response = self._session.post(
                TOKEN_URL,
                data={
                    "client_id": settings.google_client_id,
                    "client_secret": settings.google_client_secret,
                    "refresh_token": settings.google_refresh_token,
                    "grant_type": "refresh_token",
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                timeout=settings.google_timeout,
            )
        except requests.RequestException as exc:
            raise ProviderFailed(
                "Could not reach the Google token endpoint. Check outbound network "
                "access from this machine."
            ) from exc

        if response.status_code == 400:
            # invalid_grant, most often. The sentence has to name the fix, because
            # this is the failure that appears after a week of a working demo.
            raise ProviderFailed(
                "Google refused the refresh token (invalid_grant). Re-authorise: while "
                "the consent screen is in Testing, refresh tokens expire after 7 days."
            )
        if response.status_code >= 400:
            raise ProviderFailed(
                f"Google token endpoint rejected the request: {response.status_code}"
            )

        try:
            body = response.json()
        except ValueError as exc:
            raise ProviderFailed("Google returned an unreadable token response.") from exc

        token = body.get("access_token")
        if not token:
            raise ProviderFailed("Google returned no access token.")

        expires_in = body.get("expires_in")
        seconds = float(expires_in) if isinstance(expires_in, (int, float)) else 3599.0
        self._token = str(token)
        self._expires_at = time.monotonic() + seconds
        logger.info("google_token_refreshed expiresInSeconds=%s", int(seconds))
        return self._token

    # ----------------------------------------------------------------- event

    def create_event(
        self,
        *,
        meeting_id: int,
        title: str,
        start: datetime,
        duration_minutes: int,
        attendees: Sequence[str],
    ) -> ProviderResult:
        """Create the event and its Meet link. Raises ProviderFailed on any refusal."""
        calendar_id = (self._settings.google_calendar_id or "").strip()
        if not calendar_id:
            raise ProviderFailed(
                "The common Google calendar is not configured. Set "
                "WEALTH_MCP_GOOGLE_CALENDAR_ID to the same value Spring uses."
            )

        token = self.access_token()
        payload = _request_body(meeting_id, title, start, duration_minutes, attendees)

        url = (
            f"{BASE}/calendars/{quote(calendar_id, safe='')}/events"
            f"?conferenceDataVersion=1"
            f"&sendUpdates={'all' if self._settings.google_send_invites else 'none'}"
        )

        try:
            response = self._session.post(
                url,
                json=payload,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                },
                timeout=self._settings.google_timeout,
            )
        except requests.RequestException as exc:
            raise ProviderFailed(
                f"Could not reach Google for meeting {meeting_id}. The booking can be "
                f"retried."
            ) from exc

        if response.status_code >= 500:
            raise ProviderFailed(
                f"Google is unavailable; meeting {meeting_id} can be retried"
            )
        if response.status_code >= 400:
            logger.warning(
                "google_meeting_rejected meetingId=%s status=%s calendarId=%s",
                meeting_id,
                response.status_code,
                calendar_id,
            )
            raise ProviderFailed(_describe(response, calendar_id))

        try:
            body: dict[str, Any] = response.json()
        except ValueError as exc:
            raise ProviderFailed(
                f"Google returned an unreadable response for meeting {meeting_id}"
            ) from exc

        event_id = body.get("id")
        join_url = body.get("hangoutLink")

        if not event_id:
            raise ProviderFailed(f"Google created no event for meeting {meeting_id}")
        if not join_url:
            # The event exists but carries no conference. Name the id so the orphan
            # can be found, then fail the row honestly rather than reporting a
            # video call with no way to join it.
            logger.warning(
                "google_meeting_no_meet_link meetingId=%s eventId=%s",
                meeting_id,
                event_id,
            )
            raise ProviderFailed(
                f"Google created event {event_id} without a Meet link for meeting "
                f"{meeting_id}"
            )

        logger.info(
            "google_meeting_created meetingId=%s eventId=%s calendarId=%s invitees=%s",
            meeting_id,
            event_id,
            calendar_id,
            len(attendees),
        )
        return ProviderResult(str(event_id), str(join_url), "CONFIRMED")


class StubCalendar:
    """Stands in for Google when WEALTH_MCP_MEETING_PROVIDER=stub.

    Mirrors Spring's StubMeetingProvider so a demo can run with no network and no
    credentials. The link keeps the word stub in the code, so nobody mistakes it
    for a real Meet room.
    """

    def create_event(
        self,
        *,
        meeting_id: int,
        title: str,
        start: datetime,
        duration_minutes: int,
        attendees: Sequence[str],
    ) -> ProviderResult:
        logger.info("stub_meeting_created meetingId=%s", meeting_id)
        return ProviderResult(
            external_meeting_id=f"stub-event-{meeting_id}",
            join_url=f"https://meet.google.com/stub-{meeting_id}",
            status="CONFIRMED",
        )


def build_provider(settings: Settings) -> GoogleCalendar | StubCalendar:
    """The provider the environment asked for. Default is the real one."""
    if (settings.meeting_provider or "google").strip().lower() == "stub":
        logger.warning("meeting_provider=stub: no real calendar events will be created")
        return StubCalendar()
    return GoogleCalendar(settings)


# ---------------------------------------------------------------- internals


def _request_body(
    meeting_id: int,
    title: str,
    start: datetime,
    duration_minutes: int,
    attendees: Sequence[str],
) -> dict[str, Any]:
    end = start + timedelta(minutes=duration_minutes)

    event: dict[str, Any] = {
        "summary": title or "",
        "start": {"dateTime": _rfc3339(start)},
        "end": {"dateTime": _rfc3339(end)},
        "conferenceData": {
            "createRequest": {
                # Derived from the meeting id so a retry of the same row reuses the
                # id rather than creating a second conference.
                "requestId": f"kbc-meeting-{meeting_id}",
                "conferenceSolutionKey": {"type": "hangoutsMeet"},
            }
        },
    }
    if attendees:
        event["attendees"] = [{"email": address} for address in attendees]
    return event


def _rfc3339(value: datetime) -> str:
    """RFC 3339 with seconds and a numeric offset.

    Google answers a bare 400 that names no field when the seconds are absent,
    which is why this does not rely on isoformat() defaults.
    """
    aware = value.replace(tzinfo=ZONE) if value.tzinfo is None else value
    return aware.isoformat(timespec="seconds")


def _describe(response: requests.Response, calendar_id: str) -> str:
    """The same sentences Spring returns, so both sides read alike."""
    status = response.status_code
    if status == 400:
        return (
            "Google could not parse the request. Check that every dateTime is RFC "
            "3339 with seconds."
        )
    if status == 401:
        return "Google rejected the access token. The refresh token may be revoked."
    if status == 403:
        return (
            f"Google denied access to calendar {calendar_id}. Confirm it is shared "
            f"with the service mailbox as 'Make changes to events', and that the "
            f"calendar.events scope is granted."
        )
    if status == 404:
        return f"Calendar not found: {calendar_id}."
    if status == 429:
        return "Google quota exceeded. Retry later."
    return f"Google rejected the request: {status}"