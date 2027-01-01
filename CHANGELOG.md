# Changelog

All notable changes to the Docusage project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to Semantic Versioning.

> **Maintenance Protocol:** Every commit or significant code change MUST update this file with the commit date and time (including timezone), along with categorized descriptions under `Added`, `Changed`, `Deprecated`, `Removed`, `Fixed`, or `Security`. The `README.md` and `ARCHITECTURE.md` must also be kept synchronized.

---

## [Unreleased] - 2027-01-01 15:18:00 UTC+05:30

### Added
- **Provider Credential Deletion (`DELETE /settings/`)**: Added `delete_provider_settings()` in `provider_manager.py` and `DELETE /settings/` in `routes/settings.py` returning HTTP `204 No Content` so workspace admins can clear stored provider settings and encrypted API keys.

### Fixed
- **Duplicate Policy Conflict Handling**: `create_policy()` and `update_policy()` now catch `psycopg2.errors.UniqueViolation`, roll back the failed transaction, and surface `409 Conflict` (`"A policy with this name already exists in this organization"`).
- **Ingestion `task_id` Persistence**: `upload_contract` and `retry_contract_ingestion` now persist `task_id` to PostgreSQL via `update_contract_ingestion_state`, and `update_contract_ingestion_state` defaults `task_id=_UNSET` so worker status transitions preserve `task_id` for `GET /contracts/tasks/{task_id}`.
- **Empty Upload & Deleted Contract Responses**: `POST /contracts/upload` rejects 0-byte files with HTTP `400`, and `GET /contracts/{contract_id}` returns HTTP `404` for missing/deleted contracts instead of `403`.

### Security
- **Local Fallback Storage Encryption at Rest**: Local contract binaries stored under `data/contracts/` are now encrypted at rest with the application's HKDF-derived Fernet cipher (`DOCUSAGE_ENC_V1:` prefix) and transparently decrypted on read, download streaming, and R2 migration (with backward-compatible plaintext read fallback).

---

## [Unreleased] - 2026-12-15 11:08:00 UTC+05:30

### Changed
- **Architecture Documentation Sync (`ARCHITECTURE.md`)**:
  - Updated monorepo topology (`pytest.ini`, `agents/checkpointer.py`, `120` backend Pytest tests, `32` Vitest tests across `10` suites).
  - Documented persistent PostgreSQL checkpointing (`PostgresCheckpointSaver` / `AsyncPostgresSaver`, `contract_analysis_threads`, `FOR UPDATE` locking, `"human_review" in snapshot.next` guard, `CheckpointStoreError` HTTP `503`), updated `ContractAnalysisState`, strict per-chunk `sanitize_citations`, Jev `>= 0.60` escalation, and fail-closed CRAG/refinement semantics.
  - Updated relational schema ER diagram & table specs (`contract_analysis_threads`, `contracts.ingestion_status`/`task_id`, `TIMESTAMPTZ` expiry columns, tenant-scoped `policies` & `user_settings`, `idx_clauses_embedding` HNSW index), Defense-in-Depth table (HKDF, SSRF, `is_active`, `Navbar` fail-closed auth), and Section 9.2 (`/health/ready` & fail-closed export).

---

## [Unreleased] - 2026-12-15 05:38:00 UTC+05:30

### Changed
- **Phase 6 — Integrated Verification Gate & Documentation Sync**:
  - Updated `README.md` to document the persistent PostgreSQL LangGraph checkpointer (`PostgresCheckpointSaver` / `AsyncPostgresSaver` + `contract_analysis_threads`) and unified deterministic offline test commands.
  - Updated `backend/tests/test_security_and_settings.py` to mock `routes.auth.get_db_connection` with `FakePGConnection` for offline `get_current_user` active-user verification.
  - Verified full deterministic offline gates: backend `120 passed, 0 failed, 0 skipped` (`pytest -c pytest.ini -m "not integration" -v`), frontend `10/10` test files (`32/32` tests) in Vitest, and `npx tsc --noEmit` exit `0`.

---

## [Unreleased] - 2026-12-15 05:34:00 UTC+05:30

