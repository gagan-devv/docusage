import os
import re
import math
import tempfile
import pytest
import numpy as np
from hypothesis import given, strategies as st, settings, HealthCheck
from fastapi.testclient import TestClient

from src.backend.app.utils.helpers import clean_text, chunk_text, validate_contract_metadata
from src.backend.app.services.rag import compute_cosine_similarity
from src.backend.app.models.contracts import ContractCreate
from src.backend.app.utils.file_processing import process_uploaded_file
from src.backend.app.main import app

client = TestClient(app)


# ----------------------------------------------------------------------
# Property 1 & 2: Text Chunking Invariants
# ----------------------------------------------------------------------

@given(
    text=st.text(min_size=0, max_size=5000),
    chunk_size=st.integers(min_value=1, max_value=512)
)
def test_chunk_text_reconstruction_property(text: str, chunk_size: int):
    """Property: Concatenating chunks must reconstruct the original text exactly."""
    chunks = chunk_text(text, chunk_size)
    assert "".join(chunks) == text


@given(
    text=st.text(min_size=1, max_size=5000),
    chunk_size=st.integers(min_value=1, max_value=512)
)
def test_chunk_text_bounds_property(text: str, chunk_size: int):
    """Property: Every chunk must not exceed chunk_size, and non-terminal chunks must be exactly chunk_size."""
    chunks = chunk_text(text, chunk_size)
    assert len(chunks) == math.ceil(len(text) / chunk_size)
    for i, chunk in enumerate(chunks):
        assert len(chunk) <= chunk_size
        if i < len(chunks) - 1:
            assert len(chunk) == chunk_size


# ----------------------------------------------------------------------
# Property 3 & 4: Text Normalization Invariants
# ----------------------------------------------------------------------

@given(text=st.text(min_size=0, max_size=1000))
def test_clean_text_idempotence_property(text: str):
    """Property: clean_text must be idempotent: f(f(x)) == f(x)."""
    cleaned_once = clean_text(text)
    cleaned_twice = clean_text(cleaned_once)
    assert cleaned_once == cleaned_twice


@given(text=st.text(min_size=0, max_size=1000))
def test_clean_text_formatting_invariants(text: str):
    """Property: Cleaned text has no consecutive whitespace, no leading/trailing whitespace, and no disallowed symbols."""
    cleaned = clean_text(text)
    # No multiple spaces
    assert re.search(r'\s{2,}', cleaned) is None
    # No leading or trailing whitespace
    assert cleaned == cleaned.strip()
    # No disallowed symbols (only alphanumeric, whitespace, and $, %, ., -)
    assert re.search(r'[^\w\s$%.\-]', cleaned) is None


# ----------------------------------------------------------------------
# Property 5: Metadata Validation Soundness
# ----------------------------------------------------------------------

@given(
    name=st.text(min_size=1, max_size=50),
    file_path=st.text(min_size=1, max_size=100),
    extras=st.dictionaries(keys=st.text(min_size=1, max_size=20), values=st.text(max_size=50)),
    missing_key=st.sampled_from(["name", "file_path"]),
)
def test_validate_contract_metadata_soundness_property(name: str, file_path: str, extras: dict, missing_key: str):
    """Property: Valid metadata remains valid with extra keys, and becomes invalid if a required key is removed."""
    valid = {**extras, "name": name, "file_path": file_path}
    assert validate_contract_metadata(valid) is True

    incomplete = dict(valid)
    del incomplete[missing_key]
    assert validate_contract_metadata(incomplete) is False


# ----------------------------------------------------------------------
# Property 6, 7 & 8: Vector Cosine Similarity Mathematical Properties
# ----------------------------------------------------------------------

@given(
    vec=st.lists(
        st.floats(min_value=-100.0, max_value=100.0, allow_nan=False, allow_infinity=False),
        min_size=2,
        max_size=128
    )
)
def test_cosine_similarity_reflexivity_property(vec: list):
    """Property: Any non-zero vector compared with itself has cosine similarity ~ 1.0."""
    arr = np.array(vec, dtype=np.float64)
    norm = np.linalg.norm(arr)
    sim = compute_cosine_similarity(arr, arr)
    if norm == 0.0:
        assert sim == 0.0
    else:
        assert math.isclose(sim, 1.0, rel_tol=1e-5, abs_tol=1e-5)


