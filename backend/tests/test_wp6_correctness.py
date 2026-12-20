"""WP6 Correctness tests: tenant-scoped settings, fail-closed errors, and open /metrics."""

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

from src.backend.agents.analyzer import auditor_node
from src.backend.agents.checkpointer import CheckpointStoreError
from src.backend.app.main import app
from src.backend.app.routes.contracts import (
    _lock_and_fetch_thread_for_review,
    _lookup_thread_record,
)
from src.backend.app.services.llm import (
    HFInferenceService,
    LLMUnavailableError,
    _get_active_decrypted_api_key,
)
from src.backend.app.services.provider_manager import get_active_setting
from src.backend.app.utils.security import CredentialDecryptionError


def _mock_db_with_cursor(row=None, side_effect=None):
    cursor = MagicMock()
    if side_effect is not None:
        cursor.execute.side_effect = side_effect
    cursor.fetchone.return_value = row
    conn = MagicMock()
    conn.cursor.return_value = cursor
    return conn, cursor


@pytest.mark.asyncio
async def test_get_active_setting_scopes_null_org_id():
    """org_id=None must query WHERE org_id IS NULL AND is_active = TRUE, never another tenant's row."""
    conn, cursor = _mock_db_with_cursor(row=None)
    with (
        patch("src.backend.app.services.provider_manager.get_db_connection", return_value=conn),
        patch("src.backend.app.services.provider_manager.release_db_connection") as mock_release,
    ):
        result = await get_active_setting(org_id=None)

    assert result["provider"] == "local"
    executed_sql = cursor.execute.call_args[0][0]
    assert "org_id IS NULL" in executed_sql
    assert "is_active = TRUE" in executed_sql
    mock_release.assert_called_once_with(conn)


@pytest.mark.asyncio
async def test_get_active_setting_scopes_specific_org_id():
    """org_id=<id> must query WHERE org_id = %s AND is_active = TRUE."""
    conn, cursor = _mock_db_with_cursor(row=None)
    with (
        patch("src.backend.app.services.provider_manager.get_db_connection", return_value=conn),
        patch("src.backend.app.services.provider_manager.release_db_connection"),
    ):
        await get_active_setting(org_id="org-tenant-a")

    executed_sql, params = cursor.execute.call_args[0]
    assert "org_id = %s" in executed_sql
    assert params == ("org-tenant-a",)


def test_get_active_decrypted_api_key_scopes_by_org_id():
    """_get_active_decrypted_api_key must scope SQL by org_id or org_id IS NULL."""
    conn_none, cursor_none = _mock_db_with_cursor(row=None)
    with (
        patch("src.backend.app.services.llm.get_db_connection", return_value=conn_none),
        patch("src.backend.app.services.llm.release_db_connection"),
    ):
        assert _get_active_decrypted_api_key(org_id=None) == ""
    assert "org_id IS NULL" in cursor_none.execute.call_args[0][0]

    conn_org, cursor_org = _mock_db_with_cursor(row=("enc-key",))
    with (
        patch("src.backend.app.services.llm.get_db_connection", return_value=conn_org),
        patch("src.backend.app.services.llm.release_db_connection"),
        patch("src.backend.app.services.llm.decrypt_api_key", return_value="sk-tenant-b"),
    ):
        assert _get_active_decrypted_api_key(org_id="org-b") == "sk-tenant-b"
    sql_org, params_org = cursor_org.execute.call_args[0]
    assert "org_id = %s" in sql_org
    assert params_org == ("org-b",)


def test_get_active_decrypted_api_key_fails_closed_on_db_or_decrypt_error():
    """DB errors and CredentialDecryptionError must raise LLMUnavailableError instead of returning ''."""
    conn_err, _ = _mock_db_with_cursor(side_effect=RuntimeError("DB connection lost"))
    with (
        patch("src.backend.app.services.llm.get_db_connection", return_value=conn_err),
        patch("src.backend.app.services.llm.release_db_connection") as mock_release,
    ):
        with pytest.raises(LLMUnavailableError, match="Failed to load active provider API key"):
            _get_active_decrypted_api_key(org_id="org-a")
    mock_release.assert_called_once_with(conn_err)

    conn_dec, _ = _mock_db_with_cursor(row=("bad-cipher",))
    with (
        patch("src.backend.app.services.llm.get_db_connection", return_value=conn_dec),
        patch("src.backend.app.services.llm.release_db_connection"),
        patch(
            "src.backend.app.services.llm.decrypt_api_key",
            side_effect=CredentialDecryptionError("tampered"),
        ),
    ):
        with pytest.raises(LLMUnavailableError, match="Failed to load active provider API key"):
            _get_active_decrypted_api_key(org_id="org-a")


