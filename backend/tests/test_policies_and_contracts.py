import pytest
from fastapi.testclient import TestClient
from unittest.mock import MagicMock, patch, AsyncMock
from src.backend.app.main import app
from src.backend.app.models.policies import PolicyCreate, PolicyResponse
from src.backend.app.services.rbac import CurrentUser
from tests.clerk_helpers import configure_clerk_jwks_mock, mint_clerk_token

client = TestClient(app)


@pytest.fixture(autouse=True)
def _mock_auth_user_active_db(monkeypatch):
    """Stub Clerk JWKS and user resolution so route tests run offline."""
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


ADMIN_TOKEN = mint_clerk_token(sub="clerk_admin", email="admin@example.com")
ADMIN_HEADERS = {"Authorization": f"Bearer {ADMIN_TOKEN}"}

USER_TOKEN = mint_clerk_token(sub="clerk_user", email="associate@example.com")
USER_HEADERS = {"Authorization": f"Bearer {USER_TOKEN}"}

# ----------------------------------------------------------------------
# Policy Model & Validation Tests
# ----------------------------------------------------------------------

def test_policy_create_and_response_models():
    policy_data = {
        "name": "Standard Vendor Terms",
        "rules": [
            {"name": "governing_law", "query": "New York law"},
            {"name": "liability", "query": "limitation of liability", "threshold": 1.0}
        ]
    }
    policy_create = PolicyCreate(**policy_data)
    assert policy_create.name == "Standard Vendor Terms"
    assert len(policy_create.rules) == 2

    response_data = {"id": 1, **policy_data}
    policy_resp = PolicyResponse(**response_data)
    assert policy_resp.id == 1
    assert policy_resp.name == "Standard Vendor Terms"


# ----------------------------------------------------------------------
# Policy API Routes Tests (with DB Mocking)
# ----------------------------------------------------------------------

@patch("src.backend.app.routes.policies.create_policy")
def test_create_policy_endpoint(mock_create):
    mock_create.return_value = PolicyResponse(
        id=1,
        name="Security Policy",
        rules=[{"name": "data_retention", "query": "delete within 30 days"}]
    )
    payload = {"name": "Security Policy", "rules": [{"name": "data_retention", "query": "delete within 30 days"}]}

    # Unauthenticated rejected
    assert client.post("/policies/", json=payload).status_code == 401
    # Non-admin forbidden
    assert client.post("/policies/", json=payload, headers=USER_HEADERS).status_code == 403

    # Admin succeeds
    response = client.post("/policies/", json=payload, headers=ADMIN_HEADERS)
    assert response.status_code == 201
    assert response.json()["id"] == 1
    assert response.json()["name"] == "Security Policy"


@patch("src.backend.app.routes.policies.list_policies")
def test_list_policies_endpoint(mock_list):
    mock_list.return_value = [
        PolicyResponse(id=1, name="Policy A", rules=[]),
        PolicyResponse(id=2, name="Policy B", rules=[])
    ]

    # Unauthenticated rejected
    assert client.get("/policies/").status_code == 401

    # Authenticated succeeds
    response = client.get("/policies/", headers=USER_HEADERS)
    assert response.status_code == 200
    data = response.json()
    assert len(data) == 2
    assert data[0]["id"] == 1
    assert data[1]["id"] == 2


@patch("src.backend.app.routes.policies.get_policy")
def test_get_policy_by_id_endpoints(mock_get):
    mock_get.return_value = PolicyResponse(id=42, name="Compliance Policy", rules=[])

    # Unauthenticated rejected
    assert client.get("/policies/42").status_code == 401

    resp = client.get("/policies/42", headers=USER_HEADERS)
    assert resp.status_code == 200
    assert resp.json()["id"] == 42

    mock_get.return_value = None
    resp404 = client.get("/policies/9999", headers=USER_HEADERS)
    assert resp404.status_code == 404


