import uuid
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver

from src.backend.agents.analyzer import (
    PROVIDER_NOT_CONFIGURED_REASON,
    ContractAnalysisEngine,
)
from src.backend.app.main import app
from src.backend.app.services.llm import HFInferenceService, ProviderNotConfiguredError
from src.backend.app.services.provider_manager import get_active_setting
from src.backend.app.services.rbac import CurrentUser
from tests.clerk_helpers import configure_clerk_jwks_mock, mint_clerk_token
from tests.fakes import FakePGConnection


@pytest.fixture(autouse=True)
def _mock_auth(monkeypatch):
    configure_clerk_jwks_mock(monkeypatch)

    async def _fake_resolve(clerk_id: str, email=None, name=None, active_org_id=None):
        return CurrentUser(
            id="00000000-0000-0000-0000-000000000001",
            email="admin@example.com",
            name="Admin User",
            org_id="11111111-1111-1111-1111-111111111111",
            role="Partner",
            priority=100,
            is_admin=True,
        )

    monkeypatch.setattr("src.backend.app.routes.auth.resolve_or_provision_clerk_user", _fake_resolve)


client = TestClient(app)
ADMIN_TOKEN = mint_clerk_token(sub="clerk_admin", email="admin@example.com")
ADMIN_HEADERS = {"Authorization": f"Bearer {ADMIN_TOKEN}"}


@pytest.mark.asyncio
async def test_get_active_setting_readiness_for_local_ollama_and_cloud(monkeypatch):
    # 1. No DB row -> defaults to local (no API key required)
    fake_empty_conn = FakePGConnection()
    fake_empty_conn.add_handler("user_settings", rows=[])
    monkeypatch.setattr("src.backend.app.services.provider_manager.get_db_connection", lambda: fake_empty_conn)
    monkeypatch.setattr("src.backend.app.services.provider_manager.release_db_connection", lambda conn: None)

    local_setting = await get_active_setting(org_id="11111111-1111-1111-1111-111111111111")
    assert local_setting["provider"] == "local"
    assert local_setting["is_configured"] is True
    assert local_setting["missing_credentials"] is False
    assert local_setting["status_label"] == "Ready"
    assert local_setting["status_reason"] is None

    # 2. Ollama row without API key -> Ready (no API key required)
    ollama_row = (1, "ollama", "llama3.2", "nomic-embed-text", None, "http://localhost:11434", True, None)
    fake_ollama_conn = FakePGConnection()
    fake_ollama_conn.add_handler("user_settings", rows=[ollama_row])
    monkeypatch.setattr("src.backend.app.services.provider_manager.get_db_connection", lambda: fake_ollama_conn)

    ollama_setting = await get_active_setting(org_id="11111111-1111-1111-1111-111111111111")
    assert ollama_setting["provider"] == "ollama"
    assert ollama_setting["is_configured"] is True
    assert ollama_setting["missing_credentials"] is False
    assert ollama_setting["status_label"] == "Ready"
    assert ollama_setting["status_reason"] is None

    # 3. Cloud provider (openai) without API key and without platform key -> Missing API Key
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    cloud_missing_row = (2, "openai", "gpt-4o", "text-embedding-3-small", None, "http://localhost:11434", True, None)
    fake_missing_conn = FakePGConnection()
    fake_missing_conn.add_handler("user_settings", rows=[cloud_missing_row])
    monkeypatch.setattr("src.backend.app.services.provider_manager.get_db_connection", lambda: fake_missing_conn)

    cloud_missing = await get_active_setting(org_id="11111111-1111-1111-1111-111111111111")
    assert cloud_missing["provider"] == "openai"
    assert cloud_missing["is_configured"] is False
    assert cloud_missing["missing_credentials"] is True
    assert cloud_missing["status_label"] == "Missing API Key"
    assert "OpenAI API key is required" in cloud_missing["status_reason"]

    # 4. Cloud provider (openai) with encrypted API key -> Ready, no secret leaked
    from src.backend.app.utils.security import encrypt_api_key

    encrypted = encrypt_api_key("sk-secret-value-1234567890")
    cloud_ready_row = (3, "openai", "gpt-4o", "text-embedding-3-small", encrypted, "http://localhost:11434", True, None)
    fake_ready_conn = FakePGConnection()
    fake_ready_conn.add_handler("user_settings", rows=[cloud_ready_row])
    monkeypatch.setattr("src.backend.app.services.provider_manager.get_db_connection", lambda: fake_ready_conn)

    cloud_ready = await get_active_setting(org_id="11111111-1111-1111-1111-111111111111")
    assert cloud_ready["is_configured"] is True
    assert cloud_ready["missing_credentials"] is False
    assert cloud_ready["status_label"] == "Ready"
    assert cloud_ready["status_reason"] is None
    assert "sk-secret-value-1234567890" not in str(cloud_ready)