### Fixed
- **Phase 5C — Dashboard, Contracts, Policies, Evals & Browser Test Repair**:
  - Removed fabricated fallback contracts/metrics/policies and fake local mutations across `frontend/src/app/page.tsx`, `frontend/src/app/contracts/page.tsx`, `frontend/src/app/policies/page.tsx`, `frontend/src/app/policies/new/page.tsx`, `frontend/src/app/evals/page.tsx`, and `frontend/src/components/contracts/AccessGrantModal.tsx`; API errors now surface explicit error banners and preserve server truth without deleting rows or redirecting.
  - Fixed `contracts/page.tsx` status tab filtering to use `c.ingestion_status` instead of `String(c.id) === "1"`.
  - Replaced hardcoded `http://localhost:8000/metrics` link in `evals/page.tsx` with `NEXT_PUBLIC_API_URL`.
  - Repaired the 3 stale selectors in `frontend/tests/run_browser_tests.js`.
  - Added `frontend/tests/pages_fail_closed.test.tsx` (10/10 Vitest files, 32/32 tests passing, `tsc --noEmit` exit 0).

---

## [Unreleased] - 2026-12-15 05:29:00 UTC+05:30

### Fixed
- **Phase 5B — Reviewer Workspace, HITL Thread Persistence & Deviations**:
  - Removed the fabricated `"Contract_Document.pdf"` and offline `PAUSED_AT_HUMAN_REVIEW` fallbacks in `frontend/src/app/contracts/[id]/page.tsx`; HTTP 403/404 now renders an explicit fail-closed error card, `startAnalysis` no longer double-fires when `policies` loads, reloads inspect `getAnalysisState` before starting a new graph, and `handleDecision` errors no longer mutate `graphState` to `APPROVED_BY_LEGAL`/`REJECTED_BY_LEGAL`.
  - Fixed `0%` confidence distortion (no longer rewritten to `95%`) in `contracts/[id]/page.tsx` and `DocumentViewer.tsx`, and mapped `AUDIT_ERROR`/`UNVERIFIED_COVENANT` accurately.
  - Updated `PolicyInspector.tsx` and `DocumentViewer.tsx` to use `replaceAll("_", " ")` (rendering `"WAIVED BY COUNSEL"` cleanly) and render `graphState.deviations`.
  - Added `frontend/tests/reviewer_fail_closed.test.tsx` (12/12 tests passing across reviewer suites, `tsc --noEmit` exit 0).

---

## [Unreleased] - 2026-12-15 05:25:00 UTC+05:30

### Security
- **Phase 5A — Frontend API Client, 401 Refresh & Auth/Navbar/Profile/Settings**:
  - Removed the hardcoded Admin Partner `"Eleanor Vance"` fallback in `frontend/src/components/layout/Navbar.tsx` when `api.getMe()` fails; unauthenticated/401 responses now clear `user` to `null`.
  - Added single-flight 401 token refresh (`POST /auth/refresh`) and automatic auth storage cleanup on refresh failure in `frontend/src/lib/api.ts`, and preserved backend JSON `detail` errors on `uploadContract` and `downloadExportPdf`.
  - Removed hardcoded `"123456"` demo OTP fallback in `frontend/src/components/auth/AuthForm.tsx`.

### Fixed
- Removed fabricated demo profile/session fallbacks and fake local-success session revocation mutations in `frontend/src/app/profile/page.tsx`.
- Removed silent hardcoded provider fallbacks in `frontend/src/app/settings/page.tsx` and `frontend/src/components/settings/SettingsModal.tsx`, and synced LLM/embedding selections on provider change.
- Updated `frontend/src/types/index.ts` (`WAIVED_BY_COUNSEL`, `AUDIT_ERROR`, `UNVERIFIED_COVENANT`, `chunk_id`, `ingestion_status`, `task_id`) and added `frontend/tests/api_and_auth_fail_closed.test.tsx` (3/3 passing, `tsc --noEmit` exit 0).

---

## [Unreleased] - 2026-12-15 05:20:00 UTC+05:30

### Added
- **Phase 4A — Persistent Checkpointer, LangGraph Engine & Graph Routes**:
  - Created `backend/src/backend/agents/checkpointer.py` with PostgreSQL-backed persistent checkpointer (`PostgresCheckpointSaver` / `AsyncPostgresSaver` support, `JsonPlusSerializer(pickle_fallback=False)`), `CheckpointStoreError`, and `CheckpointCorruptedError` (fail-closed, no `MemorySaver` fallback).
  - Added `backend/tests/test_checkpointer_persistence.py` and expanded `backend/tests/test_analyzer_graph.py` (10/10 passing).

### Changed
- Removed `MemorySaver()` default from `create_contract_analysis_graph` and `ContractAnalysisEngine`; wired `app.state.analysis_engine` in `backend/src/backend/app/main.py` `lifespan` and `Depends(get_analysis_engine)` in `routes/contracts.py`.
- Updated `ContractAnalysisState` (`org_id`, `initiated_by_user_id`, `error`, `errors`, `audit_mode`, `counsel_notes`, `compliance_score`), fixed `fetch_contract_metadata` to include `"contract_id"`, preserved prior waivers across refinement loops, fixed `iteration_count`/`max_iterations` off-by-one, persisted `last_result` JSONB to `contract_analysis_threads`, and deprecated broken `agents/retriever.py`.

