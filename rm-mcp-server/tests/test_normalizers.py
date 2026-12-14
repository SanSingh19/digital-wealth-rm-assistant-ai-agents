from __future__ import annotations

import pytest

from wealth_mcp.errors import ValidationError
from wealth_mcp.normalizers import (
    normalize_identifier,
    normalize_meeting_date,
    normalize_meeting_time,
    normalize_positive_int,
    normalize_text,
)


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("2026-11-29", "2026-11-29"),
        ("29-11-2026", "2026-11-29"),
        ("29/11/2026", "2026-11-29"),
        ("29-11-26", "2026-11-29"),
        ("  2026-11-29  ", "2026-11-29"),
    ],
)
def test_normalize_meeting_date_accepts_known_formats(raw, expected):
    assert normalize_meeting_date(raw) == expected


@pytest.mark.parametrize("raw", ["", None, "   ", "2026/11/29", "next tuesday", "29-13-2026"])
def test_normalize_meeting_date_rejects_the_rest(raw):
    with pytest.raises(ValidationError):
        normalize_meeting_date(raw)


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("18:00", "18:00"),
        ("9:05", "09:05"),
        ("18:00:00", "18:00"),
        ("6pm", "18:00"),
        ("6 pm", "18:00"),
        ("6:30pm", "18:30"),
        ("6:30 PM", "18:30"),
        ("630pm", "18:30"),
        ("1830", "18:30"),
        ("09:15 am", "09:15"),
    ],
)
def test_normalize_meeting_time_accepts_known_formats(raw, expected):
    assert normalize_meeting_time(raw) == expected


@pytest.mark.parametrize("raw", ["", None, "half past six", "25:00", "13pm"])
def test_normalize_meeting_time_rejects_the_rest(raw):
    with pytest.raises(ValidationError):
        normalize_meeting_time(raw)


def test_normalize_identifier_trims_and_rejects_blank():
    assert normalize_identifier("  12 ", "client_id") == "12"
    with pytest.raises(ValidationError):
        normalize_identifier("  ", "client_id")
    with pytest.raises(ValidationError):
        normalize_identifier(None, "client_id")


def test_normalize_positive_int():
    assert normalize_positive_int("1001", "rm_id") == 1001
    with pytest.raises(ValidationError):
        normalize_positive_int(0, "rm_id")
    with pytest.raises(ValidationError):
        normalize_positive_int(None, "rm_id")


def test_normalize_text_uses_default_then_rejects_blank():
    assert normalize_text(None, "meeting_location", max_length=10, default="Zoom Meet") == "Zoom Meet"
    assert normalize_text("  Office ", "meeting_location", max_length=10) == "Office"
    with pytest.raises(ValidationError):
        normalize_text("", "meeting_location", max_length=10)
    with pytest.raises(ValidationError):
        normalize_text("x" * 11, "meeting_location", max_length=10)