@given(st.data())
def test_cosine_similarity_symmetry_and_bounds_property(data):
    """Property: Cosine similarity is symmetric and bounded in [-1.0, 1.0]."""
    dim = data.draw(st.integers(min_value=2, max_value=64))
    vec_a = np.array(data.draw(st.lists(st.floats(-50.0, 50.0, allow_nan=False, allow_infinity=False), min_size=dim, max_size=dim)))
    vec_b = np.array(data.draw(st.lists(st.floats(-50.0, 50.0, allow_nan=False, allow_infinity=False), min_size=dim, max_size=dim)))

    sim_ab = compute_cosine_similarity(vec_a, vec_b)
    sim_ba = compute_cosine_similarity(vec_b, vec_a)

    # Symmetry
    assert math.isclose(sim_ab, sim_ba, rel_tol=1e-6, abs_tol=1e-6)
    # Bounded range [-1.0, 1.0] (allowing slight float epsilon)
    assert -1.00001 <= sim_ab <= 1.00001


# ----------------------------------------------------------------------
# Property 9: Pydantic Contract Model Round-trip Invariance
# ----------------------------------------------------------------------

@given(
    name=st.text(min_size=1, max_size=100),
    file_path=st.text(min_size=1, max_size=200),
    metadata=st.dictionaries(keys=st.text(min_size=1, max_size=20), values=st.text(max_size=50))
)
def test_contract_create_model_roundtrip_property(name: str, file_path: str, metadata: dict):
    """Property: ContractCreate model dumps and validates without information mutation."""
    contract = ContractCreate(name=name, file_path=file_path, metadata=metadata)
    dumped = contract.model_dump()
    reconstituted = ContractCreate(**dumped)
    assert contract == reconstituted


# ----------------------------------------------------------------------
# Property 10: File Upload Format Rejection Safety
# ----------------------------------------------------------------------

@given(ext=st.sampled_from([".exe", ".bin", ".py", ".csv", ".json", ".sh", ".zip"]))
def test_process_uploaded_file_unsupported_extension_rejection(ext: str):
    """Property: Unsupported file extensions must unconditionally raise ValueError."""
    with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
        tmp.write(b"dummy payload")
        tmp_path = tmp.name

    try:
        with pytest.raises(ValueError, match="Unsupported file format"):
            process_uploaded_file(tmp_path)
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


# ----------------------------------------------------------------------
# System Verification: FastAPI Gateway
# ----------------------------------------------------------------------

def test_fastapi_gateway_health():
    """Verify health endpoint operates as expected."""
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "healthy", "service": "docusage"}


def test_fastapi_gateway_root():
    """Verify root endpoint responds with metadata."""
    response = client.get("/")
    assert response.status_code == 200
    assert "docs_url" in response.json()


# ----------------------------------------------------------------------
# Property 11: BM25 Sparse & RRF Ranking Invariants
# ----------------------------------------------------------------------

@given(query=st.text(min_size=3, max_size=40))
def test_bm25_sparse_scores_non_negative_invariant(query: str):
    """Property: BM25 sparse scores must always be non-negative real numbers."""
    from src.backend.app.services.rag import compute_bm25_sparse_scores

    chunks = [
        {"id": 1, "text": "This MOU is governed by the laws of India and subject to Gwalior jurisdiction."},
        {"id": 2, "text": "Advance disbursement cap of 70% shall apply to all logistics requests."},
        {"id": 3, "text": "Uncapped liability for data security breaches and gross negligence."}
    ]

    scores = compute_bm25_sparse_scores(query, chunks)
    assert len(scores) == len(chunks)
    for score in scores:
        assert score >= 0.0


# ----------------------------------------------------------------------
# Property 12: Hierarchical Chunking Token Preservation Invariant
# ----------------------------------------------------------------------

@given(doc_text=st.text(min_size=10, max_size=500))
def test_hierarchical_chunking_token_preservation_invariant(doc_text: str):
    """Property: Hierarchical chunking must preserve all non-whitespace tokens without loss."""
    from src.backend.app.utils.helpers import hierarchical_chunk_document

    max_chunk_size = 150
    chunks = hierarchical_chunk_document(doc_text, max_chunk_size=max_chunk_size)
    if doc_text.strip():
        assert len(chunks) >= 1
        for chunk in chunks:
            assert chunk["text"].strip() != ""
        combined_chunks = " ".join([c["text"] for c in chunks])
        combined_no_space = "".join(c["text"] for c in chunks)
        for token in doc_text.split():
            if len(token) <= max_chunk_size:
                assert token in combined_chunks
            else:
                assert token in combined_no_space