def test_get_settings_endpoint_exposes_readiness_without_leaking_secrets(monkeypatch):
    monkeypatch.setattr(
        "src.backend.app.routes.settings.get_active_setting",
        AsyncMock(
            return_value={
                "id": 2,
                "provider": "gemini",
                "selected_llm": "gemini-3.8-flash",
                "selected_embedding": "gemini-embedding-001",
                "api_key_masked": "",
                "has_api_key": False,
                "ollama_base_url": "http://localhost:11434",
                "is_active": True,
                "updated_at": None,
                "is_configured": False,
                "missing_credentials": True,
                "status_label": "Missing API Key",
                "status_reason": "Google Gemini API key is required. Configure credentials in Settings.",
            }
        ),
    )

    resp = client.get("/settings/", headers=ADMIN_HEADERS)
    assert resp.status_code == 200
    data = resp.json()
    assert data["provider"] == "gemini"
    assert data["is_configured"] is False
    assert data["missing_credentials"] is True
    assert data["status_label"] == "Missing API Key"
    assert "Google Gemini API key is required" in data["status_reason"]
    assert "encrypted_api_key" not in data


def test_audit_blocked_with_provider_not_configured_when_cloud_key_missing():
    engine = ContractAnalysisEngine(checkpointer=MemorySaver())
    cid = str(uuid.uuid4())
    thread_id = "test-provider-blocked-001"

    with (
        patch("src.backend.agents.analyzer.fetch_policy_rules", return_value=[{"name": "Liability Cap", "query": "liability"}]),
        patch("src.backend.agents.analyzer.fetch_contract_metadata", return_value={"contract_id": cid, "name": "MSA.pdf", "metadata": {}}),
        patch("src.backend.agents.analyzer.retrieve_relevant_chunks_with_metadata", return_value=[{"id": 1, "text": "Liability is capped."}]),
        patch(
            "src.backend.agents.analyzer.get_active_setting",
            new_callable=AsyncMock,
            return_value={
                "provider": "openai",
                "selected_llm": "gpt-4o",
                "has_api_key": False,
                "is_configured": False,
                "missing_credentials": True,
                "status_label": "Missing API Key",
                "status_reason": "OpenAI API key is required.",
            },
        ),
        patch("src.backend.agents.analyzer.execute_crag_audit_pipeline", new_callable=AsyncMock) as mock_crag,
        patch("src.backend.agents.analyzer.persist_thread_state"),
    ):
        result = engine.start_review(contract_id=cid, policy_id=1, thread_id=thread_id)

    mock_crag.assert_not_called()
    assert result["status"] == "FAILED"
    assert result["error_code"] == "PROVIDER_NOT_CONFIGURED"
    assert result["failure_reason"] == PROVIDER_NOT_CONFIGURED_REASON
    assert result["awaiting_human_decision"] is False
    assert result["is_interrupted"] is False
    assert result["state"]["status"] == "FAILED"
    assert result["state"]["error_code"] == "PROVIDER_NOT_CONFIGURED"
    assert result["state"]["failure_reason"] == PROVIDER_NOT_CONFIGURED_REASON
    assert result["state"]["risk_score"] is None
    assert result["state"]["compliance_score"] is None
    assert result["state"]["awaiting_human_decision"] is False


