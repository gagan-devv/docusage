import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from celery.exceptions import SoftTimeLimitExceeded
from fastapi.testclient import TestClient
import pytest

from src.backend.app.main import app
from src.backend.app.models.contracts import ContractResponse
from src.backend.app.routes.auth import get_current_user
from src.backend.app.services.contracts import _row_to_contract, update_contract_ingestion_state
from src.backend.app.services.rbac import CurrentUser
from src.backend.worker.tasks import (
    INGESTION_TIMEOUT_ERROR,
    ingest_contract_task,
    ingest_contract_with_parents,
)


def _make_user(is_admin: bool = False) -> CurrentUser:
    return CurrentUser(
        id="00000000-0000-0000-0000-000000000010",
        email="counsel@example.com",
        name="Counsel",
        org_id="00000000-0000-0000-0000-000000000001",
        role="Counsel",
        priority=50,
        is_admin=is_admin,
        is_personal_workspace=False,
    )


def test_worker_transitions_processing_to_completed_and_clears_error(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    contracts_dir = tmp_path / "data" / "contracts"
    contracts_dir.mkdir(parents=True)
    contract_file = contracts_dir / "sample.txt"
    contract_file.write_text(
        "1. PAYMENT\nThe Vendor shall pay $10,000.00 within 30 days of invoice receipt.",
        encoding="utf-8",
    )

    executed_queries = []
    mock_cursor = MagicMock()
    mock_cursor.execute.side_effect = lambda sql, params=None: executed_queries.append((sql.strip(), params))
    mock_cursor.fetchone.return_value = ("parent-uuid-1",)

    mock_conn = MagicMock()
    mock_conn.cursor.return_value = mock_cursor

    with patch("src.backend.worker.tasks.get_db_connection", return_value=mock_conn), \
         patch("src.backend.worker.tasks.release_db_connection"), \
         patch("src.backend.worker.tasks.get_active_embedding_model", return_value="local:all-MiniLM-L6-v2"), \
         patch("src.backend.worker.tasks.generate_embeddings", side_effect=lambda texts: [[0.1] * 768 for _ in texts]):
        count = ingest_contract_with_parents("contract-1", str(contract_file))

    assert count >= 1
    status_calls = [
        params for sql, params in executed_queries
        if "UPDATE CONTRACTS" in sql.upper() and "INGESTION_STATUS" in sql.upper()
    ]
    assert len(status_calls) >= 2
    assert status_calls[0][0] == "processing"
    assert status_calls[-1][0] == "completed"


def test_worker_transitions_processing_to_failed_with_concrete_error(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    contracts_dir = tmp_path / "data" / "contracts"
    contracts_dir.mkdir(parents=True)
    contract_file = contracts_dir / "broken.txt"
    contract_file.write_text("1. TERM\nThis agreement lasts one year.", encoding="utf-8")

    executed_queries = []
    mock_cursor = MagicMock()
    mock_cursor.execute.side_effect = lambda sql, params=None: executed_queries.append((sql.strip(), params))

    mock_conn = MagicMock()
    mock_conn.cursor.return_value = mock_cursor

    with patch("src.backend.worker.tasks.get_db_connection", return_value=mock_conn), \
         patch("src.backend.worker.tasks.release_db_connection"), \
         patch("src.backend.worker.tasks.generate_embeddings", side_effect=RuntimeError("OpenAI rate limit exceeded")):
        with pytest.raises(RuntimeError, match="OpenAI rate limit exceeded"):
            ingest_contract_with_parents("contract-2", str(contract_file))

    status_calls = [
        params for sql, params in executed_queries
        if "UPDATE CONTRACTS" in sql.upper() and "INGESTION_STATUS" in sql.upper()
    ]
    assert len(status_calls) >= 2
    assert status_calls[0][0] == "processing"
    assert status_calls[-1][0] == "failed"
    assert status_calls[-1][1] == "OpenAI rate limit exceeded"


def test_row_to_contract_exposes_ingestion_error_and_updated_at():
    now = datetime.now(timezone.utc)
    updated_iso = "2026-12-20T15:00:00+00:00"
    row = (
        "00000000-0000-0000-0000-000000000123",
        "MSA.pdf",
        "data/contracts/msa.pdf",
        json.dumps({"size": 1234, "ingestion_error": "PDF corrupted", "ingestion_updated_at": updated_iso}),
        now,
        "failed",
        "task-999",
    )
    contract = _row_to_contract(row)
    assert contract.ingestion_status == "failed"
    assert contract.ingestion_error == "PDF corrupted"
    assert contract.updated_at == datetime.fromisoformat(updated_iso)
    assert contract.task_id == "task-999"


@pytest.mark.asyncio
async def test_update_contract_ingestion_state_persists_and_clears_error():
    executed = []
    mock_cursor = MagicMock()
    mock_cursor.execute.side_effect = lambda sql, params=None: executed.append((sql, params))
    mock_conn = MagicMock()
    mock_conn.cursor.return_value = mock_cursor

    with patch("src.backend.app.services.contracts.get_db_connection", return_value=mock_conn), \
         patch("src.backend.app.services.contracts.release_db_connection"):
        await update_contract_ingestion_state(
            "contract-1",
            ingestion_status="failed",
            task_id=None,
            ingestion_error="Embedding provider timeout",
        )
        await update_contract_ingestion_state(
            "contract-1",
            ingestion_status="queued",
            task_id="celery-task-42",
            ingestion_error=None,
        )

    assert len(executed) == 2
    assert executed[0][1][0] == "failed"
    assert executed[0][1][2] == "Embedding provider timeout"
    assert executed[1][1][0] == "queued"
    assert executed[1][1][1] == "celery-task-42"
    assert "- 'ingestion_error'" in executed[1][0]


def test_retry_ingestion_endpoint_rbac_and_state_reset():
    contract_id = "00000000-0000-0000-0000-000000000777"
    failed_contract = ContractResponse(
        id=contract_id,
        name="Vendor_MSA.pdf",
        file_path="data/contracts/vendor.pdf",
        metadata={"size": 500, "ingestion_error": "Previous worker crash"},
        created_at=datetime.now(timezone.utc),
        ingestion_status="failed",
        ingestion_error="Previous worker crash",
        task_id=None,
    )
    queued_contract = ContractResponse(
        id=contract_id,
        name="Vendor_MSA.pdf",
        file_path="data/contracts/vendor.pdf",
        metadata={"size": 500, "ingestion_updated_at": datetime.now(timezone.utc).isoformat()},
        created_at=failed_contract.created_at,
        updated_at=datetime.now(timezone.utc),
        ingestion_status="queued",
        ingestion_error=None,
        task_id="retry-task-123",
    )

    app.dependency_overrides[get_current_user] = lambda: _make_user()
    client = TestClient(app)

    try:
        # 1. Forbidden when user lacks edit permission
        with patch("src.backend.app.routes.auth.check_contract_access", new_callable=AsyncMock, return_value=False) as mock_access:
            resp_403 = client.post(f"/contracts/{contract_id}/retry-ingestion")
        assert resp_403.status_code == 403
        mock_access.assert_awaited_once()
        assert mock_access.call_args.kwargs.get("required_level") == "edit"

        # 2. 404 when contract does not exist
        with patch("src.backend.app.routes.auth.check_contract_access", new_callable=AsyncMock, return_value=True), \
             patch("src.backend.app.routes.contracts.get_contract", new_callable=AsyncMock, return_value=None):
            resp_404 = client.post(f"/contracts/{contract_id}/retry-ingestion")
        assert resp_404.status_code == 404

        # 3. Success: resets to queued BEFORE delay(), clears error, enqueues Celery task, returns updated ContractResponse
        call_order = []
        mock_async_result = MagicMock()
        mock_async_result.id = "retry-task-123"

        async def record_update(*args, **kwargs):
            call_order.append(("update", kwargs.get("ingestion_status")))

        def record_delay(*args, **kwargs):
            call_order.append(("delay", args))
            return mock_async_result

        mock_update = AsyncMock(side_effect=record_update)
        with patch("src.backend.app.routes.auth.check_contract_access", new_callable=AsyncMock, return_value=True), \
             patch("src.backend.app.routes.contracts.get_contract", new_callable=AsyncMock, side_effect=[failed_contract, queued_contract]), \
             patch("src.backend.app.services.contracts.update_contract_ingestion_state", mock_update), \
             patch("src.backend.worker.tasks.ingest_contract_task") as mock_task:
            mock_task.delay.side_effect = record_delay
            resp_ok = client.post(f"/contracts/{contract_id}/retry-ingestion")

        assert resp_ok.status_code == 200
        body = resp_ok.json()
        assert body["ingestion_status"] == "queued"
        assert body["ingestion_error"] is None
        assert body["task_id"] == "retry-task-123"
        mock_task.delay.assert_called_once_with(contract_id, "data/contracts/vendor.pdf")
        assert mock_update.await_count == 2
        assert mock_update.await_args_list[-1].kwargs.get("task_id") == "retry-task-123"
        assert call_order[0] == ("update", "queued")
        assert call_order[1][0] == "delay"
        assert call_order[2] == ("update", "queued")

        # 4. 409 Conflict when contract is already 'queued' or 'processing'
        for active_status in ("queued", "processing"):
            active_contract = failed_contract.model_copy(update={"ingestion_status": active_status})
            mock_update_409 = AsyncMock()
            with patch("src.backend.app.routes.auth.check_contract_access", new_callable=AsyncMock, return_value=True), \
                 patch("src.backend.app.routes.contracts.get_contract", new_callable=AsyncMock, return_value=active_contract), \
                 patch("src.backend.app.services.contracts.update_contract_ingestion_state", mock_update_409), \
                 patch("src.backend.worker.tasks.ingest_contract_task") as mock_task_409:
                resp_409 = client.post(f"/contracts/{contract_id}/retry-ingestion")
            assert resp_409.status_code == 409
            mock_update_409.assert_not_awaited()
            mock_task_409.delay.assert_not_called()

        # 5. Marks 'failed' when both Celery delay and sync fallback fail
        mock_update_fail = AsyncMock()
        with patch("src.backend.app.routes.auth.check_contract_access", new_callable=AsyncMock, return_value=True), \
             patch("src.backend.app.routes.contracts.get_contract", new_callable=AsyncMock, return_value=failed_contract), \
             patch("src.backend.app.services.contracts.update_contract_ingestion_state", mock_update_fail), \
             patch("src.backend.worker.tasks.ingest_contract_task") as mock_task_fail, \
             patch("src.backend.worker.tasks.ingest_contract", side_effect=RuntimeError("sync parse failed")):
            mock_task_fail.delay.side_effect = ConnectionError("broker down")
            resp_503 = client.post(f"/contracts/{contract_id}/retry-ingestion")
        assert resp_503.status_code == 503
        statuses = [call.kwargs["ingestion_status"] for call in mock_update_fail.await_args_list]
        assert statuses == ["queued", "failed"]
    finally:
        app.dependency_overrides.clear()


def test_ingest_contract_task_handles_soft_time_limit_exceeded(tmp_path, monkeypatch):
    assert ingest_contract_task.soft_time_limit == 540
    assert ingest_contract_task.time_limit == 600

    monkeypatch.chdir(tmp_path)
    contracts_dir = tmp_path / "data" / "contracts"
    contracts_dir.mkdir(parents=True)
    contract_file = contracts_dir / "slow.txt"
    contract_file.write_text("1. TERM\nThis agreement lasts one year.", encoding="utf-8")

    executed_queries = []
    mock_cursor = MagicMock()
    mock_cursor.execute.side_effect = lambda sql, params=None: executed_queries.append((sql.strip(), params))

    mock_conn = MagicMock()
    mock_conn.cursor.return_value = mock_cursor

    with patch("src.backend.worker.tasks.get_db_connection", return_value=mock_conn), \
         patch("src.backend.worker.tasks.release_db_connection"), \
         patch("src.backend.worker.tasks.generate_embeddings", side_effect=SoftTimeLimitExceeded()):
        with pytest.raises(SoftTimeLimitExceeded):
            ingest_contract_task("contract-timeout-1", str(contract_file))

    status_calls = [
        params for sql, params in executed_queries
        if "UPDATE CONTRACTS" in sql.upper() and "INGESTION_STATUS" in sql.upper()
    ]
    assert len(status_calls) >= 2
    assert status_calls[0][0] == "processing"
    assert status_calls[-1][0] == "failed"
    assert status_calls[-1][1] == INGESTION_TIMEOUT_ERROR
    assert status_calls[-1][1] == (
        "Contract ingestion timed out while indexing or downloading embedding models. Please retry."
    )


def test_ingest_contract_task_direct_soft_time_limit_marks_failed():
    executed_queries = []
    mock_cursor = MagicMock()
    mock_cursor.execute.side_effect = lambda sql, params=None: executed_queries.append((sql.strip(), params))

    mock_conn = MagicMock()
    mock_conn.cursor.return_value = mock_cursor

    with patch("src.backend.worker.tasks.get_db_connection", return_value=mock_conn), \
         patch("src.backend.worker.tasks.release_db_connection"), \
         patch("src.backend.worker.tasks.ingest_contract_with_parents", side_effect=SoftTimeLimitExceeded()):
        with pytest.raises(SoftTimeLimitExceeded):
            ingest_contract_task("contract-timeout-2", "data/contracts/slow.txt")

    status_calls = [
        params for sql, params in executed_queries
        if "UPDATE CONTRACTS" in sql.upper() and "INGESTION_STATUS" in sql.upper()
    ]
    assert len(status_calls) == 1
    assert status_calls[0][0] == "failed"
    assert status_calls[0][1] == INGESTION_TIMEOUT_ERROR
