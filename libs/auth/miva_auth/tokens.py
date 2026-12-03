"""Short-lived signed tokens between MIVA's own services (HMAC-SHA256 over compact JSON; the key is AUTH_SECRET in
.env / Secret Manager, shared by the backend and the voice agent, never by the browser).

    ws ticket  (typ "ws")     backend -> browser -> voice agent: open a console socket as this user (60 s, once)
    act-as     (typ "act_as") voice agent -> backend: this request is on behalf of this signed-in user (60 s)

`verify` checks the signature (constant time), the type, the expiry, and (with `seen`) that a one-time token was
not used before. Claims are data from MIVA itself; no claim ever comes from a model.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from collections.abc import MutableMapping
from typing import Any


class TokenError(ValueError):
    """Not a valid token: bad signature, wrong type, expired or already used."""


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def sign(claims: dict[str, Any], secret: bytes, *, typ: str, ttl_s: float, now: float | None = None) -> str:
    t = time.time() if now is None else now
    body = {**claims, "typ": typ, "exp": int(t + ttl_s), "jti": secrets.token_urlsafe(12)}
    payload = _b64(json.dumps(body, separators=(",", ":"), sort_keys=True).encode())
    mac = hmac.new(secret, payload.encode(), hashlib.sha256).digest()
    return f"{payload}.{_b64(mac)}"


def verify(
    token: str,
    secret: bytes,
    *,
    typ: str,
    now: float | None = None,
    seen: MutableMapping[str, float] | None = None,
) -> dict[str, Any]:
    try:
        payload, mac = token.split(".", 1)
        expected = hmac.new(secret, payload.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _unb64(mac)):
            raise TokenError("bad signature")
        claims = json.loads(_unb64(payload))
    except TokenError:
        raise
    except Exception as e:  # noqa: BLE001 - malformed
        raise TokenError("malformed token") from e
    t = time.time() if now is None else now
    if claims.get("typ") != typ:
        raise TokenError("wrong token type")
    if int(claims.get("exp", 0)) < t:
        raise TokenError("expired")
    if seen is not None:
        for k in [k for k, exp in seen.items() if exp < t]:
            seen.pop(k, None)
        jti = str(claims.get("jti"))
        if jti in seen:
            raise TokenError("already used")
        seen[jti] = float(claims["exp"])
    return claims


_EPHEMERAL = secrets.token_bytes(32)


def signing_key(auth_secret: str | None, fallback: str | None = None) -> tuple[bytes, str]:
    """(key, source). AUTH_SECRET (shared by the backend and the voice agent) when set; else derived from the
    services' shared token (local dev); else a per-process random key: tickets then only verify in the process that
    signed them (single-process tests), and the caller should log that."""
    if auth_secret:
        return hashlib.sha256(b"miva-auth|" + auth_secret.encode()).digest(), "AUTH_SECRET"
    if fallback:
        return hashlib.sha256(b"miva-auth-derived|" + fallback.encode()).digest(), "derived from MEET_BOT_TOKEN"
    return _EPHEMERAL, "ephemeral (set AUTH_SECRET)"
