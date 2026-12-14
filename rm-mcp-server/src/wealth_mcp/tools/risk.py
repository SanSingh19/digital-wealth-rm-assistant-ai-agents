"""Risk read tool.

The columns in `client_risk_overview` are VARCHAR and hold formatted strings
("12.5", "12.5%"), so they are returned exactly as stored. Parsing them to
floats here would invent precision the source data does not have, and a Sharpe
ratio of 1.2 and "1.2%" are not the same claim.
"""

from __future__ import annotations

from typing import Any

from .. import db
from ..config import Settings
from ..errors import tool_guard
from ..http_client import BackendClient
from ._shared import owned_client, rm_id


def get_risk_indicators(
    client: BackendClient,
    settings: Settings,
    client_id: str | None,
) -> dict[str, Any]:
    """Concentration, Sharpe ratio, value at risk and max drawdown."""
    rm = rm_id(settings)

    with db.connect(settings) as conn:
        numeric_id, code, _ = owned_client(conn, client_id, rm)
        # client_risk_overview.client_id is the numeric id as TEXT. See _shared:
        # the column name is misleading.
        row = conn.execute(
            "SELECT concentration_pct, concentration_asset, sharpe_ratio, "
            "value_at_risk, max_drawdown "
            "FROM client_risk_overview WHERE client_id = ?",
            (str(numeric_id),),
        ).fetchone()

    if row is None:
        # A client with no risk row is a gap in the data, not an error.
        return {"status": "ok", "client_code": code, "risk": {}}

    return {
        "status": "ok",
        "client_code": code,
        "risk": {
            "concentrationPct": row[0],
            "concentrationAsset": row[1],
            "sharpeRatio": row[2],
            "valueAtRisk": row[3],
            "maxDrawdown": row[4],
        },
    }


def register(mcp: Any, client: BackendClient, settings: Settings) -> None:
    @mcp.tool(
        name="get_risk_indicators",
        description=(
            "Concentration percentage and its asset, Sharpe ratio, value at risk "
            "and maximum drawdown, exactly as stored. Use for questions about "
            "risk. client_id is the client code, e.g. AB345678."
        ),
        tags={"clients", "read"},
    )
    @tool_guard
    def get_risk_indicators_tool(client_id: str) -> dict[str, Any]:
        return get_risk_indicators(client, settings, client_id)