@patch("src.backend.app.routes.policies.delete_policy")
def test_delete_policy_endpoint(mock_delete):
    mock_delete.return_value = True

    # Unauthenticated rejected
    assert client.delete("/policies/1").status_code == 401
    # Non-admin forbidden
    assert client.delete("/policies/1", headers=USER_HEADERS).status_code == 403

    # Admin succeeds
    resp = client.delete("/policies/1", headers=ADMIN_HEADERS)
    assert resp.status_code == 204

    mock_delete.return_value = False
    resp404 = client.delete("/policies/999", headers=ADMIN_HEADERS)
    assert resp404.status_code == 404


# ----------------------------------------------------------------------
# Contract Extended Routes Tests (List, Delete, Tasks)
# ----------------------------------------------------------------------

@patch("src.backend.app.services.contracts.list_contracts")
def test_list_contracts_endpoint(mock_list):
    from src.backend.app.models.contracts import ContractResponse
    from datetime import datetime, timezone

    mock_list.return_value = [
        ContractResponse(
            id=1,
            name="MSA.pdf",
            file_path="data/contracts/1.pdf",
            metadata={"size": 1024},
            created_at=datetime.now(timezone.utc)
        )
    ]

    # Unauthenticated rejected
    assert client.get("/contracts/").status_code == 401

    resp = client.get("/contracts/", headers=USER_HEADERS)
    assert resp.status_code == 200
    assert len(resp.json()) == 1
    assert resp.json()[0]["name"] == "MSA.pdf"


@patch("src.backend.app.routes.auth.check_contract_access", new_callable=AsyncMock)
@patch("src.backend.app.services.contracts.delete_contract")
def test_delete_contract_endpoint(mock_del, mock_access):
    cid = "00000000-0000-0000-0000-000000000001"
    mock_del.return_value = True
    mock_access.return_value = True

    # Unauthenticated rejected
    assert client.delete(f"/contracts/{cid}").status_code == 401

    # Non-admin forbidden
    mock_access.return_value = False
    assert client.delete(f"/contracts/{cid}", headers=USER_HEADERS).status_code == 403

    # Admin with access succeeds
    mock_access.return_value = True
    resp = client.delete(f"/contracts/{cid}", headers=ADMIN_HEADERS)
    assert resp.status_code == 204

    mock_del.return_value = False
    resp404 = client.delete(f"/contracts/{cid}", headers=ADMIN_HEADERS)
    assert resp404.status_code == 404


@patch("src.backend.app.routes.auth.check_contract_access", new_callable=AsyncMock)
@patch("src.backend.app.services.contracts.get_contract_by_task_id", new_callable=AsyncMock)
def test_get_task_status_endpoint(mock_get_by_task, mock_access):
    from src.backend.app.models.contracts import ContractResponse
    from datetime import datetime, timezone

    # Unauthenticated rejected
    assert client.get("/contracts/tasks/dummy-task-id-12345").status_code == 401

    mock_get_by_task.return_value = ContractResponse(
        id="00000000-0000-0000-0000-000000000042",
        name="MSA.pdf",
        file_path="data/contracts/42.pdf",
        metadata={},
        created_at=datetime.now(timezone.utc),
        task_id="dummy-task-id-12345",
        ingestion_status="queued",
    )
    mock_access.return_value = True

    resp = client.get("/contracts/tasks/dummy-task-id-12345", headers=USER_HEADERS)
    assert resp.status_code == 200
    assert "status" in resp.json()
    assert resp.json()["task_id"] == "dummy-task-id-12345"


@patch("src.backend.app.routes.auth.check_contract_access", new_callable=AsyncMock)
@patch("src.backend.app.services.contracts.get_contract_evals")
def test_get_contract_evals_endpoint(mock_get_evals, mock_access):
    from src.backend.app.models.contracts import EvalResponse
    from datetime import datetime, timezone

    cid = "00000000-0000-0000-0000-000000000042"
    mock_access.return_value = True
    mock_get_evals.return_value = [
        EvalResponse(
            id=1,
            contract_id=42,
            metric_name="compliance_score",
            value=0.95,
            timestamp=datetime.now(timezone.utc)
        ),
        EvalResponse(
            id=2,
            contract_id=42,
            metric_name="risk_score",
            value=0.05,
            timestamp=datetime.now(timezone.utc)
        )
    ]

    # Unauthenticated rejected
    assert client.get(f"/contracts/{cid}/evals").status_code == 401

    # Unauthorized contract rejected
    mock_access.return_value = False
    assert client.get(f"/contracts/{cid}/evals", headers=USER_HEADERS).status_code == 403

    # Authorized succeeds
    mock_access.return_value = True
    resp = client.get(f"/contracts/{cid}/evals", headers=USER_HEADERS)
    assert resp.status_code == 200
    evals = resp.json()
    assert len(evals) == 2
    assert evals[0]["metric_name"] == "compliance_score"
    assert evals[0]["value"] == 0.95
    assert evals[1]["metric_name"] == "risk_score"
    assert evals[1]["value"] == 0.05



