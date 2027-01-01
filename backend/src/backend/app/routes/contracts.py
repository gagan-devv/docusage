from fastapi import APIRouter, UploadFile, File, HTTPException, Depends, Response, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from src.backend.app.services.contracts import save_contract, get_contract
from src.backend.app.services.storage import (
    StorageError,
    StorageNotFoundError,
    StorageTransientError,
    content_type_for_extension,
    open_contract_stream,
    store_contract_file,
)
from src.backend.app.models.contracts import ContractCreate, ContractResponse, EvalResponse
from src.backend.app.routes.auth import (
    get_current_user,
    get_accessible_contract_id,
    get_editable_contract_id,
    get_admin_contract_id,
)
from src.backend.app.services.rbac import CurrentUser, check_contract_access
from src.backend.app.utils.db import get_db_connection, release_db_connection
from typing import Any, List, Optional, Literal
from pydantic import BaseModel
from src.backend.agents.analyzer import (
    ContractAnalysisEngine,
    ContractNotFoundError,
    PolicyNotFoundError,
    ThreadAlreadyFinalizedError,
    ThreadNotFoundError,
)
from src.backend.agents.checkpointer import CheckpointStoreError
from src.backend.app.services.circuit_breaker import CircuitOpenError
from src.backend.app.services.rate_limiter import RateLimitExceededError
import asyncio
import re
import tempfile
import uuid
import os

router = APIRouter()

_THREAD_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_TERMINAL_THREAD_STATUSES = frozenset(
    {"APPROVED_BY_LEGAL", "REJECTED_BY_LEGAL", "WAIVED_BY_COUNSEL", "AUTO_COMPLETED", "FAILED"}
)


def _validate_thread_id(thread_id: Optional[str]) -> str:
    if thread_id is None:
        return str(uuid.uuid4())
    if not _THREAD_ID_RE.match(thread_id):
        raise HTTPException(status_code=400, detail="Invalid thread_id format")
    return thread_id


def _rate_limit_response(
    exc: RateLimitExceededError,
    thread_id: str,
    contract_id: Any,
    policy_id: Optional[int] = None,
) -> JSONResponse:
    """Return HTTP 429 with Retry-After and Package A's canonical failed shape."""
    return JSONResponse(
        status_code=429,
        headers={"Retry-After": str(exc.retry_after_seconds)},
        content={
            "thread_id": thread_id,
            "status": "FAILED",
            "is_interrupted": False,
            "awaiting_human_decision": False,
            "failure_reason": str(exc),
            "error_code": exc.error_code,
            "retry_after_seconds": exc.retry_after_seconds,
            "available_at": exc.available_at,
            "funding_mode": exc.funding_mode,
            "next_step": [],
            "state": {
                "contract_id": contract_id,
                "policy_id": policy_id,
                "thread_id": thread_id,
                "status": "FAILED",
                "failure_reason": str(exc),
                "error_code": exc.error_code,
                "risk_score": None,
                "compliance_score": None,
                "awaiting_human_decision": False,
                "funding_mode": exc.funding_mode,
            },
        },
    )


def get_analysis_engine(request: Request) -> ContractAnalysisEngine:
    engine = getattr(request.app.state, "analysis_engine", None)
    if engine is None:
        raise CheckpointStoreError("Analysis engine checkpointer is unavailable")
    return engine


def _lookup_thread_record(thread_id: str) -> Optional[dict]:
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT contract_id, org_id, status FROM contract_analysis_threads WHERE thread_id = %s",
            (thread_id,),
        )
        row = cursor.fetchone()
        cursor.close()
        if row:
            return {"contract_id": str(row[0]), "org_id": str(row[1]), "status": row[2]}
        return None
    except (CircuitOpenError, HTTPException):
        raise
    except Exception as exc:
        raise CheckpointStoreError(f"Thread metadata store unavailable: {exc}") from exc
    finally:
        if conn is not None:
            release_db_connection(conn)


