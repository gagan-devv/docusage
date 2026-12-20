from datetime import datetime, timezone
import json
import logging
import os
from typing import Any, Optional
from src.backend.worker.celery_app import celery_app
from src.backend.app.config import settings
from src.backend.app.services.storage import (
    StorageTransientError,
    materialize_contract_for_reading,
    migrate_local_contracts_to_r2,
)
from src.backend.app.utils.file_processing import read_document_pages
from src.backend.app.utils.helpers import hierarchical_chunk_document
from src.backend.app.services.embeddings import get_active_embedding_model
from src.backend.app.services.rag import generate_embeddings
from src.backend.app.utils.db import get_db_connection, release_db_connection

logger = logging.getLogger("docusage.worker")


def _update_ingestion_status(
    cursor: Any,
    contract_id: Any,
    status: str,
    error: Optional[str] = None,
) -> None:
    updated_at = datetime.now(timezone.utc).isoformat()
    clean_error = str(error).strip()[:2000] if error else None
    if clean_error is None:
        cursor.execute(
            """
            UPDATE contracts
            SET ingestion_status = %s,
                metadata = (COALESCE(metadata, '{}'::jsonb) - 'ingestion_error')
                           || jsonb_build_object('ingestion_updated_at', %s)
            WHERE id = %s
            """,
            (status, updated_at, str(contract_id)),
        )
    else:
        cursor.execute(
            """
            UPDATE contracts
            SET ingestion_status = %s,
                metadata = COALESCE(metadata, '{}'::jsonb)
                           || jsonb_build_object('ingestion_error', %s, 'ingestion_updated_at', %s)
            WHERE id = %s
            """,
            (status, clean_error, updated_at, str(contract_id)),
        )


def _mark_processing(contract_id: Any) -> None:
    """Persist ingestion_status='processing' and clear stale errors before work begins."""
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        _update_ingestion_status(cursor, contract_id, "processing", error=None)
        conn.commit()
        cursor.close()
    except Exception as status_err:
        logger.debug("Could not mark ingestion_status='processing' for %s: %s", contract_id, status_err)
    finally:
        if conn is not None:
            release_db_connection(conn)


def _resolve_contract_org_id(contract_id: Any) -> str | None:
    """Look up contracts.org_id without interfering with main ingestion transaction."""
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT org_id FROM contracts WHERE id = %s", (str(contract_id),))
        row = cursor.fetchone()
        cursor.close()
        if row and row[0]:
            import uuid
            return str(uuid.UUID(str(row[0])))
    except Exception:
        return None
    finally:
        if conn is not None:
            release_db_connection(conn)
    return None