# ----------------------------------------------------------------------
# Workstream 2C TDD Vertical Slices
# ----------------------------------------------------------------------

@pytest.mark.asyncio
async def test_list_contracts_multi_org_and_empty_org_fail_closed():
    from src.backend.app.services.contracts import list_contracts

    with patch("src.backend.app.services.contracts.get_db_connection") as mock_get_conn, \
         patch("src.backend.app.services.contracts.release_db_connection"):
        # Empty org_id or user_id must fail closed without querying DB
        assert await list_contracts(user_id="u1", is_admin=False, org_id="") == []
        assert await list_contracts(user_id="u1", is_admin=True, org_id=None) == []
        assert await list_contracts(user_id="", is_admin=True, org_id="org-1") == []
        assert await list_contracts(user_id=None, is_admin=False, org_id="org-1") == []
        mock_get_conn.assert_not_called()

        # Non-admin query must scope scalar subqueries by org_id and NOT expose created_by_user_id IS NULL
        fake_cursor = MagicMock()
        fake_cursor.fetchall.return_value = []
        fake_conn = MagicMock()
        fake_conn.cursor.return_value = fake_cursor
        mock_get_conn.return_value = fake_conn

        rows = await list_contracts(
            skip=0,
            limit=20,
            user_id="00000000-0000-0000-0000-000000000002",
            is_admin=False,
            org_id="11111111-1111-1111-1111-111111111111",
        )
        assert rows == []
        executed_sql = fake_cursor.execute.call_args[0][0]
        assert "created_by_user_id IS NULL" not in executed_sql
        assert "m.org_id = c.org_id" in executed_sql
        assert "m2.org_id = c.org_id" in executed_sql