### Security
- Enforced `check_contract_access`, `thread_id` regex validation, cross-tenant `thread_id` collision rejection (HTTP 409), `SELECT ... FOR UPDATE` row locking, `"human_review" in snapshot.next` guard (HTTP 409 on finalized threads), and HTTP 503 (`Retry-After: 5`) on checkpointer outages.

### Fixed
- **Phase 4B — Fail-Closed Audit Export & Telemetry Alignment**:
  - Exported `ContractNotFoundError`, `PolicyNotFoundError`, and `AuditIncompleteError` in `services/export.py`; removed dummy contract/policy fabrication, required ingested clauses (`> 0`) and persisted audit results, included `MISSING_COVENANT`/`UNVERIFIED_COVENANT`/`AUDIT_ERROR` in `risk_score`, read persisted HITL decisions without re-running CRAG, and eliminated PDF+JSON metric double-counting.
  - Protected `GET /metrics` in `routes/metrics.py` with authentication, removed private Prometheus internal hooks in `utils/metrics.py`, avoided root logger `basicConfig` mutation at import time in `utils/logging.py`, and aligned `utils/tracking.py` with `settings.mlflow_enabled`.
  - Verified with 16/16 passing tests in `backend/tests/test_export.py` and `backend/tests/test_metrics_and_tracking.py`.

---

## [Unreleased] - 2026-12-15 01:15:00 UTC+05:30

### Changed
- **Phase 3A — Retrievers (`rag.py`, `multi_vector_retriever.py`, `hybrid_retriever.py`)**:
  - Updated `rag.py` and `LegalMultiVectorRetriever` to decode `pgvector` string/array/ndarray embeddings cleanly, safely register `pgvector` on raw connections, populate `retrieval_score`, and raise `RetrievalError` on retrieval/DB failures instead of silently returning `[]`.
  - Offloaded synchronous DB/embedding operations in `LegalMultiVectorRetriever.retrieve_clauses` and `HybridLegalRetriever.retrieve` via `asyncio.to_thread`, preserved RRF rank ordering across `parent_documents`, and normalized `str(id)` keys during hybrid score fusion.
  - Added `backend/tests/test_retrievers.py` (2/2 passing).

### Security
- Enforced mandatory `contract_id` scoping in `LegalMultiVectorRetriever.retrieve_clauses` and `rag.retrieve_relevant_chunks_with_metadata` (raising `ValueError` on missing/empty/invalid `contract_id`), preventing unscoped cross-tenant `clauses` scans.

---

## [Unreleased] - 2026-12-15 01:13:00 UTC+05:30

### Changed
- **Phase 3C — CRAG Pipeline, Jev Confidence Routing & `sanitize_citations`**:
  - Widened `CRAGCitation.chunk_id` to `Optional[Union[int, str]]` for UUID `parent_documents.id` support, added `normalize_citation_whitespace` (`\xa0`, `\u200b`, whitespace run collapsing), removed the 4-word prefix fallback and cross-chunk concatenation, enforced per-chunk matching with `chunk_index` hint prioritization, rejected trivial/malformed quotes, clamped `relevance_score` to `[0.0, 1.0]`, and deduplicated on `(chunk_index, normalized_quote.lower())`.
  - Updated `execute_crag_audit_pipeline` to pass `rule.get("query", r_name)` to `multi_vector_retriever.retrieve_clauses` when `settings.enable_multi_vector` and `contract_id` are set.
  - Added reusable `httpx.AsyncClient` lifecycle, strict choice validation (`CORRECT` / `AMBIGUOUS` / `INCORRECT`), and `>= 0.60` confidence gating in `_grade_with_jev` to escalate to `grade_retrieval_quality` on low confidence, unknown choice, non-200 HTTP, or error.

