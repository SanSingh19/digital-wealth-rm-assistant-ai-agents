"""Client preference tools.

Status: the write now goes straight to the shared SQLite database, inside this
process, instead of calling Spring Boot over HTTP.

Read this before changing it
----------------------------
Spring Boot owns validation, entitlement and the schema. This tool writes to the
same table Spring writes to, so there are now two writers and two validators.
`_check_portfolio_floor` below is the second one, on purpose: it refuses a set of
bands whose minimums cannot fit a 100% portfolio, using the rows already stored,
which the per-request schema check in schemas.py cannot see.

Output contract
---------------
The result is a flat, stable record (`UpdatePreferencesResult`). `preferences`
holds the rows this call wrote, with canonical upper-case security types and the
rounded bandwidths. `total_min` and `total_max` are the totals across the
client's whole portfolio after the write, not just the rows in this request.
`message` is a factual sentence the agent can relay unchanged.
"""

from __future__ import annotations

from typing import Any, TypedDict

from .. import db
from ..config import Settings
from ..errors import ValidationError, tool_guard
from ..http_client import BackendClient
from ..normalizers import normalize_client_code
from ..schemas import Preference, validate_preference_set
from ._shared import owned_client, rm_id


TOTAL_TOLERANCE = 1e-9


class PreferenceLine(TypedDict):
    security_type: str
    bandwidth_min: float
    bandwidth_max: float


class UpdatePreferencesResult(TypedDict):
    """What `update_preferences` returns, and what the agent reads.

    Keep the key set stable: a test asserts it, and the tool description
    depends on it.
    """

    status: str
    client_id: str
    preferences: list[PreferenceLine]
    total_min: float
    total_max: float
    message: str


def update_preferences(
    client: BackendClient,          # unused: the write is local now. Kept so no caller changes.
    settings: Settings,
    client_id: str | int | None,
    preferences: list[Preference]) -> UpdatePreferencesResult:
    """Validate, merge with what is already stored, then write the rows."""
    clean_client_id = normalize_client_code(client_id, "client_id")
    validated = validate_preference_set(preferences)

    requested: dict[str, PreferenceLine] = {}
    for preference in validated:
        line = preference.to_backend()
        security_type = str(line["securityType"]).upper()
        requested[security_type] = {
            "security_type": security_type,
            "bandwidth_min": round(float(line["bandwidthMin"]), 2),
            "bandwidth_max": round(float(line["bandwidthMax"]), 2),
        }

    with db.connect(settings) as conn:
        numeric_id = db.client_numeric_id(conn, clean_client_id)
        if numeric_id is None:
            raise ValidationError(f"Unknown client code: {clean_client_id}")

        # The portfolio rule needs the rows this request is not changing, so the
        # merge happens inside the same transaction as the write. Another writer
        # cannot slip in between the check and the update.
        merged = db.load_preferences(conn, numeric_id)
        merged.update(
            {
                key: (line["bandwidth_min"], line["bandwidth_max"])
                for key, line in requested.items()
            }
        )
        _check_portfolio_floor(clean_client_id, merged)

        for line in requested.values():
            db.upsert_preference(
                conn,
                numeric_id,
                line["security_type"],
                line["bandwidth_min"],
                line["bandwidth_max"],
            )

    saved = list(requested.values())
    total_min = round(sum(low for low, _ in merged.values()), 2)
    total_max = round(sum(high for _, high in merged.values()), 2)

    return {
        "status": "updated",
        "client_id": clean_client_id,
        "preferences": saved,
        "total_min": total_min,
        "total_max": total_max,
        "message": _build_message(clean_client_id, saved, total_min, total_max),
    }


# ----------------------------------------------------------------- internals

def get_preferences(
    client: BackendClient,
    settings: Settings,
    client_id: str | None,
) -> dict[str, Any]:
    """The agreed bandwidth per asset class.

    Same table `update_preferences` writes, same file, so a confirmed change is
    visible on the next turn with nothing to invalidate. Kept beside the write on
    purpose: a schema change must never have to be found in two files.

    client_id is the client code. The numeric id behind it is what
    client_preferences.client_id actually stores, as TEXT.
    """
    rm = rm_id(settings)

    with db.connect(settings) as conn:
        numeric_id, code, _ = owned_client(conn, client_id, rm)
        rows = conn.execute(
            "SELECT security_type, bandwidth_min, bandwidth_max "
            "FROM client_preferences WHERE client_id = ? "
            "ORDER BY security_type",
            (str(numeric_id),),
        ).fetchall()

    return {
        "status": "ok",
        "client_code": code,
        "preferences": [
            {"security_type": str(row[0]).upper(), "min": row[1], "max": row[2]}
            for row in rows
        ],
    }