@pytest.mark.asyncio
async def test_upload_streams_size_limit_returns_task_id_and_fails_on_broker_and_local_error(tmp_path, monkeypatch):
    import src.backend.app.routes.contracts as contracts_routes
    from src.backend.app.models.contracts import ContractResponse
    from src.backend.app.services.contracts import delete_contract
    from datetime import datetime, timezone

    # 1. Pagination validation on GET /contracts/
    assert client.get("/contracts/?skip=-1", headers=USER_HEADERS).status_code == 422
    assert client.get("/contracts/?limit=0", headers=USER_HEADERS).status_code == 422
    assert client.get("/contracts/?limit=101", headers=USER_HEADERS).status_code == 422

    # 2. Streamed MAX_UPLOAD_SIZE check cleans up partial file and returns 413
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(contracts_routes, "MAX_UPLOAD_SIZE", 1024)
    oversized_bytes = b"A" * 2048
    resp_413 = client.post(
        "/contracts/upload",
        headers=USER_HEADERS,
        files={"file": ("big.pdf", oversized_bytes, "application/pdf")},
    )
    assert resp_413.status_code == 413
    contracts_dir = tmp_path / "data" / "contracts"
    if contracts_dir.exists():
        assert list(contracts_dir.iterdir()) == []

    # 3. Long filename truncated <= 255 chars and Celery task_id + ingestion_status returned
    monkeypatch.setattr(contracts_routes, "MAX_UPLOAD_SIZE", 25 * 1024 * 1024)
    captured_save = {}

    async def fake_save_contract(**kwargs):
        captured_save.update(kwargs)
        return ContractResponse(
            id=kwargs["contract_id"],
            name=kwargs["name"],
            file_path=kwargs["file_path"],
            metadata=kwargs["metadata"],
            created_at=datetime.now(timezone.utc),
            ingestion_status=kwargs.get("ingestion_status", "pending"),
            task_id=kwargs.get("task_id"),
        )

    mock_update_state = AsyncMock()
    mock_async_result = MagicMock()
    mock_async_result.id = "celery-task-xyz-999"

    long_name = ("x" * 280) + ".pdf"
    with patch("src.backend.app.routes.contracts.save_contract", side_effect=fake_save_contract), \
         patch("src.backend.app.services.contracts.update_contract_ingestion_state", mock_update_state), \
         patch("src.backend.worker.tasks.ingest_contract_task") as mock_task:
        mock_task.delay.return_value = mock_async_result
        resp_ok = client.post(
            "/contracts/upload",
            headers=USER_HEADERS,
            files={"file": (long_name, b"hello pdf", "application/pdf")},
        )

    assert resp_ok.status_code == 200
    assert len(captured_save["name"]) <= 255
    assert captured_save["name"].endswith(".pdf")
    body = resp_ok.json()
    assert body["task_id"] == "celery-task-xyz-999"
    assert body["ingestion_status"] == "queued"
    assert mock_update_state.await_count == 2
    assert mock_update_state.await_args_list[-1].kwargs["task_id"] == "celery-task-xyz-999"

    # 4. Both Celery broker AND local fallback failing -> fail closed 503
    with patch("src.backend.app.routes.contracts.save_contract", side_effect=fake_save_contract), \
         patch("src.backend.app.services.contracts.update_contract_ingestion_state", AsyncMock()), \
         patch("src.backend.worker.tasks.ingest_contract_task") as mock_task, \
         patch("src.backend.worker.tasks.ingest_contract", side_effect=RuntimeError("local parse failed")):
        mock_task.delay.side_effect = ConnectionError("redis down")
        resp_503 = client.post(
            "/contracts/upload",
            headers=USER_HEADERS,
            files={"file": ("doc.pdf", b"hello pdf", "application/pdf")},
        )
    assert resp_503.status_code == 503

    # 5. delete_contract removes file inside data/contracts/ (and refuses outside)
    target_file = contracts_dir / "00000000-0000-0000-0000-000000000099.pdf"
    target_file.parent.mkdir(parents=True, exist_ok=True)
    target_file.write_bytes(b"contract bytes")
    outside_file = tmp_path / "outside.txt"
    outside_file.write_text("keep me")

    fake_cursor = MagicMock()
    fake_cursor.fetchone.return_value = ("data/contracts/00000000-0000-0000-0000-000000000099.pdf",)
    fake_cursor.rowcount = 1
    fake_conn = MagicMock()
    fake_conn.cursor.return_value = fake_cursor

    with patch("src.backend.app.services.contracts.get_db_connection", return_value=fake_conn), \
         patch("src.backend.app.services.contracts.release_db_connection"):
        deleted = await delete_contract("00000000-0000-0000-0000-000000000099")
    assert deleted is True
    assert not target_file.exists()

    # Outside path must NOT be deleted
    fake_cursor.fetchone.return_value = (str(outside_file),)
    with patch("src.backend.app.services.contracts.get_db_connection", return_value=fake_conn), \
         patch("src.backend.app.services.contracts.release_db_connection"):
        deleted_out = await delete_contract("00000000-0000-0000-0000-000000000098")
    assert deleted_out is True
    assert outside_file.exists()


