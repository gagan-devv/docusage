import ipaddress
import os
import socket
import httpx
from typing import Dict, Any, List, Optional, Union
from urllib.parse import urlparse
from src.backend.app.config import settings
from src.backend.app.utils.db import get_db_connection, get_guarded_cursor, release_db_connection
from src.backend.app.utils.security import encrypt_api_key, decrypt_api_key, mask_api_key
from src.backend.app.services.rate_limiter import FundingMode, resolve_funding_mode

SUPPORTED_PROVIDERS = [
    {
        "id": "openai",
        "name": "OpenAI",
        "requires_api_key": True,
        "llm_models": ["gpt-4o", "gpt-4o-mini", "gpt-4-turbo", "gpt-3.5-turbo"],
        "embedding_models": ["text-embedding-3-small", "text-embedding-3-large", "text-embedding-ada-002"],
    },
    {
        "id": "anthropic",
        "name": "Anthropic",
        "requires_api_key": True,
        "llm_models": ["claude-3-5-sonnet-20241022", "claude-3-5-haiku-20241022", "claude-3-opus-20240229"],
        "embedding_models": ["sentence-transformers/all-mpnet-base-v2"],
    },
    {
        "id": "gemini",
        "name": "Google Gemini",
        "requires_api_key": True,
        "llm_models": [
            "gemini-3.8-flash",
            "gemini-3.1-flash-lite",
            "gemini-1.5-pro",
            "gemini-1.5-flash",
            "gemini-2.0-flash-exp",
        ],
        "embedding_models": [
            "gemini-embedding-001",
            "sentence-transformers/all-mpnet-base-v2",
        ],
    },
    {
        "id": "ollama",
        "name": "Ollama (Local)",
        "requires_api_key": False,
        "llm_models": ["llama3.2", "llama3.1", "mistral", "qwen2.5", "codellama"],
        "embedding_models": ["nomic-embed-text", "mxbai-embed-large", "all-minilm"],
    },
    {
        "id": "local",
        "name": "SentenceTransformers (Offline Baseline)",
        "requires_api_key": False,
        "llm_models": ["rule-based-auditor"],
        "embedding_models": ["sentence-transformers/all-mpnet-base-v2", "sentence-transformers/all-MiniLM-L6-v2"],
    },
]

_PROVIDER_MAP = {p["id"]: p for p in SUPPORTED_PROVIDERS}
_ALLOWED_PROVIDER_IDS = set(_PROVIDER_MAP.keys())

_PLATFORM_KEY_ENV_VARS: Dict[str, tuple[str, ...]] = {
    "openai": ("OPENAI_API_KEY",),
    "anthropic": ("ANTHROPIC_API_KEY",),
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "local": ("HF_TOKEN",),
}


def get_platform_api_key(provider: str) -> str:
    """Return the server-side platform API key for the given provider, or '' if unset."""
    normalized = (provider or "").strip().lower()
    for env_var in _PLATFORM_KEY_ENV_VARS.get(normalized, ()):
        setting_val = getattr(settings, env_var.lower(), None)
        if setting_val is not None:
            raw = setting_val.get_secret_value() if hasattr(setting_val, "get_secret_value") else str(setting_val)
            if raw.strip():
                return raw.strip()
        env_val = os.environ.get(env_var, "").strip()
        if env_val:
            return env_val
    return ""


def _has_platform_api_key(provider: str) -> bool:
    """Return True if a platform-level API key is configured for the cloud provider."""
    return bool(get_platform_api_key(provider))


def evaluate_provider_readiness(
    provider: str,
    has_api_key: bool,
    ollama_base_url: Optional[str] = None,
    funding_mode: Optional[Union[FundingMode, str]] = None,
) -> Dict[str, Any]:
    """Compute non-secret readiness state for the configured LLM provider."""
    normalized = (provider or "").strip().lower()
    meta = _PROVIDER_MAP.get(normalized)
    if not meta:
        return {
            "is_configured": False,
            "missing_credentials": True,
            "status_label": "Not Configured",
            "status_reason": f"Unsupported provider: {provider}",
        }

    if meta.get("requires_api_key"):
        if has_api_key:
            return {
                "is_configured": True,
                "missing_credentials": False,
                "status_label": "Ready",
                "status_reason": None,
            }
        raw_mode = (
            funding_mode.value
            if isinstance(funding_mode, FundingMode)
            else funding_mode
        )
        effective_mode = str(
            raw_mode or resolve_funding_mode(provider=normalized, has_api_key=has_api_key).value
        ).strip().lower()
        if effective_mode == FundingMode.PLATFORM.value and _has_platform_api_key(normalized):
            return {
                "is_configured": True,
                "missing_credentials": False,
                "status_label": "Ready",
                "status_reason": None,
            }
        return {
            "is_configured": False,
            "missing_credentials": True,
            "status_label": "Missing API Key",
            "status_reason": f"{meta['name']} API key is required. Configure credentials in Settings.",
        }

    if normalized == "ollama":
        effective_url = (ollama_base_url or get_ollama_base_url() or "").strip()
        if not effective_url or not is_safe_ollama_url(effective_url):
            return {
                "is_configured": False,
                "missing_credentials": False,
                "status_label": "Invalid URL",
                "status_reason": "Ollama base URL is missing or disallowed.",
            }

    return {
        "is_configured": True,
        "missing_credentials": False,
        "status_label": "Ready",
        "status_reason": None,
    }


