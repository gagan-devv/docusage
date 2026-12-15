import os
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from src.backend.app.main import app
from src.backend.app.models.contracts import ContractResponse
from src.backend.app.services import storage
from src.backend.app.services.rbac import CurrentUser
from src.backend.app.routes.auth import get_current_user, get_accessible_contract_id
from src.backend.worker.tasks import migrate_local_contracts_task

client = TestClient(app)


def _configure_r2(monkeypatch, *, enabled=True, fallback=True):
    monkeypatch.setattr(storage.settings, "storage_backend", "r2" if enabled else "local")
    monkeypatch.setattr(storage.settings, "r2_fallback_enabled", fallback)
    monkeypatch.setattr(storage.settings, "r2_account_id", "acct-123" if enabled else "")
    monkeypatch.setattr(storage.settings, "r2_access_key_id", SecretStr("key-123" if enabled else ""))
    monkeypatch.setattr(storage.settings, "r2_secret_access_key", SecretStr("sec-123" if enabled else ""))
    monkeypatch.setattr(storage.settings, "r2_bucket_name", "docusage-contracts")
    monkeypatch.setattr(storage.settings, "r2_endpoint_url", "")


@pytest.mark.parametrize("ext", [".pdf", ".docx", ".txt"])
def test_store_contract_file_uploads_to_r2(tmp_path, monkeypatch, ext):
    monkeypatch.chdir(tmp_path)
    _configure_r2(monkeypatch, enabled=True, fallback=True)

    src_file = tmp_path / f"sample{ext}"
    src_file.write_bytes(b"contract content")

    mock_client = MagicMock()
    with patch.object(storage, "get_r2_client", return_value=mock_client):
        result = storage.store_contract_file("cid-1", ext, str(src_file))

    assert result.file_path == f"r2://contracts/cid-1{ext}"
    assert result.backend == "r2"
    assert result.fallback_used is False
    mock_client.upload_file.assert_called_once()


