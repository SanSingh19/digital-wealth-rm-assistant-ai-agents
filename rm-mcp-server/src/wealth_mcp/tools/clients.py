"""Client tools. Read-only, straight from the shared SQLite database.

What changed and why
--------------------
`get_client_profile` used to call `/client/profile` and `/client/portfolio` over
HTTP, and `list_my_clients` used to call `/api/agent/copilot/clients`. Both
tables are in the file this process already opens, so those were a second path
to the same rows: two shapes to keep in step, two places to get entitlement
wrong. The agent now reaches every tool here, and here reads the database.

`client_id` is the business code (AB345678). The numeric primary key is
`clients.id`, and in `client_preferences` and `client_risk_overview` the column
named `client_id` holds that numeric id as TEXT, not the code.
"""

from __future__ import annotations

from typing import Any

from .. import db
from ..config import Settings
from ..errors import tool_guard
from ..http_client import BackendClient
from ._shared import TOTAL_VALUE_SQL, owned_client, rm_id


def list_my_clients(client: BackendClient, settings: Settings) -> dict[str, Any]:
    """The configured RM's book: codes and names, one query.

    The RM is not an argument. It comes from server configuration, so the model
    cannot choose whose book it reads.
    """
    rm = rm_id(settings)
    with db.connect(settings) as conn:
        rows = conn.execute(
            "SELECT client_code, name FROM clients WHERE rm_id = ? "
            "ORDER BY client_code",
            (rm,),
        ).fetchall()

    return {
        "status": "ok",
        "clients": [
            {"client_code": str(row[0]), "name": row[1]} for row in rows
        ],
    }


def get_client_profile(
    client: BackendClient,          # unused: the read is local now, kept for callers
    settings: Settings,
    client_id: str | None,
) -> dict[str, Any]:
    """Name, risk profile and total value for one client code."""
    rm = rm_id(settings)

    with db.connect(settings) as conn:
        numeric_id, code, name = owned_client(conn, client_id, rm)
        risk = conn.execute(
            "SELECT risk_profile FROM clients WHERE id = ?", (numeric_id,)
        ).fetchone()
        total = conn.execute(TOTAL_VALUE_SQL, (numeric_id,)).fetchone()

    return {
        "status": "ok",
        "client_code": code,
        "name": name,
        "risk_profile": risk[0] if risk else None,
        "total_value": round(float(total[0]), 2) if total and total[0] else 0.0,
    }


def register(mcp: Any, client: BackendClient, settings: Settings) -> None:
    @mcp.tool(
        name="get_client_profile",
        description=(
            "Name, risk profile and total portfolio value for one client. Use "
            "when the RM asks how a client is doing, or who a code is. client_id "
            "is the client code, e.g. AB345678."
        ),
        tags={"clients", "read"},
    )
    @tool_guard
    def get_client_profile_tool(client_id: str) -> dict[str, Any]:
        return get_client_profile(client, settings, client_id)

    @mcp.tool(
        name="list_my_clients",
        description=(
            "The clients on this relationship manager's book, with names. Takes "
            "no arguments. Use when the RM asks for their book or their clients."
        ),
        tags={"clients", "read"},
    )
    @tool_guard
    def list_my_clients_tool() -> dict[str, Any]:
        return list_my_clients(client, settings)