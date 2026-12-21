"""Tests for Package G: Platform-Key Rate Limits & BYOK Isolation."""

import logging
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from src.backend.agents.analyzer import ContractAnalysisEngine
from src.backend.app.config import settings
from src.backend.app.main import app
from src.backend.app.routes.auth import get_accessible_contract_id, get_current_user
from src.backend.app.routes.contracts import get_analysis_engine
from src.backend.app.services import embeddings as embeddings_mod
from src.backend.app.services import provider_manager as pm_mod
from src.backend.app.services.llm import HFInferenceService
from src.backend.app.services.rate_limiter import (
    FundingMode,
    RateLimitExceededError,
    RateLimiter,
    rate_limiter,
    resolve_funding_mode,
)
from src.backend.app.services.rbac import CurrentUser


from src.backend.app.services.circuit_breaker import CircuitOpenError


class RetryExhaustedError(RuntimeError):
    """Simulated Package F retry exhausted error."""


@pytest.fixture(autouse=True)
def _reset_global_rate_limiter(monkeypatch):
    rate_limiter.reset()
    monkeypatch.setattr(rate_limiter, "_use_redis", False)
    yield
    rate_limiter.reset()


def test_resolve_funding_mode():
    assert resolve_funding_mode({"provider": "local", "has_api_key": False}) == FundingMode.BYOK
    assert resolve_funding_mode({"provider": "ollama", "has_api_key": False}) == FundingMode.BYOK
    assert resolve_funding_mode({"provider": "openai", "has_api_key": True}) == FundingMode.BYOK
    assert resolve_funding_mode({"provider": "gemini", "api_key": "gk-123"}) == FundingMode.BYOK
    assert resolve_funding_mode({"provider": "openai", "has_api_key": False}) == FundingMode.PLATFORM
    assert resolve_funding_mode({"provider": "anthropic", "has_api_key": False}) == FundingMode.PLATFORM
    assert resolve_funding_mode({"provider": "gemini", "has_api_key": False}) == FundingMode.PLATFORM


def test_platform_rpm_and_tpd_throttling(monkeypatch):
    limiter = RateLimiter(use_redis=False)
    monkeypatch.setattr(settings, "platform_rpm_limit_workspace", 2)
    monkeypatch.setattr(settings, "platform_rpm_limit_user", 5)
    monkeypatch.setattr(settings, "platform_tpd_limit_workspace", 100)
    monkeypatch.setattr(settings, "platform_tpd_limit_user", 100)

    # 2 requests succeed
    limiter.check_and_consume_request(funding_mode="platform", workspace_id="ws-1", user_id="u-1")
    limiter.check_and_consume_request(funding_mode="platform", workspace_id="ws-1", user_id="u-1")

    # 3rd hits workspace RPM limit
    with pytest.raises(RateLimitExceededError) as exc_info:
        limiter.check_and_consume_request(funding_mode="platform", workspace_id="ws-1", user_id="u-1")

    err = exc_info.value
    assert err.limit_type == "rpm"
    assert err.funding_mode == "platform"
    assert err.error_code == "RATE_LIMIT_EXCEEDED"
    assert err.retry_after_seconds >= 1
    assert "Platform rate limit reached (rpm), available again at " in str(err)
    datetime.fromisoformat(err.available_at.replace("Z", "+00:00"))

    # Separate workspace still has quota, test TPD limit
    limiter.check_and_consume_request(funding_mode="platform", workspace_id="ws-2", user_id="u-2")
    limiter.record_token_usage(funding_mode="platform", workspace_id="ws-2", user_id="u-2", tokens=100)

    with pytest.raises(RateLimitExceededError) as tpd_exc:
        limiter.check_and_consume_request(funding_mode="platform", workspace_id="ws-2", user_id="u-2")

    assert tpd_exc.value.limit_type == "tpd"
    assert "Platform rate limit reached (tpd), available again at " in str(tpd_exc.value)


