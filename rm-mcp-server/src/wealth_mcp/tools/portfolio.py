"""Portfolio read tools: what the client holds, and what moved recently.

There is no asset class on `holdings`; the class lives on `securities`. Grouping
without that join returns one row per stock instead of one per asset class,
which is the mistake this file exists to prevent. `transactions` hangs off
`accounts`, not off the client, so both queries pass through accounts to reach
`clients`.
"""

from __future__ import annotations

from typing import Any

from .. import db
from ..config import Settings
from ..errors import tool_guard
from ..http_client import BackendClient
from ._shared import TOTAL_VALUE_SQL, owned_client, pct, rm_id

DEFAULT_TRANSACTION_LIMIT = 10
DEFAULT_HOLDING_LIMIT = 5


def get_holdings(
    client: BackendClient,
    settings: Settings,
    client_id: str | None,
) -> dict[str, Any]:
    """Asset allocation by security type, the bandwidth for each, and top positions."""
    rm = rm_id(settings)

    with db.connect(settings) as conn:
        numeric_id, code, _ = owned_client(conn, client_id, rm)

        allocation_rows = conn.execute(
            """
            SELECT s.security_type, SUM(h.weight_pct), SUM(h.current_value)
            FROM holdings h
            JOIN portfolios p ON p.id = h.portfolio_id
            JOIN accounts a   ON a.id = p.account_id
            JOIN securities s ON s.id = h.security_id
            WHERE a.client_id = ? AND COALESCE(a.is_active, 1) = 1
            GROUP BY s.security_type
            ORDER BY SUM(h.weight_pct) DESC
            """,
            (numeric_id,),
        ).fetchall()

        position_rows = conn.execute(
            """
            SELECT s.ticker, s.name, h.weight_pct, h.current_value
            FROM holdings h
            JOIN portfolios p ON p.id = h.portfolio_id
            JOIN accounts a   ON a.id = p.account_id
            JOIN securities s ON s.id = h.security_id
            WHERE a.client_id = ? AND COALESCE(a.is_active, 1) = 1
            ORDER BY h.weight_pct DESC
            LIMIT ?
            """,
            (numeric_id, DEFAULT_HOLDING_LIMIT),
        ).fetchall()

        # client_preferences.client_id is the numeric id as TEXT, despite the
        # name. Passing the code here would silently match nothing.
        band_rows = conn.execute(
            "SELECT security_type, bandwidth_min, bandwidth_max "
            "FROM client_preferences WHERE client_id = ?",
            (str(numeric_id),),
        ).fetchall()

        total = conn.execute(TOTAL_VALUE_SQL, (numeric_id,)).fetchone()

    bands = {str(row[0]).upper(): (row[1], row[2]) for row in band_rows}

    allocation = []
    for row in allocation_rows:
        asset_class = str(row[0]) if row[0] else "Unclassified"
        weight = row[1]
        low, high = bands.get(asset_class.upper(), (None, None))
        in_range = None
        if weight is not None and low is not None and high is not None:
            in_range = float(low) <= float(weight) <= float(high)
        allocation.append({
            "asset_class": asset_class,
            "weight": pct(weight),
            "bandwidth": (f"{float(low):g}-{float(high):g}%"
                          if low is not None and high is not None else None),
            "in_range": in_range,
        })

    return {
        "status": "ok",
        "client_code": code,
        "total_value": round(float(total[0]), 2) if total and total[0] else 0.0,
        "allocation": allocation,
        "positions": [
            {"ticker": row[0], "name": row[1], "weight": pct(row[2]),
             "value": round(float(row[3]), 2) if row[3] is not None else None}
            for row in position_rows
        ],
    }


def get_recent_transactions(
    client: BackendClient,
    settings: Settings,
    client_id: str | None,
) -> dict[str, Any]:
    """The most recent trades across every account the client holds.

    No column in `transactions` is monotonic, so the date sorts and `id` breaks
    ties inside a day. A client with no trades returns an empty list, because
    "no recent activity" is an answer and not a missing client.
    """
    rm = rm_id(settings)

    with db.connect(settings) as conn:
        numeric_id, code, _ = owned_client(conn, client_id, rm)
        rows = conn.execute(
            """
            SELECT t.transaction_type, t.ticker, t.product_name, t.amount,
                   t.currency, t.transaction_date
            FROM transactions t
            JOIN accounts a ON a.id = t.account_id
            WHERE a.client_id = ?
            ORDER BY t.transaction_date DESC, t.id DESC
            LIMIT ?
            """,
            (numeric_id, DEFAULT_TRANSACTION_LIMIT),
        ).fetchall()

    return {
        "status": "ok",
        "client_code": code,
        "transactions": [
            {
                "transactionType": row[0],
                "ticker": row[1],
                "productName": row[2],
                "amount": round(float(row[3]), 2) if row[3] is not None else None,
                "currency": row[4],
                "transactionDate": str(row[5]) if row[5] else None,
            }
            for row in rows
        ],
    }


def register(mcp: Any, client: BackendClient, settings: Settings) -> None:
    @mcp.tool(
        name="get_holdings",
        description=(
            "Asset allocation by class with the agreed bandwidth for each, and the "
            "largest positions, read from the bank's own records. Use for questions "
            "about what a client holds or how the portfolio is split. client_id is "
            "the client code, e.g. AB345678."
        ),
        tags={"clients", "read"},
    )
    @tool_guard
    def get_holdings_tool(client_id: str) -> dict[str, Any]:
        return get_holdings(client, settings, client_id)

    @mcp.tool(
        name="get_recent_transactions",
        description=(
            "The client's most recent trades, newest first: type, ticker, product, "
            "amount, currency and date. Use for questions about recent activity, or "
            "what was bought or sold. client_id is the client code, e.g. AB345678."
        ),
        tags={"clients", "read"},
    )
    @tool_guard
    def get_recent_transactions_tool(client_id: str) -> dict[str, Any]:
        return get_recent_transactions(client, settings, client_id)