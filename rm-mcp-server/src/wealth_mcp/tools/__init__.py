"""Tool modules, one file per backend domain.

Adding a capability is meant to be two steps:
  1. create tools/domain.py with a plain function plus a register(mcp, ...)
  2. append its register to REGISTRARS below
Nothing else in the server needs to change.

The tuple order is the order tools are listed to a client. It carries no other
meaning: no module may depend on another having registered first.
"""

from __future__ import annotations

from . import clients, meetings, portfolio, preferences, risk

REGISTRARS = (
    clients.register,
    meetings.register,
    portfolio.register,
    preferences.register,
    risk.register,
)

__all__ = ["REGISTRARS", "clients", "meetings", "portfolio", "preferences", "risk"]
