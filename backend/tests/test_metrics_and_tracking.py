import logging
from unittest.mock import patch
import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver
import mlflow

from src.backend.agents.analyzer import ContractAnalysisEngine, create_contract_analysis_graph

_orig_engine_init = ContractAnalysisEngine.__init__


def _init_with_memory_checkpointer(self, checkpointer=None, *args, **kwargs):
    if checkpointer is None:
        checkpointer = MemorySaver()
    return _orig_engine_init(self, checkpointer=checkpointer, *args, **kwargs)


with patch.object(ContractAnalysisEngine, "__init__", _init_with_memory_checkpointer):
    from src.backend.app.main import app
from src.backend.app.config import settings
from src.backend.app.services.rbac import CurrentUser
from src.backend.app.routes.auth import get_current_user, require_admin
from src.backend.app.utils.metrics import (
    http_requests_total,
    contract_evaluations_total,
    rag_search_duration_seconds,
    get_metrics_content,
    get_or_create_counter,
    get_or_create_histogram,
)
from src.backend.app.utils.tracking import (
    track_contract_evaluation,
    safe_mlflow_run,
    log_param,
    log_metric,
    is_tracking_enabled,
)
from src.backend.app.utils.logging import setup_logging

client = TestClient(app)


def _admin_user() -> CurrentUser:
    return CurrentUser(
        id="00000000-0000-0000-0000-000000000001",
        email="admin@docusage.local",
        name="Admin User",
        org_id="00000000-0000-0000-0000-000000000010",
        role="Admin",
        priority=100,
        is_admin=True,
    )


def _non_admin_user() -> CurrentUser:
    return CurrentUser(
        id="00000000-0000-0000-0000-000000000002",
        email="assoc@docusage.local",
        name="Associate User",
        org_id="00000000-0000-0000-0000-000000000010",
        role="Associate",
        priority=40,
        is_admin=False,
    )


def test_export_no_double_counting_and_metrics_auth():
    """Verify /metrics rejects unauthenticated/non-admin callers and allows admin callers."""
    app.dependency_overrides.clear()

    # Unauthenticated request must fail closed (401)
    unauth_resp = client.get("/metrics")
    assert unauth_resp.status_code == 401

    # Non-admin authenticated user must be forbidden (403)
    app.dependency_overrides[get_current_user] = _non_admin_user
    try:
        non_admin_resp = client.get("/metrics")
        assert non_admin_resp.status_code == 403
    finally:
        app.dependency_overrides.clear()

    # Admin user succeeds (200)
    app.dependency_overrides[require_admin] = _admin_user
    try:
        admin_resp = client.get("/metrics")
        assert admin_resp.status_code == 200
        assert "http_requests_total" in admin_resp.text
    finally:
        app.dependency_overrides.clear()


def test_metrics_endpoint_returns_prometheus_format():
    """Verify that /metrics returns HTTP 200 with Prometheus exposition format for admin."""
    app.dependency_overrides[require_admin] = _admin_user
    try:
        response = client.get("/metrics")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    assert "text/plain" in response.headers.get("content-type", "")

    body = response.text
    assert "http_requests_total" in body
    assert "contract_evaluations_total" in body
    assert "rag_search_duration_seconds" in body


def test_metrics_middleware_increments_http_requests():
    """Verify that HTTP requests increment the http_requests_total counter via middleware."""
    health_resp = client.get("/health")
    assert health_resp.status_code == 200

    app.dependency_overrides[require_admin] = _admin_user
    try:
        metrics_resp = client.get("/metrics")
    finally:
        app.dependency_overrides.clear()

    assert metrics_resp.status_code == 200
    body = metrics_resp.text
    assert "http_requests_total" in body
    assert 'endpoint="/health"' in body


def test_prometheus_metric_cardinality_normalized():
    """Verify that arbitrary dynamic/404 URL paths are normalized to prevent cardinality DoS."""
    client.get("/nonexistent-endpoint-uuid-12345")
    client.get("/nonexistent-endpoint-uuid-67890")

    metrics_text = get_metrics_content().decode("utf-8")
    assert 'endpoint="unmatched"' in metrics_text
    assert 'endpoint="/nonexistent-endpoint-uuid-12345"' not in metrics_text
    assert 'endpoint="/nonexistent-endpoint-uuid-67890"' not in metrics_text


def test_metric_objects_safe_counter_and_histogram():
    """Verify counters and histograms can be incremented and observed safely without private internals."""
    contract_evaluations_total.inc()
    http_requests_total.inc()

    # Idempotent retrieval returns the same metric instance
    assert get_or_create_counter("contract_evaluations_total", "doc", ("status",)) is contract_evaluations_total
    assert get_or_create_histogram("rag_search_duration_seconds", "doc") is rag_search_duration_seconds

    contract_evaluations_total.labels(status="APPROVED_TEST").inc(2)
    http_requests_total.labels(method="POST", endpoint="/test", status="200").inc(1)
    rag_search_duration_seconds.observe(0.045)

    metrics_text = get_metrics_content().decode("utf-8")
    assert 'status="APPROVED_TEST"' in metrics_text
    assert "rag_search_duration_seconds_count" in metrics_text