@pytest.mark.asyncio
async def test_task_status_enforces_tenant_and_policies_are_org_scoped():
    from pydantic import ValidationError
    from src.backend.app.models.contracts import ContractResponse
    from src.backend.app.services.policies import (
        list_policies,
        ensure_default_policies_seeded,
        update_policy,
    )
    from datetime import datetime, timezone

    # 1. Task status enforces contract existence & tenant ownership
    with patch("src.backend.app.services.contracts.get_contract_by_task_id", new_callable=AsyncMock) as mock_by_task:
        mock_by_task.return_value = None
        assert client.get("/contracts/tasks/unknown-task", headers=USER_HEADERS).status_code == 404

    with patch("src.backend.app.services.contracts.get_contract_by_task_id", new_callable=AsyncMock) as mock_by_task, \
         patch("src.backend.app.routes.auth.check_contract_access", new_callable=AsyncMock) as mock_access:
        mock_by_task.return_value = ContractResponse(
            id="00000000-0000-0000-0000-000000000077",
            name="OtherOrg.pdf",
            file_path="data/contracts/77.pdf",
            metadata={},
            created_at=datetime.now(timezone.utc),
            task_id="other-org-task",
        )
        mock_access.return_value = False
        assert client.get("/contracts/tasks/other-org-task", headers=USER_HEADERS).status_code == 403

    # 2. PolicyCreate rule validation
    with pytest.raises(ValidationError):
        PolicyCreate(name="Bad", rules=[{"name": "", "query": "valid", "threshold": 0.8}])
    with pytest.raises(ValidationError):
        PolicyCreate(name="Bad", rules=[{"name": "valid", "query": "  ", "threshold": 0.8}])
    with pytest.raises(ValidationError):
        PolicyCreate(name="Bad", rules=[{"name": "valid", "query": "valid", "threshold": 1.5}])
    with pytest.raises(ValidationError):
        PolicyCreate(name="Bad", rules=[{"name": "valid", "query": "valid", "threshold": -0.1}])

    bad_payload = {"name": "Bad", "rules": [{"name": "r1", "query": "q1", "threshold": 2.0}]}
    assert client.post("/policies/", json=bad_payload, headers=ADMIN_HEADERS).status_code == 422

    # 3. Policies service org-scoping and idempotent seeding
    with patch("src.backend.app.services.policies.get_db_connection") as mock_get_conn, \
         patch("src.backend.app.services.policies.release_db_connection"):
        assert await list_policies(org_id="") == []
        assert await update_policy(1, "New", [], org_id="") is None
        mock_get_conn.assert_not_called()

        fake_cursor = MagicMock()
        ensure_default_policies_seeded(fake_cursor, org_id="11111111-1111-1111-1111-111111111111")
        assert fake_cursor.execute.call_count == 4
        for call in fake_cursor.execute.call_args_list:
            sql = call[0][0]
            assert "ON CONFLICT (org_id, name) DO NOTHING" in sql

    # 4. Policies routes pass user.org_id and support PUT /{policy_id}
    with patch("src.backend.app.routes.policies.list_policies", new_callable=AsyncMock) as mock_list, \
         patch("src.backend.app.routes.policies.update_policy", new_callable=AsyncMock) as mock_update:
        mock_list.return_value = []
        assert client.get("/policies/", headers=USER_HEADERS).status_code == 200
        assert mock_list.call_args.kwargs["org_id"] == "11111111-1111-1111-1111-111111111111"

        mock_update.return_value = PolicyResponse(
            id=5,
            name="Updated",
            rules=[{"name": "r1", "query": "q1", "threshold": 0.9}],
            org_id="11111111-1111-1111-1111-111111111111",
        )
        valid_payload = {"name": "Updated", "rules": [{"name": "r1", "query": "q1", "threshold": 0.9}]}
        assert client.put("/policies/5", json=valid_payload, headers=USER_HEADERS).status_code == 403
        resp_put = client.put("/policies/5", json=valid_payload, headers=ADMIN_HEADERS)
        assert resp_put.status_code == 200
        assert mock_update.call_args.kwargs["org_id"] == "11111111-1111-1111-1111-111111111111"


