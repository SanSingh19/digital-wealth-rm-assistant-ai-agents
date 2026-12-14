"""Helpers shared by the read tools.

Not a tool module: nothing here is registered, so the model cannot call any of
it. It exists because `owned_client` is the ownership check, and an ownership
check that exists in four copies is an ownership check that will be missing from
one of them. Every read goes through this function, and every query puts the RM
in the WHERE clause rather than filtering afterwards.
"""

from __future__ import annotations

from typing import Any

from ..config import Settings
from ..errors import ValidationError

# A client with several accounts has several portfolios. Every total goes through
# accounts, or a client with two accounts reads as their first one only.
TOTAL_VALUE_SQL = """
    SELECT COALESCE(SUM(p.total_value), 0)
    FROM portfolios p
    JOIN accounts a ON a.id = p.account_id
    WHERE a.client_id = ? AND COALESCE(a.is_active, 1) = 1
"""


def rm_id(settings: Settings) -> str:
    """The RM this server acts for.

    Not a tool argument, on purpose. An MCP argument is chosen by the model, and
    the model must never be able to pick whose book it reads.
    """
    value = settings.default_rm_id.strip()
    if not value:
        raise ValidationError(
            "No RM is configured for this server. Set WEALTH_MCP_RM_ID."
        )
    return value


def owned_client(conn: Any, client_id: str | None, rm: str) -> tuple[int, str, str]:
    """The client row for this code, if and only if this RM manages it.

    Returns (numeric_id, client_code, name). A client on another book and a
    client that does not exist both raise the same ValidationError, so the tool
    cannot be used to discover which codes are real.
    """
    if not client_id:
        raise ValidationError("client_id is required, e.g. AB345678")
    row = conn.execute(
        "SELECT id, client_code, name FROM clients "
        "WHERE client_code = ? AND rm_id = ?",
        (client_id.strip().upper(), rm),
    ).fetchone()
    if row is None:
        raise ValidationError(f"Unknown client: {client_id}")
    return int(row[0]), str(row[1]), str(row[2])


def pct(value: Any) -> str | None:
    """52.3412 -> '52.34%'. None stays None so a gap reads as a gap."""
    if value is None:
        return None
    try:
        return f"{float(value):.2f}%"
    except (TypeError, ValueError):
        return str(value)