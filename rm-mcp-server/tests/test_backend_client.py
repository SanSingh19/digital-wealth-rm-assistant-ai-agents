from __future__ import annotations

import json
from typing import Any

import pytest
import requests

from wealth_mcp.errors import (
    BackendFault,
    BackendRejected,
    BackendTimeout,
    BackendUnavailable,
)
from wealth_mcp.http_client import BackendClient


def make_response(status: int = 200, body: Any = None, text: str | None = None) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response.url = "http://backend.test/whatever"
    if body is not None:
        response._content = json.dumps(body).encode()
        response.headers["Content-Type"] = "application/json"
    elif text is not None:
        response._content = text.encode()
        response.headers["Content-Type"] = "text/plain"
    else:
        response._content = b""
    return response


class StubSession:
    """Queues responses or exceptions and records the calls it received."""

    def __init__(self, *queue: Any) -> None:
        self.queue = list(queue)
        self.calls: list[dict[str, Any]] = []

    def request(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, **kwargs})
        item = self.queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def test_returns_parsed_json(settings):
    session = StubSession(make_response(body={"status": "success", "id": 7}))
    client = BackendClient(settings, session=session)

    assert client.post("/meeting/schedule", params={"rmId": "1"}) == {"status": "success", "id": 7}
    assert session.calls[0]["url"] == "http://backend.test/meeting/schedule"
    assert session.calls[0]["timeout"] == (0.1, 0.1)
    assert session.calls[0]["headers"]["X-Request-Id"]


def test_non_json_body_is_tolerated(settings):
    """The Spring endpoint currently returns a record's toString, not JSON."""
    session = StubSession(make_response(text="ScheduleMeetingResponse[status=success]"))
    client = BackendClient(settings, session=session)

    result = client.post("/meeting/schedule")

    assert result == {"raw": "ScheduleMeetingResponse[status=success]"}


def test_empty_body_returns_empty_dict(settings):
    session = StubSession(make_response(status=204))
    assert BackendClient(settings, session=session).post("/x") == {}


def test_4xx_raises_backend_rejected_with_message(settings):
    session = StubSession(make_response(status=400, body={"message": "Already scheduled"}))
    client = BackendClient(settings, session=session)

    with pytest.raises(BackendRejected) as excinfo:
        client.post("/meeting/schedule")

    assert excinfo.value.status_code == 400
    assert "Already scheduled" in str(excinfo.value)


def test_5xx_raises_backend_fault(settings):
    session = StubSession(make_response(status=503, text="upstream down"))
    with pytest.raises(BackendFault):
        BackendClient(settings, session=session).get("/client/profile")


def test_connection_error_raises_unavailable(settings):
    session = StubSession(requests.ConnectionError("refused"))
    with pytest.raises(BackendUnavailable):
        BackendClient(settings, session=session).post("/meeting/schedule")


def test_timeout_raises_timeout_error(settings):
    session = StubSession(requests.Timeout("too slow"))
    with pytest.raises(BackendTimeout):
        BackendClient(settings, session=session).post("/meeting/schedule")


def test_get_is_retried_then_succeeds(settings):
    session = StubSession(requests.ConnectionError("refused"), make_response(body={"ok": True}))
    client = BackendClient(settings, session=session)

    assert client.get("/client/profile") == {"ok": True}
    assert len(session.calls) == 2


def test_post_is_never_retried(settings):
    """A timed out write may still have committed, so replaying it is unsafe."""
    session = StubSession(requests.Timeout("too slow"))
    client = BackendClient(settings, session=session)

    with pytest.raises(BackendTimeout):
        client.post("/meeting/schedule")

    assert len(session.calls) == 1
