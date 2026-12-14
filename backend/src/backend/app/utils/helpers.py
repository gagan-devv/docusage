from typing import List, Dict, Any
import re

def clean_text(text: str) -> str:
    """Clean and normalize text while preserving financial/legal symbols ($, %, ., -)."""
    text = re.sub(r'[^\w\s$%.\-]', '', text)
    text = re.sub(r'\s+', ' ', text)
    return text.strip()

def validate_contract_metadata(metadata: Dict[str, Any]) -> bool:
    """Validate contract metadata."""
    required_keys = ["name", "file_path"]
    return all(key in metadata for key in required_keys)

def chunk_text(text: str, chunk_size: int = 512, overlap: int = 0) -> List[str]:
    """Split text into chunks of a specified size with optional character overlap."""
    if not text:
        return []
    if overlap <= 0 or overlap >= chunk_size:
        return [text[i:i + chunk_size] for i in range(0, len(text), chunk_size)]

    step = chunk_size - overlap
    chunks: List[str] = []
    for i in range(0, len(text), step):
        chunks.append(text[i:i + chunk_size])
        if i + chunk_size >= len(text):
            break
    return chunks


def _split_text_with_overlap(text: str, max_chunk_size: int, overlap: int) -> List[str]:
    """Split a block of text into chunks <= max_chunk_size while preserving word boundaries and overlap."""
    effective_overlap = max(0, min(overlap, max_chunk_size // 2))
    raw_units = re.split(r'(?<=[.!?])\s+', text.strip())

    # Break any oversized unit into word-level or character-level pieces <= max_chunk_size
    units: List[str] = []
    for unit in raw_units:
        unit = unit.strip()
        if not unit:
            continue
        if len(unit) <= max_chunk_size:
            units.append(unit)
        else:
            words = unit.split()
            for w in words:
                if len(w) <= max_chunk_size:
                    units.append(w)
                else:
                    units.extend(chunk_text(w, max_chunk_size, effective_overlap))

    if not units:
        return []

    result: List[str] = []
    sub_buf: List[str] = []
    sub_len = 0

    for unit in units:
        added_len = len(unit) if not sub_buf else len(unit) + 1
        if sub_buf and sub_len + added_len > max_chunk_size:
            emitted = " ".join(sub_buf)
            result.append(emitted)

            # Build overlap prefix from trailing units of the emitted chunk
            carry: List[str] = []
            carry_len = 0
            if effective_overlap > 0:
                for prev_u in reversed(sub_buf):
                    cand_len = len(prev_u) if not carry else carry_len + 1 + len(prev_u)
                    if cand_len + 1 + len(unit) > max_chunk_size:
                        break
                    carry.insert(0, prev_u)
                    carry_len = cand_len
                    if carry_len >= effective_overlap:
                        break

            sub_buf = carry + [unit]
            sub_len = len(" ".join(sub_buf))
        else:
            sub_buf.append(unit)
            sub_len += added_len

    if sub_buf:
        result.append(" ".join(sub_buf))

    return result


def hierarchical_chunk_document(
    text: str,
    max_chunk_size: int = 512,
    overlap: int = 64
) -> List[Dict[str, Any]]:
    """
    Structure-aware legal chunker that detects section headers, clause numbers,
    and paragraph boundaries while preserving section breadcrumbs.
    """
    if not text or not text.strip():
        return []

    section_header_pattern = re.compile(
        r'(?:^(?:SECTION|ARTICLE|CLAUSE|SCHEDULE|ANNEXURE)\s+[A-Za-z0-9IVXLCDM]+(?:\.[0-9]+)*[^\n]*|^[0-9]{1,2}\.\s+[A-Z][^\n]*)',
        re.IGNORECASE | re.MULTILINE
    )

    lines = text.splitlines()
    current_section = "Preamble"
    current_clause_type = "Header / Preamble"
    
    sections = []
    current_buffer = []
    
    for line in lines:
        stripped = line.strip()
        if not stripped:
            if current_buffer:
                current_buffer.append("")
            continue
            
        header_match = len(stripped) <= 120 and section_header_pattern.match(stripped)
        if header_match:
            if current_buffer:
                section_text = "\n".join(current_buffer).strip()
                if section_text:
                    sections.append({
                        "section_header": current_section,
                        "clause_type": current_clause_type,
                        "text": section_text
                    })
                current_buffer = []
            current_section = stripped
            current_clause_type = "Section Header"
        
        current_buffer.append(stripped)
        if current_clause_type == "Section Header" and len(current_buffer) > 1:
            current_clause_type = "Clause"

    if current_buffer:
        section_text = "\n".join(current_buffer).strip()
        if section_text:
            sections.append({
                "section_header": current_section,
                "clause_type": current_clause_type,
                "text": section_text
            })

    chunks: List[Dict[str, Any]] = []
    for parent_idx, sec in enumerate(sections):
        sec_text = sec["text"]
        sec_header = sec["section_header"]
        sec_type = sec["clause_type"]

        if len(sec_text) <= max_chunk_size:
            chunks.append({
                "text": sec_text,
                "clause_type": sec_type,
                "section_header": sec_header,
                "parent_text": sec_text,
                "parent_index": parent_idx,
            })
        else:
            paragraphs = sec_text.split("\n\n")
            for para in paragraphs:
                para = para.strip()
                if not para:
                    continue
                if len(para) <= max_chunk_size:
                    chunks.append({
                        "text": para,
                        "clause_type": "Paragraph",
                        "section_header": sec_header,
                        "parent_text": sec_text,
                        "parent_index": parent_idx,
                    })
                else:
                    for sub_text in _split_text_with_overlap(para, max_chunk_size, overlap):
                        chunks.append({
                            "text": sub_text,
                            "clause_type": "Sub-clause",
                            "section_header": sec_header,
                            "parent_text": sec_text,
                            "parent_index": parent_idx,
                        })

    return chunks if chunks else [{
        "text": text,
        "clause_type": "General",
        "section_header": "Document",
        "parent_text": text,
        "parent_index": 0,
    }]