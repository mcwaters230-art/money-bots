"""Constant-time bearer check for POST /inbox."""

from __future__ import annotations

import hmac


def extract_bearer(header: str | None) -> str:
    """Return the token after ``Bearer``, or an empty string."""
    if not header:
        return ""
    scheme, separator, rest = header.partition(" ")
    if separator != " " or scheme.lower() != "bearer":
        return ""
    return rest.strip()


def bearer_matches(header: str | None, expected: str) -> bool:
    """True only when ``header`` carries the expected bearer token.

    Comparison uses ``hmac.compare_digest``. An empty expected token rejects
    every request, so a missing ``INBOX_TOKEN`` fails closed.
    """
    provided = extract_bearer(header).encode("utf-8")
    if not expected:
        hmac.compare_digest(provided, b"")
        return False
    return hmac.compare_digest(provided, expected.encode("utf-8"))