### Security
- **Fail-Closed CRAG Grading, Auditing, Classification & Refinement**:
  - Added typed `CRAGGradingError`, `CRAGAuditError`, `PolicyClassificationError`, and `RefinementError`.
  - `grade_retrieval_quality` and `filter_and_recompose_chunks` now reject unknown grades, preserve `<= 0.0` confidence and empty `AMBIGUOUS` indices, deduplicate indices, and raise `CRAGGradingError` on LLM/validation errors or all-out-of-bounds indices.
  - `audit_covenant_crag` now downgrades `SATISFIED` with zero verified citations to `UNVERIFIED_COVENANT` and fails closed with `status="AUDIT_ERROR"` on unknown status or exception.
  - `classify_contract_type` wraps `sample_text[:1500]` in `<contract_sample>` delimiters, validates `recommended_policy_id` against `available_policies`, and raises `PolicyClassificationError` on failure.
  - `refine_findings_with_feedback` removes the `"waive"` substring heuristic auto-waiver fallback, validates statuses, preserves omitted rules, and raises `RefinementError` on failure.
  - Verified with 21/21 deterministic offline tests in `backend/tests/test_crag_pipeline.py` and `backend/tests/test_crag_jev.py`.

---

## [Unreleased] - 2026-12-15 01:11:00 UTC+05:30

### Added
- **Phase 3B — LLM Provider Wiring & Fail-Closed Inference**:
  - Exported `LLMUnavailableError` and `LLMResponseError` from `src/backend/app/services/llm.py` and added offline unit tests in `backend/tests/test_llm_service.py` (2/2 passing).

### Changed
- Wired `HFInferenceService.generate_json` to `get_active_setting()` and decrypted `user_settings` credentials/Ollama base URLs (`openai`, `anthropic`, `gemini`, `ollama`, and `HF_TOKEN`-backed HuggingFace inference).

### Removed
- Removed `_heuristic_fallback` from `HFInferenceService` and the non-JSON `Key: Value` parser fallback from `_extract_json` so unconfigured or malformed LLM responses fail closed instead of returning fabricated audit results.

---

## [Unreleased] - 2026-12-15 01:07:00 UTC+05:30

### Security
- **Phase 2B — Hierarchical RBAC, Multi-Tenancy & Admin Endpoints**:
  - Hardened `check_contract_access` in `services/rbac.py` to fail closed on null/empty `org_id`, fail closed when `created_by_user_id IS NULL` (for non-admin/non-grantee/non-`org_wide` access), default missing creator priority to `100`, remove the `user.role` string admin bypass (requiring `user.is_admin is True`), and normalize naive `expires_at` datetimes to UTC.
  - Enforced UUID, `permission_level` (`view`/`edit`/`admin`), and same-organization target-user validation in `grant_contract_access`, organization-scoped `role_id` validation in `update_member_role`, and mandatory non-empty `org_id` filtering in `update_org_role`.
  - Protected `GET /admin/org/roles` and `GET /admin/org/members` with `require_admin` in `routes/admin.py`, mapped `ValueError`/cross-tenant/not-found errors to `400`/`403`/`404`, and masked internal 500 errors.

### Changed
- Rewrote `backend/tests/test_rbac_hierarchy.py` to run deterministically offline with `FakeDBPool` (removing `skipif(not is_db_connected())`) and added vertical-slice tests for fail-closed RBAC and admin org-boundary enforcement (10/10 passing).
- Rewrote `backend/tests/test_rbac_properties.py` so Hypothesis property tests exercise the real `rbac.check_contract_access` against `FakeDBPool` instead of a local decoy function.

---

## [Unreleased] - 2026-12-15 01:04:00 UTC+05:30

### Security
- **Phase 2C — Contracts CRUD, Upload & Policies Tenant Isolation**:
  - Enforced fail-closed tenant and user identity checks in `list_contracts`, removed `created_by_user_id IS NULL` exposure to non-admins, and scoped seniority subqueries by `m.org_id = c.org_id`.
  - Enforced contract ownership / RBAC checks on `GET /contracts/tasks/{task_id}` and scoped all policies CRUD (`create`, `get`, `list`, `update`, `delete`) and default policy seeding by `org_id`.
  - Added streamed `MAX_UPLOAD_SIZE` enforcement with partial-file cleanup, `<= 255`-char filename truncation, and path-confined file deletion on `DELETE /contracts/{id}`.

### Fixed
- Prevented `CardinalityViolation` 500s for multi-org users in `list_contracts`.
- Persisted `task_id` and `ingestion_status` during contract upload and failed closed with HTTP 503 when both Celery enqueue and sync fallback fail.
- Validated `PolicyCreate.rules` (`name`, `query`, `threshold` in `[0.0, 1.0]`) and `GET /contracts/` pagination bounds (`skip >= 0`, `1 <= limit <= 100`).
- Added 3 `/tdd` vertical-slice tests in `backend/tests/test_policies_and_contracts.py` (12/12 passing).

---

## [Unreleased] - 2026-12-15 01:02:00 UTC+05:30

