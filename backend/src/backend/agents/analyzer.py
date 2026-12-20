import asyncio
import json
import logging
import uuid
from typing import Any, Dict, List, Optional, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from src.backend.agents.checkpointer import CheckpointStoreError
from src.backend.app.config import settings
from src.backend.app.services.circuit_breaker import CircuitOpenError
from src.backend.app.services.crag import (
    CRAGFinding,
    execute_crag_audit_pipeline,
    refine_findings_with_feedback,
)
from src.backend.app.services.llm import ProviderNotConfiguredError
from src.backend.app.services.provider_manager import get_active_setting
from src.backend.app.services.rag import retrieve_relevant_chunks_with_metadata
from src.backend.app.services.rate_limiter import (
    FundingMode,
    RateLimitExceededError,
    rate_limiter,
    resolve_funding_mode,
)
from src.backend.app.utils.db import get_db_connection, release_db_connection
from src.backend.app.utils.metrics import contract_evaluations_total
from src.backend.app.utils.tracking import track_contract_evaluation

logger = logging.getLogger("docusage.analyzer")

PROVIDER_NOT_CONFIGURED_REASON = (
    "No LLM provider credentials configured. Configure a provider in Settings to run an audit."
)


class ContractNotFoundError(Exception):
    """Raised when the requested contract does not exist."""


class PolicyNotFoundError(Exception):
    """Raised when the requested policy does not exist or has no rules."""


class ThreadAlreadyFinalizedError(Exception):
    """Raised when a human decision is submitted to a finalized or non-paused thread."""


class ThreadNotFoundError(ValueError):
    """Raised when a graph thread does not exist."""


class ContractAnalysisState(TypedDict):
    contract_id: Any
    policy_id: int
    thread_id: str
    org_id: Optional[str]
    initiated_by_user_id: Optional[str]
    audit_mode: str
    funding_mode: str
    rules: List[Dict[str, Any]]
    retrieved_clauses: Dict[str, List[str]]
    candidate_chunks: Dict[str, List[Dict[str, Any]]]
    crag_findings: List[Dict[str, Any]]
    citations: List[Dict[str, Any]]
    deviations: List[Dict[str, Any]]
    risk_score: Optional[float]
    compliance_score: Optional[float]
    counsel_notes: Optional[str]
    status: str
    error: Optional[str]
    failure_reason: Optional[str]
    error_code: Optional[str]
    awaiting_human_decision: bool
    errors: List[str]
    human_action: Optional[str]  # 'approve', 'reject', 'revise'
    human_feedback: Optional[str]
    iteration_count: int
    max_iterations: int


def fetch_policy_rules(policy_id: int, org_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """Fetch policy rules from the database; fail closed with PolicyNotFoundError if missing."""
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        if org_id:
            cursor.execute("SELECT rules FROM policies WHERE id = %s AND org_id = %s", (policy_id, str(org_id)))
        else:
            cursor.execute("SELECT rules FROM policies WHERE id = %s", (policy_id,))
        row = cursor.fetchone()
        cursor.close()
    finally:
        release_db_connection(conn)

    if not row or not row[0]:
        raise PolicyNotFoundError(f"Policy {policy_id} not found or has no rules")
    return row[0]


def fetch_contract_metadata(contract_id: Any) -> Dict[str, Any]:
    """Fetch contract name, metadata, and contract_id from database; raise ContractNotFoundError if missing."""
    try:
        valid_uuid = str(uuid.UUID(str(contract_id)))
    except (ValueError, AttributeError) as exc:
        raise ContractNotFoundError(f"Invalid contract ID: {contract_id}") from exc

    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT name, metadata FROM contracts WHERE id = %s", (valid_uuid,))
        row = cursor.fetchone()
        cursor.close()
    finally:
        release_db_connection(conn)

    if not row:
        raise ContractNotFoundError(f"Contract {contract_id} not found")
    return {"contract_id": valid_uuid, "name": row[0], "metadata": row[1] or {}}


def persist_eval_metric(contract_id: Any, metric_name: str, value: float) -> None:
    """Save compliance or risk metric to evals table."""
    try:
        valid_uuid = str(uuid.UUID(str(contract_id)))
    except (ValueError, AttributeError):
        return

    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO evals (contract_id, metric_name, value) VALUES (%s, %s, %s)",
            (valid_uuid, metric_name, value),
        )
        conn.commit()
        cursor.close()
    except Exception:
        pass
    finally:
        if conn:
            release_db_connection(conn)