@pytest.mark.asyncio
async def test_platform_concurrency_throttling_and_byok_isolation(monkeypatch):
    limiter = RateLimiter(use_redis=False)
    monkeypatch.setattr(settings, "platform_rpm_limit_workspace", 1)
    monkeypatch.setattr(settings, "platform_rpm_limit_user", 1)
    monkeypatch.setattr(settings, "platform_tpd_limit_workspace", 1)
    monkeypatch.setattr(settings, "platform_tpd_limit_user", 1)
    monkeypatch.setattr(settings, "platform_max_concurrent_audits_workspace", 1)
    monkeypatch.setattr(settings, "platform_max_concurrent_audits_user", 1)
    monkeypatch.setattr(settings, "byok_max_concurrent_per_provider", 2)

    # Platform concurrency cap = 1
    async with limiter.audit_slot(funding_mode="platform", workspace_id="ws-p", user_id="u-p", provider="openai"):
        with pytest.raises(RateLimitExceededError) as exc_info:
            async with limiter.audit_slot(
                funding_mode="platform", workspace_id="ws-p", user_id="u-p", provider="openai"
            ):
                pass
        assert exc_info.value.limit_type == "concurrency"
        assert "available again at " in str(exc_info.value)

    # Slot is released after exit
    async with limiter.audit_slot(funding_mode="platform", workspace_id="ws-p", user_id="u-p", provider="openai"):
        pass

    # BYOK is NOT subject to platform RPM/TPD/audit quotas
    for _ in range(5):
        limiter.check_and_consume_request(funding_mode="byok", workspace_id="ws-byok", user_id="u-byok")
        limiter.record_token_usage(funding_mode="byok", workspace_id="ws-byok", user_id="u-byok", tokens=999999)

    # BYOK enforces ONLY per-provider concurrency cap (2)
    async with limiter.provider_slot(funding_mode="byok", workspace_id="ws-byok", provider="openai"):
        async with limiter.provider_slot(funding_mode="byok", workspace_id="ws-byok", provider="openai"):
            with pytest.raises(RateLimitExceededError) as byok_exc:
                async with limiter.provider_slot(
                    funding_mode="byok", workspace_id="ws-byok", provider="openai"
                ):
                    pass
            assert byok_exc.value.limit_type == "concurrency"
            assert byok_exc.value.funding_mode == "byok"
            assert "available again at " in str(byok_exc.value)

            # Different provider still has its own cap
            async with limiter.provider_slot(
                funding_mode="byok", workspace_id="ws-byok", provider="anthropic"
            ):
                pass


@pytest.mark.asyncio
async def test_concurrency_slot_released_on_circuit_open_error(monkeypatch):
    limiter = RateLimiter(use_redis=False)
    monkeypatch.setattr(settings, "platform_max_concurrent_audits_workspace", 1)
    monkeypatch.setattr(settings, "platform_max_concurrent_audits_user", 1)

    with pytest.raises(CircuitOpenError):
        async with limiter.audit_slot(funding_mode="platform", workspace_id="ws-f", user_id="u-f"):
            raise CircuitOpenError("llm", 30.0)

    # Slot must have been released in finally even though CircuitOpenError was raised
    async with limiter.audit_slot(funding_mode="platform", workspace_id="ws-f", user_id="u-f"):
        pass

    with pytest.raises(RetryExhaustedError):
        with limiter.sync_provider_slot(funding_mode="byok", workspace_id="ws-f", provider="gemini"):
            raise RetryExhaustedError("retries exhausted")


def test_redis_backend_rate_limiter(monkeypatch):
    class FakeRedis:
        def __init__(self):
            self.store = {}

        def get(self, key):
            return self.store.get(key)

        def incrby(self, key, amount):
            val = int(self.store.get(key, 0)) + int(amount)
            self.store[key] = val
            return val

        def incr(self, key):
            return self.incrby(key, 1)

        def decr(self, key):
            return self.incrby(key, -1)

        def expire(self, key, ttl):
            return True

        def delete(self, key):
            self.store.pop(key, None)

    monkeypatch.setattr(settings, "platform_rpm_limit_workspace", 1)
    monkeypatch.setattr(settings, "platform_rpm_limit_user", 5)

    fake_redis = FakeRedis()
    limiter = RateLimiter(redis_client=fake_redis, use_redis=True)
    limiter.check_and_consume_request(funding_mode="platform", workspace_id="ws-r", user_id="u-r")
    with pytest.raises(RateLimitExceededError) as exc_info:
        limiter.check_and_consume_request(funding_mode="platform", workspace_id="ws-r", user_id="u-r")
    assert exc_info.value.limit_type == "rpm"


