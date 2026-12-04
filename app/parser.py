"""Patent number normalization and document parsing (DOCX, XLSX, PDF, CSV, TXT)."""

from __future__ import annotations

import csv
import io
import os
import re
from typing import Iterable

from docx import Document as DocxDocument
from openpyxl import load_workbook
from pypdf import PdfReader

# Two-letter country/office codes recognized for patent publication numbers.
COUNTRY_CODES = (
    "US", "EP", "WO", "JP", "CN", "TW", "KR", "DE", "GB", "FR", "CA", "AU",
    "RU", "BR", "IN", "ES", "IT", "NL", "SE", "CH", "AT", "BE", "DK", "FI",
    "NO", "PL", "SG", "HK", "MY", "TH", "ID", "VN", "PH", "MX", "ZA", "NZ",
    "IL", "UA", "CZ", "HU", "PT", "GR", "IE", "TR", "AR", "CL", "CO",
)

_CC_PATTERN = "|".join(COUNTRY_CODES)

# Standard international patent publication pattern, e.g.:
# US10123456B2, US 10,123,456 B2, US 2020/0123456 A1, WO 2020/123456 A1,
# EP3456789A1, JP 2020-123456 A, JP-6789012-B2, TW I712345 B, CN 112345678 A
STANDARD_PATENT_RE = re.compile(
    rf"(?<![A-Za-z0-9])"
    rf"(?P<cc>{_CC_PATTERN})"
    rf"[\s\-]?"
    rf"(?P<prefix>[IYM]|RE|PP|D|H|S|T)?"
    rf"(?P<num>\d{{1,4}}(?:[\s/\-,]\d{{2,7}})+|\d{{5,13}})"
    rf"(?:[\s\-]?(?P<kind>[A-Z]\d?))?"
    rf"(?![A-Za-z0-9])",
    re.IGNORECASE,
)

# Japanese native notation patterns:
# 特開2020-123456 / 特表2020-512345 / 特公H07-12345 / 特許第6789012号 / 特許6789012
JP_KOKAI_RE = re.compile(
    r"(?:JP[\s\-]?)?(?:特開|特表|再表|公開特許公報)\s*(?:第)?\s*"
    r"(?P<year>[HSＲR]?\d{2,4})[\-\s/年]*(?P<serial>\d{4,7})(?:号)?",
    re.IGNORECASE,
)

JP_GRANTED_RE = re.compile(
    r"(?:JP[\s\-]?)?(?:特許|特許公報)\s*(?:第)?\s*"
    r"(?P<num>\d{6,8})(?:号)?",
    re.IGNORECASE,
)

_NORMALIZE_CLEAN_RE = re.compile(r"[\s,/\-_]+")


def normalize_patent_number(raw: str) -> str:
    """Normalize a single patent number into Google Patents compatible format."""
    if not raw:
        return ""
    text = raw.strip()

    # Check Japanese native formats first
    m_kokai = JP_KOKAI_RE.fullmatch(text)
    if m_kokai:
        year = m_kokai.group("year").upper().replace("Ｒ", "R")
        serial = m_kokai.group("serial").zfill(6)
        return f"JP{year}{serial}A"

    m_grant = JP_GRANTED_RE.fullmatch(text)
    if m_grant:
        return f"JP{m_grant.group('num')}B2"

    # Strip whitespace, commas, slashes, hyphens
    cleaned = _NORMALIZE_CLEAN_RE.sub("", text).upper()
    return cleaned