def test_audit_blocked_when_local_provider_lacks_hf_token(monkeypatch):
    monkeypatch.delenv("HF_TOKEN", raising=False)
    monkeypatch.setattr("src.backend.app.services.llm.settings.hf_token", "")
    engine = ContractAnalysisEngine(checkpointer=MemorySaver())
    cid = str(uuid.uuid4())
    thread_id = "test-local-no-hf-token-001"

    fresh_hf = HFInferenceService(token="")
    local_setting = {
        "provider": "local",
        "selected_llm": "rule-based-auditor",
        "has_api_key": False,
        "is_configured": True,
        "missing_credentials": False,
        "status_label": "Ready",
        "status_reason": None,
    }

    with (
        patch("src.backend.agents.analyzer.fetch_policy_rules", return_value=[{"name": "Liability Cap", "query": "liability"}]),
        patch("src.backend.agents.analyzer.fetch_contract_metadata", return_value={"contract_id": cid, "name": "MSA.pdf", "metadata": {}}),
        patch("src.backend.agents.analyzer.retrieve_relevant_chunks_with_metadata", return_value=[{"id": 1, "text": "Liability is capped."}]),
        patch("src.backend.agents.analyzer.get_active_setting", new_callable=AsyncMock, return_value=local_setting),
        patch("src.backend.app.services.crag.get_active_setting", new_callable=AsyncMock, return_value=local_setting),
        patch("src.backend.app.services.llm.get_active_setting", new_callable=AsyncMock, return_value=local_setting),
        patch("src.backend.app.services.crag.hf_service", fresh_hf),
        patch("src.backend.app.services.crag._grade_with_jev", new_callable=AsyncMock, return_value=None),
        patch("src.backend.app.services.crag.settings.enable_multi_vector", False),
        patch("src.backend.agents.analyzer.settings.enable_multi_vector", False),
        patch("src.backend.agents.analyzer.persist_thread_state"),
    ):
        result = engine.start_review(contract_id=cid, policy_id=1, thread_id=thread_id)

    assert result["status"] == "FAILED"
    assert result["error_code"] == "PROVIDER_NOT_CONFIGURED"
    assert result["failure_reason"] == PROVIDER_NOT_CONFIGURED_REASON
    assert result["awaiting_human_decision"] is False
    assert result["state"]["risk_score"] is None
    assert result["state"]["compliance_score"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider", "env_var", "env_value"),
    [
        ("openai", "OPENAI_API_KEY", "sk-platform-openai"),
        ("anthropic", "ANTHROPIC_API_KEY", "sk-ant-platform"),
        ("gemini", "GEMINI_API_KEY", "gk-platform-gemini"),
        ("gemini", "GOOGLE_API_KEY", "gk-platform-google"),
    ],
)
async def test_platform_funded_cloud_provider_ready_when_platform_key_present(
    monkeypatch, provider, env_var, env_value
):
    for var in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv(env_var, env_value)

    row = (10, provider, "default-llm", "default-emb", None, "http://localhost:11434", True, None)
    fake_conn = FakePGConnection()
    fake_conn.add_handler("user_settings", rows=[row])
    monkeypatch.setattr("src.backend.app.services.provider_manager.get_db_connection", lambda: fake_conn)
    monkeypatch.setattr("src.backend.app.services.provider_manager.release_db_connection", lambda conn: None)

    setting = await get_active_setting(org_id="11111111-1111-1111-1111-111111111111")
    assert setting["provider"] == provider
    assert setting["has_api_key"] is False
    assert setting["funding_mode"] == "platform"
    assert setting["is_configured"] is True
    assert setting["missing_credentials"] is False
    assert setting["status_label"] == "Ready"
    assert setting["status_reason"] is None
