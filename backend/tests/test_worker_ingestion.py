import os
from unittest.mock import MagicMock, patch
from docx import Document
import pytest

from src.backend.app.utils.file_processing import read_docx, read_txt, read_document_pages
from src.backend.app.utils.helpers import clean_text, hierarchical_chunk_document
from src.backend.worker.celery_app import celery_app
from src.backend.worker.tasks import ingest_contract_with_parents


def test_docx_extracts_tables_and_txt_handles_latin1(tmp_path):
    """DOCX extraction must include tables and headers/footers; TXT must handle non-UTF-8 encodings."""
    docx_path = tmp_path / "contract.docx"
    doc = Document()
    section = doc.sections[0]
    section.header.paragraphs[0].text = "CONFIDENTIAL AGREEMENT HEADER"
    section.footer.paragraphs[0].text = "Footer Page 1"
    doc.add_paragraph("Master Services Agreement")
    table = doc.add_table(rows=2, cols=3)
    table.cell(0, 0).text = "Item"
    table.cell(0, 1).text = "Fee Cap"
    table.cell(0, 2).text = "Advance"
    table.cell(1, 0).text = "Production"
    table.cell(1, 1).text = "$50,000"
    table.cell(1, 2).text = "70%"
    doc.save(str(docx_path))

    extracted_docx = read_docx(str(docx_path))
    assert "Master Services Agreement" in extracted_docx
    assert "Fee Cap" in extracted_docx
    assert "$50,000" in extracted_docx
    assert "70%" in extracted_docx
    assert "CONFIDENTIAL AGREEMENT HEADER" in extracted_docx
    assert "Footer Page 1" in extracted_docx

    pages = read_document_pages(str(docx_path))
    assert len(pages) == 1
    assert "$50,000" in pages[0]["text"]
    assert "70%" in pages[0]["text"]

    txt_path = tmp_path / "latin1_contract.txt"
    txt_path.write_bytes("Café £50,000 – Section 1: Payment Terms".encode("cp1252"))

    extracted_txt = read_txt(str(txt_path))
    assert "Payment Terms" in extracted_txt
    assert "50,000" in extracted_txt

    txt_pages = read_document_pages(str(txt_path))
    assert len(txt_pages) == 1
    assert "Payment Terms" in txt_pages[0]["text"]


def test_hierarchical_chunker_separates_large_parents_and_small_overlapping_children():
    """clean_text preserves $, %, ., -; hierarchical_chunk_document applies overlap and separates parent/child."""
    cleaned = clean_text("Total fee is $50000.00 (70% advance) - non-refundable!")
    assert "$50000.00" in cleaned
    assert "70%" in cleaned
    assert "-" in cleaned

    sentence = "The Vendor shall deliver all milestones on time and maintain a $50,000.00 bond with 70% coverage. "
    section_1 = "1. PAYMENT AND DELIVERY TERMS\n" + (sentence * 12)
    section_2 = "2. LIABILITY AND INDEMNIFICATION\n" + (sentence * 12)
    large_doc = f"{section_1}\n\n{section_2}"

    chunks = hierarchical_chunk_document(large_doc, max_chunk_size=300, overlap=64)
    assert len(chunks) >= 4

    for chunk in chunks:
        assert len(chunk["text"]) <= 300
        assert "parent_text" in chunk
        assert len(chunk["parent_text"]) > len(chunk["text"])

    # Verify consecutive chunks in the same parent share overlapping content
    same_parent_pairs = [
        (chunks[i], chunks[i + 1])
        for i in range(len(chunks) - 1)
        if chunks[i]["parent_text"] == chunks[i + 1]["parent_text"]
    ]
    assert len(same_parent_pairs) >= 1
    for prev_chunk, next_chunk in same_parent_pairs:
        tail = prev_chunk["text"][-32:].strip()
        assert tail in next_chunk["text"]