@pytest.mark.asyncio
async def test_llm_logs_funding_mode_and_throttles_platform_vs_byok(monkeypatch, caplog):
    monkeypatch.setattr(settings, "platform_rpm_limit_workspace", 1)
    monkeypatch.setattr(settings, "platform_rpm_limit_user", 5)
    service = HFInferenceService()

    # 1. Platform mode (cloud provider without workspace key)
    with (
        patch(
            "src.backend.app.services.llm.get_active_setting",
            new_callable=AsyncMock,
            return_value={"provider": "openai", "selected_llm": "gpt-4o", "has_api_key": False},
        ),
        patch.object(
            service,
            "_invoke_http_provider",
            new_callable=AsyncMock,
            return_value='{"status": "SATISFIED"}',
        ),
    ):
        with caplog.at_level(logging.INFO, logger="docusage.llm"):
            res = await service.generate_json("sys", "user", org_id="ws-llm-p", user_id="u-llm-p")
        assert res == {"status": "SATISFIED"}
        assert any(getattr(r, "funding_mode", None) == "platform" for r in caplog.records)

        with pytest.raises(RateLimitExceededError) as exc_info:
            await service.generate_json("sys", "user", org_id="ws-llm-p", user_id="u-llm-p")
        assert exc_info.value.limit_type == "rpm"

    # 2. BYOK mode (cloud provider WITH workspace key) is not throttled by platform RPM=1
    caplog.clear()
    with (
        patch(
            "src.backend.app.services.llm.get_active_setting",
            new_callable=AsyncMock,
            return_value={
                "provider": "openai",
                "selected_llm": "gpt-4o",
                "has_api_key": True,
                "api_key": "sk-byok",
            },
        ),
        patch.object(
            service,
            "_invoke_http_provider",
            new_callable=AsyncMock,
            return_value='{"status": "SATISFIED"}',
        ),
    ):
        with caplog.at_level(logging.INFO, logger="docusage.llm"):
            await service.generate_json("sys", "user", org_id="ws-llm-b", user_id="u-llm-b")
            await service.generate_json("sys", "user", org_id="ws-llm-b", user_id="u-llm-b")
        assert any(getattr(r, "funding_mode", None) == "byok" for r in caplog.records)


@pytest.mark.asyncio
async def test_llm_does_not_swallow_circuit_open_error():
    service = HFInferenceService()
    with (
        patch(
            "src.backend.app.services.llm.get_active_setting",
            new_callable=AsyncMock,
            return_value={"provider": "openai", "selected_llm": "gpt-4o", "has_api_key": True, "api_key": "sk"},
        ),
        patch.object(
            service,
            "_invoke_http_provider",
            new_callable=AsyncMock,
            side_effect=CircuitOpenError("llm", 30.0),
        ),
    ):
        with pytest.raises(CircuitOpenError):
            await service.generate_json("sys", "user", org_id="ws-cb")


def test_embeddings_resolves_and_logs_funding_mode(monkeypatch, caplog):
    async def fake_platform_setting(org_id=None):
        return {"provider": "gemini", "selected_embedding": "gemini-embedding-001", "has_api_key": False}

    monkeypatch.setattr(pm_mod, "get_active_setting", fake_platform_setting)
    monkeypatch.setattr(pm_mod, "get_active_decrypted_api_key", lambda org_id=None: "")
    monkeypatch.setenv("GEMINI_API_KEY", "platform-gem-key")
    monkeypatch.setattr(settings, "platform_rpm_limit_workspace", 1)

    cfg = embeddings_mod.resolve_embedding_config(org_id="ws-emb")
    assert cfg["funding_mode"] == "platform"

    monkeypatch.setattr(
        embeddings_mod,
        "_gemini_embed_query",
        lambda text, model, api_key: [0.1] * embeddings_mod.EMBEDDING_DIMENSION,
    )
    with caplog.at_level(logging.INFO, logger="docusage.embeddings"):
        vec = embeddings_mod.embed_query("hello", org_id="ws-emb")
    assert len(vec) == embeddings_mod.EMBEDDING_DIMENSION
    assert any(getattr(r, "funding_mode", None) == "platform" for r in caplog.records)

    with pytest.raises(RateLimitExceededError):
        embeddings_mod.embed_query("hello again", org_id="ws-emb")


