import asyncio
import logging
import os
import sys

sys.path.append(os.path.abspath("backend"))
from src.backend.app.utils.db import get_db_connection, release_db_connection
from src.backend.worker.tasks import ingest_contract_with_parents

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("migration")


async def migrate():
    """Migrate all existing contracts to MultiVector (parent_documents) format."""
    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()

        # 1. Fetch all contracts
        cursor.execute("SELECT id, file_path FROM contracts;")
        contracts = cursor.fetchall()

        if not contracts:
            logger.info("No contracts found to migrate.")
            return

        logger.info(f"Found {len(contracts)} contracts to migrate.")

        for contract_id, file_path in contracts:
            logger.info(f"Migrating contract {contract_id} ({file_path})...")

            if not os.path.exists(file_path):
                logger.warning(f"File {file_path} not found for contract {contract_id}, skipping.")
                continue

            # Check if it already has parent documents
            cursor.execute("SELECT COUNT(*) FROM parent_documents WHERE contract_id = %s;", (str(contract_id),))
            count = cursor.fetchone()[0]
            if count > 0:
                logger.info(f"Contract {contract_id} already has {count} parent documents, skipping.")
                continue

            # Capture legacy clause IDs before ingestion so we never delete data if ingestion fails
            cursor.execute("SELECT id FROM clauses WHERE contract_id = %s;", (str(contract_id),))
            old_clause_ids = [row[0] for row in cursor.fetchall()]

            # Ingest using the new parent-child chunking first
            num_chunks = ingest_contract_with_parents(contract_id, file_path)
            logger.info(f"Migrated contract {contract_id}: {num_chunks} child clauses created with parents.")

            # Delete legacy clauses only after new parent-child ingestion has succeeded
            if old_clause_ids:
                logger.info(f"Removing {len(old_clause_ids)} legacy clauses for contract {contract_id}...")
                cursor.execute("DELETE FROM clauses WHERE id = ANY(%s);", (old_clause_ids,))
                conn.commit()

    except Exception as e:
        logger.error(f"Migration failed: {e}")
    finally:
        if cursor is not None:
            cursor.close()
        if conn is not None:
            release_db_connection(conn)


if __name__ == "__main__":
    asyncio.run(migrate())