@pytest.mark.asyncio
async def test_generate_json_fails_closed_when_get_active_setting_errors(monkeypatch):
    """generate_json must not fall back to local provider when get_active_setting raises."""
    monkeypatch.setenv("HF_TOKEN", "hf_should_not_be_used")
    service = HFInferenceService(token="hf_should_not_be_used")
    service._client = MagicMock()

    with patch(
        "src.backend.app.services.llm.get_active_setting",
        new_callable=AsyncMock,
        side_effect=RuntimeError("DB down"),
    ):
        with pytest.raises(LLMUnavailableError, match="Failed to load active provider setting"):
            await service.generate_json(
                system_prompt="Audit",
                user_prompt="Clause",
                org_id="org-123",
            )
    service._client.chat_completion.assert_not_called()


@pytest.mark.asyncio
async def test_generate_json_passes_org_id_to_setting_and_key_lookup(monkeypatch):
    """generate_json must forward org_id to get_active_setting and _get_active_decrypted_api_key."""
    monkeypatch.delenv("HF_TOKEN", raising=False)
    service = HFInferenceService(token="")

    class FakeResp:
        status_code = 200
        text = '{"ok": true}'

        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": '{"status": "SATISFIED"}'}}]}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, headers=None, json=None):
            return FakeResp()

    with (
        patch(
            "src.backend.app.services.llm.get_active_setting",
            new_callable=AsyncMock,
            return_value={
                "provider": "openai",
                "selected_llm": "gpt-4o",
                "has_api_key": True,
                "ollama_base_url": "http://localhost:11434",
            },
        ) as mock_get_setting,
        patch(
            "src.backend.app.services.llm._get_active_decrypted_api_key",
            return_value="sk-org-specific",
        ) as mock_get_key,
        patch("src.backend.app.services.llm.httpx.AsyncClient", FakeClient),
    ):
        res = await service.generate_json(
            system_prompt="Audit",
            user_prompt="Clause",
            org_id="org-xyz",
        )

    assert res == {"status": "SATISFIED"}
    mock_get_setting.assert_awaited_once_with(org_id="org-xyz")
    mock_get_key.assert_called_once_with(org_id="org-xyz")


@pytest.mark.asyncio
async def test_auditor_node_forwards_org_id_to_crag_pipeline():
    """analyzer.auditor_node must forward state['org_id'] to execute_crag_audit_pipeline."""
    state = {
        "contract_id": "11111111-1111-1111-1111-111111111111",
        "policy_id": 1,
        "thread_id": "t-1",
        "org_id": "org-workspace-42",
        "rules": [{"name": "Liability", "query": "liability"}],
        "candidate_chunks": {"Liability": [{"id": 1, "text": "Liability capped"}]},
        "status": "retrieved",
        "error": None,
        "errors": [],
    }
    with (
        patch(
            "src.backend.agents.analyzer.fetch_contract_metadata",
            return_value={"contract_id": state["contract_id"], "name": "MSA.pdf", "metadata": {}},
        ),
        patch(
            "src.backend.agents.analyzer.execute_crag_audit_pipeline",
            new_callable=AsyncMock,
            return_value=[],
        ) as mock_pipeline,
    ):
        await auditor_node(state)

    mock_pipeline.assert_awaited_once()
    assert mock_pipeline.call_args.kwargs.get("org_id") == "org-workspace-42"


def test_thread_lookup_helpers_fail_closed_on_db_error():
    """Thread lookup helpers must raise CheckpointStoreError instead of returning None ('no record')."""
    conn, _ = _mock_db_with_cursor(side_effect=RuntimeError("DB query failed"))
    with (
        patch("src.backend.app.routes.contracts.get_db_connection", return_value=conn),
        patch("src.backend.app.routes.contracts.release_db_connection") as mock_release,
    ):
        with pytest.raises(CheckpointStoreError, match="DB query failed"):
            _lookup_thread_record("thread-1")
    mock_release.assert_called_once_with(conn)

    conn2, _ = _mock_db_with_cursor(side_effect=RuntimeError("DB lock failed"))
    with (
        patch("src.backend.app.routes.contracts.get_db_connection", return_value=conn2),
        patch("src.backend.app.routes.contracts.release_db_connection") as mock_release2,
    ):
        with pytest.raises(CheckpointStoreError, match="DB lock failed"):
            _lock_and_fetch_thread_for_review("thread-2")
    conn2.rollback.assert_called_once()
    mock_release2.assert_called_once_with(conn2)


def test_metrics_route_is_open_without_auth():
    """GET /metrics must be open for Prometheus scraping without authentication."""
    app.dependency_overrides.clear()
    client = TestClient(app)
    resp = client.get("/metrics")
    assert resp.status_code == 200
    assert "http_requests_total" in resp.text