def _lock_and_fetch_thread_for_review(thread_id: str) -> Optional[dict]:
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT contract_id, org_id, status FROM contract_analysis_threads WHERE thread_id = %s FOR UPDATE",
            (thread_id,),
        )
        row = cursor.fetchone()
        conn.commit()
        cursor.close()
        if row:
            return {"contract_id": str(row[0]), "org_id": str(row[1]), "status": row[2]}
        return None
    except (CircuitOpenError, HTTPException):
        raise
    except Exception as exc:
        if conn is not None:
            try:
                conn.rollback()
            except Exception:
                pass
        raise CheckpointStoreError(f"Thread metadata store unavailable: {exc}") from exc
    finally:
        if conn is not None:
            release_db_connection(conn)

ALLOWED_EXTENSIONS = {".pdf", ".docx", ".txt"}
MAX_UPLOAD_SIZE = 25 * 1024 * 1024  # 25 MB
UPLOAD_CHUNK_SIZE = 64 * 1024  # 64 KB

class HumanReviewRequest(BaseModel):
    action: Literal["approve", "reject", "revise"]
    feedback: Optional[str] = None

async def _enqueue_or_run_ingestion(contract_id: str, file_path: str) -> tuple[Optional[str], str]:
    """Enqueue Celery ingestion task, falling back to synchronous ingestion if broker is unavailable."""
    from src.backend.app.services.contracts import update_contract_ingestion_state

    # Persist 'queued' before enqueueing so a fast worker's 'processing' state cannot be overwritten.
    await update_contract_ingestion_state(
        contract_id,
        ingestion_status="queued",
        task_id=None,
        ingestion_error=None,
    )

    try:
        from src.backend.worker.tasks import ingest_contract_task
        async_result = ingest_contract_task.delay(contract_id, file_path)
        task_id = getattr(async_result, "id", None)
        return task_id, "queued"
    except Exception:
        try:
            from src.backend.worker.tasks import ingest_contract
            ingest_contract(contract_id, file_path)
            ingestion_status = "completed"
            await update_contract_ingestion_state(
                contract_id,
                ingestion_status=ingestion_status,
                task_id=None,
                ingestion_error=None,
            )
            return None, ingestion_status
        except (CircuitOpenError, HTTPException):
            raise
        except Exception as exc:
            err_msg = str(exc).strip() or type(exc).__name__
            try:
                await update_contract_ingestion_state(
                    contract_id,
                    ingestion_status="failed",
                    task_id=None,
                    ingestion_error=err_msg,
                )
            except Exception:
                pass
            raise HTTPException(
                status_code=503,
                detail="Contract ingestion service unavailable",
            )


@router.post("/upload", response_model=ContractResponse)
async def upload_contract(file: UploadFile = File(...), user: CurrentUser = Depends(get_current_user)):
    raw_filename = os.path.basename(file.filename or "")
    ext = os.path.splitext(raw_filename)[1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file format '{ext}'. Allowed formats: {', '.join(sorted(ALLOWED_EXTENSIONS))}"
        )

    stem = os.path.splitext(raw_filename)[0] or "contract"
    max_stem_len = max(1, 255 - len(ext))
    safe_name = f"{stem[:max_stem_len]}{ext}"

    contract_id = str(uuid.uuid4())
    total_size = 0
    tmp_fd, tmp_path = tempfile.mkstemp(suffix=ext)
    try:
        with os.fdopen(tmp_fd, "wb") as f:
            while True:
                chunk = await file.read(UPLOAD_CHUNK_SIZE)
                if not chunk:
                    break
                total_size += len(chunk)
                if total_size > MAX_UPLOAD_SIZE:
                    raise HTTPException(
                        status_code=413,
                        detail="File exceeds maximum allowed upload size (25MB)",
                    )
                f.write(chunk)

        if total_size == 0:
            raise HTTPException(
                status_code=400,
                detail="Uploaded file is empty",
            )

        try:
            storage_result = await asyncio.to_thread(
                store_contract_file,
                contract_id,
                ext,
                tmp_path,
                file.content_type,
            )
        except StorageError as exc:
            raise HTTPException(
                status_code=503,
                detail="Contract object storage unavailable",
            ) from exc
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)

    file_path = storage_result.file_path
    contract = await save_contract(
        name=safe_name,
        file_path=file_path,
        metadata={
            "size": total_size,
            "storage_backend": storage_result.backend,
            "fallback_used": storage_result.fallback_used,
        },
        contract_id=contract_id,
        org_id=user.org_id,
        created_by_user_id=user.id,
        ingestion_status="pending",
        task_id=None,
    )

    task_id, ingestion_status = await _enqueue_or_run_ingestion(contract.id, file_path)
    if task_id is not None:
        from src.backend.app.services.contracts import update_contract_ingestion_state
        await update_contract_ingestion_state(
            contract.id,
            ingestion_status=ingestion_status,
            task_id=task_id,
            ingestion_error=None,
        )

    contract.task_id = task_id
    contract.ingestion_status = ingestion_status
    contract.ingestion_error = None
    return contract

