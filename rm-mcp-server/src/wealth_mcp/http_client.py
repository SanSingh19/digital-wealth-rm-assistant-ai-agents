"""The only place that knows how to talk to the Spring backend.

Tools call get/post/put here instead of requests directly, so timeouts, retries,
error mapping and logging are defined once.
"""

from __future__ import annotations

import logging
import time
import uuid
from typing import Any

import requests

from .config import Settings
from .errors import BackendFault, BackendRejected, BackendTimeout, BackendUnavailable

logger = logging.getLogger(__name__)

IDEMPOTENT_METHODS = frozenset({"GET", "HEAD"})


class BackendClient:
    def __init__(
        self,
        settings: Settings,
        session: requests.Session | None = None,
        sleep: Any = time.sleep,
    ) -> None:
        self._settings = settings
        self._session = session or requests.Session()
        self._sleep = sleep

    # ---------------------------------------------------------------- public

    def get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.request("GET", path, params=params)

    def post(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self.request("POST", path, params=params, json_body=json_body)

    def put(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self.request("PUT", path, params=params, json_body=json_body)

    def request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        method = method.upper()
        url = f"{self._settings.backend_base_url}{path}"
        # Retry only what is safe to repeat. A POST that creates a meeting must
        # never be replayed: a timeout does not mean the write did not happen.
        attempts = self._settings.max_attempts if method in IDEMPOTENT_METHODS else 1

        last_error: Exception | None = None
        for attempt in range(1, attempts + 1):
            request_id = uuid.uuid4().hex[:12]
            started = time.monotonic()
            try:
                response = self._session.request(
                    method,
                    url,
                    params=params,
                    json=json_body,
                    timeout=self._settings.http_timeout,
                    headers={"Accept": "application/json", "X-Request-Id": request_id},
                )
            except requests.Timeout as exc:
                last_error = BackendTimeout(
                    f"Backend did not respond within "
                    f"{self._settings.read_timeout_seconds}s for {method} {path}."
                )
                logger.warning("backend_timeout id=%s %s %s", request_id, method, path)
            except requests.RequestException as exc:
                last_error = BackendUnavailable(
                    f"Backend unreachable at {self._settings.backend_base_url}. "
                    f"Is the Spring application running?"
                )
                logger.warning(
                    "backend_unreachable id=%s %s %s: %s", request_id, method, path, exc
                )
            else:
                duration_ms = round((time.monotonic() - started) * 1000)
                logger.info(
                    "backend_call id=%s %s %s -> %s in %sms",
                    request_id,
                    method,
                    path,
                    response.status_code,
                    duration_ms,
                )
                return self._handle(response, method, path)

            if attempt < attempts:
                self._sleep(self._settings.retry_backoff_seconds * attempt)

        assert last_error is not None
        raise last_error

    # --------------------------------------------------------------- private

    def _handle(
        self, response: requests.Response, method: str, path: str
    ) -> dict[str, Any]:
        status = response.status_code
        if 200 <= status < 300:
            return self._payload(response)

        detail = self._detail(response)
        if 400 <= status < 500:
            raise BackendRejected(
                f"Backend rejected {method} {path} ({status}): {detail}", status
            )
        raise BackendFault(f"Backend error on {method} {path} ({status}): {detail}")

    def _payload(self, response: requests.Response) -> dict[str, Any]:
        """Return a dict for every response, JSON or not.

        The Spring endpoint currently returns a Java record's toString rather
        than JSON, so a strict .json() would throw on a successful call. Until
        that endpoint returns a real body, hand the text back under "raw" and
        let the caller decide.
        """
        if not response.content:
            return {}
        try:
            parsed = response.json()
        except ValueError:
            logger.warning("backend_non_json_body path=%s", response.url)
            return {"raw": response.text}
        if isinstance(parsed, dict):
            return parsed
        return {"data": parsed}

    @staticmethod
    def _detail(response: requests.Response) -> str:
        try:
            body = response.json()
        except ValueError:
            body = (response.text or "").strip()
        if isinstance(body, dict):
            for key in ("message", "error", "detail"):
                if isinstance(body.get(key), str):
                    return body[key]
        text = str(body)
        return text[:300] if text else "no detail"