def extract_patents_from_text(text: str) -> list[str]:
    """Extract and normalize unique patent numbers from arbitrary text, preserving order."""
    if not text:
        return []

    found: list[str] = []
    seen: set[str] = set()

    def _add(candidate: str) -> None:
        norm = normalize_patent_number(candidate)
        if not norm or len(norm) < 7:
            return
        if norm not in seen:
            seen.add(norm)
            found.append(norm)

    # Collect matches with their string positions so order matches the document
    positioned: list[tuple[int, str]] = []

    for match in JP_KOKAI_RE.finditer(text):
        year = match.group("year").upper().replace("Ｒ", "R")
        serial = match.group("serial").zfill(6)
        positioned.append((match.start(), f"JP{year}{serial}A"))

    for match in JP_GRANTED_RE.finditer(text):
        positioned.append((match.start(), f"JP{match.group('num')}B2"))

    for match in STANDARD_PATENT_RE.finditer(text):
        cc = match.group("cc").upper()
        prefix = (match.group("prefix") or "").upper()
        num_raw = match.group("num")
        kind = (match.group("kind") or "").upper()

        # Avoid false positives like "IN 2020-01-01" (dates) or pure years
        digits_only = re.sub(r"\D", "", num_raw)
        if len(digits_only) < 5:
            continue
        if cc in {"IN", "AT", "BE", "NO", "ES", "IT", "ID", "MY", "PH"} and not kind and len(digits_only) < 7:
            continue

        # For JP/WO/US year-serial with hyphen/slash like JP 2020-12345 -> pad serial to 6 digits if JP 4-digit year
        if cc == "JP" and not prefix and re.fullmatch(r"\d{4}[\-/]\d{1,6}", num_raw):
            yr, ser = re.split(r"[\-/]", num_raw)
            digits_only = f"{yr}{ser.zfill(6)}"

        combined = f"{cc}{prefix}{digits_only}{kind}"
        positioned.append((match.start(), combined))

    positioned.sort(key=lambda item: item[0])
    for _, pat in positioned:
        _add(pat)

    return found


def deduplicate_patents(patents: Iterable[str]) -> list[str]:
    """Normalize and deduplicate an iterable of patent numbers while preserving order."""
    result: list[str] = []
    seen: set[str] = set()
    for raw in patents:
        # If a single line contains multiple patents or extra text, extract from it
        extracted = extract_patents_from_text(raw)
        if extracted:
            for item in extracted:
                if item not in seen:
                    seen.add(item)
                    result.append(item)
        else:
            norm = normalize_patent_number(raw)
            if norm and len(norm) >= 7 and norm not in seen:
                seen.add(norm)
                result.append(norm)
    return result


def _decode_bytes(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "cp950", "shift_jis", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="ignore")


def parse_docx_bytes(data: bytes) -> list[str]:
    """Extract patent numbers from DOCX paragraphs and tables."""
    doc = DocxDocument(io.BytesIO(data))
    chunks: list[str] = []
    for para in doc.paragraphs:
        if para.text:
            chunks.append(para.text)
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                if cell.text:
                    chunks.append(cell.text)
    return extract_patents_from_text("\n".join(chunks))


def parse_xlsx_bytes(data: bytes) -> list[str]:
    """Extract patent numbers from all sheets and cells of an XLSX workbook."""
    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    chunks: list[str] = []
    try:
        for sheet in wb.worksheets:
            for row in sheet.iter_rows(values_only=True):
                for cell in row:
                    if cell is not None:
                        chunks.append(str(cell))
    finally:
        wb.close()
    return extract_patents_from_text("\n".join(chunks))


def parse_pdf_bytes(data: bytes) -> list[str]:
    """Extract patent numbers from all pages of a PDF document."""
    reader = PdfReader(io.BytesIO(data))
    chunks: list[str] = []
    for page in reader.pages:
        page_text = page.extract_text() or ""
        if page_text:
            chunks.append(page_text)
    return extract_patents_from_text("\n".join(chunks))


def parse_csv_bytes(data: bytes) -> list[str]:
    """Extract patent numbers from a CSV/TSV file."""
    text = _decode_bytes(data)
    reader = csv.reader(io.StringIO(text))
    chunks: list[str] = []
    for row in reader:
        for cell in row:
            if cell:
                chunks.append(cell)
    return extract_patents_from_text("\n".join(chunks))


def parse_uploaded_file(filename: str, data: bytes) -> list[str]:
    """Dispatch parser based on file extension."""
    ext = os.path.splitext(filename or "")[1].lower()
    if ext == ".docx":
        return parse_docx_bytes(data)
    if ext in {".xlsx", ".xlsm"}:
        return parse_xlsx_bytes(data)
    if ext == ".pdf":
        return parse_pdf_bytes(data)
    if ext in {".csv", ".tsv"}:
        return parse_csv_bytes(data)
    if ext in {".txt", ".md", ""}:
        return extract_patents_from_text(_decode_bytes(data))
    raise ValueError(f"不支援的檔案格式：{ext}（支援 .docx, .xlsx, .pdf, .csv, .txt）")
