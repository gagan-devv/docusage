import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from src.backend.app.utils.db import get_db_connection, get_guarded_cursor, release_db_connection
from src.backend.app.models.contracts import ContractResponse, EvalResponse


def _parse_updated_at(raw_ts: object) -> Optional[datetime]:
    if isinstance(raw_ts, datetime):
        return raw_ts
    if isinstance(raw_ts, str) and raw_ts.strip():
        try:
            return datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def _row_to_contract(row) -> ContractResponse:
    raw_meta = row[3]
    parsed_meta = raw_meta if isinstance(raw_meta, dict) else json.loads(raw_meta) if raw_meta else {}
    ingestion_status = row[5] if len(row) > 5 and row[5] else "pending"
    task_id = row[6] if len(row) > 6 else None
    ingestion_error = parsed_meta.get("ingestion_error")
    updated_at = _parse_updated_at(parsed_meta.get("ingestion_updated_at"))
    return ContractResponse(
        id=str(row[0]),
        name=row[1],
        file_path=row[2],
        metadata=parsed_meta,
        created_at=row[4],
        updated_at=updated_at,
        ingestion_status=ingestion_status,
        ingestion_error=ingestion_error,
        task_id=task_id,
    )


async def save_contract(
    name: str,
    file_path: str,
    metadata: dict,
    contract_id: Optional[str] = None,
    org_id: Optional[str] = None,
    created_by_user_id: Optional[str] = None,
    access_scope: str = "seniority",
    ingestion_status: str = "pending",
    task_id: Optional[str] = None,
) -> ContractResponse:
    conn = get_db_connection()
    try:
        cursor = get_guarded_cursor(conn)
        if contract_id:
            cursor.execute(
                """
                INSERT INTO contracts (id, name, file_path, metadata, org_id, created_by_user_id, access_scope, ingestion_status, task_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id, name, file_path, metadata, created_at, ingestion_status, task_id
                """,
                (contract_id, name, file_path, json.dumps(metadata), org_id, created_by_user_id, access_scope, ingestion_status, task_id)
            )
        else:
            cursor.execute(
                """
                INSERT INTO contracts (name, file_path, metadata, org_id, created_by_user_id, access_scope, ingestion_status, task_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id, name, file_path, metadata, created_at, ingestion_status, task_id
                """,
                (name, file_path, json.dumps(metadata), org_id, created_by_user_id, access_scope, ingestion_status, task_id)
            )
        contract = cursor.fetchone()
        conn.commit()
        cursor.close()
        return _row_to_contract(contract)
    finally:
        release_db_connection(conn)


_UNSET = object()


def execute_ingestion_status_update(
    cursor: Any,
    contract_id: Any,
    ingestion_status: str,
    *,
    task_id: Any = _UNSET,
    ingestion_error: Optional[str] = None,
) -> None:
    """Execute the shared ingestion_status and metadata JSONB update on an open cursor."""
    updated_at = datetime.now(timezone.utc).isoformat()
    clean_error = str(ingestion_error).strip()[:2000] if ingestion_error else None

    set_clauses = ["ingestion_status = %s"]
    params: list[Any] = [ingestion_status]

    if task_id is not _UNSET:
        set_clauses.append("task_id = %s")
        params.append(task_id)

    if clean_error is None:
        set_clauses.append(
            "metadata = (COALESCE(metadata, '{}'::jsonb) - 'ingestion_error') "
            "|| jsonb_build_object('ingestion_updated_at', %s)"
        )
        params.append(updated_at)
    else:
        set_clauses.append(
            "metadata = COALESCE(metadata, '{}'::jsonb) "
            "|| jsonb_build_object('ingestion_error', %s, 'ingestion_updated_at', %s)"
        )
        params.extend([clean_error, updated_at])

    params.append(str(contract_id))
    cursor.execute(
        f"UPDATE contracts SET {', '.join(set_clauses)} WHERE id = %s",
        tuple(params),
    )


async def update_contract_ingestion_state(
    contract_id: str,
    ingestion_status: str,
    task_id: Optional[str] = None,
    ingestion_error: Optional[str] = None,
) -> None:
    """Persist ingestion_status, task_id, ingestion_error, and updated timestamp for a contract."""
    conn = get_db_connection()
    try:
        cursor = get_guarded_cursor(conn)
        execute_ingestion_status_update(
            cursor,
            contract_id,
            ingestion_status,
            task_id=task_id,
            ingestion_error=ingestion_error,
        )
        conn.commit()
        cursor.close()
    finally:
        release_db_connection(conn)


async def get_contract(contract_id: str) -> Optional[ContractResponse]:
    try:
        import uuid
        valid_uuid = str(uuid.UUID(str(contract_id)))
    except (ValueError, AttributeError):
        return None

    conn = get_db_connection()
    try:
        cursor = get_guarded_cursor(conn)
        cursor.execute(
            "SELECT id, name, file_path, metadata, created_at, ingestion_status, task_id FROM contracts WHERE id = %s",
            (valid_uuid,)
        )
        contract = cursor.fetchone()
        cursor.close()
        return _row_to_contract(contract) if contract else None
    finally:
        release_db_connection(conn)


async def get_contract_by_task_id(task_id: str) -> Optional[ContractResponse]:
    """Look up a contract by its Celery task_id."""
    if not task_id:
        return None
    conn = get_db_connection()
    try:
        cursor = get_guarded_cursor(conn)
        cursor.execute(
            "SELECT id, name, file_path, metadata, created_at, ingestion_status, task_id FROM contracts WHERE task_id = %s",
            (task_id,)
        )
        row = cursor.fetchone()
        cursor.close()
        return _row_to_contract(row) if row else None
    finally:
        release_db_connection(conn)