@router.get("/", response_model=List[ContractResponse])
async def get_all_contracts(
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    user: CurrentUser = Depends(get_current_user),
):
    from src.backend.app.services.contracts import list_contracts
    return await list_contracts(skip=skip, limit=limit, user_id=user.id, is_admin=user.is_admin, org_id=user.org_id)

@router.get("/tasks/{task_id}")
async def get_task_status(task_id: str, user: CurrentUser = Depends(get_current_user)):
    from src.backend.app.services.contracts import get_contract_by_task_id
    from src.backend.app.routes.auth import check_contract_access

    contract = await get_contract_by_task_id(task_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Task not found")
    if not await check_contract_access(user, str(contract.id), required_level="view"):
        raise HTTPException(status_code=403, detail="Access denied")

    try:
        from celery.result import AsyncResult
        from src.backend.worker.celery_app import celery_app
        result = AsyncResult(task_id, app=celery_app)
        return {
            "task_id": task_id,
            "status": result.status,
            "ready": result.ready(),
            "result": result.result if result.ready() and not isinstance(result.result, Exception) else str(result.result) if result.ready() else None
        }
    except Exception as e:
        return {"task_id": task_id, "status": "UNKNOWN", "error": str(e)}

@router.get("/{contract_id}", response_model=ContractResponse)
async def get_contract_by_id(contract_id: str, user: CurrentUser = Depends(get_current_user)):
    from src.backend.app.services.rbac import check_contract_access, contract_exists
    if not await check_contract_access(user, contract_id, required_level="view"):
        if not await contract_exists(contract_id):
            raise HTTPException(status_code=404, detail="Contract not found")
        raise HTTPException(
            status_code=403,
            detail="Forbidden: Insufficient seniority priority or access permissions",
        )
    contract = await get_contract(contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Contract not found")
    return contract


@router.post("/{contract_id}/retry-ingestion", response_model=ContractResponse)
async def retry_contract_ingestion(contract_id: str = Depends(get_editable_contract_id)):
    contract = await get_contract(contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Contract not found")

    if contract.ingestion_status in {"queued", "processing"}:
        raise HTTPException(
            status_code=409,
            detail=f"Contract ingestion is already {contract.ingestion_status}",
        )

    task_id, ingestion_status = await _enqueue_or_run_ingestion(contract.id, contract.file_path)
    if task_id is not None:
        from src.backend.app.services.contracts import update_contract_ingestion_state
        await update_contract_ingestion_state(
            contract.id,
            ingestion_status=ingestion_status,
            task_id=task_id,
            ingestion_error=None,
        )

    updated = await get_contract(contract.id)
    if updated:
        return updated

    contract.task_id = task_id
    contract.ingestion_status = ingestion_status
    contract.ingestion_error = None
    contract.metadata = {k: v for k, v in (contract.metadata or {}).items() if k != "ingestion_error"}
    return contract

@router.get("/{contract_id}/download")
async def download_contract(contract_id: str = Depends(get_accessible_contract_id)):
    contract = await get_contract(contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Contract not found")

    try:
        chunk_iter, content_length = await asyncio.to_thread(open_contract_stream, contract.file_path)
    except StorageNotFoundError:
        raise HTTPException(status_code=404, detail="Contract file not found in storage")
    except PermissionError:
        raise HTTPException(status_code=404, detail="Contract file path invalid")
    except StorageTransientError:
        raise HTTPException(status_code=503, detail="Contract storage temporarily unavailable")

    ext = os.path.splitext(contract.name)[1].lower() or os.path.splitext(contract.file_path)[1].lower()
    media_type = content_type_for_extension(ext)
    safe_download_name = re.sub(r'[^A-Za-z0-9._ -]', "_", os.path.basename(contract.name or f"{contract.id}{ext}"))
    headers = {"Content-Disposition": f'attachment; filename="{safe_download_name}"'}
    if content_length is not None:
        headers["Content-Length"] = str(content_length)

    return StreamingResponse(chunk_iter, media_type=media_type, headers=headers)

@router.get("/{contract_id}/evals", response_model=List[EvalResponse])
async def get_evals_for_contract(contract_id: str = Depends(get_accessible_contract_id)):
    from src.backend.app.services.contracts import get_contract_evals
    return await get_contract_evals(contract_id)

@router.get("/{contract_id}/clauses")
async def get_clauses_for_contract(contract_id: str = Depends(get_accessible_contract_id)):
    from src.backend.app.services.contracts import get_contract_clauses_list
    return await get_contract_clauses_list(contract_id)

@router.delete("/{contract_id}", status_code=204)
async def remove_contract(contract_id: str = Depends(get_admin_contract_id)):
    from src.backend.app.services.contracts import delete_contract
    deleted = await delete_contract(contract_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Contract not found")
    return None

@router.post("/{contract_id}/graph/start/{policy_id}")
async def start_graph_analysis(
    policy_id: int,
    thread_id: Optional[str] = None,
    contract_id: str = Depends(get_accessible_contract_id),
    user: CurrentUser = Depends(get_current_user),
    engine: ContractAnalysisEngine = Depends(get_analysis_engine),
):
    session_id = _validate_thread_id(thread_id)
    if thread_id is not None:
        existing_record = _lookup_thread_record(session_id)
        if existing_record and (
            existing_record["contract_id"] != str(contract_id)
            or existing_record["org_id"] != str(user.org_id)
        ):
            raise HTTPException(
                status_code=409,
                detail="Thread ID already belongs to another contract or organization",
            )
        existing_state = await engine.aget_state(session_id)
        if existing_state:
            st = existing_state.get("state", {})
            if str(st.get("contract_id")) != str(contract_id) or (
                st.get("org_id") and str(st.get("org_id")) != str(user.org_id)
            ):
                raise HTTPException(
                    status_code=409,
                    detail="Thread ID already belongs to another contract or organization",
                )

    try:
        return await engine.astart_review(
            contract_id=contract_id,
            policy_id=policy_id,
            thread_id=session_id,
            org_id=user.org_id,
            initiated_by_user_id=user.id,
        )
    except (ContractNotFoundError, PolicyNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except RateLimitExceededError as exc:
        return _rate_limit_response(exc, thread_id=session_id, contract_id=contract_id, policy_id=policy_id)
    except CheckpointStoreError as exc:
        return JSONResponse(
            status_code=503,
            content={"detail": str(exc)},
            headers={"Retry-After": "5"},
        )


@router.get("/graph/{thread_id}")
async def get_graph_status(
    thread_id: str,
    user: CurrentUser = Depends(get_current_user),
    engine: ContractAnalysisEngine = Depends(get_analysis_engine),
):
    _validate_thread_id(thread_id)
    record = _lookup_thread_record(thread_id)
    state = await engine.aget_state(thread_id)

    if not record and not state:
        raise HTTPException(status_code=404, detail="Graph thread not found")

    contract_id = (
        record["contract_id"]
        if record
        else str(state["state"].get("contract_id", ""))
    )
    if not await check_contract_access(user, contract_id, required_level="view"):
        raise HTTPException(status_code=403, detail="Access denied")

    if not state:
        raise HTTPException(status_code=404, detail="Graph thread not found")
    return state


@router.post("/graph/{thread_id}/review")
async def submit_graph_review(
    thread_id: str,
    review: HumanReviewRequest,
    user: CurrentUser = Depends(get_current_user),
    engine: ContractAnalysisEngine = Depends(get_analysis_engine),
):
    _validate_thread_id(thread_id)
    record = _lock_and_fetch_thread_for_review(thread_id)
    if record:
        if not await check_contract_access(user, record["contract_id"], required_level="view"):
            raise HTTPException(status_code=403, detail="Access denied")
        if record.get("status") in _TERMINAL_THREAD_STATUSES:
            raise HTTPException(
                status_code=409,
                detail=f"Thread '{thread_id}' is already finalized",
            )
    else:
        existing_state = await engine.aget_state(thread_id)
        if not existing_state:
            raise HTTPException(status_code=404, detail=f"No active session for thread_id: {thread_id}")
        contract_id = str(existing_state["state"].get("contract_id", ""))
        if not await check_contract_access(user, contract_id, required_level="view"):
            raise HTTPException(status_code=403, detail="Access denied")

    try:
        return await engine.asubmit_human_decision(
            thread_id, action=review.action, feedback=review.feedback
        )
    except ThreadAlreadyFinalizedError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except (ThreadNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except RateLimitExceededError as exc:
        fallback_contract_id = record["contract_id"] if record else ""
        return _rate_limit_response(exc, thread_id=thread_id, contract_id=fallback_contract_id)
    except CheckpointStoreError as exc:
        return JSONResponse(
            status_code=503,
            content={"detail": str(exc)},
            headers={"Retry-After": "5"},
        )


@router.post("/{contract_id}/analyze/{policy_id}")
async def analyze_contract(
    policy_id: int,
    contract_id: str = Depends(get_accessible_contract_id),
    user: CurrentUser = Depends(get_current_user),
    engine: ContractAnalysisEngine = Depends(get_analysis_engine),
):
    session_id = str(uuid.uuid4())
    try:
        return await engine.astart_review(
            contract_id=contract_id,
            policy_id=policy_id,
            thread_id=session_id,
            org_id=user.org_id,
            initiated_by_user_id=user.id,
        )
    except (ContractNotFoundError, PolicyNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except RateLimitExceededError as exc:
        return _rate_limit_response(exc, thread_id=session_id, contract_id=contract_id, policy_id=policy_id)
    except CheckpointStoreError as exc:
        return JSONResponse(
            status_code=503,
            content={"detail": str(exc)},
            headers={"Retry-After": "5"},
        )


@router.get("/{contract_id}/export")
async def export_contract_audit(
    policy_id: Optional[int] = 1,
    format: Optional[str] = "json",
    contract_id: str = Depends(get_accessible_contract_id),
    user: CurrentUser = Depends(get_current_user),
):
    from src.backend.app.services.export import generate_audit_json_data, generate_audit_pdf_bytes

    try:
        if format and format.lower() == "pdf":
            pdf_bytes = await generate_audit_pdf_bytes(contract_id, policy_id, org_id=user.org_id)
            filename = f"Docusage_Audit_{contract_id[:8]}.pdf"
            return Response(
                content=pdf_bytes,
                media_type="application/pdf",
                headers={"Content-Disposition": f"attachment; filename={filename}"}
            )
        return await generate_audit_json_data(contract_id, policy_id, org_id=user.org_id)
    except (ContractNotFoundError, PolicyNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        err_name = type(exc).__name__
        if err_name in ("ContractNotFoundError", "PolicyNotFoundError"):
            raise HTTPException(status_code=404, detail=str(exc))
        if err_name == "AuditIncompleteError":
            raise HTTPException(status_code=422, detail=str(exc))
        raise
