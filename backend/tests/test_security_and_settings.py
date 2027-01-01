import pytest
from fastapi.testclient import TestClient
from unittest.mock import patch, AsyncMock
from src.backend.app.main import app
from src.backend.app.utils.security import encrypt_api_key, decrypt_api_key, mask_api_key

from src.backend.app.services.rbac import CurrentUser
from tests.clerk_helpers import configure_clerk_jwks_mock, mint_clerk_token
from tests.fakes import FakePGConnection


@pytest.fixture(autouse=True)
def _mock_auth_active_user_db(monkeypatch):
    configure_clerk_jwks_mock(monkeypatch)

    async def _fake_resolve(clerk_id: str, email=None, name=None, active_org_id=None):
        if clerk_id == "clerk_admin":
            return CurrentUser(
                id="00000000-0000-0000-0000-000000000001",
                email="admin@example.com",
                name="Admin User",
                org_id="11111111-1111-1111-1111-111111111111",
                role="Partner",
                priority=100,
                is_admin=True,
            )
        return CurrentUser(
            id="00000000-0000-0000-0000-000000000002",
            email="associate@example.com",
            name="Associate User",
            org_id="11111111-1111-1111-1111-111111111111",
            role="Associate",
            priority=30,
            is_admin=False,
        )

    monkeypatch.setattr("src.backend.app.routes.auth.resolve_or_provision_clerk_user", _fake_resolve)


client = TestClient(app)

ADMIN_TOKEN = mint_clerk_token(sub="clerk_admin", email="admin@example.com")
ADMIN_HEADERS = {"Authorization": f"Bearer {ADMIN_TOKEN}"}

USER_TOKEN = mint_clerk_token(sub="clerk_user", email="associate@example.com")
USER_HEADERS = {"Authorization": f"Bearer {USER_TOKEN}"}

def test_fernet_encryption_and_masking():
    raw_key = "sk-proj-1234567890abcdefghijklmnopqrstuvwxyz"
    encrypted = encrypt_api_key(raw_key)
    assert encrypted != raw_key
    assert len(encrypted) > 20

    decrypted = decrypt_api_key(encrypted)
    assert decrypted == raw_key

    masked = mask_api_key(raw_key)
    assert masked.startswith("sk-proj")
    assert masked.endswith("wxyz")
    assert "••••••••" in masked

def test_empty_key_encryption():
    assert encrypt_api_key("") == ""
    assert decrypt_api_key("") == ""
    assert mask_api_key("") == ""

def test_get_providers_endpoint():
    # Unauthenticated request must return 401 Unauthorized
    unauth = client.get("/settings/providers")
    assert unauth.status_code == 401

    # Authenticated request succeeds
    response = client.get("/settings/providers", headers=ADMIN_HEADERS)
    assert response.status_code == 200
    data = response.json()
    assert "providers" in data
    provider_ids = [p["id"] for p in data["providers"]]
    assert "openai" in provider_ids
    assert "ollama" in provider_ids
    assert "anthropic" in provider_ids

@patch("src.backend.app.routes.settings.fetch_ollama_tags", new_callable=AsyncMock)
def test_get_ollama_models_endpoint(mock_tags):
    mock_tags.return_value = [
        {"name": "llama3.2", "size": 2000000000, "digest": "a1b2c3d4e5f6"},
        {"name": "nomic-embed-text", "size": 500000000, "digest": "f6e5d4c3b2a1"},
    ]
    # Unauthenticated request must return 401
    unauth = client.get("/settings/ollama/models")
    assert unauth.status_code == 401

    # Non-admin user gets 403 Forbidden
    forbidden = client.get("/settings/ollama/models", headers=USER_HEADERS)
    assert forbidden.status_code == 403

    # Admin user succeeds
    response = client.get("/settings/ollama/models", headers=ADMIN_HEADERS)
    assert response.status_code == 200
    data = response.json()
    assert data["connected"] is True
    assert len(data["models"]) == 2
    assert data["models"][0]["name"] == "llama3.2"

@patch("src.backend.app.routes.settings.save_provider_setting", new_callable=AsyncMock)
def test_post_settings_endpoint(mock_save):
    mock_save.return_value = {
        "id": 1,
        "provider": "openai",
        "selected_llm": "gpt-4o",
        "selected_embedding": "text-embedding-3-small",
        "api_key_masked": "sk-proj••••••••89ab",
        "has_api_key": True,
        "ollama_base_url": "http://localhost:11434",
        "is_active": True,
        "updated_at": "2026-08-30T22:00:00",
    }
    payload = {
        "provider": "openai",
        "selected_llm": "gpt-4o",
        "selected_embedding": "text-embedding-3-small",
        "api_key": "sk-proj-secret12389ab",
    }
    # Unauthenticated request must return 401
    unauth = client.post("/settings/", json=payload)
    assert unauth.status_code == 401

    # Non-admin user gets 403
    forbidden = client.post("/settings/", json=payload, headers=USER_HEADERS)
    assert forbidden.status_code == 403

    # Admin user succeeds
    response = client.post("/settings/", json=payload, headers=ADMIN_HEADERS)
    assert response.status_code == 200
    data = response.json()
    assert data["provider"] == "openai"
    assert data["api_key_masked"] == "sk-proj••••••••89ab"