async def list_contracts(
    skip: int = 0,
    limit: int = 50,
    user_id: Optional[str] = None,
    is_admin: bool = False,
    org_id: Optional[str] = None,
) -> list[ContractResponse]:
    # Fail closed if tenant or user identity is missing
    if not org_id or not user_id:
        return []

    conn = get_db_connection()
    try:
        cursor = get_guarded_cursor(conn)
        if is_admin:
            cursor.execute(
                "SELECT id, name, file_path, metadata, created_at, ingestion_status, task_id "
                "FROM contracts WHERE org_id = %s ORDER BY created_at DESC LIMIT %s OFFSET %s",
                (str(org_id), limit, skip)
            )
        else:
            # Hierarchical Seniority + Explicit Grants RBAC Query with Tenant Scoping
            query = """
                SELECT c.id, c.name, c.file_path, c.metadata, c.created_at, c.ingestion_status, c.task_id
                FROM contracts c
                WHERE c.org_id = %s AND (
                    c.created_by_user_id = %s
                    OR c.access_scope = 'org_wide'
                    OR EXISTS (
                        SELECT 1 FROM contract_access_grants g
                        WHERE g.contract_id = c.id AND g.user_id = %s
                        AND (g.expires_at IS NULL OR g.expires_at > NOW())
                    )
                    OR COALESCE((
                        SELECT COALESCE(m.custom_priority_override, r.priority)
                        FROM organization_members m
                        JOIN organization_roles r ON m.role_id = r.id
                        WHERE m.user_id = %s AND m.org_id = c.org_id
                    ), 0) > COALESCE((
                        SELECT COALESCE(m2.custom_priority_override, r2.priority)
                        FROM organization_members m2
                        JOIN organization_roles r2 ON m2.role_id = r2.id
                        WHERE m2.user_id = c.created_by_user_id AND m2.org_id = c.org_id
                    ), 0)
                )
                ORDER BY c.created_at DESC LIMIT %s OFFSET %s
            """
            cursor.execute(query, (str(org_id), user_id, user_id, user_id, limit, skip))
        rows = cursor.fetchall()
        cursor.close()
        return [_row_to_contract(r) for r in rows]
    finally:
        release_db_connection(conn)


def _safe_delete_contract_file(file_path: Optional[str]) -> None:
    """Remove stored contract from R2 or local data/contracts/ directory."""
    from src.backend.app.services.storage import delete_stored_contract

    delete_stored_contract(file_path)


async def delete_contract(contract_id: str) -> bool:
    try:
        import uuid
        valid_uuid = str(uuid.UUID(str(contract_id)))
    except (ValueError, AttributeError):
        return False

    conn = get_db_connection()
    try:
        cursor = get_guarded_cursor(conn)
        cursor.execute("SELECT file_path FROM contracts WHERE id = %s", (valid_uuid,))
        row = cursor.fetchone()
        file_path = row[0] if row else None

        cursor.execute("DELETE FROM clauses WHERE contract_id = %s", (valid_uuid,))
        cursor.execute("DELETE FROM evals WHERE contract_id = %s", (valid_uuid,))
        cursor.execute("DELETE FROM contracts WHERE id = %s", (valid_uuid,))
        deleted = cursor.rowcount > 0
        conn.commit()
        cursor.close()
        if deleted:
            _safe_delete_contract_file(file_path)
        return deleted
    finally:
        release_db_connection(conn)

async def get_contract_evals(contract_id: str) -> list[EvalResponse]:
    try:
        import uuid
        valid_uuid = str(uuid.UUID(str(contract_id)))
    except (ValueError, AttributeError):
        return []

    conn = get_db_connection()
    try:
        cursor = get_guarded_cursor(conn)
        cursor.execute(
            "SELECT id, contract_id, metric_name, value, timestamp FROM evals WHERE contract_id = %s ORDER BY timestamp DESC",
            (valid_uuid,)
        )
        rows = cursor.fetchall()
        cursor.close()
        return [
            EvalResponse(
                id=r[0],
                contract_id=str(r[1]),
                metric_name=r[2],
                value=r[3],
                timestamp=r[4]
            )
            for r in rows
        ]
    finally:
        release_db_connection(conn)

async def get_contract_clauses_list(contract_id: str) -> list[dict]:
    try:
        import uuid
        valid_uuid = str(uuid.UUID(str(contract_id)))
    except (ValueError, AttributeError):
        return []

    conn = get_db_connection()
    try:
        cursor = get_guarded_cursor(conn)
        cursor.execute(
            "SELECT id, contract_id, text, clause_type, entities FROM clauses WHERE contract_id = %s ORDER BY id ASC",
            (valid_uuid,)
        )
        rows = cursor.fetchall()
        cursor.close()
        result = []
        for r in rows:
            raw_ent = r[4]
            ent_dict = raw_ent if isinstance(raw_ent, dict) else json.loads(raw_ent) if isinstance(raw_ent, str) and raw_ent.startswith("{") else {}
            result.append({
                "id": r[0],
                "contract_id": str(r[1]),
                "text": r[2],
                "clause_type": r[3] or "Clause",
                "entities": ent_dict,
                "page_number": ent_dict.get("page_number", 1),
                "section_header": ent_dict.get("section_header", "Document"),
            })
        return result
    finally:
        release_db_connection(conn)