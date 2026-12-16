import threading
from typing import Any, Dict, Optional

import jwt
from jwt import PyJWKClient, PyJWKClientError

from src.backend.app.config import settings

_jwks_lock = threading.Lock()
_jwks_client_cache: Dict[str, Any] = {"url": "", "ttl": 0, "client": None}


class ClerkTokenError(ValueError):
    """Raised when a Clerk session token is missing, invalid, or cannot be verified."""


def get_clerk_jwks_url() -> str:
    """Resolve the Clerk JWKS URL from explicit setting or CLERK_ISSUER."""
    explicit = (settings.clerk_jwks_url or "").strip()
    if explicit:
        return explicit
    issuer = (settings.clerk_issuer or "").strip().rstrip("/")
    if not issuer:
        return ""
    return f"{issuer}/.well-known/jwks.json"


def _get_jwks_client(jwks_url: str) -> PyJWKClient:
    ttl = max(60, int(settings.clerk_jwks_cache_ttl_seconds or 3600))
    with _jwks_lock:
        cached_client = _jwks_client_cache.get("client")
        if (
            cached_client is not None
            and _jwks_client_cache.get("url") == jwks_url
            and _jwks_client_cache.get("ttl") == ttl
        ):
            return cached_client
        client = PyJWKClient(
            jwks_url,
            cache_keys=True,
            max_cached_keys=16,
            lifespan=ttl,
            timeout=5,
        )
        _jwks_client_cache["url"] = jwks_url
        _jwks_client_cache["ttl"] = ttl
        _jwks_client_cache["client"] = client
        return client


def reset_jwks_client_cache() -> None:
    """Clear cached PyJWKClient (useful for tests)."""
    with _jwks_lock:
        _jwks_client_cache["url"] = ""
        _jwks_client_cache["ttl"] = 0
        _jwks_client_cache["client"] = None


def verify_clerk_token(token: str) -> Dict[str, Any]:
    """Verify a Clerk RS256 session JWT against Clerk's JWKS, issuer, and authorized parties.

    Fails closed when issuer/JWKS configuration is missing, JWKS cannot be fetched,
    or any required claim/signature check fails.
    """
    if not token or not token.strip():
        raise ClerkTokenError("Missing authentication token.")

    issuer = (settings.clerk_issuer or "").strip().rstrip("/")
    jwks_url = get_clerk_jwks_url()
    if not issuer or not jwks_url:
        raise ClerkTokenError("Clerk token verification is not configured (CLERK_ISSUER missing).")

    try:
        jwks_client = _get_jwks_client(jwks_url)
        signing_key = jwks_client.get_signing_key_from_jwt(token)
    except (PyJWKClientError, jwt.PyJWTError, Exception) as exc:
        raise ClerkTokenError("Unable to verify token signing key.") from exc

    audience = (settings.clerk_audience or "").strip() or None
    decode_kwargs: Dict[str, Any] = {
        "algorithms": ["RS256"],
        "issuer": issuer,
        "leeway": 5,
        "options": {
            "require": ["exp", "iat", "sub", "iss"],
            "verify_signature": True,
            "verify_exp": True,
            "verify_nbf": True,
            "verify_iat": True,
            "verify_iss": True,
            "verify_aud": bool(audience),
        },
    }
    if audience:
        decode_kwargs["audience"] = audience

    try:
        payload = jwt.decode(token, signing_key.key, **decode_kwargs)
    except (jwt.PyJWTError, Exception) as exc:
        raise ClerkTokenError("Invalid or expired authentication token.") from exc

    sub = str(payload.get("sub") or "").strip()
    if not sub:
        raise ClerkTokenError("Token is missing subject claim.")

    allowed_azp_raw = (settings.clerk_authorized_parties or "").strip()
    if allowed_azp_raw:
        allowed_azp = {part.strip().rstrip("/") for part in allowed_azp_raw.split(",") if part.strip()}
        azp = str(payload.get("azp") or "").strip().rstrip("/")
        if not azp or azp not in allowed_azp:
            raise ClerkTokenError("Token authorized party (azp) is not permitted.")

    return payload
