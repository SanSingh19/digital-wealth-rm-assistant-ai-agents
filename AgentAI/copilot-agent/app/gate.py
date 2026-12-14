"""The confirmation card, minted to match GateTokenService.java exactly.

The format, and it must not drift:

    hex(json body) + "." + hex(HmacSHA256(secret, json body))

with the body's keys sorted and its separators compact, so both languages
serialise the same bytes. Java reads it with HexFormat, Python with bytes.hex().

    {"a": action, "p": payload, "s": rm_id, "c": client_code, "n": nonce, "e": exp}

If you change a key name or the separators on one side, every Confirm is
refused as a bad signature. `tests/test_gate_format.py` pins the shape, and
`spring-boot-copilot/verify/test_gate_interop.py` checks it from the other side.

The four properties:
    signed       the payload cannot be edited between card and confirm
    bound to RM  another RM cannot confirm your card
    expiring     a card left open does not act an hour later
    single use   enforced on the Java side, which records the nonce
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import uuid
from dataclasses import dataclass
from typing import Any

from .config import Settings


class GateRefused(Exception):
    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class Proposal:
    action: str
    payload: dict[str, Any]
    rm_id: str
    client_code: str
    nonce: str
    expires_at: int


def _sign(secret: bytes, payload: bytes) -> str:
    return hmac.new(secret, payload, hashlib.sha256).hexdigest()


class Gate:
    def __init__(self, settings: Settings) -> None:
        self._secret = settings.gate_secret
        self._ttl = settings.proposal_ttl_seconds

    def propose(self, *, action: str, payload: dict[str, Any], rm_id: str,
                client_code: str) -> tuple[str, Proposal]:
        nonce = uuid.uuid4().hex
        expires_at = int(time.time()) + self._ttl
        body = {
            "a": action,
            "p": payload,
            "s": rm_id,
            "c": client_code,
            "n": nonce,
            "e": expires_at,
        }
        raw = json.dumps(body, separators=(",", ":"), sort_keys=True).encode()
        token = f"{raw.hex()}.{_sign(self._secret, raw)}"
        return token, Proposal(action, payload, rm_id, client_code, nonce, expires_at)

    def verify(self, token: str, *, rm_id: str) -> Proposal:
        """Kept for the tests and for a future local-confirm mode.

        In the shipped flow Spring Boot verifies, because it performs the write.
        """
        if not isinstance(token, str) or token.count(".") != 1:
            raise GateRefused("malformed")
        encoded, signature = token.split(".", 1)
        try:
            raw = bytes.fromhex(encoded)
        except ValueError as exc:
            raise GateRefused("malformed") from exc

        if not hmac.compare_digest(_sign(self._secret, raw), signature):
            raise GateRefused("bad signature")

        try:
            body = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise GateRefused("malformed") from exc

        if str(body.get("s")) != rm_id:
            raise GateRefused("not your proposal")
        if int(body.get("e", 0)) < int(time.time()):
            raise GateRefused("expired")

        return Proposal(
            action=body["a"], payload=body["p"], rm_id=str(body["s"]),
            client_code=str(body["c"]), nonce=str(body["n"]),
            expires_at=int(body["e"]),
        )
