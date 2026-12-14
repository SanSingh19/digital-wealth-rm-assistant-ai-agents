"""Types that cross the tool boundary.

Pydantic models here do three jobs at once: they validate what the model sends,
they produce the JSON schema the client shows to the LLM, and they give the tool
body a typed object instead of a dict to index by hand.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .errors import ValidationError

# Mirrors ClientPreference.security_type values used by seed_clients.py.
# Extend this set when a new asset class is introduced.
ALLOWED_SECURITY_TYPES = frozenset(
    {"EQUITY", "FIXED_INCOME", "REAL_ESTATE", "ALTERNATIVES", "LIQUIDITY"}
)

# Percentages are stored as floats in the shared database, so sums need a
# tolerance: 33.33 + 33.33 + 33.34 is 99.99999999999999 in binary floating point.
EPSILON = 1e-9


class Preference(BaseModel):
    """One target bandwidth for an asset class, in percent of portfolio."""

    model_config = ConfigDict(extra="forbid")

    security_type: str = Field(
        description="Asset class, e.g. EQUITY, FIXED_INCOME, REAL_ESTATE, ALTERNATIVES, LIQUIDITY"
    )
    bandwidth_min: float = Field(ge=0, le=100, description="Lower bound in percent, decimals allowed")
    bandwidth_max: float = Field(ge=0, le=100, description="Upper bound in percent, decimals allowed")

    @model_validator(mode="after")
    def _check(self) -> "Preference":
        security_type = self.security_type.strip().upper()
        if security_type not in ALLOWED_SECURITY_TYPES:
            allowed = ", ".join(sorted(ALLOWED_SECURITY_TYPES))
            raise ValueError(f"security_type must be one of: {allowed}")
        # Two decimals is what the database and the UI can meaningfully hold;
        # rounding here also stops 45.00000000000001 reaching the column.
        self.bandwidth_min = round(self.bandwidth_min, 2)
        self.bandwidth_max = round(self.bandwidth_max, 2)
        if self.bandwidth_min > self.bandwidth_max:
            raise ValueError("bandwidth_min must be less than or equal to bandwidth_max")
        return self

    def to_backend(self) -> dict[str, object]:
        """Camel case, because that is what the Spring controller binds."""
        return {
            "securityType": self.security_type.strip().upper(),
            "bandwidthMin": self.bandwidth_min,
            "bandwidthMax": self.bandwidth_max,
        }


def validate_preference_set(preferences: list[Preference] | None) -> list[Preference]:
    """Rules that only make sense across the whole set, not one row at a time.

    A single row cannot be checked for fitting inside a 100 percent portfolio, and
    two rows for EQUITY would leave the client's equity band undefined. Both are
    real data faults, so they are rejected at the tool boundary rather than
    discovered by whoever reads the client later.
    """
    items = [
        preference
        if isinstance(preference, Preference)
        else Preference.model_validate(preference)
        for preference in (preferences or [])
    ]
    if not items:
        raise ValidationError("At least one preference is required.")

    seen: set[str] = set()
    for item in items:
        key = item.security_type.strip().upper()
        if key in seen:
            raise ValidationError(
                f"Duplicate security_type {key}. Send one row per asset class."
            )
        seen.add(key)

    total_min = sum(item.bandwidth_min for item in items)
    total_max = sum(item.bandwidth_max for item in items)

    if total_min > 100 + EPSILON:
        raise ValidationError(
            f"Minimum bandwidths total {total_min:.2f}%, which cannot fit a 100% portfolio."
        )
    # Only enforceable once every asset class is present: a partial update can
    # legitimately leave the remaining classes untouched.
    if len(seen) == len(ALLOWED_SECURITY_TYPES) and total_max < 100 - EPSILON:
        raise ValidationError(
            f"Maximum bandwidths total {total_max:.2f}%, so no allocation can reach 100%."
        )

    return items