@pytest.mark.asyncio
async def test_analyzer_rate_limit_fails_with_canonical_shape(monkeypatch):
    from langgraph.checkpoint.memory import MemorySaver

    engine = ContractAnalysisEngine(checkpointer=MemorySaver())
    monkeypatch.setattr(
        "src.backend.agents.analyzer.get_active_setting",
        AsyncMock(return_value={"provider": "openai", "has_api_key": False, "funding_mode": "platform", "is_configured": True}),
    )
    monkeypatch.setattr(
        "src.backend.agents.analyzer.fetch_policy_rules",
        lambda policy_id, org_id=None: [{"name": "Liability", "query": "liability"}],
    )
    monkeypatch.setattr(
        "src.backend.agents.analyzer.fetch_contract_metadata",
        lambda contract_id: {"contract_id": str(contract_id), "name": "test.pdf", "metadata": {}},
    )
    monkeypatch.setattr("src.backend.agents.analyzer.persist_thread_state", lambda **kwargs: None)
    monkeypatch.setattr(
        "src.backend.agents.analyzer.execute_crag_audit_pipeline",
        AsyncMock(
            side_effect=RateLimitExceededError(
                limit_type="rpm",
                available_at="2026-12-20T15:00:00Z",
                retry_after_seconds=42,
                funding_mode="platform",
            )
        ),
    )

    result = await engine.astart_review(
        contract_id="00000000-0000-0000-0000-000000000001",
        policy_id=1,
        thread_id="thread-rl-1",
        org_id="00000000-0000-0000-0000-000000000010",
        initiated_by_user_id="00000000-0000-0000-0000-000000000020",
    )

    assert result["status"] == "FAILED"
    assert result["error_code"] == "RATE_LIMIT_EXCEEDED"
    assert "available again at 2026-12-20T15:00:00Z" in result["failure_reason"]
    assert result["awaiting_human_decision"] is False
    assert result["funding_mode"] == "platform"
    assert result["state"]["risk_score"] is None
    assert result["state"]["compliance_score"] is None
    assert result["state"]["funding_mode"] == "platform"


