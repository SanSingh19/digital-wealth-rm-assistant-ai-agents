# wealth-mcp

MCP server that exposes the Wealth RM assistant backend (Spring Boot, port 9090)
as tools an agent can call. Replaces the single-file prototype: same behaviour,
plus config, typed errors, retries that are safe, and a test suite.

## Tool contracts

`schedule_meeting(rm_id, client_id, meeting_date, meeting_time, meeting_location?, meeting_title?, meeting_platform?)`

- `meeting_date`: `2026-11-29` preferred, `29-11-2026` accepted.
- `meeting_time`: `18:00` preferred, `6pm`, `6:30pm`, `630pm`, `1830` accepted.
- `meeting_title`: free text, up to 120 characters, defaults to `Client meeting`.
- `meeting_platform`: stored as `Video Call` or `In person`. `zoom`, `teams`,
  `online`, `remote` fold to `Video Call`; `office`, `onsite`, `in-person`,
  `face to face` fold to `In person`. Anything else is rejected.
- `meeting_location`: free text venue or link, defaults to `Zoom Meet`.

The four required arguments are unchanged from the prototype, so existing
prompts keep working; title and platform are additive.

### What travels in a URL, and what does not

| Call | Shape |
|---|---|
| `POST /meeting/schedule` | JSON body. Date, time, title, location and platform stay out of URLs and out of access logs. |
| `PUT /client/{clientId}/preferences` | Identifier in the path, preference set in the body. |
| `GET /client/profile?clientId=AB345678` | Query parameter, which is right for a read filter. |

The rule: identifiers may sit in the path, payload never does. A path segment
is logged just like a query string, so an id is not "hidden" by moving it, but
appointment details and free text are kept out of logs entirely.

## Layout

| Path | Responsibility |
|---|---|
| `src/wealth_mcp/config.py` | Reads `WEALTH_MCP_*` env vars once, validates, fails fast. Tools never read env. |
| `src/wealth_mcp/errors.py` | One error vocabulary plus `tool_guard`, which turns failures into a `ToolError` the client sees as a failed call. |
| `src/wealth_mcp/http_client.py` | The only code that knows the backend exists. Timeouts, retry policy, status mapping, request ids. |
| `src/wealth_mcp/normalizers.py` | Pure input validation and canonicalisation. No I/O, so it is cheap to test. |
| `src/wealth_mcp/schemas.py` | Pydantic models for structured arguments. They double as the JSON schema shown to the model. |
| `src/wealth_mcp/server.py` | Wiring only: settings, logging, client, registration, transport. |
| `src/wealth_mcp/tools/<domain>.py` | One file per backend domain. A plain function plus `register()`. |
| `tests/` | Normalisers, HTTP client against a stub session, tools against a fake client. |

## Run

```bash
pip install -e ".[dev]"
cp .env.example .env        # optional, every value has a default
python -m wealth_mcp        # stdio transport, which is what the MCP host expects
```

ython -m venv .venv

\.venv\Scripts\Activate.ps1
python -m pip install -e .
python -m rm-mcp-server

Point it at the backend with `WEALTH_MCP_BACKEND_BASE_URL`. The default is
`http://localhost:9090`, never a hardcoded machine path.

## Add a new tool

Two edits, and no changes anywhere else.

1. Create `src/wealth_mcp/tools/portfolio.py`:

```python
from typing import Any
from ..config import Settings
from ..errors import tool_guard
from ..http_client import BackendClient
from ..normalizers import normalize_positive_int


def get_portfolio(client: BackendClient, settings: Settings, client_id: int) -> dict[str, Any]:
    clean_id = normalize_positive_int(client_id, "client_id")
    return client.get("/portfolio", params={"clientId": clean_id})


def register(mcp: Any, client: BackendClient, settings: Settings) -> None:
    @mcp.tool(name="get_portfolio", description="Fetch a client's portfolio.", tags={"portfolio"})
    @tool_guard
    def get_portfolio_tool(client_id: int) -> dict[str, Any]:
        return get_portfolio(client, settings, client_id)
```

2. Add `portfolio.register` to `REGISTRARS` in `src/wealth_mcp/tools/__init__.py`.

Test the plain function with `FakeBackendClient` from `tests/conftest.py`. The
MCP layer needs no test of its own, because `register()` contains no logic.

## Rules the code follows

- **Nothing prints.** On stdio, stdout carries JSON-RPC frames. A stray `print`
  corrupts the protocol and the client reports a broken server. Logs go to
  stderr via `configure_logging`.
- **Only GET is retried.** A POST that times out may still have committed.
  Replaying it can double-book a meeting. Non-idempotent calls get one attempt.
- **Validation happens before the network call.** A bad date must not reach the
  backend, so the failure is fast and the message names the accepted formats.
- **Backend text is tolerated.** The scheduling endpoint currently returns a Java
  record's `toString`, not JSON. `_payload` wraps that as `{"raw": ...}` so a
  successful call is not reported as a failure. Remove that once the endpoint
  returns a real body.
- **Errors are typed.** `BackendRejected` (4xx, do not retry), `BackendFault`
  (5xx), `BackendTimeout`, `BackendUnavailable`, `ValidationError`. All become a
  `ToolError` with a readable message, and the traceback stays in the log.

## Tests

```bash
python -m pytest
```

Covers date and time normalisation including the ambiguous `6pm`, `630pm`,
`13pm` cases; HTTP status mapping; retry policy per method; and every tool
against a fake client, plus one call through the real MCP layer.

## Not done here

- Auth, gateway policy and deployment: needs Security and DevOps.
- `update_preferences` calls `PUT /client/preferences`, which does not exist on
  the backend yet. The tool is written to the agreed contract and will return a
  clear backend error until it does.
- `get_client_profile` targets `/client/profile` from the wealth-rm-api README.
  Confirm the path against the controller before relying on it.
