"""Password hashing: scrypt (memory-hard, standard library), a random salt per password, constant-time checks.
Stored as `scrypt$n$r$p$<salt b64>$<hash b64>`; the parameters travel with the hash so they can be raised later."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

N, R, P, DKLEN = 2**14, 8, 1, 32


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=N, r=R, p=P, dklen=DKLEN)
    b = base64.b64encode
    return f"scrypt${N}${R}${P}${b(salt).decode()}${b(dk).decode()}"


def verify_password(password: str, stored: str | None) -> bool:
    if not stored:
        return False
    try:
        algo, n, r, p, salt, dk = stored.split("$")
        if algo != "scrypt":
            return False
        want = base64.b64decode(dk)
        got = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                             dklen=len(want))  # fmt: skip
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(want, got)


# A hash of a random password: login for an unknown user still spends the same time (no user enumeration).
DUMMY_HASH = hash_password(secrets.token_urlsafe(16))
