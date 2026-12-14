import base64
from typing import Optional, Union
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from pydantic import SecretStr
from src.backend.app.config import settings

DEFAULT_SALT = b"docusage-secure-vault-salt-2026!"
_DEV_FALLBACK_SECRET = "docusage-master-encryption-key-32bytes-secret!"
_FERNET_INSTANCE: Optional[Fernet] = None


class CredentialDecryptionError(Exception):
    """Raised when an encrypted credential cannot be decrypted or is tampered."""


def _unwrap_secret(value: Union[SecretStr, str, None]) -> str:
    if isinstance(value, SecretStr):
        return value.get_secret_value()
    return value or ""


def get_fernet_cipher() -> Fernet:
    global _FERNET_INSTANCE
    if _FERNET_INSTANCE is None:
        docusage_env = (settings.docusage_env or "development").lower()
        secret = _unwrap_secret(settings.secret_key)
        if not secret:
            if docusage_env not in ("development", "test"):
                raise RuntimeError("SECRET_KEY environment variable must be set in production mode!")
            secret = _DEV_FALLBACK_SECRET
        hkdf = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=DEFAULT_SALT,
            info=b"docusage-fernet-key-v1",
        )
        key_32 = hkdf.derive(secret.encode("utf-8"))
        url_safe_key = base64.urlsafe_b64encode(key_32)
        _FERNET_INSTANCE = Fernet(url_safe_key)
    return _FERNET_INSTANCE


def encrypt_api_key(raw_key: str) -> str:
    if not raw_key or not raw_key.strip():
        return ""
    cipher = get_fernet_cipher()
    encrypted_bytes = cipher.encrypt(raw_key.strip().encode("utf-8"))
    return encrypted_bytes.decode("utf-8")


def decrypt_api_key(encrypted_key: str) -> str:
    if not encrypted_key or not encrypted_key.strip():
        return ""
    cipher = get_fernet_cipher()
    try:
        decrypted_bytes = cipher.decrypt(encrypted_key.strip().encode("utf-8"))
        return decrypted_bytes.decode("utf-8")
    except InvalidToken as exc:
        raise CredentialDecryptionError("Failed to decrypt API key: invalid or tampered token") from exc
    except Exception as exc:
        raise CredentialDecryptionError("Failed to decrypt API key") from exc

def mask_api_key(raw_key: str) -> str:
    if not raw_key or len(raw_key) < 6:
        return "••••••••" if raw_key else ""
    prefix = raw_key[:7] if raw_key.startswith("sk-") else raw_key[:3]
    suffix = raw_key[-4:]
    return f"{prefix}••••••••{suffix}"