def _is_blocked_ip(ip: Union[ipaddress.IPv4Address, ipaddress.IPv6Address]) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def _matches_configured_ollama(hostname: str, port: int) -> bool:
    configured_raw = (settings.ollama_base_url or "http://localhost:11434").strip()
    configured = urlparse(configured_raw)
    configured_host = (configured.hostname or "").lower().strip().rstrip(".")
    if not configured_host:
        return False
    configured_port = configured.port or (443 if configured.scheme == "https" else 80)
    return hostname == configured_host and port == configured_port


def is_safe_ollama_url(url: str) -> bool:
    if not url or not isinstance(url, str):
        return False
    try:
        parsed = urlparse(url.strip())
        if parsed.scheme not in ("http", "https"):
            return False
        if parsed.username is not None or parsed.password is not None:
            return False
        hostname = (parsed.hostname or "").lower().strip().rstrip(".")
        if not hostname:
            return False
        if hostname in ("metadata.google.internal", "instance-data"):
            return False
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        if _matches_configured_ollama(hostname, port):
            return True
        try:
            ip = ipaddress.ip_address(hostname)
            return not _is_blocked_ip(ip)
        except ValueError:
            pass

        addr_info = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
        if not addr_info:
            return False
        for entry in addr_info:
            ip_str = entry[4][0].split("%")[0]
            ip = ipaddress.ip_address(ip_str)
            if _is_blocked_ip(ip):
                return False
        return True
    except Exception:
        return False


def get_ollama_base_url() -> str:
    configured_url = (settings.ollama_base_url or "").strip()
    if configured_url and is_safe_ollama_url(configured_url):
        return configured_url
    return "http://localhost:11434"


async def fetch_ollama_tags(base_url: Optional[str] = None) -> List[Dict[str, Any]]:
    raw_base = (base_url or get_ollama_base_url()).strip()
    if not is_safe_ollama_url(raw_base):
        return []

    url = raw_base.rstrip("/") + "/api/tags"
    urls_to_try = [url]
    if "localhost" in url:
        urls_to_try.append(url.replace("localhost", "host.docker.internal"))

    for target_url in urls_to_try:
        try:
            async with httpx.AsyncClient(timeout=3.0, follow_redirects=False) as client:
                resp = await client.get(target_url)
                if resp.status_code == 200:
                    data = resp.json()
                    models = data.get("models", [])
                    return [
                        {
                            "name": m.get("name"),
                            "size": m.get("size"),
                            "digest": m.get("digest", "")[:12],
                        }
                        for m in models
                    ]
        except Exception:
            continue
    return []


async def save_provider_setting(
    provider: str,
    selected_llm: str,
    selected_embedding: str,
    api_key: Optional[str] = None,
    ollama_base_url: Optional[str] = None,
    org_id: Optional[str] = None,
) -> Dict[str, Any]:
    if provider not in _ALLOWED_PROVIDER_IDS:
        raise ValueError(f"Unsupported provider: {provider}")
    if ollama_base_url is not None and not is_safe_ollama_url(ollama_base_url):
        raise ValueError("Disallowed Ollama base URL host or scheme")

    conn = get_db_connection()
    try:
        cursor = get_guarded_cursor(conn)
        clear_key = api_key is not None and api_key.strip() == ""
        encrypted = encrypt_api_key(api_key) if (api_key is not None and not clear_key) else None
        target_ollama_url = ollama_base_url or get_ollama_base_url()

        # Deactivate previous active settings for this workspace only
        if org_id:
            cursor.execute("UPDATE user_settings SET is_active = FALSE WHERE org_id = %s", (str(org_id),))
        else:
            cursor.execute("UPDATE user_settings SET is_active = FALSE WHERE org_id IS NULL")

        if api_key is None:
            on_conflict_key_sql = "COALESCE(EXCLUDED.encrypted_api_key, user_settings.encrypted_api_key)"
        else:
            on_conflict_key_sql = "EXCLUDED.encrypted_api_key"

        cursor.execute(
            f"""
            INSERT INTO user_settings (org_id, provider, selected_llm, selected_embedding, encrypted_api_key, ollama_base_url, is_active, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, TRUE, NOW())
            ON CONFLICT (org_id, provider)
            DO UPDATE SET 
                selected_llm = EXCLUDED.selected_llm,
                selected_embedding = EXCLUDED.selected_embedding,
                encrypted_api_key = {on_conflict_key_sql},
                ollama_base_url = EXCLUDED.ollama_base_url,
                is_active = TRUE,
                updated_at = NOW()
            RETURNING id, provider, selected_llm, selected_embedding, encrypted_api_key, ollama_base_url, is_active, updated_at
            """,
            (str(org_id) if org_id else None, provider, selected_llm, selected_embedding, encrypted, target_ollama_url),
        )
        row = cursor.fetchone()
        conn.commit()
        cursor.close()

        decrypted = decrypt_api_key(row[4]) if row[4] else ""
        has_key = bool(decrypted)
        funding_mode = resolve_funding_mode(provider=row[1], has_api_key=has_key).value
        readiness = evaluate_provider_readiness(
            provider=row[1],
            has_api_key=has_key,
            ollama_base_url=row[5],
            funding_mode=funding_mode,
        )
        return {
            "id": row[0],
            "provider": row[1],
            "selected_llm": row[2],
            "selected_embedding": row[3],
            "api_key_masked": mask_api_key(decrypted),
            "has_api_key": has_key,
            "funding_mode": funding_mode,
            "ollama_base_url": row[5],
            "is_active": row[6],
            "updated_at": row[7].isoformat() if row[7] else None,
            **readiness,
        }
    finally:
        release_db_connection(conn)


