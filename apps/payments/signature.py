"""HMAC-SHA256 webhook signatures, in the style of Stripe.

The provider and we share a secret. For each webhook the provider sends:

    X-Payment-Signature: t=<unix timestamp>,v1=<hex HMAC-SHA256(secret, "<t>.<raw body>")>

We recompute the HMAC over the exact raw bytes we received. A match proves
the request came from someone who knows the secret and that the body was not
changed. Including the timestamp in the signed data, and rejecting old
timestamps, stops an attacker from re-sending (replaying) a captured request
later. Several v1 values are accepted so the secret can be rotated.
"""

import hashlib
import hmac
import time

SIGNATURE_HEADER = "HTTP_X_PAYMENT_SIGNATURE"


class SignatureError(Exception):
    pass


def compute_signature(secret: str, timestamp: int, payload: bytes) -> str:
    signed_payload = f"{timestamp}.".encode() + payload
    return hmac.new(secret.encode(), signed_payload, hashlib.sha256).hexdigest()


def build_signature_header(secret: str, payload: bytes, timestamp: int | None = None) -> str:
    timestamp = int(time.time()) if timestamp is None else timestamp
    return f"t={timestamp},v1={compute_signature(secret, timestamp, payload)}"


def verify_signature(*, header: str, payload: bytes, secret: str, tolerance_seconds: int, now: int | None = None) -> int:
    """Return the signed timestamp, or raise SignatureError."""
    timestamp, signatures = None, []
    for part in (header or "").split(","):
        key, _, value = part.strip().partition("=")
        if key == "t" and value.isdigit():
            timestamp = int(value)
        elif key == "v1" and value:
            signatures.append(value)
    if timestamp is None or not signatures:
        raise SignatureError("Missing or malformed signature header.")

    now = int(time.time()) if now is None else now
    if abs(now - timestamp) > tolerance_seconds:
        raise SignatureError("Timestamp outside the tolerance window.")

    expected = compute_signature(secret, timestamp, payload)
    # compare_digest takes the same time whether the first or last character differs,
    # so an attacker can't guess the signature byte by byte from response times.
    if not any(hmac.compare_digest(expected, signature) for signature in signatures):
        raise SignatureError("Signature does not match.")
    return timestamp
