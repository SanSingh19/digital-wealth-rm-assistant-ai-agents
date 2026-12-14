"""The agent service: two endpoints, port 8091.

    uvicorn app.main:app --port 8091

`/agent/chat`    reads, and proposes. Never writes.
`/agent/confirm` kept for compatibility. In the shipped flow Spring Boot
                 verifies the card and writes itself, so this endpoint is not
                 on the path. It is here so you can test the gate standalone.
`/healthz`       for the compose file and for Azure.

The only thing this process holds that matters is the gate secret. It does not
hold the model key unless you set one, it holds no database credentials, and it
has no way to write: its tool layer is validation only.
"""

from __future__ import annotations

import logging
import time
from .mcp_write import McpUnavailable, call_write
from typing import Any
from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse

from .agent import AnthropicPlanner, RuleBasedPlanner, run_turn
from .config import Settings, load_settings
from .gate import Gate
from .tools import McpToolLayer

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s  %(name)s  %(message)s",
)
log = logging.getLogger("service")

app = FastAPI(title="RM copilot agent", version="1.0.0")

_settings: Settings | None = None
_gate: Gate | None = None


def settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = load_settings()
    return _settings


def gate() -> Gate:
    global _gate
    if _gate is None:
        _gate = Gate(settings())
    return _gate


def planner():
    current = settings()
    if current.model_key:
        log.info("planner: anthropic (%s)", current.model_name)
        return AnthropicPlanner(current)
    log.info("planner: rule based (no ANTHROPIC_API_KEY set)")
    return RuleBasedPlanner()


@app.on_event("startup")
async def startup() -> None:
    """Fail here, not on the first request.

    A missing gate secret must stop the process: it would silently refuse every
    confirmation otherwise, which looks like a frontend bug for an hour.
    """
    current = settings()
    gate()                                    # raises ConfigError if unusable
    log.info("ready: backend=%s gate_ttl=%ss model=%s",
             current.backend_base_url, current.proposal_ttl_seconds,
             "anthropic" if current.model_key else "rule-based")


@app.get("/healthz")
def healthz() -> dict[str, Any]:
    current = settings()
    return {
        "status": "ok",
        "planner": "anthropic" if current.model_key else "rule-based",
        "backend": current.backend_base_url,
    }


def _authorised(header: str | None) -> bool:
    """The BFF-to-agent secret.

    Open when no secret is configured, so a laptop run needs no setup. Set
    COPILOT_SHARED_SECRET and Spring Boot's copilot.shared-secret together to
    close it. In a deployment, always closed.
    """
    expected = settings().shared_secret
    if not expected:
        return True
    return header == expected

def _normalise_rm(value: object) -> str:
    """Accept 1001 and '1001'. The POC reads the RM from the body, and a client
    that sends a JSON number must not crash the handler."""
    trimmed = str(value or "").strip()
    return trimmed[3:] if trimmed[:3].upper() == "RM-" else trimmed

MAX_HISTORY_TURNS = 6
MAX_HISTORY_CHARS = 4000


def _history_from(body: dict) -> list[dict[str, str]]:
    """Recent turns from Spring. Optional, so an older caller still works."""
    raw = body.get("history") or []
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw[-MAX_HISTORY_TURNS:]:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "").strip().lower()
        content = str(item.get("content") or "").strip()
        if role not in {"rm", "assistant"} or not content:
            continue
        out.append({"role": role, "content": content[:MAX_HISTORY_CHARS]})
    return out

@app.post("/agent/chat")
async def chat(request: Request, x_copilot_secret: str | None = Header(default=None)):
    if not _authorised(x_copilot_secret):
        return JSONResponse({"detail": "unauthorised"}, status_code=401)

    body = await request.json()
    message = str(body.get("message") or "").strip()
    rm_id = _normalise_rm(body.get("rmId") or "")
    client_id = str(body.get("clientId") or "").strip().upper()
    allowed = body.get("allowedClients") or []
    history = _history_from(body)
    request_id = request.headers.get("x-request-id") or f"turn-{int(time.time() * 1000)}"

    if not message:
        return JSONResponse({"detail": "message is required"}, status_code=422)
    if not rm_id:
        return JSONResponse({"detail": "rmId is required (POC)"}, status_code=422)
    if not isinstance(allowed, list) or not allowed:
        # No book means nothing is readable. Fail closed rather than open.
        return JSONResponse(
            {"kind": "refusal",
             "text": "I could not load your client book, so I cannot answer about "
                     "any client right now.",
             "reason": "no_scope", "toolsUsed": [], "turnId": request_id,
             "timings_ms": {"total": 0.0}},
            status_code=200,
        )
    
    if client_id and client_id not in [str(c).strip().upper() for c in allowed]:
        return JSONResponse(
            {
                "kind": "refusal",
                "text": "The selected client is not in your authorised client list.",
                "toolsUsed": [],
                "turnId": request_id,
            },
            status_code=200,
        )

    current = settings()
    tools = McpToolLayer(current, [str(c) for c in allowed])

    result = await run_turn(
        message=message, rm_id=rm_id, client_id=client_id, allowed_clients=[str(c) for c in allowed],
        request_id=request_id, tools=tools, planner=planner(),
        gate=gate(), settings=current, history=history,
    )


    log.info("rid=%s kind=%s total=%sms", request_id, result.get("kind"),
             result.get("timings_ms", {}).get("total"))
    return JSONResponse(result)


