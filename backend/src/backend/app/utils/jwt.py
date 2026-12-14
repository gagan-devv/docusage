import uuid
import jwt
from datetime import datetime, timedelta, timezone
from typing import Dict, Any, Optional, Union
from pydantic import SecretStr
from src.backend.app.config import settings

JWT_ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 30
REFRESH_TOKEN_EXPIRE_DAYS = 7
_DEV_FALLBACK_JWT_SECRET = "docusage-dev-jwt-secret-only-for-local-development!"


def _unwrap_secret(value: Union[SecretStr, str, None]) -> str:
    if isinstance(value, SecretStr):
        return value.get_secret_value()
    return value or ""


def get_jwt_secret() -> str:
    """Resolve JWT signing secret from settings, failing closed outside dev/test."""
    secret = _unwrap_secret(settings.jwt_secret) or _unwrap_secret(settings.secret_key)
    if secret:
        return secret
    env = (settings.docusage_env or "development").lower()
    if env not in ("development", "test"):
        raise RuntimeError(
            "JWT_SECRET or SECRET_KEY environment variable must be set outside development/test mode!"
        )
    return _DEV_FALLBACK_JWT_SECRET

def create_access_token(
    user_id: str,
    email: str,
    org_id: str,
    role: str,
    priority: int,
    is_admin: bool = False,
    expires_delta: Optional[timedelta] = None,
) -> str:
    now = datetime.now(timezone.utc)
    expire = now + (expires_delta if expires_delta else timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES))
    
    payload: Dict[str, Any] = {
        "sub": str(user_id),
        "email": email,
        "org_id": str(org_id),
        "role": role,
        "priority": priority,
        "is_admin": is_admin,
        "type": "access",
        "iat": int(now.timestamp()),
        "exp": int(expire.timestamp()),
        "jti": str(uuid.uuid4()),
    }
    return jwt.encode(payload, get_jwt_secret(), algorithm=JWT_ALGORITHM)

def create_refresh_token(
    user_id: str,
    family_id: Optional[str] = None,
    expires_delta: Optional[timedelta] = None,
) -> Dict[str, Any]:
    now = datetime.now(timezone.utc)
    expire = now + (expires_delta if expires_delta else timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS))
    fam_id = family_id or str(uuid.uuid4())
    token_id = str(uuid.uuid4())

    payload: Dict[str, Any] = {
        "sub": str(user_id),
        "family_id": fam_id,
        "type": "refresh",
        "iat": int(now.timestamp()),
        "exp": int(expire.timestamp()),
        "jti": token_id,
    }
    encoded = jwt.encode(payload, get_jwt_secret(), algorithm=JWT_ALGORITHM)
    return {
        "token": encoded,
        "family_id": fam_id,
        "token_id": token_id,
        "expires_at": expire,
    }

def decode_token(token: str) -> Optional[Dict[str, Any]]:
    try:
        payload = jwt.decode(token, get_jwt_secret(), algorithms=[JWT_ALGORITHM])
        return payload
    except (jwt.PyJWTError, Exception):
        return None
