from __future__ import annotations

import hashlib
import hmac
import time
from collections.abc import Mapping

from app.config import Settings
from app.core.errors import AuthError


def _header(headers: Mapping[str, str], name: str) -> str:
    # Starlette Headers is case-insensitive; plain dicts are not.
    value = headers.get(name)
    if value is not None:
        return value
    lowered = name.lower()
    for key, candidate in headers.items():
        if key.lower() == lowered:
            return candidate
    return ""


def hmac_signature(secret: str, timestamp: str, body: bytes) -> str:
    return hmac.new(
        secret.encode("utf-8"),
        timestamp.encode("ascii") + b"." + body,
        hashlib.sha256,
    ).hexdigest()


def verify_auth(headers: Mapping[str, str], body: bytes, settings: Settings) -> None:
    """Verify the platform request.

    Supported modes:
      - none: local development only
      - bearer: Authorization: Bearer <PLATFORM_SHARED_SECRET>
      - hmac: X-Platform-Timestamp + X-Platform-Signature
    """
    mode = (settings.auth_mode or "none").strip().lower()
    if mode in ("", "none"):
        return

    secret = settings.platform_secret
    if not secret:
        raise AuthError("authentication is enabled but PLATFORM_SHARED_SECRET is empty")

    if mode == "bearer":
        authorization = _header(headers, "Authorization")
        prefix = "Bearer "
        if not authorization.startswith(prefix):
            raise AuthError("missing bearer token")
        token = authorization[len(prefix):].strip()
        if not hmac.compare_digest(token, secret):
            raise AuthError("invalid bearer token")
        return

    if mode == "hmac":
        timestamp = _header(headers, "X-Platform-Timestamp").strip()
        signature = _header(headers, "X-Platform-Signature").strip()
        if not timestamp or not signature:
            raise AuthError("missing HMAC timestamp or signature")
        try:
            timestamp_int = int(timestamp)
        except ValueError as exc:
            raise AuthError("invalid HMAC timestamp") from exc
        if abs(time.time() - timestamp_int) > settings.hmac_window_seconds:
            raise AuthError("HMAC timestamp outside allowed window")
        expected = hmac_signature(secret, timestamp, body)
        if not hmac.compare_digest(signature, expected):
            raise AuthError("invalid HMAC signature")
        return

    raise AuthError(f"unsupported auth mode: {mode}")


def trace_id_from_headers(headers: Mapping[str, str]) -> str:
    return _header(headers, "X-Request-Id").strip()