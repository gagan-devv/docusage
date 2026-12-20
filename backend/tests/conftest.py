"""Shared pytest fixtures and offline-safe defaults for backend tests."""

import os

import pytest

# Force offline-safe environment before importing application settings
os.environ.setdefault("DOCUSAGE_ENV", "test")

from src.backend.app.config import settings
from src.backend.app.services.circuit_breaker import reset_all_circuit_breakers
from tests.fakes import (
    FakeAsyncResult,
    FakeDBPool,
    FakeEmbeddingModel,
    FakeLLMClient,
)


@pytest.fixture(autouse=True, scope="session")
def _offline_test_settings():
    """Ensure external AI/tracking integrations are disabled by default in tests."""
    os.environ["DOCUSAGE_ENV"] = "test"
    orig_jev = getattr(settings, "enable_jev_grader", None)
    orig_mlflow = getattr(settings, "mlflow_enabled", None)

    if hasattr(settings, "enable_jev_grader"):
        settings.enable_jev_grader = False
    if hasattr(settings, "mlflow_enabled"):
        settings.mlflow_enabled = False

    yield

    if orig_jev is not None and hasattr(settings, "enable_jev_grader"):
        settings.enable_jev_grader = orig_jev
    if orig_mlflow is not None and hasattr(settings, "mlflow_enabled"):
        settings.mlflow_enabled = orig_mlflow


@pytest.fixture(autouse=True)
def _reset_circuit_breakers():
    """Ensure each test starts and ends with clean CLOSED circuit breakers."""
    reset_all_circuit_breakers()
    yield
    reset_all_circuit_breakers()


@pytest.fixture
def fake_db_pool() -> FakeDBPool:
    return FakeDBPool()


@pytest.fixture
def fake_llm() -> FakeLLMClient:
    return FakeLLMClient()


@pytest.fixture
def fake_embedding_model() -> FakeEmbeddingModel:
    return FakeEmbeddingModel()


@pytest.fixture
def fake_async_result() -> FakeAsyncResult:
    return FakeAsyncResult()