def test_store_contract_file_falls_back_to_local_on_r2_failure(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _configure_r2(monkeypatch, enabled=True, fallback=True)

    src_file = tmp_path / "sample.pdf"
    src_file.write_bytes(b"pdf-bytes")

    mock_client = MagicMock()
    mock_client.upload_file.side_effect = ConnectionError("R2 unreachable")

    with patch.object(storage, "get_r2_client", return_value=mock_client):
        result = storage.store_contract_file("cid-fallback", ".pdf", str(src_file))

    assert result.file_path == "data/contracts/cid-fallback.pdf"
    assert result.backend == "local"
    assert result.fallback_used is True
    assert (tmp_path / "data" / "contracts" / "cid-fallback.pdf").read_bytes() == b"pdf-bytes"


def test_store_contract_file_raises_when_r2_fails_and_fallback_disabled(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _configure_r2(monkeypatch, enabled=True, fallback=False)

    src_file = tmp_path / "sample.txt"
    src_file.write_text("hello", encoding="utf-8")

    mock_client = MagicMock()
    mock_client.upload_file.side_effect = RuntimeError("R2 503")

    with patch.object(storage, "get_r2_client", return_value=mock_client):
        with pytest.raises(storage.StorageError):
            storage.store_contract_file("cid-fail", ".txt", str(src_file))


def test_materialize_contract_for_reading_downloads_and_cleans_up_r2(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _configure_r2(monkeypatch, enabled=True, fallback=True)

    mock_client = MagicMock()

    def fake_download(bucket, key, dst_path):
        assert bucket == "docusage-contracts"
        assert key == "contracts/abc.txt"
        Path(dst_path).write_text("downloaded text", encoding="utf-8")

    mock_client.download_file.side_effect = fake_download

    yielded_path = None
    with patch.object(storage, "get_r2_client", return_value=mock_client):
        with storage.materialize_contract_for_reading("r2://contracts/abc.txt") as readable_path:
            yielded_path = readable_path
            assert Path(readable_path).read_text(encoding="utf-8") == "downloaded text"

    assert yielded_path is not None
    assert not Path(yielded_path).exists()


def test_delete_stored_contract_handles_r2_and_local(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _configure_r2(monkeypatch, enabled=True, fallback=True)

    mock_client = MagicMock()
    with patch.object(storage, "get_r2_client", return_value=mock_client):
        storage.delete_stored_contract("r2://contracts/del-1.pdf")
    mock_client.delete_object.assert_called_once_with(
        Bucket="docusage-contracts",
        Key="contracts/del-1.pdf",
    )

    local_file = tmp_path / "data" / "contracts" / "del-2.txt"
    local_file.parent.mkdir(parents=True, exist_ok=True)
    local_file.write_text("bye", encoding="utf-8")
    storage.delete_stored_contract("data/contracts/del-2.txt")
    assert not local_file.exists()


def test_migrate_local_contracts_to_r2_skips_when_unhealthy_and_migrates_when_healthy(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _configure_r2(monkeypatch, enabled=True, fallback=True)

    local_file = tmp_path / "data" / "contracts" / "11111111-1111-1111-1111-111111111111.pdf"
    local_file.parent.mkdir(parents=True, exist_ok=True)
    local_file.write_bytes(b"%PDF-1.4")

    mock_client = MagicMock()
    mock_client.head_bucket.side_effect = ConnectionError("still down")

    with patch.object(storage, "get_r2_client", return_value=mock_client):
        unhealthy_summary = storage.migrate_local_contracts_to_r2()
    assert unhealthy_summary.r2_healthy is False
    assert unhealthy_summary.migrated == 0
    assert local_file.exists()

    # Now R2 is healthy
    mock_client.head_bucket.side_effect = None
    fake_cursor = MagicMock()
    fake_cursor.fetchall.return_value = [
        (
            "11111111-1111-1111-1111-111111111111",
            "data/contracts/11111111-1111-1111-1111-111111111111.pdf",
            {"size": 8, "storage_backend": "local", "fallback_used": True},
        )
    ]
    fake_conn = MagicMock()
    fake_conn.cursor.return_value = fake_cursor

    with patch.object(storage, "get_r2_client", return_value=mock_client), \
         patch.object(storage, "get_db_connection", return_value=fake_conn), \
         patch.object(storage, "release_db_connection"):
        summary = storage.migrate_local_contracts_to_r2()

    assert summary.r2_healthy is True
    assert summary.scanned == 1
    assert summary.migrated == 1
    assert summary.failed == 0
    mock_client.upload_file.assert_called_once()
    fake_conn.commit.assert_called_once()
    assert not local_file.exists()


def test_migrate_keeps_local_file_if_db_commit_fails(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _configure_r2(monkeypatch, enabled=True, fallback=True)

    local_file = tmp_path / "data" / "contracts" / "22222222-2222-2222-2222-222222222222.docx"
    local_file.parent.mkdir(parents=True, exist_ok=True)
    local_file.write_bytes(b"PK-docx")

    mock_client = MagicMock()
    fake_cursor = MagicMock()
    fake_cursor.fetchall.return_value = [
        ("22222222-2222-2222-2222-222222222222", "data/contracts/22222222-2222-2222-2222-222222222222.docx", {})
    ]
    fake_conn = MagicMock()
    fake_conn.cursor.return_value = fake_cursor
    fake_conn.commit.side_effect = RuntimeError("DB commit error")

    with patch.object(storage, "get_r2_client", return_value=mock_client), \
         patch.object(storage, "get_db_connection", return_value=fake_conn), \
         patch.object(storage, "release_db_connection"):
        summary = storage.migrate_local_contracts_to_r2()

    assert summary.failed == 1
    assert summary.migrated == 0
    fake_conn.rollback.assert_called_once()
    assert local_file.exists()


def test_download_contract_route_streams_local_and_r2(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    cid = str(uuid.uuid4())
    local_file = tmp_path / "data" / "contracts" / f"{cid}.txt"
    local_file.parent.mkdir(parents=True, exist_ok=True)
    local_file.write_text("NDA Contract Text", encoding="utf-8")

    fake_user = CurrentUser(
        id="user-1",
        email="u@example.com",
        name="User",
        org_id="org-1",
        role="Counsel",
        priority=50,
        is_admin=False,
    )
    app.dependency_overrides[get_current_user] = lambda: fake_user
    app.dependency_overrides[get_accessible_contract_id] = lambda: cid

    try:
        local_contract = ContractResponse(
            id=cid,
            name="nda.txt",
            file_path=f"data/contracts/{cid}.txt",
            metadata={"size": 17},
            created_at=datetime.now(timezone.utc),
            ingestion_status="completed",
            task_id=None,
        )
        with patch("src.backend.app.routes.contracts.get_contract", AsyncMock(return_value=local_contract)):
            resp = client.get(f"/contracts/{cid}/download")
        assert resp.status_code == 200
        assert resp.text == "NDA Contract Text"
        assert 'attachment; filename="nda.txt"' in resp.headers["content-disposition"]

        # Also test R2 streaming
        r2_contract = ContractResponse(
            id=cid,
            name="msa.pdf",
            file_path=f"r2://contracts/{cid}.pdf",
            metadata={"size": 9},
            created_at=datetime.now(timezone.utc),
            ingestion_status="completed",
            task_id=None,
        )
        mock_body = MagicMock()
        mock_body.iter_chunks.return_value = [b"%PDF-mock"]
        mock_client = MagicMock()
        mock_client.get_object.return_value = {"Body": mock_body, "ContentLength": 9}

        with patch("src.backend.app.routes.contracts.get_contract", AsyncMock(return_value=r2_contract)), \
             patch.object(storage, "get_r2_client", return_value=mock_client):
            resp_r2 = client.get(f"/contracts/{cid}/download")
        assert resp_r2.status_code == 200
        assert resp_r2.content == b"%PDF-mock"
        assert resp_r2.headers["content-type"] == "application/pdf"
    finally:
        app.dependency_overrides.clear()


def test_migrate_local_contracts_celery_task(monkeypatch):
    monkeypatch.setattr(storage.settings, "r2_auto_migrate_enabled", True)
    fake_summary = storage.MigrationSummary(
        scanned=2, migrated=2, skipped=0, failed=0, r2_healthy=True
    )
    with patch("src.backend.worker.tasks.migrate_local_contracts_to_r2", return_value=fake_summary):
        res = migrate_local_contracts_task()
    assert res["status"] == "ok"
    assert res["migrated"] == 2