def test_ollama_ssrf_rejection():
    # Attempting to query cloud metadata endpoint must be blocked by SSRF filter
    resp = client.get(
        "/settings/ollama/models?url=http://169.254.169.254/latest/meta-data",
        headers=ADMIN_HEADERS
    )
    assert resp.status_code == 400
    assert "Disallowed Ollama base URL host" in resp.json()["detail"]


def test_secrets_loaded_from_settings_fail_closed_outside_dev(monkeypatch):
    import src.backend.app.config as config_mod
    import src.backend.app.utils.security as sec_mod
    import src.backend.app.utils.jwt as jwt_mod
    from pydantic import SecretStr

    # 1. Fail closed outside development/test when secret_key is missing, and fail closed when clerk_issuer is missing
    for env_name in ("production", "staging"):
        monkeypatch.setattr(config_mod.settings, "docusage_env", env_name)
        monkeypatch.setattr(config_mod.settings, "secret_key", SecretStr(""))
        monkeypatch.setattr(config_mod.settings, "clerk_issuer", "")
        monkeypatch.setattr(config_mod.settings, "clerk_jwks_url", "")
        monkeypatch.setattr(sec_mod, "_FERNET_INSTANCE", None)

        with pytest.raises(RuntimeError):
            sec_mod.get_fernet_cipher()
        with pytest.raises(jwt_mod.ClerkTokenError):
            jwt_mod.verify_clerk_token("some.jwt.token")

    # 2. HKDF preserves entropy beyond 32 bytes (two >32-byte secrets with identical 32-byte prefix produce distinct ciphers)
    prefix_32 = "a" * 32
    monkeypatch.setattr(config_mod.settings, "docusage_env", "production")
    monkeypatch.setattr(config_mod.settings, "secret_key", SecretStr(prefix_32 + "-suffix-one"))
    monkeypatch.setattr(sec_mod, "_FERNET_INSTANCE", None)
    ct1 = sec_mod.encrypt_api_key("sk-test-entropy-check")

    monkeypatch.setattr(config_mod.settings, "secret_key", SecretStr(prefix_32 + "-suffix-two"))
    monkeypatch.setattr(sec_mod, "_FERNET_INSTANCE", None)
    with pytest.raises(sec_mod.CredentialDecryptionError):
        sec_mod.decrypt_api_key(ct1)


def test_decrypt_api_key_raises_on_tampered_ciphertext():
    from src.backend.app.utils.security import CredentialDecryptionError

    encrypted = encrypt_api_key("sk-valid-key-123456")
    # Tamper with ciphertext
    tampered = encrypted[:-4] + ("AAAA" if encrypted[-4:] != "AAAA" else "BBBB")
    with pytest.raises(CredentialDecryptionError):
        decrypt_api_key(tampered)

    with pytest.raises(CredentialDecryptionError):
        decrypt_api_key("not-a-valid-fernet-token")


def test_ssrf_blocks_rfc1918_dns_rebind_and_ipv4_mapped_ipv6(monkeypatch):
    import socket
    from src.backend.app.services.provider_manager import is_safe_ollama_url

    # RFC1918, loopback (non-configured port), link-local, multicast, unspecified, credentials in URL
    blocked_urls = [
        "http://10.0.0.1:11434",
        "http://172.16.0.10:11434",
        "http://192.168.1.50:11434",
        "http://127.0.0.1:8080",
        "http://[::1]:8080",
        "http://[::ffff:127.0.0.1]:11434",
        "http://[::ffff:169.254.169.254]/latest/meta-data",
        "http://[::ffff:10.0.0.1]:11434",
        "http://0.0.0.0:11434",
        "http://user:pass@ollama.example.com:11434",
        "file:///etc/passwd",
    ]
    for bad_url in blocked_urls:
        assert is_safe_ollama_url(bad_url) is False, f"Expected {bad_url} to be blocked"

    # Configured settings.ollama_base_url host/port is allowed
    assert is_safe_ollama_url("http://localhost:11434") is True

    # DNS rebinding: hostname resolves to RFC1918 IP -> must be blocked
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, *args, **kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.100.5", 11434))
        ],
    )
    assert is_safe_ollama_url("http://rebind.attacker.example:11434") is False

    # Public DNS IP -> allowed
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, *args, **kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 11434))
        ],
    )
    assert is_safe_ollama_url("http://ollama.public.example:11434") is True

    # Endpoint enforcement on GET /settings/ollama/models
    resp_get = client.get(
        "/settings/ollama/models?url=http://[::ffff:10.0.0.1]:11434",
        headers=ADMIN_HEADERS,
    )
    assert resp_get.status_code == 400

    # Endpoint enforcement on POST /settings/
    resp_post = client.post(
        "/settings/",
        json={
            "provider": "ollama",
            "selected_llm": "llama3.2",
            "selected_embedding": "nomic-embed-text",
            "ollama_base_url": "http://192.168.1.50:11434",
        },
        headers=ADMIN_HEADERS,
    )
    assert resp_post.status_code == 400