### Security
- **Phase 2A — Auth, OTP, Session Rotation & Profile Security**:
  - Enforced `EmailStr` validation on `OTPRequest.email` and `OTPVerify.email`, active user checks (`users.is_active = TRUE`) in `get_current_user`, `verify_email_otp`, and `refresh_user_tokens`, and strict `user.is_admin` enforcement in `require_admin` (removing role-string privilege escalation).
  - Hardened OTP generation and delivery in `services/auth.py` using `secrets.randbelow`, preserving active attempt counts against lockout bypasses, redacting plaintext OTPs from logs, restricting `dev_otp` strictly to `development`/`test` environments, and failing closed (HTTP 503) when email delivery fails in non-dev/non-test environments.
  - Locked OTP verification (`SELECT ... FOR UPDATE`, `attempts < 5`) and removed uninvited user/tenant auto-enrollment into `SELECT id FROM organizations LIMIT 1`.
  - Hardened refresh token rotation with `SELECT ... FOR UPDATE` and atomic `UPDATE ... WHERE is_revoked = FALSE RETURNING`, scoped `family_id` revocation with `AND user_id = %s` in `revoke_user_sessions`, and added `ORDER BY m.org_id LIMIT 1` for multi-org users.
  - Removed `ensure_profile_schema()` per-request DDL execution, removed fabricated profile/session entries, added UUID validation on `revoke_single_session`, validated `avatar_url` against unsafe schemes, and sanitized 500 error responses in `routes/auth.py`.
  - Converted `backend/tests/test_auth_and_rbac.py` to deterministic offline execution (13/13 passing, 0 skipped).

---

## [Unreleased] - 2026-12-15 00:58:00 UTC+05:30

### Security
- **Phase 1B — Config, Secrets, Crypto & SSRF Hardening**:
  - Centralized `docusage_env`, `jwt_secret`, `secret_key`, `enable_dev_otp`, `cors_origins`, and `ollama_base_url` in `Settings`, failing closed when secrets are unset outside `development`/`test`.
  - Upgraded Fernet key derivation in `get_fernet_cipher()` to HKDF-SHA256 to preserve full entropy for secrets >32 bytes, and raised `CredentialDecryptionError` on invalid/tampered ciphertext in `decrypt_api_key()`.
  - Hardened `is_safe_ollama_url()` against SSRF (DNS resolution, IPv4-mapped IPv6 unwrapping, RFC 1918/loopback/link-local/multicast/reserved/unspecified blocking, URL credential rejection), disabled HTTP redirects in `fetch_ollama_tags()`, and enforced URL validation on both `GET /settings/ollama/models` and `POST /settings/`.

### Fixed
- Validated provider IDs in `save_provider_setting()`, allowed clearing stored API keys when `api_key == ""`, mapped `ValueError` to HTTP 400 in `routes/settings.py`, and prevented raw exception leakage on HTTP 500 responses.
- Added 4 `/tdd` vertical-slice tests in `backend/tests/test_security_and_settings.py` (10/10 passing).

---

## [Unreleased] - 2026-12-15 00:56:00 UTC+05:30

### Added
- **Phase 1C — File Processing, Chunking & Celery Worker Reliability**:
  - Added unit tests in `backend/tests/test_worker_ingestion.py` covering DOCX table/header/footer extraction, non-UTF-8 `.txt` decoding, hierarchical parent/child chunking with overlap, symlink traversal rejection, idempotent ingestion retries, ingestion status updates, and Celery worker reliability settings.

### Changed
- Configured `celery_app` with `task_acks_late=True`, `task_reject_on_worker_lost=True`, `task_soft_time_limit=300`, and `task_time_limit=600`.
- Updated `backend/tests/test_properties.py` so `test_validate_contract_metadata_soundness_property` checks behavioral invariants without duplicating implementation logic, `test_clean_text_formatting_invariants` allows preserved financial symbols, and `test_hierarchical_chunking_token_preservation_invariant` checks all non-whitespace tokens.

### Fixed
- `file_processing.py`: Extracted DOCX tables and headers/footers alongside paragraphs, and added `utf-8` -> `cp1252` -> `latin-1` -> `errors="replace"` fallback for `.txt` files.
- `helpers.py`: Preserved `$`, `%`, `.`, `-` in `clean_text`; applied `overlap` in `chunk_text` and `hierarchical_chunk_document`; attached distinct `parent_text` / `parent_index` metadata so large sections split into smaller overlapping child chunks without 1:1 duplication.
- `worker/tasks.py`: Made `ingest_contract_with_parents` idempotent on retry (deleting prior `clauses` and `parent_documents` in-transaction), stored distinct parent sections vs. child clauses, and updated `contracts.ingestion_status` to `'completed'` on success or `'failed'` (with rollback and re-raise) on error.

