"""Domain-separated tunnel registration credential. Never transmit SECRET_KEY."""
import hashlib
import hmac


def derive_registration_key(secret_key: str) -> str:
    if not isinstance(secret_key, str) or not secret_key:
        raise ValueError("SECRET_KEY must be a non-empty string")
    return hmac.new(
        secret_key.encode("utf-8"),
        b"StoreLimitless:cloudflare-tunnel-registration:v1",
        hashlib.sha256,
    ).hexdigest()
