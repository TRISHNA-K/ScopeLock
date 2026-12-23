"""Password hashing, signed session cookies, CSRF protection, tokens, and rate limiting."""
from __future__ import annotations

import base64
from collections import deque
import hashlib
import hmac
import json
import secrets
import threading
import time
from typing import Any

from app.config import (
    PUBLIC_RATE_LIMIT_MAX,
    PUBLIC_RATE_LIMIT_WINDOW,
    SECRET_KEY,
    SESSION_MAX_AGE_SECONDS,
)


def generate_token(nbytes: int = 24) -> str:
    return secrets.token_urlsafe(nbytes)


def hash_password(password: str) -> str:
    """Hash a password using stdlib scrypt with a random 16-byte salt."""
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=2**14,
        r=8,
        p=1,
        dklen=32,
    )
    return f"scrypt${salt.hex()}${derived.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, salt_hex, hash_hex = stored_hash.split("$", 2)
        if scheme != "scrypt":
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
    except (ValueError, TypeError):
        return False

    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=2**14,
        r=8,
        p=1,
        dklen=len(expected),
    )
    return hmac.compare_digest(derived, expected)


def _sign(payload_b64: str) -> str:
    sig = hmac.new(
        SECRET_KEY.encode("utf-8"),
        payload_b64.encode("ascii"),
        hashlib.sha256,
    ).digest()
    return base64.urlsafe_b64encode(sig).rstrip(b"=").decode("ascii")


def encode_session(data: dict[str, Any]) -> str:
    envelope = dict(data)
    envelope["exp"] = int(time.time()) + SESSION_MAX_AGE_SECONDS
    raw = json.dumps(envelope, separators=(",", ":"), sort_keys=True).encode("utf-8")
    payload_b64 = base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
    return f"{payload_b64}.{_sign(payload_b64)}"


def decode_session(token: str | None) -> dict[str, Any] | None:
    if not token or "." not in token:
        return None
    parts = token.split(".", 1)
    if len(parts) != 2:
        return None
    payload_b64, sig = parts
    expected_sig = _sign(payload_b64)
    if not hmac.compare_digest(sig, expected_sig):
        return None
    padding = "=" * (-len(payload_b64) % 4)
    try:
        raw = base64.urlsafe_b64decode(payload_b64 + padding)
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, TypeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    if int(data.get("exp", 0)) < int(time.time()):
        return None
    return data


def verify_csrf_token(expected: str | None, submitted: str | None) -> bool:
    if not expected or not submitted:
        return False
    return hmac.compare_digest(str(expected), str(submitted))


def make_public_csrf_token(purpose: str, public_token: str) -> str:
    """Stateless HMAC CSRF token bound to a public page token (works without session cookie)."""
    message = f"public-csrf:{purpose}:{public_token}".encode("utf-8")
    return hmac.new(SECRET_KEY.encode("utf-8"), message, hashlib.sha256).hexdigest()


def verify_public_csrf_token(purpose: str, public_token: str, submitted: str | None) -> bool:
    if not submitted:
        return False
    expected = make_public_csrf_token(purpose, public_token)
    return hmac.compare_digest(expected, str(submitted))


class SlidingWindowRateLimiter:
    """Lightweight in-memory sliding-window rate limiter for public approval endpoints."""

    def __init__(self, max_requests: int = PUBLIC_RATE_LIMIT_MAX, window_seconds: int = PUBLIC_RATE_LIMIT_WINDOW):
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            bucket = self._hits.setdefault(key, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.max_requests:
                return False
            bucket.append(now)
            # Periodic cleanup if many unique keys accumulate
            if len(self._hits) > 5000:
                stale_keys = [k for k, v in self._hits.items() if not v or v[-1] <= cutoff]
                for k in stale_keys:
                    del self._hits[k]
            return True


public_rate_limiter = SlidingWindowRateLimiter()