### Security
- `worker/tasks.py`: Enforced `os.path.realpath` containment checks against `data/contracts/` to reject symlink traversal outside the allowed directory with `PermissionError`.

---

## [Unreleased] - 2026-12-15 00:55:00 UTC+05:30

### Added
- **Phase 1A — DB Pool, Schema & Health Readiness**:
  - Added `GET /health/ready` readiness endpoint in `backend/src/backend/app/main.py` checking PostgreSQL (`SELECT 1`) and Redis (`PING`), returning HTTP 503 when unhealthy and HTTP 200 when ready.
  - Added `DatabaseUnavailableError`, `init_db_pool()`, `close_db_pool()`, and `pgvector` adapter registration on connection checkout in `backend/src/backend/app/utils/db.py`.
  - Added `contract_analysis_threads` table (`idx_analysis_threads_contract`), `idx_clauses_embedding` HNSW vector index, `contracts.ingestion_status` / `contracts.task_id`, and `org_id` columns on `policies` and `user_settings` in `scripts/setup_db.sql`.
  - Added `backend/tests/test_db_and_schema.py` (7 offline TDD tests).

### Changed
- Replaced `SimpleConnectionPool` with lock-guarded `ThreadedConnectionPool` and removed silent `localhost` fallback on `OperationalError` in `backend/src/backend/app/utils/db.py`.
- Converted `expires_at` columns in `contract_access_grants`, `refresh_tokens`, and `auth_otp_codes` to `TIMESTAMPTZ` in `scripts/setup_db.sql`.

### Fixed
- Rolled back (or closed/discarded if broken) pooled connections on `release_db_connection()` to prevent `InFailedSqlTransaction` pool poisoning.
- Prevented premature `DELETE FROM clauses` before `ingest_contract_with_parents()` succeeds and fixed `UnboundLocalError` in `finally:` on early DB connection failure in `scripts/migrate_to_multi_vector.py`.

### Security
- Hardened `backend/Dockerfile` to set `PYTHONPATH=/app` and run the runtime container as non-root `appuser`.

---

## [Unreleased] - 2026-12-15 00:36:00 UTC+05:30

### Added
- **Phase 0A — Backend Test Harness & Offline Fakes**:
  - Added offline test harness in `backend/tests/conftest.py` forcing `DOCUSAGE_ENV=test` with `enable_jev_grader=False` and `mlflow_enabled=False`, and providing `fake_db_pool`, `fake_llm`, `fake_embedding_model`, and `fake_async_result` fixtures.
  - Added deterministic offline fakes in `backend/tests/fakes.py` (`FakePGCursor`, `FakePGConnection`, `FakeDBPool` with `InFailedSqlTransaction` and `FOR UPDATE` tracking, `FakeLLMClient` failing loudly on unscripted prompts, `FakeEmbeddingModel` producing 768-dim normalized vectors, and `FakeAsyncResult`).

### Changed
- **Phase 0A — Pytest Config & Dependencies**:
  - Unified `pytest.ini` and `backend/pytest.ini` to register the `integration` marker and resolve `src.backend.*` and `backend/tests` from both repository root and `backend/`.
  - Updated `backend/requirements.txt` and `requirements.txt` with missing runtime and test dependencies (`anyio`, `pytest-asyncio`, `numpy`, `langgraph-checkpoint-postgres`, `psycopg[binary]`, `psycopg-pool`, `email-validator`).

---

## [Unreleased] - 2026-12-15 00:33:00 UTC+05:30

### Added
- **Phase 0B — Frontend Test Harness & `fakeFetch` Seam**:
  - Added `FakeHttpRouter` and `installFakeFetch` in `frontend/tests/helpers/fakeFetch.ts` for deterministic offline `globalThis.fetch` mocking with method/path/regex matching, JSON/Blob/PDF responses, request header/JSON/`FormData` inspection, and loud errors on unmocked routes.

### Changed
- **Phase 0B — Vitest Isolation**:
  - Updated `frontend/tests/setup.ts` to clear `localStorage` and restore all Vitest mocks in `beforeEach` for cross-test isolation.

---

## [Unreleased] - 2026-09-22 01:26:00 UTC+05:30

### Added
- **BuildKit Acceleration & Cache Mounts**:
  - `backend/Dockerfile`: Integrated official standalone `uv` binary (`ghcr.io/astral-sh/uv:latest`) and `--mount=type=cache,target=/root/.cache/uv` for host-persisted wheel cache, dropping Python package installation time from 3 minutes to ~12 seconds.
  - `frontend/Dockerfile`: Integrated `--mount=type=cache,target=/root/.npm` for package downloads and `--mount=type=cache,target=/app/.next/cache` for Next.js Turbopack compiler cache.