def ingest_contract_with_parents(
    contract_id: Any,
    file_path: str,
    org_id: str | None = None,
) -> int:
    """
    Updated ingestion with parent-child hierarchy.
    - Stores distinct parent documents (sections) in parent_documents table
    - Stores smaller overlapping child chunks (clauses) in clauses table with parent references
    - Idempotent on retry and updates contracts.ingestion_status
    """
    conn = None
    try:
        _mark_processing(contract_id)
        with materialize_contract_for_reading(file_path) as target_path:
            pages = read_document_pages(target_path)

        parent_documents = []
        parent_index_map = {}
        child_chunks = []

        for page in pages:
            page_num = page.get("page_number", 1)
            page_text = page.get("text", "")
            if not page_text.strip():
                continue

            page_chunks = hierarchical_chunk_document(page_text, max_chunk_size=512, overlap=64)

            for chk in page_chunks:
                section_header = chk.get("section_header", "Document")
                clause_type = chk.get("clause_type", "Clause")
                parent_key = (page_num, chk.get("parent_index", 0))

                if parent_key not in parent_index_map:
                    parent_text = chk.get("parent_text", chk["text"])
                    parent_entities = {
                        "page_number": page_num,
                        "section_header": section_header,
                        "clause_type": "Section",
                    }
                    parent_index_map[parent_key] = len(parent_documents)
                    parent_documents.append({
                        "contract_id": str(contract_id),
                        "section_header": section_header,
                        "clause_type": "Section",
                        "text": parent_text,
                        "page_number": page_num,
                        "metadata": parent_entities,
                    })

                entities = {
                    "page_number": page_num,
                    "section_header": section_header,
                    "clause_type": clause_type,
                }
                child_chunks.append({
                    "contract_id": str(contract_id),
                    "text": chk["text"],
                    "clause_type": clause_type,
                    "entities": entities,
                    "parent_doc_idx": parent_index_map[parent_key],
                })

        if not child_chunks:
            conn = get_db_connection()
            cursor = conn.cursor()
            _update_ingestion_status(cursor, contract_id, "completed")
            conn.commit()
            cursor.close()
            return 0

        resolved_org_id = org_id if org_id is not None else _resolve_contract_org_id(contract_id)
        active_embedding_model = get_active_embedding_model(org_id=resolved_org_id)

        parent_texts = [p["text"] for p in parent_documents]
        parent_embeddings = (
            generate_embeddings(parent_texts, org_id=resolved_org_id)
            if resolved_org_id
            else generate_embeddings(parent_texts)
        )

        child_texts = [c["text"] for c in child_chunks]
        child_embeddings = (
            generate_embeddings(child_texts, org_id=resolved_org_id)
            if resolved_org_id
            else generate_embeddings(child_texts)
        )

        conn = get_db_connection()
        cursor = conn.cursor()

        # Idempotent retry: clear prior ingestion artifacts for this contract inside the transaction
        cursor.execute("DELETE FROM clauses WHERE contract_id = %s", (str(contract_id),))
        cursor.execute("DELETE FROM parent_documents WHERE contract_id = %s", (str(contract_id),))

        parent_ids = []
        for parent, emb in zip(parent_documents, parent_embeddings):
            cursor.execute(
                """
                INSERT INTO parent_documents
                (contract_id, section_header, clause_type, text, embedding, metadata, embedding_model)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (
                    parent["contract_id"],
                    parent["section_header"],
                    parent["clause_type"],
                    parent["text"],
                    str(emb),
                    json.dumps(parent["metadata"]),
                    active_embedding_model,
                ),
            )
            parent_id = cursor.fetchone()[0]
            parent_ids.append(parent_id)

        for child, emb in zip(child_chunks, child_embeddings):
            parent_id = parent_ids[child["parent_doc_idx"]]
            cursor.execute(
                """
                INSERT INTO clauses
                (contract_id, text, clause_type, entities, embedding, parent_document_id, embedding_model)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    child["contract_id"],
                    child["text"],
                    child["clause_type"],
                    json.dumps(child["entities"]),
                    str(emb),
                    str(parent_id),
                    active_embedding_model,
                ),
            )

        _update_ingestion_status(cursor, contract_id, "completed")
        conn.commit()
        cursor.close()
        return len(child_chunks)
    except Exception as e:
        logger.error(f"Ingestion failed for contract {contract_id}: {e}")
        error_message = str(e).strip() or type(e).__name__
        try:
            if conn is None:
                conn = get_db_connection()
            else:
                conn.rollback()
            err_cursor = conn.cursor()
            _update_ingestion_status(err_cursor, contract_id, "failed", error=error_message)
            conn.commit()
            err_cursor.close()
        except Exception as status_err:
            logger.error(f"Failed to update ingestion_status='failed' for {contract_id}: {status_err}")
        raise
    finally:
        if conn is not None:
            release_db_connection(conn)

@celery_app.task(
    autoretry_for=(StorageTransientError,),
    retry_backoff=True,
    max_retries=3,
)
def ingest_contract_task(contract_id: Any, file_path: str) -> int:
    return ingest_contract_with_parents(contract_id, file_path)


@celery_app.task(
    name="src.backend.worker.tasks.migrate_local_contracts_task",
    ignore_result=True,
)
def migrate_local_contracts_task() -> dict[str, Any]:
    """Periodic task that moves locally stored fallback contracts to R2 when healthy."""
    if not settings.r2_auto_migrate_enabled:
        return {"status": "disabled"}

    lock = None
    try:
        import redis

        redis_client = redis.Redis(
            host=settings.redis_host,
            port=settings.redis_port,
            password=settings.redis_password or None,
            db=0,
        )
        lock = redis_client.lock("docusage:r2_migration_lock", timeout=240, blocking=False)
        if not lock.acquire(blocking=False):
            return {"status": "locked"}
    except Exception as exc:
        logger.debug("Proceeding without Redis migration lock: %s", exc)
        lock = None

    try:
        summary = migrate_local_contracts_to_r2()
        return {
            "status": "ok" if summary.r2_healthy else "r2_unavailable",
            "r2_healthy": summary.r2_healthy,
            "scanned": summary.scanned,
            "migrated": summary.migrated,
            "skipped": summary.skipped,
            "failed": summary.failed,
        }
    finally:
        if lock is not None:
            try:
                lock.release()
            except Exception:
                pass


ingest_contract = ingest_contract_with_parents