@pytest.mark.anyio
async def test_duplicate_policy_returns_409_and_rolls_back():
    import psycopg2
    from src.backend.app.services.policies import DuplicatePolicyError, create_policy

    mock_cursor = MagicMock()
    mock_cursor.execute.side_effect = psycopg2.errors.UniqueViolation("duplicate key value violates unique constraint")
    mock_conn = MagicMock()
    mock_conn.cursor.return_value = mock_cursor

    with patch("src.backend.app.services.policies.get_db_connection", return_value=mock_conn), \
         patch("src.backend.app.services.policies.release_db_connection"):
        with pytest.raises(DuplicatePolicyError, match="already exists"):
            await create_policy("Corporate MSA", [], org_id="11111111-1111-1111-1111-111111111111")
        mock_conn.rollback.assert_called_once()

    with patch(
        "src.backend.app.routes.policies.create_policy",
        new_callable=AsyncMock,
        side_effect=DuplicatePolicyError("A policy with this name already exists in this organization"),
    ):
        resp = client.post(
            "/policies/",
            json={"name": "Corporate MSA", "rules": []},
            headers=ADMIN_HEADERS,
        )
        assert resp.status_code == 409
        assert "already exists" in resp.json()["detail"]


def test_empty_upload_returns_400_and_deleted_contract_returns_404():
    # 1. Empty 0-byte upload rejected with 400
    resp_empty = client.post(
        "/contracts/upload",
        files={"file": ("empty.txt", b"", "text/plain")},
        headers=USER_HEADERS,
    )
    assert resp_empty.status_code == 400
    assert resp_empty.json()["detail"] == "Uploaded file is empty"

    # 2. Missing/deleted contract returns 404 instead of 403
    with patch("src.backend.app.services.rbac.check_contract_access", new_callable=AsyncMock, return_value=False), \
         patch("src.backend.app.services.rbac.contract_exists", new_callable=AsyncMock, return_value=False):
        resp_missing = client.get(
            "/contracts/00000000-0000-0000-0000-000000000999",
            headers=USER_HEADERS,
        )
        assert resp_missing.status_code == 404
        assert resp_missing.json()["detail"] == "Contract not found"


@pytest.mark.anyio
async def test_task_id_persisted_on_upload_and_preserved_during_status_updates():
    from datetime import datetime, timezone
    from src.backend.app.models.contracts import ContractResponse
    from src.backend.app.services.contracts import update_contract_ingestion_state
    from src.backend.app.services.storage import StorageResult

    # 1. update_contract_ingestion_state without task_id preserves existing task_id
    executed = []
    mock_cursor = MagicMock()
    mock_cursor.execute.side_effect = lambda sql, params=None: executed.append((sql, params))
    mock_conn = MagicMock()
    mock_conn.cursor.return_value = mock_cursor

    with patch("src.backend.app.services.contracts.get_db_connection", return_value=mock_conn), \
         patch("src.backend.app.services.contracts.release_db_connection"):
        await update_contract_ingestion_state("cid-123", "processing")

    assert len(executed) == 1
    assert "task_id = %s" not in executed[0][0]

    # 2. POST /contracts/upload persists task_id after _enqueue_or_run_ingestion
    saved_contract = ContractResponse(
        id="00000000-0000-0000-0000-000000000123",
        name="sample.txt",
        file_path="data/contracts/00000000-0000-0000-0000-000000000123.txt",
        metadata={},
        created_at=datetime.now(timezone.utc),
        ingestion_status="pending",
        task_id=None,
    )
    with patch(
        "src.backend.app.routes.contracts.store_contract_file",
        return_value=StorageResult(file_path=saved_contract.file_path, backend="local", fallback_used=True),
    ), \
         patch("src.backend.app.routes.contracts.save_contract", new_callable=AsyncMock, return_value=saved_contract), \
         patch(
             "src.backend.app.routes.contracts._enqueue_or_run_ingestion",
             new_callable=AsyncMock,
             return_value=("celery-task-abc", "queued"),
         ), \
         patch(
             "src.backend.app.services.contracts.update_contract_ingestion_state",
             new_callable=AsyncMock,
         ) as mock_update_state:
        resp = client.post(
            "/contracts/upload",
            files={"file": ("sample.txt", b"hello contract", "text/plain")},
            headers=USER_HEADERS,
        )
        assert resp.status_code == 200
        assert resp.json()["task_id"] == "celery-task-abc"
        mock_update_state.assert_awaited_once_with(
            saved_contract.id,
            ingestion_status="queued",
            task_id="celery-task-abc",
            ingestion_error=None,
        )
