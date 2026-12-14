"""The tool layer: one door, MCP.

Every tool the agent can reach lives in the MCP server, so this module holds no
Spring client, no id resolver and no endpoint paths. What it still owns: the
catalogue, argument checks, the RM's book check, result trimming, and the two
writes, which validate and return "proposed" and never write.

rm_id is never a tool argument. It is the parameter of tools.call, set by the
server, so the model cannot choose whose book is read.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Protocol

from .config import Settings
from .mcp_write import McpUnavailable, call_tool

log = logging.getLogger("tools")

# Two letters, six digits: AB345678. An identifier with two spellings is an
# identifier with two access paths, and one will miss a check.
CLIENT_CODE = re.compile(r"^[A-Z]{2}\d{6}$")

SECURITY_TYPES = {"EQUITY", "FIXED_INCOME", "REAL_ESTATE", "ALTERNATIVES", "LIQUIDITY"}


class ToolError(Exception):
    """A bad argument. Returned to the model as text, never a crash."""


@dataclass
class ToolCall:
    name: str
    arguments: dict[str, Any]


def clean_client_code(value: Any) -> str:
    if not isinstance(value, str):
        raise ToolError("client_code must be a string like AB345678")
    code = value.strip().upper()
    if not CLIENT_CODE.match(code):
        raise ToolError("client_code must look like AB345678 (2 letters, 6 digits)")
    return code


def _number(value: Any, name: str, lo: float, hi: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ToolError(f"{name} must be a number") from exc
    if not lo <= number <= hi:
        raise ToolError(f"{name} must be between {lo} and {hi}")
    return number


class ToolLayer(Protocol):
    def catalogue(self) -> list[dict[str, Any]]: ...
    def is_write(self, name: str) -> bool: ...
    async def call(self, call: ToolCall, *, rm_id: str) -> dict[str, Any]: ...


class McpToolLayer:
    """Eight tools, strict arguments, trimmed results, and nothing else.

    A name not in this dictionary is refused before any I/O, which is what stops
    an injected instruction from reaching something that exists in MCP but was
    not offered to the model.
    """

    def __init__(self, settings: Settings,
                 allowed_clients: list[str] | None = None) -> None:
        self._settings = settings
        self._handlers = {
            "get_client_profile": self._profile,
            "get_holdings": self._holdings,
            "get_recent_transactions": self._transactions,
            "get_preferences": self._preferences,
            "get_risk_indicators": self._risk,
            "list_my_clients": self._book,
            "schedule_meeting": self._schedule,
            "update_preferences": self._update,
        }
        self._writes = {"schedule_meeting", "update_preferences"}
        self._allowed: frozenset[str] | None = (
            frozenset(c.upper() for c in allowed_clients)
            if allowed_clients is not None else None)

    def catalogue(self) -> list[dict[str, Any]]:
        return [
            {"name": "get_client_profile",
             "description": "Name, risk profile and total portfolio value for one client.",
             "arguments": {"client_code": "string, e.g. AB345678"}},
            {"name": "get_holdings",
             "description": "Asset allocation by class with the agreed bandwidth for "
                            "each, and the largest positions.",
             "arguments": {"client_code": "string"}},
            {"name": "get_recent_transactions",
             "description": "The client's most recent trades, newest first.",
             "arguments": {"client_code": "string"}},
            {"name": "get_preferences",
             "description": "Agreed asset class bandwidths for the client.",
             "arguments": {"client_code": "string"}},
            {"name": "get_risk_indicators",
             "description": "Concentration, Sharpe ratio, value at risk and max drawdown.",
             "arguments": {"client_code": "string"}},
            {"name": "list_my_clients",
             "description": "The clients on this relationship manager's book. "
                            "Takes no arguments.",
             "arguments": {}},
            {"name": "schedule_meeting",
             "description": "Proposes a meeting. Never writes: a confirmation is required.",
             "arguments": {"client_code": "string", "starts_at": "ISO timestamp",
                           "title": "string", "platform": "Video Call or In person"}},
            {"name": "update_preferences",
             "description": "Proposes a bandwidth change. Never writes: a confirmation "
                            "is required.",
             "arguments": {"client_code": "string", "security_type": "string",
                           "min": "0-100", "max": "0-100"}},
        ]

    def is_write(self, name: str) -> bool:
        return name in self._writes

    async def call(self, call: ToolCall, *, rm_id: str) -> dict[str, Any]:
        handler = self._handlers.get(call.name)
        if handler is None:
            raise ToolError(f"no such tool: {call.name}")

        # Entitlement, before the handler and before any network call. A client
        # outside the book answers as not_found, exactly like a client that does
        # not exist, so a code cannot be probed. Shape comes first so a typo is
        # reported as a typo: a malformed code cannot be a real client.
        requested = call.arguments.get("client_code")
        if isinstance(requested, str) and self._allowed is not None:
            candidate = clean_client_code(requested)
            if candidate not in self._allowed:
                log.info("tool=%s denied: client outside the book", call.name)
                return {"status": "not_found"}

        return await handler(call.arguments, rm_id)

    async def _mcp(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """not_found passes through: it is an answer. An unreachable server
        becomes "unavailable", so a stopped MCP process reads as missing data
        rather than a stack trace in the panel."""
        try:
            return await call_tool(name, arguments)
        except McpUnavailable as unavailable:
            log.warning("mcp name=%s reason=%s", name, unavailable)
            return {"status": "unavailable"}

    async def _profile(self, args, rm_id):
        code = clean_client_code(args.get("client_code"))
        result = await self._mcp("get_client_profile", {"client_id": code})
        if result.get("status") != "ok":
            return result
        return {
            "status": "ok",
            "client_code": result.get("client_code") or code,
            "name": result.get("name"),
            "risk_profile": result.get("risk_profile"),
            "total_value": result.get("total_value"),
        }

    async def _holdings(self, args, rm_id):
        code = clean_client_code(args.get("client_code"))
        result = await self._mcp("get_holdings", {"client_id": code})
        if result.get("status") != "ok":
            return result
        return {
            "status": "ok",
            "client_code": result.get("client_code") or code,
            "total_value": result.get("total_value"),
            "allocation": (result.get("allocation") or [])[: self._settings.max_holdings],
        }

    async def _transactions(self, args, rm_id):
        code = clean_client_code(args.get("client_code"))
        result = await self._mcp("get_recent_transactions", {"client_id": code})
        if result.get("status") != "ok":
            return result
        return {
            "status": "ok",
            "client_code": result.get("client_code") or code,
            "transactions": (result.get("transactions") or [])[:10],
        }

    async def _preferences(self, args, rm_id):
        code = clean_client_code(args.get("client_code"))
        result = await self._mcp("get_preferences", {"client_id": code})
        if result.get("status") != "ok":
            return result
        return {
            "status": "ok",
            "client_code": result.get("client_code") or code,
            "preferences": [
                {
                    "security_type": str(row.get("security_type", "")).upper(),
                    "min": row.get("min"),
                    "max": row.get("max"),
                }
                for row in result.get("preferences") or []
            ],
        }

    async def _risk(self, args, rm_id):
        code = clean_client_code(args.get("client_code"))
        result = await self._mcp("get_risk_indicators", {"client_id": code})
        if result.get("status") != "ok":
            return result
        return {
            "status": "ok",
            "client_code": result.get("client_code") or code,
            "risk": result.get("risk") or {},
        }

    async def _book(self, args, rm_id):
        """The RM's book, computed by MCP from the RM it is configured for.

        The allowlist is applied again here. Two independent checks, and the
        cheap one runs last: if MCP is ever configured more broadly than this
        agent expects, a client outside the book still does not appear.
        """
        if self._allowed is None:
            return {"status": "ok", "clients": []}

        result = await self._mcp("list_my_clients", {})
        if result.get("status") != "ok":
            return result

        clients: list[dict[str, Any]] = []
        for row in result.get("clients") or []:
            code = str(row.get("client_code") or "").strip().upper()
            if not code or code not in self._allowed:
                continue
            name = row.get("name")
            clients.append({"client_code": code,
                            "name": str(name).strip() if name else None})

        return {"status": "ok",
                "clients": sorted(clients, key=lambda c: c["client_code"])}

    async def _schedule(self, args, rm_id):
        """Validation only. The write happens at confirmation, in /agent/execute."""
        code = clean_client_code(args.get("client_code"))
        starts_at = str(args.get("starts_at", "")).strip()
        if not re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", starts_at):
            raise ToolError(
                "starts_at must be an ISO timestamp like 2026-12-04T10:30:00+05:30")

        platform = str(args.get("platform") or "Video Call").strip()
        if platform.lower().replace("-", " ") in {"in person", "onsite", "office"}:
            platform = "In person"
        else:
            platform = "Video Call"

        payload = {
            "client_code": code,
            "starts_at": starts_at,
            "title": str(args.get("title") or "Client meeting")[:120],
            "platform": platform,
            "duration_minutes": int(_number(args.get("duration_minutes", 30),
                                            "duration_minutes", 15, 240)),
        }
        return {"status": "proposed", "action": "schedule_meeting", "payload": payload}

    async def _update(self, args, rm_id):
        code = clean_client_code(args.get("client_code"))
        security_type = str(args.get("security_type", "")).upper()
        if security_type not in SECURITY_TYPES:
            raise ToolError(f"security_type must be one of {sorted(SECURITY_TYPES)}")

        payload = {
            "client_code": code,
            "security_type": security_type,
            "min": _number(args.get("min"), "min", 0, 100),
            "max": _number(args.get("max"), "max", 0, 100),
        }
        if payload["min"] > payload["max"]:
            raise ToolError("min must not exceed max")
        return {"status": "proposed", "action": "update_preferences", "payload": payload}