def test_ingest_rejects_symlink_traversal_and_is_idempotent_on_retry(tmp_path, monkeypatch):
    """Ingestion rejects symlinks escaping data/contracts, is idempotent on retry, and sets status/re-raises on error."""
    monkeypatch.chdir(tmp_path)
    contracts_dir = tmp_path / "data" / "contracts"
    contracts_dir.mkdir(parents=True)

    outside_secret = tmp_path / "outside_secret.txt"
    outside_secret.write_text("SECRET DATA", encoding="utf-8")

    symlink_file = contracts_dir / "symlink_escape.txt"
    os.symlink(outside_secret, symlink_file)

    with pytest.raises((ValueError, PermissionError)):
        ingest_contract_with_parents("contract-evil", str(symlink_file))

    valid_file = contracts_dir / "valid_contract.txt"
    sentence = "Clause obligation requiring $10,000.00 deposit and 25% retention across all deliverables. "
    valid_file.write_text("1. OBLIGATIONS\n" + (sentence * 18), encoding="utf-8")

    executed_queries = []
    mock_cursor = MagicMock()
    parent_seq = iter(["parent-uuid-1", "parent-uuid-2", "parent-uuid-3"])

    def _execute(sql, params=None):
        executed_queries.append((sql.strip(), params))

    mock_cursor.execute.side_effect = _execute
    mock_cursor.fetchone.side_effect = lambda: (next(parent_seq),)

    mock_conn = MagicMock()
    mock_conn.cursor.return_value = mock_cursor

    with patch("src.backend.worker.tasks.get_db_connection", return_value=mock_conn), \
         patch("src.backend.worker.tasks.release_db_connection"), \
         patch("src.backend.worker.tasks.generate_embeddings", side_effect=lambda texts: [[0.1] * 768 for _ in texts]):
        count = ingest_contract_with_parents("contract-123", str(valid_file))
        assert count > 1

    sql_strings = [q[0].upper() for q in executed_queries]
    delete_clauses_idx = next(i for i, s in enumerate(sql_strings) if "DELETE FROM CLAUSES" in s)
    delete_parents_idx = next(i for i, s in enumerate(sql_strings) if "DELETE FROM PARENT_DOCUMENTS" in s)
    insert_parent_indices = [i for i, s in enumerate(sql_strings) if "INSERT INTO PARENT_DOCUMENTS" in s]
    insert_clause_indices = [i for i, s in enumerate(sql_strings) if "INSERT INTO CLAUSES" in s]

    assert delete_clauses_idx < insert_clause_indices[0]
    assert delete_parents_idx < insert_parent_indices[0]
    assert len(insert_parent_indices) < len(insert_clause_indices)

    parent_texts_inserted = [executed_queries[i][1][3] for i in insert_parent_indices]
    clause_texts_inserted = [executed_queries[i][1][1] for i in insert_clause_indices]
    assert all(len(p) > len(c) for p in parent_texts_inserted for c in clause_texts_inserted)

    status_updates = [
        q[1] for q in executed_queries
        if "UPDATE CONTRACTS" in q[0].upper() and "INGESTION_STATUS" in q[0].upper()
    ]
    assert any(params and "completed" in params for params in status_updates)

    # Error case: DB failure must set ingestion_status='failed' and re-raise (never return 0)
    error_queries = []
    err_cursor = MagicMock()

    def _err_execute(sql, params=None):
        error_queries.append((sql.strip(), params))
        if "INSERT INTO PARENT_DOCUMENTS" in sql.upper():
            raise RuntimeError("Simulated DB write failure")

    err_cursor.execute.side_effect = _err_execute
    err_conn = MagicMock()
    err_conn.cursor.return_value = err_cursor

    with patch("src.backend.worker.tasks.get_db_connection", return_value=err_conn), \
         patch("src.backend.worker.tasks.release_db_connection"), \
         patch("src.backend.worker.tasks.generate_embeddings", side_effect=lambda texts: [[0.1] * 768 for _ in texts]):
        with pytest.raises(RuntimeError, match="Simulated DB write failure"):
            ingest_contract_with_parents("contract-123", str(valid_file))

    err_conn.rollback.assert_called()
    failed_updates = [
        q[1] for q in error_queries
        if "UPDATE CONTRACTS" in q[0].upper() and "INGESTION_STATUS" in q[0].upper()
    ]
    assert any(params and "failed" in params for params in failed_updates)


def test_celery_app_reliability_configuration():
    """Celery app must configure acks_late, reject_on_worker_lost, and time limits."""
    assert celery_app.conf.task_acks_late is True
    assert celery_app.conf.task_reject_on_worker_lost is True
    assert isinstance(celery_app.conf.task_soft_time_limit, int)
    assert isinstance(celery_app.conf.task_time_limit, int)
    assert 0 < celery_app.conf.task_soft_time_limit < celery_app.conf.task_time_limit
