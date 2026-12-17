"""The turn, and the two planners behind the same seam.

`RuleBasedPlanner` runs with no key and no network. It is a deterministic
stand-in, not a model, and it is labelled as one everywhere: its job is to make
the whole chain observable and testable before you spend a token.

`AnthropicPlanner` is the same interface wired to a real model, served here by
Azure AI Foundry on the Anthropic-compatible Messages API. Set MODEL_KEY and the
service picks it automatically.

Order in run_turn is not negotiable:

    1. scope, before the model, so a refusal costs nothing
    2. tools, bounded, each result trimmed
    3. propose, never write
    4. grounding check on the sentence that comes out
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol
from difflib import get_close_matches



import httpx

from .config import Settings
from .gate import Gate
from .guardrails import Decision, assess, unsupported_figures
from .tools import ToolCall, ToolError

log = logging.getLogger("agent")


class ModelUnavailable(RuntimeError):
    """The model provider could not be reached, or refused the key."""


@dataclass
class Plan:
    kind: str                       # "tool" or "answer"
    tool: ToolCall | None = None
    answer: str = ""


class Planner(Protocol):
    async def plan(self, *, message: str, decision: Decision,
                   observations: list[dict[str, Any]],
                   catalogue: list[dict[str, Any]],
                   history: list[dict[str, str]] = ()) -> Plan: ...


# ------------------------------------------------------------ rule planner


SECURITY_WORDS = {
    "EQUITY": "EQUITY", "EQUITIES": "EQUITY", "STOCK": "EQUITY", "STOCKS": "EQUITY",
    "FIXED_INCOME": "FIXED_INCOME", "FIXED INCOME": "FIXED_INCOME",
    "BOND": "FIXED_INCOME", "BONDS": "FIXED_INCOME",
    "REAL_ESTATE": "REAL_ESTATE", "REAL ESTATE": "REAL_ESTATE",
    "ALTERNATIVES": "ALTERNATIVES", "LIQUIDITY": "LIQUIDITY", "CASH": "LIQUIDITY",
}


class RuleBasedPlanner:
    """Deterministic. Reads the scope decision and asks for what answers it."""

    async def plan(self, *, message, decision, observations, catalogue,
                   history=()) -> Plan:
        have = [o["tool"] for o in observations]

        codes = decision.client_codes

        if decision.kind == "schedule_meeting" and "schedule_meeting" not in have:
            starts_at = _find_timestamp(message)
            if starts_at is None:
                return Plan("answer", answer=(
                    "What day and time should I book it for? A weekday name or a "
                    "date like 2026-12-08 at 15:00 works."))
            return Plan("tool", ToolCall("schedule_meeting", {
                "client_code": codes[0],
                "starts_at": starts_at,
                "title": _find_title(message),
                "platform": "In person" if "in person" in message.lower()
                or "office" in message.lower() else "Video Call",
            }))

        if decision.kind == "update_preferences":
            if "get_preferences" not in have:
                return Plan("tool", ToolCall("get_preferences", {"client_code": codes[0]}))
            if "update_preferences" not in have:
                current = {p["security_type"]: p
                           for p in _last(observations, "get_preferences").get("preferences", [])}
                security_type = _parse_security_type(message, current)
                if security_type is None:
                    return Plan("answer", answer=(
                        "Which asset class should I change? The agreed ones are "
                        + (", ".join(sorted(current)) or "none on file") + "."))
                lo, hi = _parse_range(message) or _widen(current[security_type])
                return Plan("tool", ToolCall("update_preferences", {
                    "client_code": codes[0], "security_type": security_type,
                    "min": lo, "max": hi,
                }))

        if decision.wants_book and "list_my_clients" not in have:
            return Plan("tool", ToolCall("list_my_clients", {}))

        if codes:
            code = codes[0]
            if "get_client_profile" not in have:
                return Plan("tool", ToolCall("get_client_profile", {"client_code": code}))
            if _asks_holdings(message) and "get_holdings" not in have:
                return Plan("tool", ToolCall("get_holdings", {"client_code": code}))
            if _asks_activity(message) and "get_recent_transactions" not in have:
                return Plan("tool", ToolCall("get_recent_transactions", {"client_code": code}))
            if _asks_risk(message) and "get_risk_indicators" not in have:
                return Plan("tool", ToolCall("get_risk_indicators", {"client_code": code}))

        return Plan("answer")


# ------------------------------------------------------- anthropic planner

# The model is given these alongside each tool name. Without them it invents
# argument names, which produced a client_id / client_code mismatch and a wasted
# round trip on the first real turn.
TOOL_ARGUMENTS = {
    "list_my_clients": {},
    "get_client_profile": {"client_code": "string, e.g. AB345678"},
    "get_holdings": {"client_code": "string, e.g. AB345678"},
    "get_recent_transactions": {"client_code": "string, e.g. AB345678"},
    "get_risk_indicators": {"client_code": "string, e.g. AB345678"},
    "get_preferences": {"client_code": "string, e.g. AB345678"},
    "update_preferences": {
        "client_code": "string, e.g. AB345678",
        "security_type": "one of EQUITY, FIXED_INCOME, REAL_ESTATE, ALTERNATIVES, LIQUIDITY",
        "min": "number between 0 and 100",
        "max": "number between 0 and 100, not less than min",
    },
    "schedule_meeting": {
        "client_code": "string, e.g. AB345678",
        "starts_at": "ISO 8601 with offset, e.g. 2026-12-08T15:00:00+05:30",
        "title": "string, e.g. Portfolio review",
        "platform": "either \"Video Call\" or \"In person\"",
    },
}


SYSTEM = (
    "You are a relationship manager's assistant on a private banking platform. "
    "Answer only from the tool results in the payload. Never invent a figure: if "
    "a number is not in a tool result, do not state it. If the data does not "
    "answer the question, say what is missing. Be brief, at most four sentences. "
    "Never mention that you are an AI or a model."
)


class AnthropicPlanner:
    """The same Planner seam, wired to a model.

    Provider configuration is environment, not code: the public Anthropic API and
    an Azure AI Foundry deployment differ in host, header and model name, and a
    provider change must not be a source edit.
    """

    def __init__(self, settings: Settings) -> None:
        self._key = settings.model_key
        self._model = settings.model_name
        self._max_tokens = settings.model_max_tokens
        self._timeout = settings.model_timeout_seconds

        self._base_url = os.getenv(
            "MODEL_BASE_URL",
            "https://claude2026-resource.services.ai.azure.com/anthropic").rstrip("/")
        self._auth_header = os.getenv("MODEL_AUTH_HEADER", "x-api-key")

    async def _call(self, messages: list[dict[str, str]],system: str | None = None) -> str:

        async with httpx.AsyncClient(timeout=self._timeout) as client:
            response: httpx.Response = await client.post(
                f"{self._base_url}/v1/messages",
                headers={
                    self._auth_header: self._key,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                json={
                    "model": self._model,
                    "max_tokens": self._max_tokens,
                    "system": system if system is not None else SYSTEM,
                    "messages": messages,
                },
            )
            if response.status_code >= 400:
                raise ModelUnavailable(
                    f"model call failed ({response.status_code}): {response.text[:300]}")
            body = response.json()

        text = "".join(
            b.get("text", "")
            for b in body.get("content", [])
            if isinstance(b, dict) and b.get("type") == "text"
        )
        stop_reason = body.get("stop_reason")
        if not text.strip() or stop_reason not in (None, "end_turn"):
            log.warning(
                "Model response notice: stop_reason=%s, usage=%s, content_types=%s",
                stop_reason,
                body.get("usage"),
                [b.get("type") for b in body.get("content", []) if isinstance(b, dict)],
            )
        return text

    async def plan(self, *, message, decision, observations, catalogue,
                   history=()) -> Plan:
        # The model cannot do date arithmetic reliably and has no clock, so the
        # timestamp is resolved here, deterministically, and offered as a fact.
        # The model still chooses the tool and every other argument.
        resolved_starts_at = _find_timestamp(message)

        payload = json.dumps({
            "question": message,
            "now": datetime.now().astimezone().isoformat(timespec="seconds"),
            "resolved_starts_at": resolved_starts_at,
            "tools_available": [
                {"name": c["name"], "arguments": TOOL_ARGUMENTS.get(c["name"], {})}
                for c in catalogue
            ],
            "tool_results": observations,
            "instruction": (
                "The argument is always client_code, never client_id. "
                "If resolved_starts_at is not null, use it exactly as starts_at, "
                "without recalculating it. If it is null and the request needs a "
                "date, ask for the date instead of guessing. "
                "Platform is Video Call unless the RM says in person or office. "
                "If the question is about how a client is doing, call "
                "get_client_profile and then get_holdings before answering. "
                "Reply with the answer as plain text. If you still need data, reply "
                'with exactly {"tool": "<name>", "arguments": {...}} and nothing else.'
            ),
        }, separators=(",", ":"))

        messages: list[dict[str, str]] = []
        for turn in history:
            content = str(turn.get("content") or "").strip()
            if not content:
                continue
            messages.append({
                "role": "user" if str(turn.get("role")).lower() == "rm" else "assistant",
                "content": content,
            })
        # The API expects the conversation to open with a user turn, so a history
        # that begins with an assistant line is trimmed from the front.
        while messages and messages[0]["role"] != "user":
            messages.pop(0)
        messages.append({"role": "user", "content": payload})

        raw = (await self._call(messages)).strip()

        call = _as_tool_call(raw)
        if call is not None:
            return Plan("tool", call)
        return Plan("answer", answer=raw)


def _as_tool_call(raw: str) -> ToolCall | None:
    """Read a tool call out of the model's reply, or None if it is prose.

    A model that wraps its JSON in a code fence, or says "Let me check:" first,
    used to end the turn as if it had answered. Both shapes are accepted here so
    a formatting habit cannot silently drop a tool call.
    """
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[A-Za-z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text).strip()

    if not text.startswith("{"):
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if not match:
            return None
        text = match.group(0)

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return None
    if isinstance(parsed, dict) and "tool" in parsed:
        return ToolCall(str(parsed["tool"]), parsed.get("arguments") or {})
    return None


# -------------------------------------------------------------- the answer


def compose(message: str, observations: list[dict[str, Any]]) -> str:
    """Build a grounded sentence from tool results only.

    Every figure is copied from an observation. No arithmetic across
    observations that the data service has not already done, because that is
    where a confident wrong number comes from.
    """
    by_tool: dict[str, dict[str, Any]] = {}
    for observation in observations:
        by_tool[observation["tool"]] = observation.get("result", {})

    if "schedule_meeting" in by_tool:
        payload = by_tool["schedule_meeting"].get("payload", {})
        return (f"I can book a meeting for {payload.get('client_code')} at "
                f"{payload.get('starts_at')} ({payload.get('platform')}). Nothing is "
                f"booked yet: confirm the card and I will create it.")

    if "update_preferences" in by_tool:
        payload = by_tool["update_preferences"].get("payload", {})
        return (f"I can change {payload.get('client_code')} "
                f"{payload.get('security_type')} to {payload.get('min')}-"
                f"{payload.get('max')}%. Nothing is changed yet: confirm the card.")

    if "get_preferences" in by_tool and "update_preferences" not in by_tool:
        prefs = by_tool["get_preferences"].get("preferences", [])
        if prefs:
            parts = ", ".join(
                f"{p['security_type']} {_num(p.get('min'))}-{_num(p.get('max'))}%"
                for p in prefs)
            return (f"The agreed bandwidths are {parts}. Tell me the new range and "
                    f"I will propose the change.")

    if "list_my_clients" in by_tool:
        clients = by_tool["list_my_clients"].get("clients", [])
        if not clients:
            return "I do not see any clients on your book."
        names = ", ".join(
            f"{c.get('name') or 'unnamed'} ({c['client_code']})" for c in clients)
        return f"Your book has {len(clients)} clients: {names}."

    profile = by_tool.get("get_client_profile")
    if not profile or profile.get("status") == "not_found":
        # Identical wording whether the client is on another book or absent.
        # The answer must not become a way to probe for real codes.
        codes = sorted({str(o.get("arguments", {}).get("client_code", "")).upper()
                        for o in observations} - {""})
        return (f"I do not have a client {', '.join(codes) or 'with that code'} on "
                f"your book. Check the code, or ask me for your book.")

    parts = [
        f"{profile.get('name') or 'The client'} ({profile.get('client_code')}) is "
        f"{profile.get('risk_profile') or 'unrated'} with "
        f"{_money(profile.get('total_value'))} in total."
    ]

    holdings = by_tool.get("get_holdings")
    if holdings and holdings.get("status") == "ok":
        allocation = holdings.get("allocation") or []
        if allocation:
            listed = ", ".join(
                f"{row['asset_class']} {row['weight']}" for row in allocation[:3]
                if row.get("weight"))
            parts.append(f"Allocation: {listed}.")

    transactions = by_tool.get("get_recent_transactions")
    if transactions and transactions.get("status") == "ok":
        rows = transactions.get("transactions") or []
        if rows:
            first = rows[0]
            parts.append(
                f"Most recent trade: {first.get('transactionType') or first.get('kind')} "
                f"{first.get('ticker')} {_money(first.get('amount'))} on "
                f"{first.get('transactionDate') or first.get('tradedOn')}.")

    risk = by_tool.get("get_risk_indicators")
    if risk and risk.get("status") == "ok":
        data = risk.get("risk") or {}
        concentration = data.get("concentrationPct") or data.get("concentration_pct")
        if concentration:
            parts.append(f"Concentration is {concentration}%.")
        sharpe = data.get("sharpeRatio") or data.get("sharpe_ratio")
        if sharpe:
            parts.append(f"Sharpe ratio {sharpe}.")

    return " ".join(parts)


def _money(value: Any) -> str:
    if value is None:
        return "an unrecorded value"
    try:
        return f"{float(value):,.0f}"
    except (TypeError, ValueError):
        return str(value)


def _num(value: Any) -> str:
    return "0" if value is None else str(value)


# ------------------------------------------------------------------ helpers


def _last(observations: list[dict[str, Any]], tool: str) -> dict[str, Any]:
    for observation in reversed(observations):
        if observation["tool"] == tool:
            return observation.get("result", {})
    return {}


WEEKDAYS = {
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
    "friday": 4, "saturday": 5, "sunday": 6,
}

# Spellings people actually type. "tommarow" was refused as an unknown date by
# every earlier version of this file, and the refusal looked like a bug because
# the resolver was the bug.
DAY_WORDS = {"today": 0, "tomorrow": 1, "tmrw": 1, "tmr": 1}

# A fuzzy match alone is not enough here, and the numbers say why: "tommarow"
# scores 0.750 against "tomorrow", while "monday" scores 0.727 against "today".
# No cutoff separates them, so one of those two outcomes is always wrong, and
# the wrong one books today for a message about Monday. The common misspellings
# are therefore listed, and fuzzy matching is kept only as a fallback for words
# that are not already the name of a weekday.
DAY_ALIASES = {
    "tommarow": 1, "tommorow": 1, "tomorow": 1, "tommrow": 1, "tomoro": 1,
    "2moro": 1, "2morrow": 1, "2mrow": 1, "tmw": 1, "tmrrow": 1,
    "todays": 0, "2day": 0,
}

MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11,
    "december": 12, "jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
}


def _local_tz() -> timezone:
    """The RM's own offset.

    Fixed for the POC. It becomes the RM's or the client's profile timezone when
    the identity work lands, because one bank sells across zones and "5pm" means
    nothing without an offset. Until this existed, 5pm was written as 5pm UTC,
    which is half past ten at night in Chennai.
    """
    return timezone(timedelta(hours=5, minutes=30))


def _day_offset(lowered: str) -> int | None:
    """Days ahead, tolerating the spellings people actually type."""
    if "day after tomorrow" in lowered:
        return 2
    for word in re.findall(r"[a-z0-9]+", lowered):
        if word in DAY_WORDS:
            return DAY_WORDS[word]
        if word in DAY_ALIASES:
            return DAY_ALIASES[word]
    for word in re.findall(r"[a-z]+", lowered):
        # A weekday name is handled by the weekday branch. Matching it here is
        # how "monday" would become today.
        if word in WEEKDAYS:
            continue
        close = get_close_matches(word, ("tomorrow", "today"), n=1, cutoff=0.75)
        if close and close[0][0] == word[0]:
            return DAY_WORDS[close[0]]
    return None


def _explicit_date(lowered: str) -> str | None:
    """A date spelled out, in the shapes people actually type.

    ISO, day-month-year, and "7 December 2026". Anything else returns None,
    because a guessed date is worse than a question.
    """
    iso = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", lowered)
    if iso:
        year, month, day = int(iso.group(1)), int(iso.group(2)), int(iso.group(3))
    else:
        numeric = re.search(r"\b(\d{1,2})[-/](\d{1,2})[-/](\d{4})\b", lowered)
        if numeric:
            day = int(numeric.group(1))
            month = int(numeric.group(2))
            year = int(numeric.group(3))
        else:
            named = re.search(
                r"\b(\d{1,2})(?:st|nd|rd|th)?\s+([a-z]+)\s+(\d{4})\b", lowered)
            if not named or named.group(2) not in MONTHS:
                return None
            day = int(named.group(1))
            month = MONTHS[named.group(2)]
            year = int(named.group(3))
    try:
        return datetime(year, month, day).date().isoformat()
    except ValueError:
        return None


def _find_timestamp(message: str, now: datetime | None = None) -> str | None:
    """Explicit date, then a relative day, then a weekday name, then None.

    Returning None is the point: the caller must not invent a date. A hardcoded
    fallback meant "next Tuesday" became 2026-12-04, which is a Friday.

    The offset is the RM's, not Z. The old version read "5pm" out of the message
    and appended Z, so every meeting was booked five and a half hours late and
    the timestamp lied about it.
    """
    tz = _local_tz()
    current = (now or datetime.now(tz)).astimezone(tz)
    raw = current.strftime("%z")
    suffix = f"{raw[:3]}:{raw[3:]}"
    lowered = message.lower()

    hour, minute = _find_time_of_day(lowered)

    day = _explicit_date(lowered)
    if day:
        return f"{day}T{hour:02d}:{minute:02d}:00{suffix}"

    days = _day_offset(lowered)
    if days is not None:
        target = current.date() + timedelta(days=days)
        return f"{target.isoformat()}T{hour:02d}:{minute:02d}:00{suffix}"

    for name, weekday in WEEKDAYS.items():
        if re.search(rf"\b{name}\b", lowered):
            ahead = (weekday - current.date().weekday()) % 7
            # "next Tuesday" said on a Tuesday means a week away, not today.
            if ahead == 0 or "next" in lowered:
                ahead = ahead + 7 if ahead == 0 else ahead
            target = current.date() + timedelta(days=ahead)
            return f"{target.isoformat()}T{hour:02d}:{minute:02d}:00{suffix}"
    return None


def _find_time_of_day(lowered: str) -> tuple[int, int]:
    """24 hour time from "3pm", "15:30", or nothing, which defaults to 10:00."""
    match = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", lowered)
    if match:
        hour = int(match.group(1)) % 12
        minute = int(match.group(2) or 0)
        if match.group(3) == "pm":
            hour += 12
        return hour, minute
    match = re.search(r"\b(\d{1,2}):(\d{2})\b", lowered)
    if match:
        return int(match.group(1)), int(match.group(2))
    return 10, 0


def _find_title(message: str) -> str:
    lowered = message.lower()
    if "review" in lowered:
        return "Portfolio review"
    if "annual" in lowered:
        return "Annual review"
    return "Client meeting"


def _parse_security_type(message: str, available: dict[str, Any]) -> str | None:
    upper = message.upper().replace("-", "_")
    for word, canonical in SECURITY_WORDS.items():
        if word in upper and (not available or canonical in available):
            return canonical
    if len(available) == 1:
        return next(iter(available))
    return None


def _parse_range(message: str) -> tuple[float, float] | None:
    match = re.search(r"(\d{1,3})\s*(?:-|to|until)\s*(\d{1,3})\s*%?", message)
    if not match:
        return None
    lo, hi = float(match.group(1)), float(match.group(2))
    return (lo, hi) if 0 <= lo <= hi <= 100 else None


def _widen(current: dict[str, Any]) -> tuple[float, float]:
    """No range given: widen the ceiling by five points, keep the floor.

    A small, explainable default. The RM sees the exact numbers on the card
    before anything happens, which is why a guess is acceptable here.
    """
    lo = float(current.get("min") or 0)
    hi = min(100.0, float(current.get("max") or 0) + 5)
    return lo, (hi if hi > lo else min(100.0, lo + 5))


def _asks_holdings(message: str) -> bool:
    lowered = message.lower()
    return any(w in lowered for w in ("holding", "position", "portfolio", "allocat",
                                      "exposure", "doing", "how is", "invested"))


def _asks_activity(message: str) -> bool:
    lowered = message.lower()
    return any(w in lowered for w in ("transaction", "trade", "bought", "sold",
                                      "activity", "recent"))


def _asks_risk(message: str) -> bool:
    lowered = message.lower()
    return any(w in lowered for w in ("risk", "concentration", "drawdown", "sharpe",
                                      "value at risk", "var"))


# --------------------------------------------------------------- the turn


@dataclass
class Timings:
    stages: list[tuple[str, float]] = field(default_factory=list)

    def add(self, name: str, ms: float) -> None:
        self.stages.append((name, round(ms, 1)))

    def as_dict(self) -> dict[str, float]:
        return dict(self.stages)


async def run_turn(*, message: str, rm_id: str, allowed_clients: list[str],
                   request_id: str, tools, planner: Planner, gate: Gate,
                   settings: Settings,
                   history: list[dict[str, str]] | None = None, client_id: str = "",) -> dict[str, Any]:
    timings = Timings()
    started = time.perf_counter()

    t0 = time.perf_counter()
    history = history or []

    # Use the client selected on the Angular page.
    selected_client = client_id.strip().upper()

    # Verify the selected client belongs to this RM.
    if selected_client and selected_client not in {
        code.strip().upper() for code in allowed_clients
    }:
        return {
        "kind": "refusal",
        "text": "The selected client is not available in your book.",
        "toolsUsed": [],
        "turnId": request_id,
    }

    # Supply the selected client code to the existing guardrail.
    scoped_message = (
        f"{message}\nClient code: {selected_client}"
        if selected_client else message
    )
    print("DEBUG selected_client:", repr(selected_client))
    print("DEBUG scoped_message:", repr(scoped_message))
    decision = assess(scoped_message, has_history=bool(history))
    timings.add("scope", (time.perf_counter() - t0) * 1000)

    if not decision.allowed and decision.needs_name_lookup:
        # Every keyword refusal returned above, so reaching here means the only
        # problem was that no client was named. People name clients. One cheap
        # query, then decide again with the names on the book.
        t0 = time.perf_counter()
        book = await tools.call(ToolCall("list_my_clients", {}), rm_id=rm_id)
        names = {str(c.get("client_code")): str(c.get("name") or "")
                 for c in book.get("clients") or [] if c.get("client_code")}
        if names:
            decision = assess(message, has_history=bool(history), known_names=names)
        timings.add("book_lookup", (time.perf_counter() - t0) * 1000)

    if not decision.allowed:
        log.info("rid=%s rm=%s outcome=refused reason=%s", request_id, rm_id, decision.reason)
        timings.add("total", (time.perf_counter() - started) * 1000)
        return {
            "kind": "refusal",
            "text": decision.message,
            "reason": decision.reason,
            "toolsUsed": [],
            "turnId": request_id,
            "timings_ms": timings.as_dict(),
        }

    observations: list[dict[str, Any]] = []
    catalogue = tools.catalogue()
    used: list[dict[str, Any]] = []
    plan: Plan | None = None

    for attempt in range(1, settings.max_tool_calls_per_turn + 1):
        t0 = time.perf_counter()
        try:
            plan = await planner.plan(message=scoped_message, decision=decision,
                                      observations=observations, catalogue=catalogue,
                                      history=history)
        except ModelUnavailable as unavailable:
            log.error("model_unavailable rid=%s reason=%s", request_id, unavailable)
            timings.add("total", (time.perf_counter() - started) * 1000)
            return {
                "kind": "refusal",
                "text": "The assistant's model is unavailable right now. Nothing was changed.",
                "reason": "model_unavailable",
                "toolsUsed": [],
                "turnId": request_id,
                "timings_ms": timings.as_dict(),
            }

        timings.add(f"model_plan_{attempt}", (time.perf_counter() - t0) * 1000)

        if plan.kind == "answer":
            break
        if plan.tool is None:
            break

        t0 = time.perf_counter()
        try:
            result = await tools.call(plan.tool, rm_id=rm_id)
        except ToolError as exc:
            result = {"status": "invalid", "detail": str(exc)}
        timings.add(f"tool_{plan.tool.name}", (time.perf_counter() - t0) * 1000)

        observations.append({
            "tool": plan.tool.name,
            "arguments": plan.tool.arguments,
            "result": result,
        })
        # A not_found is not a failure to report. Recording ok=false here would
        # make an unentitled client distinguishable from a nonexistent one in
        # the response body, which is exactly what the design forbids.
        if result.get("status") != "not_found":
            used.append({
                "name": plan.tool.name,
                "args": plan.tool.arguments,
                "ok": result.get("status") in {"ok", "proposed"},
            })
        log.info("rid=%s rm=%s tool=%s status=%s", request_id, rm_id,
                 plan.tool.name, result.get("status"))

        if result.get("status") == "proposed":
            timings.add("total", (time.perf_counter() - started) * 1000)
            return _proposal(result, rm_id=rm_id, request_id=request_id,
                             timings=timings, used=used, gate=gate, settings=settings)

    t0 = time.perf_counter()
    planned = plan.answer if plan is not None and plan.kind == "answer" else ""
    answer = planned or compose(message, observations)
    timings.add("compose", (time.perf_counter() - t0) * 1000)

    invented = unsupported_figures(answer, [o["result"] for o in observations])
    if invented:
        log.info("rid=%s outcome=grounding_stripped figures=%s", request_id, invented[:5])
        answer = ("I have the data but cannot state those figures confidently. Ask me "
                  "again and I will read them straight from the record.")

    timings.add("total", (time.perf_counter() - started) * 1000)
    return {
        "kind": "answer",
        "text": answer,
        "toolsUsed": used,
        "turnId": request_id,
        "timings_ms": timings.as_dict(),
    }


def _proposal(result: dict[str, Any], *, rm_id: str, request_id: str,
              timings: Timings, used: list[dict[str, Any]], gate: Gate,
              settings: Settings) -> dict[str, Any]:
    action = result["action"]
    payload = result["payload"]
    code = payload["client_code"]

    if action == "schedule_meeting":
        summary = (f"Schedule a meeting for {code} on {payload['starts_at']} "
                   f"({payload['title']}, {payload['platform']}).")
        fields = {
            "client": code,
            "starts_at": payload["starts_at"],
            "title": payload["title"],
            "platform": payload["platform"],
        }
    else:
        summary = (f"Change {code} {payload['security_type']} bandwidth to "
                   f"{payload['min']}-{payload['max']}%.")
        fields = {
            "client": code,
            "security_type": payload["security_type"],
            "bandwidth": {"min": payload["min"], "max": payload["max"]},
        }

    token, proposal = gate.propose(action=action, payload=payload,
                                  rm_id=rm_id, client_code=code)
    log.info("rid=%s rm=%s outcome=proposed action=%s nonce=%s",
             request_id, rm_id, action, proposal.nonce)

    return {
        "kind": "confirm_action",
        "text": summary + " Nothing has been changed yet.",
        "action": {
            "kind": "confirm_action",
            "tool": action,
            "summary": summary,
            "fields": fields,
            "warnings": ["This writes to the client record when you confirm."],
            "confirmToken": token,
            "expiresInSeconds": settings.proposal_ttl_seconds,
        },
        "toolsUsed": used,
        "turnId": request_id,
        "timings_ms": timings.as_dict(),
        "answer": summary,
    }