- **Next.js Standalone Runtime Mode**:
  - Added `frontend/next.config.mjs` with `output: "standalone"`, tracing minimal dependencies for deployment.
  - 3-stage multi-stage frontend build (`deps` -> `builder` -> `runner`) with minimal Node Alpine runner image (~120MB vs ~850MB previously).
- **Multi-Stage Backend Container**:
  - Two-stage build isolating `uv venv /opt/venv` in a builder stage and running from a clean `python:3.12-slim` runner stage.
- **Root and Subsystem `.dockerignore` Specifications**:
  - Added root `.dockerignore` and expanded `backend/.dockerignore` and `frontend/.dockerignore` to prevent test suites, caches, and uploaded contract files from streaming across the Docker daemon build context.

### Changed
- **Docker Compose Build Deduplication**:
  - Tagged `backend` and `celery` with shared `image: docusage-backend:latest`, eliminating redundant duplicate image builds for the shared Python codebase.
  - Tagged `frontend` with `image: docusage-frontend:latest`.
- **Container Startup Latency Tuning**:
  - Reduced `backend` healthcheck interval to 5s, timeout to 3s, retries to 3, and start_period to 5s.
  - Reduced `postgres` and `redis` healthcheck intervals to 3s.
  - Configured `frontend.depends_on: { backend: { condition: service_healthy } }` to eliminate cold start HTTP race conditions.

---

## [0.3.0] - 2026-09-22 01:20:00 UTC+05:30

### Added
- **Passwordless Sign-In & Sign-Up Flows (`/login`, `/signup`)**:
  - Reusable, dual-mode `AuthForm` component providing seamless toggle between Sign In and Create Account modes.
  - Dedicated routes `/login` and `/signup` with custom preselected modes, email validation, and 6-digit verification code entry.
  - Quick Persona Selector for development and demo clearance testing (Partner, Senior Counsel, Associate, Junior Analyst).
- **Secure Global Logout Flow (`/logout`)**:
  - Dedicated `/logout` page providing clear confirmation and countdown redirect back to `/login`.
  - Full session revocation with API endpoint `POST /auth/logout` that invalidates active refresh tokens on the backend.
  - Global `Navbar` logout trigger with user dropdown menu and drawer integration that flushes client state and cached session credentials.
- **Executive Legal User Profile Workspace (`/profile`)**:
  - Comprehensive 4-tab executive profile management suite:
    - **Identity & Credentials**: Manage full name, legal executive title, department, contact telephone, and biography.
    - **Jurisdictions & Clearance**: View primary tenant organization, assigned seniority rank ($P1 \dots P100$), administrative clearance badge, and multi-jurisdiction practice tags (US Federal, DE Delaware, NY New York, CA California, UK England & Wales, EU Transatlantic).
    - **Audit & Review Preferences**: Custom toggles for auto-expanding severe covenant deviations, strict verbatim quote verification, high-risk email alerts, and default AI model provider.
    - **Active Device Sessions**: Inspect active sessions with IP addresses, browser agents, login timestamps, and revoke individual sessions or trigger global logout.
- **Backend Authentication & Profile APIs**:
  - `GET /auth/profile`: Retrieve rich user profile with organization details, seniority rank, jurisdictions, and preferences.
  - `PUT /auth/profile`: Update user profile metadata, contact info, jurisdictions, and audit preferences.
  - `POST /auth/logout`: Revoke active refresh token session.
  - `GET /auth/sessions`: List active login sessions and device metadata.
  - `POST /auth/sessions/revoke`: Revoke a specific session by token family.
  - `POST /auth/sessions/revoke-all`: Revoke all active sessions for the authenticated user.
- **Automated Database Schema Migration (`ensure_profile_schema`)**:
  - Added profile columns to `users` table: `title`, `department`, `phone`, `bio`, `jurisdictions` (TEXT[]), `timezone`, and `preferences` (JSONB).
  - Updated `scripts/setup_db.sql` with default columns and executive seed profile data.
- **Stitch MCP UI Prototype Screens**:
  - Screen `5ce739b3` in project `7626343136948846304`: Dual-Mode Authentication Portal.
  - Screen `c88df3c2` in project `7626343136948846304`: Legal Executive Profile Workspace.

### Changed
- **Navbar User Account Experience**: Added interactive executive avatar dropdown menu displaying current user, role badge, seniority rank ($P1 \dots P100$), direct links to Profile, Settings, and immediate Log Out.
- **Next.js Vitest Test Setup**: Added standardized App Router mocks (`useRouter`, `usePathname`, `useSearchParams`) in `tests/setup.ts` to ensure clean testing across all component suites.

