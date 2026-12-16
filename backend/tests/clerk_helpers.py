from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Dict, Optional

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

import src.backend.app.config as config_mod
import src.backend.app.utils.jwt as jwt_mod

TEST_CLERK_ISSUER = "https://clerk.test.docusage.local"
TEST_CLERK_AZP = "http://localhost:3000"

_PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_PUBLIC_KEY = _PRIVATE_KEY.public_key()


def mint_clerk_token(
    sub: str = "user_test_default",
    email: Optional[str] = "user@example.com",
    name: Optional[str] = "Test User",
    issuer: str = TEST_CLERK_ISSUER,
    azp: Optional[str] = TEST_CLERK_AZP,
    expires_delta: Optional[timedelta] = None,
    algorithm: str = "RS256",
    kid: str = "test-kid-1",
    private_key: Any = None,
) -> str:
    now = datetime.now(timezone.utc)
    exp = now + (expires_delta if expires_delta is not None else timedelta(minutes=5))
    payload: Dict[str, Any] = {
        "sub": sub,
        "iss": issuer,
        "iat": int(now.timestamp()),
        "nbf": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    if azp is not None:
        payload["azp"] = azp
    if email is not None:
        payload["email"] = email
    if name is not None:
        payload["name"] = name

    key = private_key or _PRIVATE_KEY
    return jwt.encode(payload, key, algorithm=algorithm, headers={"kid": kid})


def configure_clerk_jwks_mock(monkeypatch) -> None:
    jwt_mod.reset_jwks_client_cache()
    monkeypatch.setattr(config_mod.settings, "clerk_issuer", TEST_CLERK_ISSUER)
    monkeypatch.setattr(config_mod.settings, "clerk_jwks_url", f"{TEST_CLERK_ISSUER}/.well-known/jwks.json")
    monkeypatch.setattr(config_mod.settings, "clerk_authorized_parties", TEST_CLERK_AZP)
    monkeypatch.setattr(config_mod.settings, "clerk_audience", "")

    class _FakeJWKClient:
        def __init__(self, *args, **kwargs):
            pass

        def get_signing_key_from_jwt(self, token: str):
            return SimpleNamespace(key=_PUBLIC_KEY)

    monkeypatch.setattr(jwt_mod, "PyJWKClient", _FakeJWKClient)
