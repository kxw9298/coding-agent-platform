"""Webhook signature checks.

GitHub signs deliveries with ``X-Hub-Signature-256: sha256=<hex>``. Jira Cloud
webhooks registered with a secret use ``X-Hub-Signature: sha256=<hex>`` over
the raw body. Both are HMAC-SHA256, so one helper covers them.
"""

from __future__ import annotations

import hashlib
import hmac

_PREFIX = "sha256="


def verify_hmac_sha256(secret: bytes, body: bytes, header_value: str | None) -> bool:
    """Constant-time check of an ``sha256=<hex>`` signature header."""
    if not secret or not header_value or not header_value.startswith(_PREFIX):
        return False
    expected = hmac.new(secret, body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header_value[len(_PREFIX) :])