def get_active_decrypted_api_key(org_id: Optional[str] = None) -> str:
    """Fetch and decrypt the API key for the active user_settings row (optionally scoped by org_id)."""
    conn = get_db_connection()
    try:
        cursor = get_guarded_cursor(conn)
        if org_id:
            cursor.execute(
                "SELECT encrypted_api_key FROM user_settings WHERE org_id = %s AND is_active = TRUE LIMIT 1",
                (str(org_id),),
            )
        else:
            cursor.execute(
                "SELECT encrypted_api_key FROM user_settings WHERE is_active = TRUE LIMIT 1"
            )
        row = cursor.fetchone()
        cursor.close()
        if not row or not row[0]:
            return ""
        return decrypt_api_key(row[0])
    finally:
        release_db_connection(conn)

async def get_active_setting(org_id: Optional[str] = None) -> Dict[str, Any]:
    conn = get_db_connection()
    try:
        cursor = get_guarded_cursor(conn)
        if org_id:
            cursor.execute(
                "SELECT id, provider, selected_llm, selected_embedding, encrypted_api_key, ollama_base_url, is_active, updated_at FROM user_settings WHERE org_id = %s AND is_active = TRUE LIMIT 1",
                (str(org_id),),
            )
        else:
            cursor.execute(
                "SELECT id, provider, selected_llm, selected_embedding, encrypted_api_key, ollama_base_url, is_active, updated_at FROM user_settings WHERE org_id IS NULL AND is_active = TRUE LIMIT 1"
            )
        row = cursor.fetchone()
        cursor.close()

        if not row:
            default_ollama_url = get_ollama_base_url()
            funding_mode = resolve_funding_mode(provider="local", has_api_key=False).value
            readiness = evaluate_provider_readiness(
                provider="local",
                has_api_key=False,
                ollama_base_url=default_ollama_url,
                funding_mode=funding_mode,
            )
            return {
                "id": 0,
                "provider": "local",
                "selected_llm": "rule-based-auditor",
                "selected_embedding": "sentence-transformers/all-mpnet-base-v2",
                "api_key_masked": "",
                "has_api_key": False,
                "funding_mode": funding_mode,
                "ollama_base_url": default_ollama_url,
                "is_active": True,
                "updated_at": None,
                **readiness,
            }

        decrypted = decrypt_api_key(row[4]) if row[4] else ""
        has_key = bool(decrypted)
        funding_mode = resolve_funding_mode(provider=row[1], has_api_key=has_key).value
        readiness = evaluate_provider_readiness(
            provider=row[1],
            has_api_key=has_key,
            ollama_base_url=row[5],
            funding_mode=funding_mode,
        )
        return {
            "id": row[0],
            "provider": row[1],
            "selected_llm": row[2],
            "selected_embedding": row[3],
            "api_key_masked": mask_api_key(decrypted),
            "has_api_key": has_key,
            "funding_mode": funding_mode,
            "ollama_base_url": row[5],
            "is_active": row[6],
            "updated_at": row[7].isoformat() if row[7] else None,
            **readiness,
        }
    finally:
        release_db_connection(conn)


async def delete_provider_settings(org_id: Optional[str] = None) -> int:
    """Delete all stored provider settings and encrypted credentials for an org workspace."""
    conn = get_db_connection()
    try:
        cursor = get_guarded_cursor(conn)
        if org_id:
            cursor.execute("DELETE FROM user_settings WHERE org_id = %s", (str(org_id),))
        else:
            cursor.execute("DELETE FROM user_settings WHERE org_id IS NULL")
        deleted = getattr(cursor, "rowcount", 0) or 0
        conn.commit()
        cursor.close()
        return deleted
    except Exception:
        conn.rollback()
        raise
    finally:
        release_db_connection(conn)