def test_settings_and_contracts_routes_expose_funding_mode_and_429(monkeypatch):
    fake_user = CurrentUser(
        id="00000000-0000-0000-0000-000000000020",
        email="u@example.com",
        name="User",
        org_id="00000000-0000-0000-0000-000000000010",
        role="admin",
        priority=100,
        is_admin=True,
    )

    class StubEngine:
        async def astart_review(self, **kwargs):
            raise RateLimitExceededError(
                limit_type="concurrency",
                available_at="2026-12-20T15:01:00Z",
                retry_after_seconds=17,
                funding_mode="platform",
            )

    app.dependency_overrides[get_current_user] = lambda: fake_user
    app.dependency_overrides[get_accessible_contract_id] = lambda contract_id: contract_id
    app.dependency_overrides[get_analysis_engine] = lambda: StubEngine()
    try:
        monkeypatch.setattr(
            "src.backend.app.routes.settings.get_active_setting",
            AsyncMock(
                return_value={
                    "id": 1,
                    "provider": "openai",
                    "selected_llm": "gpt-4o",
                    "selected_embedding": "text-embedding-3-small",
                    "api_key_masked": "",
                    "has_api_key": False,
                    "funding_mode": "platform",
                    "ollama_base_url": "http://localhost:11434",
                    "is_active": True,
                    "updated_at": None,
                }
            ),
        )
        client = TestClient(app)

        settings_resp = client.get("/settings/")
        assert settings_resp.status_code == 200
        assert settings_resp.json()["funding_mode"] == "platform"

        analyze_resp = client.post("/contracts/00000000-0000-0000-0000-000000000001/analyze/1")
        assert analyze_resp.status_code == 429
        assert analyze_resp.headers.get("Retry-After") == "17"
        body = analyze_resp.json()
        assert body["status"] == "FAILED"
        assert body["error_code"] == "RATE_LIMIT_EXCEEDED"
        assert "available again at 2026-12-20T15:01:00Z" in body["failure_reason"]
        assert body["awaiting_human_decision"] is False
        assert body["state"]["risk_score"] is None
        assert body["state"]["compliance_score"] is None
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_byok_audit_with_max_concurrent_1_no_double_counting(monkeypatch):
    """BYOK audit with byok_max_concurrent_per_provider=1 must succeed without double-counting audit_slot + provider_slot."""
    from langgraph.checkpoint.memory import MemorySaver
    from src.backend.app.services import crag as crag_mod

    monkeypatch.setattr(settings, "byok_max_concurrent_per_provider", 1)
    monkeypatch.setattr(settings, "enable_multi_vector", False)
    monkeypatch.setattr(settings, "enable_jev_grader", False)

    byok_setting = {
        "provider": "openai",
        "selected_llm": "gpt-4o",
        "has_api_key": True,
        "api_key": "sk-byok-test",
    }
    monkeypatch.setattr("src.backend.agents.analyzer.get_active_setting", AsyncMock(return_value=byok_setting))
    monkeypatch.setattr("src.backend.app.services.llm.get_active_setting", AsyncMock(return_value=byok_setting))
    monkeypatch.setattr("src.backend.app.services.crag.get_active_setting", AsyncMock(return_value=byok_setting))
    monkeypatch.setattr(
        "src.backend.agents.analyzer.fetch_policy_rules",
        lambda policy_id, org_id=None: [{"name": "Liability", "query": "liability"}],
    )
    monkeypatch.setattr(
        "src.backend.agents.analyzer.fetch_contract_metadata",
        lambda contract_id: {"contract_id": str(contract_id), "name": "test.pdf", "metadata": {}},
    )
    monkeypatch.setattr(
        "src.backend.agents.analyzer.retrieve_relevant_chunks_with_metadata",
        lambda *args, **kwargs: [{"id": 1, "text": "Liability is capped at fees paid."}],
    )
    monkeypatch.setattr("src.backend.agents.analyzer.persist_thread_state", lambda **kwargs: None)
    monkeypatch.setattr("src.backend.agents.analyzer.persist_eval_metric", lambda *args, **kwargs: None)

    async def fake_invoke_http_provider(**kwargs):
        if "retrieval_grade" in kwargs["system_prompt"]:
            return '{"rule_name": "Liability", "retrieval_grade": "CORRECT", "confidence": 0.9, "relevant_chunk_indices": [0], "reasoning": "ok"}'
        return '{"status": "SATISFIED", "confidence_score": 0.9, "citations": [{"chunk_index": 0, "exact_quote": "Liability is capped at fees paid.", "section_reference": "1"}], "rationale": "ok"}'

    monkeypatch.setattr(crag_mod.hf_service, "_invoke_http_provider", fake_invoke_http_provider)

    engine = ContractAnalysisEngine(checkpointer=MemorySaver())
    result = await engine.astart_review(
        contract_id="00000000-0000-0000-0000-000000000001",
        policy_id=1,
        thread_id="thread-byok-1",
        org_id="00000000-0000-0000-0000-000000000010",
        initiated_by_user_id="00000000-0000-0000-0000-000000000020",
    )

    assert result["status"] == "AUTO_COMPLETED"
    assert result["funding_mode"] == "byok"


