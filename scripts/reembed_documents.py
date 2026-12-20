"""Re-embed stored parent_documents and clauses using the active workspace embedding model."""

import argparse
import logging
import os
import sys
from typing import Any, Dict, List, Optional, Tuple

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "backend")))

from src.backend.app.services.embeddings import (
    embed_documents,
    get_active_embedding_model,
)
from src.backend.app.utils.db import get_db_connection, release_db_connection

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("reembed")


def _fetch_target_rows(
    cursor: Any,
    table: str,
    contract_id: str,
    active_model: str,
    force: bool,
) -> List[Tuple[Any, str]]:
    if force:
        cursor.execute(f"SELECT id, text FROM {table} WHERE contract_id = %s", (contract_id,))
    else:
        cursor.execute(
            f"""
            SELECT id, text FROM {table}
            WHERE contract_id = %s
              AND (embedding_model IS NULL OR embedding_model <> %s)
            """,
            (contract_id, active_model),
        )
    return list(cursor.fetchall() or [])


def _reembed_table_rows(
    cursor: Any,
    table: str,
    rows: List[Tuple[Any, str]],
    active_model: str,
    org_id: Optional[str],
    batch_size: int,
    dry_run: bool,
) -> int:
    if not rows:
        return 0
    if dry_run:
        return len(rows)

    updated = 0
    effective_batch = max(1, min(batch_size, 100))
    for start in range(0, len(rows), effective_batch):
        batch = rows[start : start + effective_batch]
        ids = [r[0] for r in batch]
        texts = [r[1] for r in batch]
        vectors = embed_documents(texts, org_id=org_id)
        for row_id, vec in zip(ids, vectors):
            cursor.execute(
                f"UPDATE {table} SET embedding = %s, embedding_model = %s WHERE id = %s",
                (str(vec), active_model, str(row_id) if table == "parent_documents" else row_id),
            )
            updated += 1
    return updated


def reembed_documents(
    org_id: Optional[str] = None,
    contract_id: Optional[str] = None,
    batch_size: int = 50,
    force: bool = False,
    dry_run: bool = False,
) -> Dict[str, int]:
    """Re-embed stored parent_documents and clauses and stamp their embedding_model."""
    conn = None
    cursor = None
    summary = {"contracts": 0, "parent_documents": 0, "clauses": 0}
    try:
        conn = get_db_connection()
        cursor = conn.cursor()

        where_clauses: List[str] = []
        params: List[Any] = []
        if org_id:
            where_clauses.append("org_id = %s")
            params.append(str(org_id))
        if contract_id:
            where_clauses.append("id = %s")
            params.append(str(contract_id))

        sql = "SELECT id, org_id FROM contracts"
        if where_clauses:
            sql += " WHERE " + " AND ".join(where_clauses)
        cursor.execute(sql, tuple(params))
        contracts = list(cursor.fetchall() or [])

        if not contracts:
            logger.info("No matching contracts found to re-embed.")
            return summary

        for cid, c_org_id in contracts:
            cid_str = str(cid)
            resolved_org = str(c_org_id) if c_org_id else org_id
            active_model = get_active_embedding_model(org_id=resolved_org)

            parent_rows = _fetch_target_rows(
                cursor, "parent_documents", cid_str, active_model, force
            )
            clause_rows = _fetch_target_rows(
                cursor, "clauses", cid_str, active_model, force
            )

            p_count = _reembed_table_rows(
                cursor, "parent_documents", parent_rows, active_model, resolved_org, batch_size, dry_run
            )
            c_count = _reembed_table_rows(
                cursor, "clauses", clause_rows, active_model, resolved_org, batch_size, dry_run
            )

            if not dry_run:
                conn.commit()

            summary["contracts"] += 1
            summary["parent_documents"] += p_count
            summary["clauses"] += c_count
            logger.info(
                "Contract %s (model=%s, dry_run=%s): parent_documents=%d, clauses=%d",
                cid_str,
                active_model,
                dry_run,
                p_count,
                c_count,
            )

        return summary
    except Exception:
        if conn is not None:
            conn.rollback()
        raise
    finally:
        if cursor is not None:
            cursor.close()
        if conn is not None:
            release_db_connection(conn)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Re-embed stored parent_documents and clauses with the active embedding model."
    )
    parser.add_argument("--org-id", default=None, help="Scope re-embedding to a single org UUID.")
    parser.add_argument("--contract-id", default=None, help="Scope re-embedding to a single contract UUID.")
    parser.add_argument("--batch-size", type=int, default=50, help="Batch size per embedding request (max 100).")
    parser.add_argument("--force", action="store_true", help="Re-embed even rows already matching active model.")
    parser.add_argument("--dry-run", action="store_true", help="Count rows without writing to the database.")
    args = parser.parse_args()

    result = reembed_documents(
        org_id=args.org_id,
        contract_id=args.contract_id,
        batch_size=args.batch_size,
        force=args.force,
        dry_run=args.dry_run,
    )
    logger.info("Re-embedding complete: %s", result)


if __name__ == "__main__":
    main()
