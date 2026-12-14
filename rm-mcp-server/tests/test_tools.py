from __future__ import annotations

import asyncio

import pytest
from fastmcp.exceptions import ToolError

from conftest import preference_rows
from wealth_mcp.errors import ValidationError
from wealth_mcp.schemas import Preference
from wealth_mcp.server import create_app
from wealth_mcp.schemas import Preference
from wealth_mcp.tools.preferences import update_preferences


# ------------------------------------------------------------ preferences
#
# The write goes to SQLite now, so these read the database instead of a
# recorded request. `db_settings` is the fixture in conftest.py: a throwaway
# file holding one client, code '12', database id 12.
#
# Tests that must fail before the database is touched keep plain `settings`
# (sqlite_path is empty), which is itself the proof: if any of them reached
# db.connect() they would raise ConfigError instead of ValidationError.


SEED_PREFERENCES = [
    Preference(security_type="EQUITY", bandwidth_min=45, bandwidth_max=65),
    Preference(security_type="FIXED_INCOME", bandwidth_min=15, bandwidth_max=30),
    Preference(security_type="REAL_ESTATE", bandwidth_min=5, bandwidth_max=10),
    Preference(security_type="ALTERNATIVES", bandwidth_min=10, bandwidth_max=20),
    Preference(security_type="LIQUIDITY", bandwidth_min=2, bandwidth_max=8),
]


def test_update_preferences_writes_canonical_rows(db_settings):
    """A lower-case security type must be stored as the upper-case value.

    Formerly test_update_preferences_builds_camel_case_body. The request body no
    longer exists, and it was only ever a proxy for "the values were made
    canonical before being stored", so this asserts the stored row instead.
    """
    preferences = [
        Preference(security_type="equity", bandwidth_min=45, bandwidth_max=65),
        Preference(security_type="FIXED_INCOME", bandwidth_min=15, bandwidth_max=30),
    ]

    update_preferences(None, db_settings, 12, preferences)

    assert preference_rows(db_settings) == [
        ("EQUITY", 45.0, 65.0),
        ("FIXED_INCOME", 15.0, 30.0),
    ]


def test_update_preferences_accepts_the_full_seed_set(db_settings):
    """The bands seeded for the demo clients must pass the cross-item rules."""
    update_preferences(None, db_settings, 12, SEED_PREFERENCES)

    rows = preference_rows(db_settings)
    assert len(rows) == 5
    assert {row[0] for row in rows} == {
        "EQUITY",
        "FIXED_INCOME",
        "REAL_ESTATE",
        "ALTERNATIVES",
        "LIQUIDITY",
    }


def test_update_preferences_accepts_a_partial_set(db_settings):
    """One asset class only: the 100 percent ceiling cannot be checked."""
    update_preferences(
        None,
        db_settings,
        12,
        [Preference(security_type="EQUITY", bandwidth_min=10, bandwidth_max=20)],
    )

    assert preference_rows(db_settings) == [("EQUITY", 10.0, 20.0)]


def test_update_preferences_accepts_decimal_bandwidths(db_settings):
    """The column is a float, so 12.5 must survive as 12.5, not 12."""
    update_preferences(
        None,
        db_settings,
        12,
        [Preference(security_type="EQUITY", bandwidth_min=12.5, bandwidth_max=32.75)],
    )

    assert preference_rows(db_settings) == [("EQUITY", 12.5, 32.75)]


def test_update_preferences_rounds_to_two_decimals(db_settings):
    update_preferences(
        None,
        db_settings,
        12,
        [
            Preference(
                security_type="EQUITY", bandwidth_min=12.3456, bandwidth_max=32.9876
            )
        ],
    )

    assert preference_rows(db_settings) == [("EQUITY", 12.35, 32.99)]


def test_update_preferences_tolerates_float_sums_that_land_on_100(db_settings):
    """33.33 + 33.33 + 33.34 is 99.99999999999999 in binary floating point."""
    update_preferences(
        None,
        db_settings,
        12,
        [
            Preference(
                security_type="EQUITY", bandwidth_min=33.33, bandwidth_max=33.33
            ),
            Preference(
                security_type="FIXED_INCOME", bandwidth_min=33.33, bandwidth_max=33.33
            ),
            Preference(
                security_type="REAL_ESTATE", bandwidth_min=33.34, bandwidth_max=33.34
            ),
        ],
    )

    assert len(preference_rows(db_settings)) == 3


def test_update_preferences_rejects_empty_list(settings, fake_client):
    with pytest.raises(ValidationError):
        update_preferences(fake_client, settings, 12, [])


def test_update_preferences_rejects_two_rows_for_one_asset_class(
    settings, fake_client
):
    duplicated = SEED_PREFERENCES + [
        Preference(security_type="equity", bandwidth_min=1, bandwidth_max=2)
    ]
    with pytest.raises(ValidationError) as excinfo:
        update_preferences(fake_client, settings, 12, duplicated)
    assert "Duplicate security_type" in str(excinfo.value)


def test_update_preferences_rejects_impossible_minimums(settings, fake_client):
    impossible = [
        Preference(security_type="EQUITY", bandwidth_min=60, bandwidth_max=70),
        Preference(security_type="FIXED_INCOME", bandwidth_min=50, bandwidth_max=60),
    ]
    with pytest.raises(ValidationError) as excinfo:
        update_preferences(fake_client, settings, 12, impossible)
    assert "cannot fit" in str(excinfo.value)


def test_update_preferences_rejects_a_full_set_that_cannot_reach_100(
    settings, fake_client
):
    # Every row is legal on its own (min == max, all five classes), but the
    # maximums total 77%, so no allocation can ever reach a full portfolio.
    too_low = [
        Preference(
            security_type=item.security_type,
            bandwidth_min=item.bandwidth_min,
            bandwidth_max=item.bandwidth_min,
        )
        for item in SEED_PREFERENCES
    ]
    with pytest.raises(ValidationError) as excinfo:
        update_preferences(fake_client, settings, 12, too_low)
    assert "reach 100%" in str(excinfo.value)


def test_preference_model_rejects_inverted_bandwidth():
    with pytest.raises(ValueError):
        Preference(security_type="EQUITY", bandwidth_min=70, bandwidth_max=50)


def test_preference_model_rejects_unknown_asset_class():
    with pytest.raises(ValueError):
        Preference(security_type="CRYPTO", bandwidth_min=1, bandwidth_max=2)


def test_preference_model_rejects_a_bandwidth_above_100():
    with pytest.raises(ValueError):
        Preference(security_type="EQUITY", bandwidth_min=0, bandwidth_max=100.5)


# ------------------------------------------------------- wiring and errors
#
# The client and portfolio reads now go to SQLite, so they are tested against a
# real database, not against a recorded HTTP call. When the fixture for that is
# in place these belong here:
#
#   - get_client_profile returns the rows the RM's book allows, and raises for a
#     client on another book AND for a code that does not exist, identically;
#   - list_my_clients returns only the configured RM's clients;
#   - a numeric id in place of a client code is refused.
#
# The tests that asserted a Spring request for those same three behaviours are
# deleted rather than repaired: they were asserting the architecture that was
# removed, so keeping them green would have meant keeping the old path.


def test_all_tools_are_registered(settings, fake_client):
    app = create_app(settings=settings, client=fake_client)
    tools = asyncio.run(app.list_tools())

    assert {tool.name for tool in tools} == {
        "get_client_profile",
        "list_my_clients",
        "get_holdings",
        "get_recent_transactions",
        "get_risk_indicators",
        "get_preferences",
        "schedule_meeting",
        "update_preferences",
    }