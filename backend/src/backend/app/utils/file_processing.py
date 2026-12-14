import pdfplumber
from docx import Document
from typing import List, Union, Optional
import os

def read_pdf(file_path: str) -> str:
    text = ""
    with pdfplumber.open(file_path) as pdf:
        for page in pdf.pages:
            extracted = page.extract_text()
            if extracted:
                text += extracted + "\n"
    return text

def read_pdf_with_tables(file_path: str) -> dict:
    result = {"text": "", "tables": []}
    with pdfplumber.open(file_path) as pdf:
        for page in pdf.pages:
            extracted = page.extract_text()
            if extracted:
                result["text"] += extracted + "\n"
            for table in page.extract_tables():
                result["tables"].append(table)
    return result

def _extract_docx_text(doc: Document) -> str:
    """Extract paragraphs, tables, and headers/footers from a DOCX Document."""
    parts: List[str] = []

    for section in doc.sections:
        for container in (section.header, section.footer):
            if container is None:
                continue
            for p in container.paragraphs:
                if p.text.strip():
                    parts.append(p.text.strip())
            for table in container.tables:
                for row in table.rows:
                    row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
                    if row_text:
                        parts.append(row_text)

    for p in doc.paragraphs:
        if p.text.strip():
            parts.append(p.text)

    for table in doc.tables:
        for row in table.rows:
            row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
            if row_text:
                parts.append(row_text)

    return "\n".join(parts)


def _read_txt_with_fallback(file_path: str) -> str:
    """Read a text file trying UTF-8 first, then cp1252/latin-1, then replace errors."""
    for encoding in ("utf-8", "cp1252", "latin-1"):
        try:
            with open(file_path, "r", encoding=encoding) as f:
                return f.read()
        except UnicodeDecodeError:
            continue
    with open(file_path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def read_docx(file_path: str) -> str:
    doc = Document(file_path)
    return _extract_docx_text(doc)


def read_txt(file_path: str) -> str:
    return _read_txt_with_fallback(file_path)
    
def process_uploaded_file(
    file_path: str,
    extract_table: bool = False
) -> Union[str, dict]:
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"File {file_path} doesn't exist.")
    
    if file_path.endswith(".pdf"):
        if extract_table:
            return read_pdf_with_tables(file_path)
        else:
            return read_pdf(file_path)
    elif file_path.endswith(".docx"):
        return read_docx(file_path)
    elif file_path.endswith(".txt"):
        return read_txt(file_path)
    else:
        raise ValueError(f"Unsupported file format: {file_path}")


def read_document_pages(file_path: str) -> List[dict]:
    """Extract pages with page numbers and clean text."""
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"File {file_path} doesn't exist.")

    pages = []
    if file_path.endswith(".pdf"):
        with pdfplumber.open(file_path) as pdf:
            for page_num, page in enumerate(pdf.pages, start=1):
                txt = page.extract_text() or ""
                pages.append({"page_number": page_num, "text": txt.replace("\x00", "")})
    elif file_path.endswith(".docx"):
        full_txt = read_docx(file_path).replace("\x00", "")
        pages.append({"page_number": 1, "text": full_txt})
    elif file_path.endswith(".txt"):
        full_txt = read_txt(file_path).replace("\x00", "")
        pages.append({"page_number": 1, "text": full_txt})
    else:
        raise ValueError(f"Unsupported file format: {file_path}")
    return pages