@pytest.mark.anyio
async def test_save_provider_setting_validates_provider_and_allows_clearing_key(monkeypatch):
    from unittest.mock import MagicMock
    from datetime import datetime, timezone
    import src.backend.app.services.provider_manager as pm_mod

    # 1. Unknown provider raises ValueError
    with pytest.raises(ValueError, match="Unsupported provider"):
        await pm_mod.save_provider_setting(
            provider="unknown_provider",
            selected_llm="gpt-4o",
            selected_embedding="text-embedding-3-small",
            api_key="sk-123",
        )

    # 2. Clearing stored key when api_key == "" must NOT use COALESCE to keep old key
    executed_queries = []
    mock_cursor = MagicMock()

    def fake_execute(sql, params=None):
        executed_queries.append((sql, params))

    mock_cursor.execute.side_effect = fake_execute
    mock_cursor.fetchone.return_value = (
        1,
        "openai",
        "gpt-4o",
        "text-embedding-3-small",
        None,
        "http://localhost:11434",
        True,
        datetime.now(timezone.utc),
    )
    mock_conn = MagicMock()
    mock_conn.cursor.return_value = mock_cursor

    monkeypatch.setattr(pm_mod, "get_db_connection", lambda: mock_conn)
    monkeypatch.setattr(pm_mod, "release_db_connection", lambda conn: None)

    result = await pm_mod.save_provider_setting(
        provider="openai",
        selected_llm="gpt-4o",
        selected_embedding="text-embedding-3-small",
        api_key="",
    )
    assert result["has_api_key"] is False
    assert result["api_key_masked"] == ""

    insert_sql, insert_params = executed_queries[1]
    assert "COALESCE" not in insert_sql
    assert insert_params[4] is None

    # 3. POST /settings/ maps ValueError to 400 and never leaks raw str(e) on 500
    resp_invalid = client.post(
        "/settings/",
        json={
            "provider": "nonexistent",
            "selected_llm": "x",
            "selected_embedding": "y",
        },
        headers=ADMIN_HEADERS,
    )
    assert resp_invalid.status_code == 400

    with patch(
        "src.backend.app.routes.settings.save_provider_setting",
        new_callable=AsyncMock,
        side_effect=RuntimeError("sensitive internal db connection string"),
    ):
        resp_500 = client.post(
            "/settings/",
            json={
                "provider": "openai",
                "selected_llm": "gpt-4o",
                "selected_embedding": "text-embedding-3-small",
            },
            headers=ADMIN_HEADERS,
        )
        assert resp_500.status_code == 500
        assert "sensitive internal db connection string" not in resp_500.json()["detail"]


@pytest.mark.anyio
async def test_delete_settings_endpoint_and_service(monkeypatch):
    from unittest.mock import MagicMock
    import src.backend.app.services.provider_manager as pm_mod

    # 1. Service deletes org-scoped user_settings rows
    executed = []
    mock_cursor = MagicMock()
    mock_cursor.rowcount = 1
    mock_cursor.execute.side_effect = lambda sql, params=None: executed.append((sql, params))
    mock_conn = MagicMock()
    mock_conn.cursor.return_value = mock_cursor
    monkeypatch.setattr(pm_mod, "get_db_connection", lambda: mock_conn)
    monkeypatch.setattr(pm_mod, "release_db_connection", lambda conn: None)

    deleted = await pm_mod.delete_provider_settings(org_id="11111111-1111-1111-1111-111111111111")
    assert deleted == 1
    assert "DELETE FROM user_settings WHERE org_id = %s" in executed[0][0]
    mock_conn.commit.assert_called_once()

    # 2. Route enforces auth/admin and returns 204
    assert client.delete("/settings/").status_code == 401
    assert client.delete("/settings/", headers=USER_HEADERS).status_code == 403

    with patch("src.backend.app.routes.settings.delete_provider_settings", new_callable=AsyncMock, return_value=1) as mock_del:
        resp = client.delete("/settings/", headers=ADMIN_HEADERS)
        assert resp.status_code == 204
        mock_del.assert_awaited_once_with(org_id="11111111-1111-1111-1111-111111111111")