@app.post("/agent/confirm")
async def confirm(request: Request, x_copilot_secret: str | None = Header(default=None)):
    """Not on the shipped path. Spring Boot confirms and writes.

    Useful for testing the gate on its own: it verifies the card and reports
    what it would have executed, without executing anything.
    """
    if not _authorised(x_copilot_secret):
        return JSONResponse({"detail": "unauthorised"}, status_code=401)

    body = await request.json()
    token = str(body.get("confirmToken") or "")
    rm_id = str(body.get("rmId") or "").strip()

    try:
        proposal = gate().verify(token, rm_id=rm_id)
    except Exception as exc:                     # GateRefused
        return JSONResponse({
            "status": "refused",
            "reason": getattr(exc, "reason", "refused"),
            "detail": "Spring Boot performs the write. This endpoint only verifies.",
        })

    return JSONResponse({
        "status": "verified",
        "action": proposal.action,
        "client_code": proposal.client_code,
        "payload": proposal.payload,
        "detail": "Card is valid. Spring Boot performs the write on its own confirm path.",
    })

@app.post("/agent/execute")
async def agent_execute(request: Request,
                        x_copilot_token: str | None = Header(default=None)):
    """Run a confirmed write through MCP.

    Only Spring Boot calls this, and only after it has verified the signed card,
    the entitlement re-check and the unspent nonce. The shared secret proves the
    caller is that service, not the RM, so nothing else on the host can reach
    this endpoint.

    The agent makes no decision here. It translates a verified card into tool
    arguments and passes them on.
    """
    current = load_settings()
    if not current.shared_secret or x_copilot_token != current.shared_secret:
        return JSONResponse({"ok": False, "text": "Not authorised."}, status_code=401)

    body = await request.json()
    action = str(body.get("action", ""))
    rm_id = _normalise_rm(str(body.get("rmId", "")))
    client_code = str(body.get("clientCode", ""))
    payload = body.get("payload") or {}

    if action not in {"schedule_meeting", "update_preferences"}:
        return JSONResponse({"ok": False, "text": "That action is not available."},
                            status_code=400)
    # The resolver needs a base_url. Without one httpx raises on the relative
    # path, the resolver's fallback returns the code, and a code reaches a write
    # endpoint that requires a numeric id. Pass the client the backend address.
    try:
        result = await call_write(action, _mcp_arguments(action, payload, rm_id, client_code))
    except McpUnavailable as unavailable:
        log.warning("mcp_write_failed action=%s reason=%s", action, unavailable)
        return JSONResponse({"ok": False, "text": str(unavailable)})

    return JSONResponse({"ok": True, "text": result.get("message", "Done."),
                         "result": result})

                         
def _mcp_arguments(action: str, payload: dict, rm_id: str, client_code: str) -> dict:
    """Card payload to the tool's own vocabulary.

    client_id is the business code, not the numeric id. Spring Boot owns the
    client table, so it resolves the code there. One conversion, one place, and
    a lookup failure is loud instead of a silent wrong value.
    """
    code = client_code.strip().upper()
    if action == "schedule_meeting":
        starts_at = str(payload.get("starts_at", ""))
        return {
            "rm_id": int(rm_id),
            "client_id": code,
            "meeting_date": starts_at[:10],
            "meeting_time": starts_at[11:16],
            "meeting_title": payload.get("title"),
            "meeting_platform": payload.get("platform"),
            "meeting_location": payload.get("location"),
        }
    return {
        "client_id": code,
        "preferences": [{
            "security_type": str(payload.get("security_type", "")).upper(),
            "bandwidth_min": float(payload.get("min")),
            "bandwidth_max": float(payload.get("max")),
        }],
    }