def persist_thread_state(
    thread_id: str,
    contract_id: Any,
    org_id: Optional[str],
    policy_id: int,
    created_by_user_id: Optional[str],
    status: str,
    last_result: Dict[str, Any],
) -> None:
    """Persist thread status and last_result JSONB into contract_analysis_threads."""
    if not org_id:
        return
    try:
        valid_contract_uuid = str(uuid.UUID(str(contract_id)))
        valid_org_uuid = str(uuid.UUID(str(org_id)))
        valid_user_uuid = str(uuid.UUID(str(created_by_user_id))) if created_by_user_id else None
    except (ValueError, AttributeError):
        return

    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO contract_analysis_threads (
                thread_id, contract_id, org_id, policy_id, created_by_user_id, status, last_result, updated_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, NOW())
            ON CONFLICT (thread_id) DO UPDATE SET
                status = EXCLUDED.status,
                last_result = EXCLUDED.last_result,
                updated_at = NOW()
            """,
            (
                thread_id,
                valid_contract_uuid,
                valid_org_uuid,
                policy_id,
                valid_user_uuid,
                status,
                json.dumps(last_result, default=str),
            ),
        )
        conn.commit()
        cursor.close()
    except Exception as exc:
        logger.warning("Failed to persist thread state for %s: %s", thread_id, exc)
    finally:
        if conn:
            release_db_connection(conn)


# ----------------------------------------------------------------------
# Graph Node Implementations (Corrective RAG - CRAG)
# ----------------------------------------------------------------------


async def retriever_node(state: ContractAnalysisState) -> Dict[str, Any]:
    """Agent Node: Retrieves candidate chunks relevant to each policy rule."""
    contract_id = state["contract_id"]
    rules = state.get("rules") or []
    retrieved_texts: Dict[str, List[str]] = {}
    candidate_chunks: Dict[str, List[Dict[str, Any]]] = {}

    try:
        if not rules:
            rules = fetch_policy_rules(state["policy_id"], org_id=state.get("org_id"))
        # Validate contract exists early so ContractNotFoundError surfaces cleanly
        fetch_contract_metadata(contract_id)
    except CircuitOpenError as exc:
        err_msg = str(exc)
        logger.error("Circuit open during retriever setup: %s", err_msg)
        return {
            "rules": rules,
            "retrieved_clauses": retrieved_texts,
            "candidate_chunks": candidate_chunks,
            "risk_score": None,
            "compliance_score": None,
            "status": "FAILED",
            "error": err_msg,
            "failure_reason": err_msg,
            "error_code": "CIRCUIT_OPEN",
            "awaiting_human_decision": False,
            "errors": [*state.get("errors", []), err_msg],
        }

    if settings.enable_multi_vector and contract_id:
        # Multi-vector retrieval runs inside execute_crag_audit_pipeline; skip duplicate single-vector pass.
        return {
            "rules": rules,
            "retrieved_clauses": retrieved_texts,
            "candidate_chunks": candidate_chunks,
            "status": "retrieved",
        }

    for rule in rules:
        r_name = rule.get("name", "rule")
        query = rule.get("query", r_name)
        try:
            chunks = retrieve_relevant_chunks_with_metadata(
                query,
                contract_id,
                top_k=3,
                org_id=state.get("org_id"),
                user_id=state.get("initiated_by_user_id"),
            )
        except CircuitOpenError as exc:
            err_msg = str(exc)
            logger.error("Circuit open during retrieval for rule '%s': %s", r_name, err_msg)
            return {
                "rules": rules,
                "retrieved_clauses": retrieved_texts,
                "candidate_chunks": candidate_chunks,
                "risk_score": None,
                "compliance_score": None,
                "status": "FAILED",
                "error": err_msg,
                "failure_reason": err_msg,
                "error_code": "CIRCUIT_OPEN",
                "awaiting_human_decision": False,
                "errors": [*state.get("errors", []), err_msg],
            }
        except Exception as exc:
            if type(exc).__name__ in ("CircuitOpenError", "RetryExhaustedError"):
                raise
            is_rate_limit = isinstance(exc, RateLimitExceededError)
            err_msg = str(exc) if is_rate_limit else f"Retrieval failed for rule '{r_name}': {exc}"
            err_code = exc.error_code if is_rate_limit else "RETRIEVAL_ERROR"
            logger.error(err_msg)
            return {
                "rules": rules,
                "retrieved_clauses": retrieved_texts,
                "candidate_chunks": candidate_chunks,
                "risk_score": None,
                "compliance_score": None,
                "status": "FAILED",
                "error": err_msg,
                "failure_reason": err_msg,
                "error_code": err_code,
                "awaiting_human_decision": False,
                "errors": [*state.get("errors", []), err_msg],
            }
        candidate_chunks[r_name] = chunks
        retrieved_texts[r_name] = [c.get("text", "") for c in chunks]

    return {
        "rules": rules,
        "retrieved_clauses": retrieved_texts,
        "candidate_chunks": candidate_chunks,
        "status": "retrieved",
    }


def _findings_to_deviations(findings: List[CRAGFinding]) -> List[Dict[str, Any]]:
    deviations = []
    for f in findings:
        if f.status in ("DEVIATION", "MISSING_COVENANT"):
            deviations.append(
                {
                    "rule": f.rule_name,
                    "risk": "HIGH" if f.status == "DEVIATION" else "MEDIUM",
                    "reason": f.rationale,
                    "status": f.status,
                    "confidence_score": f.confidence_score,
                    "citations": f.model_dump().get("citations", []),
                    "suggested_redline": f.suggested_redline,
                }
            )
    return deviations


def _collect_citations(findings: List[CRAGFinding]) -> List[Dict[str, Any]]:
    citations: List[Dict[str, Any]] = []
    for f in findings:
        citations.extend(f.model_dump().get("citations", []))
    return citations


def _compute_risk_score(findings: List[CRAGFinding], rules: List[Dict[str, Any]]) -> float:
    total_rules = max(1, len(rules)) if rules else max(1, len(findings))
    unfulfilled = sum(1 for f in findings if f.status in ("DEVIATION", "MISSING_COVENANT"))
    return float(unfulfilled / total_rules)


def _provider_not_configured_state(state: ContractAnalysisState, reset_human: bool = False) -> Dict[str, Any]:
    result: Dict[str, Any] = {
        "crag_findings": [],
        "citations": [],
        "deviations": [],
        "risk_score": None,
        "compliance_score": None,
        "status": "FAILED",
        "error": PROVIDER_NOT_CONFIGURED_REASON,
        "failure_reason": PROVIDER_NOT_CONFIGURED_REASON,
        "error_code": "PROVIDER_NOT_CONFIGURED",
        "awaiting_human_decision": False,
        "errors": [*state.get("errors", []), PROVIDER_NOT_CONFIGURED_REASON],
    }
    if reset_human:
        result["human_action"] = None
        result["human_feedback"] = None
    return result


async def auditor_node(state: ContractAnalysisState) -> Dict[str, Any]:
    """Agent Node: Audits chunks using CRAG or refines prior findings with counsel feedback."""
    if state.get("status") == "FAILED" or state.get("error"):
        err_msg = state.get("failure_reason") or state.get("error") or "Audit aborted due to prior failure"
        return {
            "risk_score": None,
            "compliance_score": None,
            "status": "FAILED",
            "error": err_msg,
            "failure_reason": err_msg,
            "error_code": state.get("error_code") or "EXECUTION_ERROR",
            "awaiting_human_decision": False,
        }

    rules = state.get("rules", [])
    candidate_chunks = state.get("candidate_chunks", {})
    try:
        contract_meta = fetch_contract_metadata(state["contract_id"])
    except CircuitOpenError as exc:
        err_msg = str(exc)
        logger.error("Circuit open during auditor setup: %s", err_msg)
        return {
            "crag_findings": [],
            "citations": [],
            "deviations": [],
            "risk_score": None,
            "compliance_score": None,
            "status": "FAILED",
            "error": err_msg,
            "failure_reason": err_msg,
            "error_code": "CIRCUIT_OPEN",
            "awaiting_human_decision": False,
            "errors": [*state.get("errors", []), err_msg],
            "human_action": None,
            "human_feedback": None,
        }
    counsel_notes = state.get("counsel_notes")
    org_id = state.get("org_id")
    user_id = state.get("initiated_by_user_id")

    try:
        active_setting = await get_active_setting(org_id=org_id)
    except Exception:
        active_setting = None

    if active_setting is not None:
        provider_id = str(active_setting.get("provider") or "local").strip().lower()
        missing_creds = bool(active_setting.get("missing_credentials"))
        is_configured = active_setting.get("is_configured")
        is_platform_funded = active_setting.get("funding_mode") == FundingMode.PLATFORM.value
        if missing_creds or is_configured is False or (
            provider_id in ("openai", "anthropic", "gemini")
            and not active_setting.get("has_api_key")
            and not (is_platform_funded and is_configured is True)
        ):
            logger.warning("Audit blocked: provider '%s' is not configured (org_id=%s)", provider_id, org_id)
            return _provider_not_configured_state(state, reset_human=True)

    is_revision = state.get("human_action") == "revise" and bool(state.get("crag_findings"))

    if is_revision:
        findings = [CRAGFinding(**f) for f in state["crag_findings"]]
        risk_score = _compute_risk_score(findings, rules)
        if state.get("human_feedback"):
            try:
                refine_res = await refine_findings_with_feedback(
                    state.get("human_feedback", ""),
                    findings,
                    contract_meta.get("name", "document"),
                    org_id=org_id,
                    user_id=user_id,
                )
                findings = refine_res.get("findings", findings)
                risk_score = refine_res.get("risk_score", risk_score)
                counsel_notes = refine_res.get("counsel_notes", counsel_notes)
            except ProviderNotConfiguredError as exc:
                logger.warning("Refinement blocked due to unconfigured provider: %s", exc)
                return _provider_not_configured_state(state, reset_human=True)
            except CircuitOpenError as exc:
                err_msg = str(exc)
                logger.error("Circuit open during refinement: %s", err_msg)
                return {
                    "risk_score": None,
                    "compliance_score": None,
                    "status": "FAILED",
                    "error": err_msg,
                    "failure_reason": err_msg,
                    "error_code": "CIRCUIT_OPEN",
                    "awaiting_human_decision": False,
                    "errors": [*state.get("errors", []), err_msg],
                    "human_action": None,
                    "human_feedback": None,
                }
            except Exception as exc:
                if type(exc).__name__ in ("CircuitOpenError", "RetryExhaustedError"):
                    raise
                is_rate_limit = isinstance(exc, RateLimitExceededError)
                err_msg = str(exc) if is_rate_limit else f"Refinement failed: {exc}"
                err_code = exc.error_code if is_rate_limit else "AUDIT_ERROR"
                logger.error(err_msg)
                return {
                    "risk_score": None,
                    "compliance_score": None,
                    "status": "FAILED",
                    "error": err_msg,
                    "failure_reason": err_msg,
                    "error_code": err_code,
                    "awaiting_human_decision": False,
                    "errors": [*state.get("errors", []), err_msg],
                    "human_action": None,
                    "human_feedback": None,
                }
    else:
        try:
            findings = await execute_crag_audit_pipeline(
                rules, candidate_chunks, contract_meta, org_id=org_id, user_id=user_id
            )
        except ProviderNotConfiguredError as exc:
            logger.warning("CRAG audit blocked due to unconfigured provider: %s", exc)
            return _provider_not_configured_state(state)
        except CircuitOpenError as exc:
            err_msg = str(exc)
            logger.error("Circuit open during CRAG audit pipeline: %s", err_msg)
            return {
                "crag_findings": [],
                "citations": [],
                "deviations": [],
                "risk_score": None,
                "compliance_score": None,
                "status": "FAILED",
                "error": err_msg,
                "failure_reason": err_msg,
                "error_code": "CIRCUIT_OPEN",
                "awaiting_human_decision": False,
                "errors": [*state.get("errors", []), err_msg],
            }
        except Exception as exc:
            if type(exc).__name__ in ("CircuitOpenError", "RetryExhaustedError"):
                raise
            is_rate_limit = isinstance(exc, RateLimitExceededError)
            err_msg = str(exc) if is_rate_limit else f"CRAG audit pipeline failed: {exc}"
            err_code = exc.error_code if is_rate_limit else "AUDIT_ERROR"
            logger.error(err_msg)
            return {
                "crag_findings": [],
                "citations": [],
                "deviations": [],
                "risk_score": None,
                "compliance_score": None,
                "status": "FAILED",
                "error": err_msg,
                "failure_reason": err_msg,
                "error_code": err_code,
                "awaiting_human_decision": False,
                "errors": [*state.get("errors", []), err_msg],
            }
        if not findings:
            err_msg = "CRAG audit pipeline produced no findings"
            logger.error(err_msg)
            return {
                "crag_findings": [],
                "citations": [],
                "deviations": [],
                "risk_score": None,
                "compliance_score": None,
                "status": "FAILED",
                "error": err_msg,
                "failure_reason": err_msg,
                "error_code": "AUDIT_ERROR",
                "awaiting_human_decision": False,
                "errors": [*state.get("errors", []), err_msg],
            }
        risk_score = _compute_risk_score(findings, rules)

    all_citations = _collect_citations(findings)
    deviations = _findings_to_deviations(findings)
    iteration = state.get("iteration_count", 0) + 1

    return {
        "crag_findings": [f.model_dump() for f in findings],
        "citations": all_citations,
        "deviations": deviations,
        "risk_score": risk_score,
        "compliance_score": float(1.0 - risk_score),
        "counsel_notes": counsel_notes,
        "iteration_count": iteration,
        "human_action": None,
        "human_feedback": None,
        "status": "audited",
    }


def should_require_human_review(state: ContractAnalysisState) -> str:
    """Routing condition: terminate on FAILED; route to human_review or finalize."""
    if state.get("status") == "FAILED" or state.get("error"):
        return "failed"

    max_iter = state.get("max_iterations", 3)
    if state.get("iteration_count", 0) > max_iter:
        return "finalize"

    deviations = state.get("deviations", [])
    has_high_risk_deviation = any(
        d.get("risk") == "HIGH" and d.get("confidence_score", 0.0) >= 0.75
        for d in deviations
    )
    risk_score = state.get("risk_score")
    if (risk_score is not None and risk_score > 0.3) or has_high_risk_deviation:
        return "human_review"
    return "finalize"


def human_review_node(state: ContractAnalysisState) -> Dict[str, Any]:
    """Human-in-the-loop Node: Records human legal counsel decision."""
    action = state.get("human_action", "pending")
    return {
        "status": f"human_decision_{action}",
    }


def route_human_decision(state: ContractAnalysisState) -> str:
    """Route based on human action: 'revise' triggers refinement loop up to max_iterations."""
    action = state.get("human_action")
    if action == "revise" and state.get("iteration_count", 0) <= state.get("max_iterations", 3):
        return "refine"
    return "finalize"


def refinement_node(state: ContractAnalysisState) -> Dict[str, Any]:
    """Remediation Node: Marks state as refining with counsel feedback."""
    return {
        "status": "refining_with_feedback",
    }


def finalizer_node(state: ContractAnalysisState) -> Dict[str, Any]:
    """Finalizer Node: Computes final status & logs compliance/audit metrics."""
    if state.get("status") == "FAILED" or state.get("error"):
        err_msg = state.get("failure_reason") or state.get("error") or "Execution failed"
        return {
            "status": "FAILED",
            "risk_score": None,
            "compliance_score": None,
            "failure_reason": err_msg,
            "error": err_msg,
            "error_code": state.get("error_code") or "EXECUTION_ERROR",
            "awaiting_human_decision": False,
        }

    findings = state.get("crag_findings", [])
    if not findings:
        err_msg = "Audit produced no findings"
        return {
            "status": "FAILED",
            "risk_score": None,
            "compliance_score": None,
            "failure_reason": err_msg,
            "error": err_msg,
            "error_code": "AUDIT_ERROR",
            "awaiting_human_decision": False,
        }

    raw_risk = state.get("risk_score")
    risk_score = float(raw_risk if raw_risk is not None else 0.0)
    compliance_score = float(1.0 - risk_score)
    human_action = state.get("human_action")

    if human_action == "reject":
        final_status = "REJECTED_BY_LEGAL"
        compliance_score = 0.0
    elif human_action == "approve":
        final_status = "APPROVED_BY_LEGAL"
        compliance_score = max(compliance_score, 0.9)
    elif any(f.get("status") == "WAIVED_BY_COUNSEL" for f in findings):
        final_status = "WAIVED_BY_COUNSEL"
    else:
        final_status = "AUTO_COMPLETED"

    persist_eval_metric(state["contract_id"], "compliance_score", compliance_score)
    persist_eval_metric(state["contract_id"], "risk_score", risk_score)

    try:
        contract_evaluations_total.labels(status=final_status).inc()
    except Exception:
        pass

    track_contract_evaluation(
        contract_id=state["contract_id"],
        policy_id=state.get("policy_id"),
        metrics={
            "compliance_score": compliance_score,
            "risk_score": risk_score,
            "iteration_count": float(state.get("iteration_count", 1)),
        },
        params={
            "final_status": final_status,
            "human_action": str(human_action or "none"),
            "deviations_count": len(state.get("deviations", [])),
        },
    )

    return {
        "status": final_status,
        "risk_score": risk_score,
        "compliance_score": compliance_score,
        "awaiting_human_decision": False,
    }


# ----------------------------------------------------------------------
# Graph Factory & Manager
# ----------------------------------------------------------------------


def create_contract_analysis_graph(checkpointer: BaseCheckpointSaver):
    """Build and compile the LangGraph workflow with an explicit persistent checkpointer."""
    if checkpointer is None:
        raise CheckpointStoreError(
            "A persistent checkpointer is required; MemorySaver fallback is disabled."
        )

    builder = StateGraph(ContractAnalysisState)
    builder.add_node("retriever", retriever_node)
    builder.add_node("auditor", auditor_node)
    builder.add_node("human_review", human_review_node)
    builder.add_node("refine", refinement_node)
    builder.add_node("finalize", finalizer_node)

    builder.add_edge(START, "retriever")
    builder.add_edge("retriever", "auditor")

    builder.add_conditional_edges(
        "auditor",
        should_require_human_review,
        {"human_review": "human_review", "finalize": "finalize", "failed": END},
    )

    builder.add_conditional_edges(
        "human_review",
        route_human_decision,
        {"refine": "refine", "finalize": "finalize"},
    )

    builder.add_edge("refine", "auditor")
    builder.add_edge("finalize", END)

    return builder.compile(checkpointer=checkpointer, interrupt_before=["human_review"])


class ContractAnalysisEngine:
    """High-level facade orchestrating iterative human-in-the-loop contract reviews with CRAG."""

    def __init__(self, checkpointer: Optional[BaseCheckpointSaver] = None):
        if checkpointer is None:
            raise CheckpointStoreError(
                "ContractAnalysisEngine requires an explicit checkpointer; MemorySaver fallback is disabled."
            )
        self.checkpointer = checkpointer
        self.graph = create_contract_analysis_graph(checkpointer=self.checkpointer)

    def _format_response(self, thread_id: str, snapshot: Any) -> Dict[str, Any]:
        next_nodes = list(snapshot.next) if snapshot and snapshot.next else []
        raw_state = dict(snapshot.values) if snapshot and snapshot.values else {}
        status = raw_state.get("status", "started")
        error = raw_state.get("error")
        failure_reason = raw_state.get("failure_reason") or error
        error_code = raw_state.get("error_code")
        crag_findings = raw_state.get("crag_findings") or []

        if status == "FAILED" or error:
            status = "FAILED"
            if not error_code:
                error_code = "EXECUTION_ERROR"
            raw_state["status"] = "FAILED"
            raw_state["risk_score"] = None
            raw_state["compliance_score"] = None
            raw_state["failure_reason"] = failure_reason
            raw_state["error_code"] = error_code

        awaiting_human_decision = (
            ("human_review" in next_nodes)
            and (status != "FAILED")
            and (not failure_reason)
            and (len(crag_findings) > 0)
        )
        raw_state.setdefault("awaiting_human_decision", awaiting_human_decision)
        raw_state["awaiting_human_decision"] = awaiting_human_decision
        raw_state.setdefault("failure_reason", failure_reason)
        raw_state.setdefault("error_code", error_code)
        raw_state.setdefault("risk_score", None)
        raw_state.setdefault("compliance_score", None)
        raw_state.setdefault("funding_mode", FundingMode.BYOK.value)

        top_status = "AWAITING_HUMAN_DECISION" if awaiting_human_decision else status
        return {
            "thread_id": thread_id,
            "status": top_status,
            "is_interrupted": awaiting_human_decision,
            "awaiting_human_decision": awaiting_human_decision,
            "failure_reason": failure_reason,
            "error_code": error_code,
            "funding_mode": raw_state.get("funding_mode"),
            "next_step": next_nodes,
            "state": raw_state,
        }

    async def astart_review(
        self,
        contract_id: Any,
        policy_id: int,
        thread_id: str,
        *,
        org_id: Optional[str] = None,
        initiated_by_user_id: Optional[str] = None,
        audit_mode: str = "standard",
    ) -> Dict[str, Any]:
        config = {"configurable": {"thread_id": thread_id}}
        active_setting: Dict[str, Any] = {"provider": "local", "has_api_key": False}
        try:
            loaded = await get_active_setting(org_id=org_id)
            if isinstance(loaded, dict):
                active_setting = loaded
        except Exception as exc:
            logger.debug("Failed to load active setting in astart_review: %s", exc)

        provider = str(active_setting.get("provider") or "local").strip().lower()
        funding_mode = resolve_funding_mode(active_setting).value

        logger.info(
            "Starting contract analysis audit",
            extra={
                "contract_id": str(contract_id),
                "policy_id": policy_id,
                "thread_id": thread_id,
                "org_id": org_id,
                "user_id": initiated_by_user_id,
                "provider": provider,
                "funding_mode": funding_mode,
            },
        )

        initial_state: ContractAnalysisState = {
            "contract_id": contract_id,
            "policy_id": policy_id,
            "thread_id": thread_id,
            "org_id": org_id,
            "initiated_by_user_id": initiated_by_user_id,
            "audit_mode": audit_mode,
            "funding_mode": funding_mode,
            "rules": [],
            "retrieved_clauses": {},
            "candidate_chunks": {},
            "crag_findings": [],
            "citations": [],
            "deviations": [],
            "risk_score": None,
            "compliance_score": None,
            "counsel_notes": None,
            "status": "started",
            "error": None,
            "failure_reason": None,
            "error_code": None,
            "awaiting_human_decision": False,
            "errors": [],
            "human_action": None,
            "human_feedback": None,
            "iteration_count": 0,
            "max_iterations": 3,
        }

        async with rate_limiter.audit_slot(
            funding_mode=funding_mode,
            workspace_id=org_id,
            user_id=initiated_by_user_id,
            provider=provider,
        ):
            await self.graph.ainvoke(initial_state, config)
        snapshot = await self.graph.aget_state(config)
        resp = self._format_response(thread_id, snapshot)
        persist_thread_state(
            thread_id=thread_id,
            contract_id=contract_id,
            org_id=org_id,
            policy_id=policy_id,
            created_by_user_id=initiated_by_user_id,
            status=snapshot.values.get("status", "started"),
            last_result=snapshot.values,
        )
        return resp

    async def asubmit_human_decision(
        self,
        thread_id: str,
        action: str,
        feedback: Optional[str] = None,
    ) -> Dict[str, Any]:
        config = {"configurable": {"thread_id": thread_id}}
        snapshot = await self.graph.aget_state(config)
        if not snapshot.values:
            raise ThreadNotFoundError(f"No active session for thread_id: {thread_id}")
        if "human_review" not in (snapshot.next or ()):
            raise ThreadAlreadyFinalizedError(
                f"Thread '{thread_id}' is already finalized or not awaiting human review"
            )

        await self.graph.aupdate_state(
            config,
            {"human_action": action, "human_feedback": feedback},
        )
        snap_values = snapshot.values or {}
        org_id = snap_values.get("org_id")
        user_id = snap_values.get("initiated_by_user_id")
        active_setting: Dict[str, Any] = {"provider": "local", "has_api_key": False}
        try:
            loaded = await get_active_setting(org_id=org_id)
            if isinstance(loaded, dict):
                active_setting = loaded
        except Exception as exc:
            logger.debug("Failed to load active setting in asubmit_human_decision: %s", exc)
        provider = str(active_setting.get("provider") or "local").strip().lower()
        funding_mode = snap_values.get("funding_mode") or resolve_funding_mode(active_setting).value

        async with rate_limiter.audit_slot(
            funding_mode=funding_mode,
            workspace_id=org_id,
            user_id=user_id,
            provider=provider,
        ):
            await self.graph.ainvoke(None, config)
        final_snapshot = await self.graph.aget_state(config)
        resp = self._format_response(thread_id, final_snapshot)
        values = final_snapshot.values
        persist_thread_state(
            thread_id=thread_id,
            contract_id=values.get("contract_id"),
            org_id=values.get("org_id"),
            policy_id=values.get("policy_id", 1),
            created_by_user_id=values.get("initiated_by_user_id"),
            status=values.get("status", "unknown"),
            last_result=values,
        )
        return resp

    async def aget_state(self, thread_id: str) -> Optional[Dict[str, Any]]:
        config = {"configurable": {"thread_id": thread_id}}
        snapshot = await self.graph.aget_state(config)
        if not snapshot or not snapshot.values:
            return None
        return self._format_response(thread_id, snapshot)

    def start_review(
        self,
        contract_id: Any,
        policy_id: int,
        thread_id: str,
        *,
        org_id: Optional[str] = None,
        initiated_by_user_id: Optional[str] = None,
        audit_mode: str = "standard",
    ) -> Dict[str, Any]:
        return asyncio.run(
            self.astart_review(
                contract_id,
                policy_id,
                thread_id,
                org_id=org_id,
                initiated_by_user_id=initiated_by_user_id,
                audit_mode=audit_mode,
            )
        )

    def submit_human_decision(
        self,
        thread_id: str,
        action: str,
        feedback: Optional[str] = None,
    ) -> Dict[str, Any]:
        return asyncio.run(self.asubmit_human_decision(thread_id, action, feedback))

    def get_state(self, thread_id: str) -> Optional[Dict[str, Any]]:
        return asyncio.run(self.aget_state(thread_id))