def _check_portfolio_floor(
    client_code: str, merged: dict[str, tuple[float, float]]
) -> None:
    """Reject a set of bands whose minimums cannot fit inside 100 percent.

    Only the minimums are checked here. A maximum total under 100 is a modelling
    warning that schema.validate_preference_set already raises on the request; a
    minimum total over 100 is arithmetic impossibility and must be refused
    whoever asked for it.
    """
    total_min = sum(low for low, _ in merged.values())
    if total_min > 100 + TOTAL_TOLERANCE:
        raise ValidationError(
            f"Those bands would take {client_code} to {total_min:.2f}% minimum "
            f"across the portfolio, which cannot fit 100%. Lower another asset "
            f"class first."
        )


def _pct(value: float) -> str:
    """45.0 -> '45%', 12.5 -> '12.5%'. Trailing .0 reads badly in chat."""
    return f"{value:g}%"


def _build_message(
    client_id: str,
    saved: list[PreferenceLine],
    total_min: float,
    total_max: float) -> str:
    """One factual sentence. Never an instruction to the assistant."""
    if not saved:
        return f"No preferences were saved for client {client_id}."

    bands = ", ".join(
        f"{line['security_type']} {_pct(line['bandwidth_min'])} to "
        f"{_pct(line['bandwidth_max'])}"
        for line in saved
    )
    sentence = f"Preferences updated for client {client_id}: {bands}."

    if total_min > 100 + TOTAL_TOLERANCE:
        sentence += (
            f" Warning: minimums total {_pct(round(total_min, 2))}, "
            f"which cannot fit a 100% portfolio."
        )
    else:
        sentence += (
            f" Minimums total {_pct(round(total_min, 2))}, "
            f"maximums total {_pct(round(total_max, 2))}."
        )

    return sentence


def register(mcp: Any, client: BackendClient, settings: Settings) -> None:
    @mcp.tool(
        name="get_preferences",
        description=(
            "The agreed target bandwidth per asset class for a client, in percent. "
            "Use before proposing a bandwidth change, so the new range is stated "
            "against the current one. client_id is the client code, e.g. AB345678."
        ),
        tags={"clients", "preferences", "read"},
    )
    @tool_guard
    def get_preferences_tool(client_id: str) -> dict[str, Any]:
        return get_preferences(client, settings, client_id)

    @mcp.tool(
        name="update_preferences",
        description=(
            "Set a client's target portfolio bandwidth per asset class, in "
            "percent of the portfolio. Use this whenever the user asks to change, "
            "set or update a client's target allocation, risk bands or bandwidths.\n\n"
            "client_id is the client code the user gave you, for example "
            "AB345678. Pass it exactly as the user wrote it.\n\n"
            "Each entry needs security_type and a min/max pair where min <= max. "
            "security_type is one of EQUITY, FIXED_INCOME, REAL_ESTATE, "
            "ALTERNATIVES, LIQUIDITY, and is matched case-insensitively. "
            "bandwidth_min and bandwidth_max are percentages between 0 and 100, "
            "decimals allowed (12.5). Do not send the same security_type twice in "
            "one call.\n\n"
            "Send only the asset classes the user asked to change. Existing bands "
            "for classes you omit are left untouched.\n\n"
            "After calling, tell the user which asset classes were set, each band, "
            "and the total minimum. If the call fails, give the error message as "
            "it was returned and say what needs to change. Do not retry with "
            "adjusted numbers on your own."
        ),
        tags={"clients", "preferences"},
    )
    @tool_guard
    def update_preferences_tool(
        client_id: str,
        preferences: list[Preference],
    ) -> UpdatePreferencesResult:
        return update_preferences(client, settings, client_id, preferences)
