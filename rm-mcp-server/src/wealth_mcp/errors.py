"""One error vocabulary for the whole server.

Layer rules:
  * the HTTP client raises Backend* errors and knows nothing about MCP
  * tools raise ValidationError for bad input and let Backend* bubble up
  * tool_guard turns any of them into a fastmcp ToolError, which the client sees
    as a failed tool call with a message, not as a server crash
"""

from __future__ import annotations

import logging
from functools import wraps
from typing import Any, Callable, TypeVar

from fastmcp.exceptions import ToolError

logger = logging.getLogger(__name__)

F = TypeVar("F", bound=Callable[..., Any])


class McpToolError(Exception):
    """Base for every expected failure. The message is safe to show a caller."""


class ValidationError(McpToolError):
    """Caller supplied something unusable. Retrying the same input will fail."""


class BackendUnavailable(McpToolError):
    """Could not reach the backend. Worth a retry later."""


class BackendTimeout(McpToolError):
    """Backend did not answer in time."""


class BackendRejected(McpToolError):
    """Backend answered 4xx. The request itself is wrong, do not retry."""

    def __init__(self, message: str, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


class BackendFault(McpToolError):
    """Backend answered 5xx. Not the caller's fault."""

class ProviderFailed(McpToolError):
    """An external provider, such as Google Calendar, refused or was unreachable.

    Kept apart from the Backend* errors on purpose: Google is not our backend, and
    a message saying 'backend error' for a revoked refresh token would send the
    reader to the wrong place.
    """



def tool_guard(fn: F) -> F:
    """Map expected failures to ToolError and log the unexpected ones."""

    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except McpToolError as exc:
            logger.warning("tool_failed", extra={"tool": fn.__name__, "reason": str(exc)})
            raise ToolError(str(exc)) from exc
        except ToolError:
            raise
        except Exception as exc:  # noqa: BLE001 - boundary, must not leak a traceback
            logger.exception("tool_crashed", extra={"tool": fn.__name__})
            raise ToolError(
                f"{fn.__name__} failed unexpectedly. The server log has the detail."
            ) from exc

    return wrapper  # type: ignore[return-value]