def test_logging_does_not_mutate_root_logger():
    """Verify setup_logging configures an app logger without mutating root logger handlers."""
    root_logger = logging.getLogger()
    handlers_before = list(root_logger.handlers)

    app_logger = setup_logging("docusage_test_logger")
    assert len(app_logger.handlers) == 1
    assert list(root_logger.handlers) == handlers_before


def test_mlflow_tracking_safe_when_disabled(monkeypatch):
    """Verify MLflow tracking gracefully skips when disabled in settings."""
    monkeypatch.setattr(settings, "mlflow_enabled", False)
    assert is_tracking_enabled() is False

    run_id = track_contract_evaluation(
        contract_id=888,
        policy_id=1,
        metrics={"compliance_score": 0.95, "risk_score": 0.05},
    )
    assert run_id is None
    assert log_param("test_param", 123) is False
    assert log_metric("test_metric", 1.0) is False


def test_mlflow_tracking_safe_when_unreachable(monkeypatch):
    """Verify MLflow tracking catches exceptions gracefully when tracking server is unreachable."""
    monkeypatch.setattr(settings, "mlflow_enabled", True)
    monkeypatch.setattr(settings, "mlflow_tracking_uri", "http://127.0.0.1:59999")

    run_id = track_contract_evaluation(
        contract_id=777,
        policy_id=2,
        metrics={"compliance_score": 0.8, "risk_score": 0.2},
        params={"category": "vendor"},
    )
    assert run_id is None

    with safe_mlflow_run(run_name="unreachable_test") as run:
        assert run is None


def test_mlflow_tracking_successful_with_local_store(monkeypatch, tmp_path):
    """Verify MLflow logs parameters and metrics accurately when tracking backend is available."""
    db_path = tmp_path / "mlflow_test.db"
    uri = f"sqlite:///{db_path}"

    monkeypatch.setattr(settings, "mlflow_enabled", True)
    monkeypatch.setattr(settings, "mlflow_tracking_uri", uri)
    monkeypatch.setattr(settings, "mlflow_experiment_name", "test-docusage-metrics")

    run_id = track_contract_evaluation(
        contract_id=1234,
        policy_id=5,
        metrics={"compliance_score": 0.92, "risk_score": 0.08},
        params={"contract_type": "NDA"},
    )
    assert run_id is not None
    assert isinstance(run_id, str)

    mlflow_client = mlflow.tracking.MlflowClient(tracking_uri=uri)
    run_data = mlflow_client.get_run(run_id).data
    assert run_data.metrics["compliance_score"] == pytest.approx(0.92)
    assert run_data.metrics["risk_score"] == pytest.approx(0.08)
    assert run_data.params["contract_type"] == "NDA"
    assert run_data.params["contract_id"] == "1234"


def test_analyzer_graph_completion_executes_metrics_and_tracking():
    """Verify that completing contract analysis graph executes finalizer metrics and tracking safely."""
    from unittest.mock import AsyncMock
    from src.backend.app.services.crag import CRAGFinding

    checkpointer = MemorySaver()
    try:
        engine = ContractAnalysisEngine(checkpointer=checkpointer)
    except TypeError:
        engine = ContractAnalysisEngine()
        engine.memory = checkpointer
        engine.graph = create_contract_analysis_graph(checkpointer=checkpointer)

    thread_id = "test-metrics-tracking-graph-run"
    fake_rules = [{"name": "Limitation of Liability", "query": "liability cap", "threshold": 0.5}]
    fake_chunks = {"Limitation of Liability": [{"id": 1, "text": "Liability capped at 1x fees.", "chunk_index": 0}]}
    fake_findings = [
        CRAGFinding(
            rule_name="Limitation of Liability",
            status="DEVIATION",
            confidence_score=0.9,
            retrieval_grade="CORRECT",
            citations=[],
            rationale="Cap is 1x instead of 2x.",
        )
    ]

    with patch("src.backend.agents.analyzer.fetch_policy_rules", return_value=fake_rules), \
         patch("src.backend.agents.analyzer.fetch_contract_metadata", return_value={"name": "Test.pdf", "metadata": {}}), \
         patch("src.backend.agents.analyzer.retrieve_relevant_chunks_with_metadata", return_value=fake_chunks["Limitation of Liability"]), \
         patch("src.backend.agents.analyzer.execute_crag_audit_pipeline", new_callable=AsyncMock, return_value=fake_findings), \
         patch("src.backend.agents.analyzer.persist_eval_metric"):

        engine.start_review(contract_id=999, policy_id=1, thread_id=thread_id)
        resume_result = engine.submit_human_decision(
            thread_id=thread_id,
            action="approve",
            feedback="Legal counsel sign-off",
        )

    assert resume_result["is_interrupted"] is False
    assert resume_result["state"]["status"] == "APPROVED_BY_LEGAL"

    metrics_text = get_metrics_content().decode("utf-8")
    assert 'contract_evaluations_total{status="APPROVED_BY_LEGAL"}' in metrics_text