@pytest.mark.asyncio
async def test_graph_audit_forwards_user_id_for_per_user_rpm(monkeypatch):
    """Per-user RPM limit must be enforced during graph audits via forwarded user_id."""
    from langgraph.checkpoint.memory import MemorySaver
    from src.backend.app.services import crag as crag_mod

    monkeypatch.setattr(settings, "platform_rpm_limit_workspace", 100)
    monkeypatch.setattr(settings, "platform_rpm_limit_user", 1)
    monkeypatch.setattr(settings, "enable_multi_vector", False)
    monkeypatch.setattr(settings, "enable_jev_grader", False)

    platform_setting = {
        "provider": "openai",
        "selected_llm": "gpt-4o",
        "has_api_key": False,
        "funding_mode": "platform",
        "is_configured": True,
    }
    monkeypatch.setattr("src.backend.agents.analyzer.get_active_setting", AsyncMock(return_value=platform_setting))
    monkeypatch.setattr("src.backend.app.services.llm.get_active_setting", AsyncMock(return_value=platform_setting))
    monkeypatch.setattr("src.backend.app.services.crag.get_active_setting", AsyncMock(return_value=platform_setting))
    monkeypatch.setattr(
        "src.backend.agents.analyzer.fetch_policy_rules",
        lambda policy_id, org_id=None: [{"name": "Liability", "query": "liability"}],
    )
    monkeypatch.setattr(
        "src.backend.agents.analyzer.fetch_contract_metadata",
        lambda contract_id: {"contract_id": str(contract_id), "name": "test.pdf", "metadata": {}},
    )
    monkeypatch.setattr(
        "src.backend.agents.analyzer.retrieve_relevant_chunks_with_metadata",
        lambda *args, **kwargs: [{"id": 1, "text": "Liability is capped at fees paid."}],
    )
    monkeypatch.setattr("src.backend.agents.analyzer.persist_thread_state", lambda **kwargs: None)

    async def fake_invoke_http_provider(**kwargs):
        return '{"rule_name": "Liability", "retrieval_grade": "CORRECT", "confidence": 0.9, "relevant_chunk_indices": [0], "reasoning": "ok"}'

    monkeypatch.setattr(crag_mod.hf_service, "_invoke_http_provider", fake_invoke_http_provider)

    engine = ContractAnalysisEngine(checkpointer=MemorySaver())
    # 1st LLM call (grader) uses the 1 per-user RPM slot; 2nd LLM call (auditor) hits per-user RPM limit!
    result = await engine.astart_review(
        contract_id="00000000-0000-0000-0000-000000000001",
        policy_id=1,
        thread_id="thread-user-rpm-1",
        org_id="00000000-0000-0000-0000-000000000010",
        initiated_by_user_id="00000000-0000-0000-0000-000000000020",
    )

    assert result["status"] == "FAILED"
    assert result["error_code"] == "RATE_LIMIT_EXCEEDED"
    assert "Platform rate limit reached (rpm)" in result["failure_reason"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider", "env_var", "env_value", "expected_header", "expected_header_val"),
    [
        ("openai", "OPENAI_API_KEY", "sk-plat-openai", "Authorization", "Bearer sk-plat-openai"),
        ("anthropic", "ANTHROPIC_API_KEY", "sk-plat-ant", "x-api-key", "sk-plat-ant"),
        ("gemini", "GEMINI_API_KEY", "gk-plat-gem", "x-goog-api-key", "gk-plat-gem"),
        ("gemini", "GOOGLE_API_KEY", "gk-plat-google", "x-goog-api-key", "gk-plat-google"),
    ],
)
async def test_llm_platform_mode_uses_server_env_key(
    monkeypatch, provider, env_var, env_value, expected_header, expected_header_val
):
    for var in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv(env_var, env_value)

    captured = {}

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            if provider == "openai":
                return {"choices": [{"message": {"content": '{"ok": true}'}}]}
            if provider == "anthropic":
                return {"content": [{"text": '{"ok": true}'}]}
            return {"candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}}]}

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, url, headers=None, json=None):
            captured["url"] = url
            captured["headers"] = headers or {}
            return FakeResponse()

    monkeypatch.setattr("src.backend.app.services.llm.httpx.AsyncClient", FakeAsyncClient)
    monkeypatch.setattr(
        "src.backend.app.services.llm.get_active_setting",
        AsyncMock(
            return_value={
                "provider": provider,
                "selected_llm": "test-model",
                "has_api_key": False,
                "funding_mode": "platform",
            }
        ),
    )

    service = HFInferenceService()
    res = await service.generate_json("sys", "user", org_id="ws-plat-env")
    assert res == {"ok": True}
    assert captured["headers"][expected_header] == expected_header_val


def test_redis_reconnect_after_cooldown(monkeypatch):
    import sys
    import types

    clock = {"now": 100.0}
    monkeypatch.setattr("src.backend.app.services.rate_limiter.time.monotonic", lambda: clock["now"])

    ping_calls = {"count": 0}
    state = {"healthy": False}

    class FakeRedisClient:
        def ping(self):
            ping_calls["count"] += 1
            if not state["healthy"]:
                raise ConnectionError("redis down")
            return True

    fake_redis_mod = types.ModuleType("redis")
    fake_redis_mod.Redis = lambda **kwargs: FakeRedisClient()
    monkeypatch.setitem(sys.modules, "redis", fake_redis_mod)

    limiter = RateLimiter(use_redis=True, redis_reconnect_cooldown_seconds=30.0)

    # First call fails and enters cooldown
    assert limiter._get_redis() is None
    assert ping_calls["count"] == 1

    # Within cooldown (<30s), does not retry even if Redis is now healthy
    state["healthy"] = True
    clock["now"] = 115.0
    assert limiter._get_redis() is None
    assert ping_calls["count"] == 1

    # After cooldown (>=30s), retries and reconnects
    clock["now"] = 131.0
    client = limiter._get_redis()
    assert client is not None
    assert ping_calls["count"] == 2