### Fixed
- Fixed Vitest router invariant error in `Navbar.tsx` by providing default navigation mocks and safe router handling.
- Fixed `test_crag_pipeline.py` to isolate HuggingFace fallback grading from Jev System 1 fast path.
- Verified all 72 Pytest tests passing and 3 skipped cleanly with `uv`.
- Verified all 23 Vitest frontend unit tests passing across all 7 test files.
- Verified all 13 Next.js routes compile and build in under 1 second.

---

## [0.2.0] - 2026-09-22 00:46:00 UTC+05:30

### Added
- **Bright Mode & Dark Mode Theming**: Full dual-theme architecture powered by CSS custom properties and Stitch design tokens (`Academic Precision` / `IEEE SANKALP` light palette and `Titanium and Zinc` dark palette).
- **Anti-FOUC Theme Initialization**: Zero-flash inline script in `src/app/layout.tsx` that reads user preference from `localStorage` or `prefers-color-scheme` before first paint.
- **Theme Provider & Switcher**: Responsive `ThemeProvider` context and animated `ThemeToggle` (Sun/Moon) component with touch targets $\ge 44\text{px}$.
- **Multi-Device Responsiveness**:
  - Sliding navigation drawer for mobile viewports (`< 768px`) with touch-friendly tap targets and backdrop dismiss.
  - Adaptive 2-segment tab switcher (`Clauses` $\leftrightarrow$ `Findings`) in the legal reviewer for mobile and tablet viewports.
  - Mobile bottom-sheet Decision Dock optimized for thumb-reach ergonomics.
  - Mobile safe-area viewport configuration (`viewport-fit=cover`).
  - Single-DOM responsive table in `ContractTable` with smooth horizontal touch-scrolling.
- **Dedicated Page Separation of Concerns**:
  - `/contracts`: Dedicated searchable, filterable document hub with lifecycle status tabs (`All`, `Pending Review`, `Compliant`, `Archived`).
  - `/policies/new`: Dedicated full-page policy and covenant rule builder, decoupling policy management from rule creation.
  - `/settings`: Dedicated full-page system and AI model provider configuration workspace.
- **Documentation & Changelog Maintenance Protocol**: Institutional requirement in `README.md`, `ARCHITECTURE.md`, and `CHANGELOG.md` requiring synchronized updates on every commit.

### Changed
- **Decluttered Executive Dashboard (`/`)**: Replaced duplicate full contract table with an executive cockpit featuring responsive KPI scorecards (`StatsBar`), an urgent Action Required Queue, a recent activity stream, and a quick ingestion dropzone.
- **Streamlined Legal Reviewer (`/contracts/[id]`)**: Consolidated export actions (PDF, JSON) into a clean dropdown menu and refined policy selector.
- **Cleaned Analytics & Evals (`/evals`)**: Replaced raw database text with clean KPI summary tiles and a searchable contract selector.
- **Simplified Seniority Governance (`/admin/roles`)**: Replaced mathematical formula paragraphs with a clean visual Seniority Ladder and responsive member assignment table.
- **Modernized Settings Modals & Drawers (`SettingsModal`, `AccessGrantModal`, `UploadModal`)**: Updated all modal overlays with semantic theme tokens and accessible focus states.
- **Modern Scrollbars**: Replaced non-standard WebKit scrollbars with standard `scrollbar-width: thin; scrollbar-color: ...` and progressive enhancement fallback.

### Removed
- Removed engineering clutter and buzzwords ("pgvector embeddings", "HUGGINGFACE CRAG • ZERO HALLUCINATIONS", "Table: evals (PostgreSQL)", "Mathematical Guarantee") from all user-facing screens.
- Removed duplicate `ContractTable` from the root Dashboard page.
- Removed hardcoded dark background hex colors (`#09090b`, `#121214`, `#18181b`, `#27272a`) in favor of semantic CSS theme tokens.

### Fixed
- Fixed missing mobile navigation where navigation links were hidden on screens `< 768px` without a fallback menu.
- Fixed layout squishing and horizontal overflow on tablet and mobile viewports.
- Fixed TypeScript property mismatches in `AccessGrantModal` (`m.email`, `g.granted_at`).
- Fixed testing library DOM collisions by eliminating duplicate mobile/desktop elements in `ContractTable`.
- Verified 18/18 Vitest unit tests passing across all 6 suites.
- Verified 10/10 Next.js routes statically generated and compiled via Turbopack in 499ms.
