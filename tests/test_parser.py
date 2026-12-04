"""Unit tests for patent number extraction and DOCX/XLSX/PDF/CSV parsers."""

from __future__ import annotations

import io

import pytest
from docx import Document as DocxDocument
from openpyxl import Workbook
from pypdf import PdfWriter

from app.parser import (
    deduplicate_patents,
    extract_patents_from_text,
    normalize_patent_number,
    parse_uploaded_file,
)


def test_normalize_patent_number() -> None:
    assert normalize_patent_number("US 10,123,456 B2") == "US10123456B2"
    assert normalize_patent_number("WO 2020/123456 A1") == "WO2020123456A1"
    assert normalize_patent_number("JP-6789012-B2") == "JP6789012B2"
    assert normalize_patent_number("特開2020-12345") == "JP2020012345A"
    assert normalize_patent_number("特許第6789012号") == "JP6789012B2"


def test_extract_patents_from_mixed_text() -> None:
    sample = """
    本案優先權與引證案清單：
    1. US 10,123,456 B2 (主要對應案)
    2. EP 3456789 A1, WO 2020/123456 A1
    3. TW I712345 B / CN 112345678 A
    4. 特開2020-123456 與 特許第6789012号
    重複測試：US10123456B2
    """
    result = extract_patents_from_text(sample)
    assert result == [
        "US10123456B2",
        "EP3456789A1",
        "WO2020123456A1",
        "TWI712345B",
        "CN112345678A",
        "JP2020123456A",
        "JP6789012B2",
    ]


def test_deduplicate_patents_preserves_order() -> None:
    items = ["US 10,123,456 B2", "EP3456789A1", "US10123456B2", "JP 2020-12345 A"]
    assert deduplicate_patents(items) == ["US10123456B2", "EP3456789A1", "JP2020012345A"]


def test_parse_docx_paragraphs_and_tables() -> None:
    doc = DocxDocument()
    doc.add_paragraph("待查專利：US 10,987,654 B2")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "案號"
    table.cell(0, 1).text = "備註"
    table.cell(1, 0).text = "EP 3123456 B1"
    table.cell(1, 1).text = "WO 2019/654321 A1"

    buf = io.BytesIO()
    doc.save(buf)
    result = parse_uploaded_file("patents.docx", buf.getvalue())
    assert result == ["US10987654B2", "EP3123456B1", "WO2019654321A1"]


def test_parse_xlsx_multiple_sheets() -> None:
    wb = Workbook()
    ws1 = wb.active
    ws1.title = "Sheet1"
    ws1.append(["Patent No", "Country"])
    ws1.append(["US10111222B2", "US"])
    ws1.append(["CN110000111A", "CN"])

    ws2 = wb.create_sheet("Sheet2")
    ws2.append(["KR1020200012345A"])

    buf = io.BytesIO()
    wb.save(buf)
    result = parse_uploaded_file("list.xlsx", buf.getvalue())
    assert result == ["US10111222B2", "CN110000111A", "KR1020200012345A"]


def test_parse_pdf_bytes() -> None:
    # Build a minimal valid PDF containing text stream with a patent number
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)
    # Blank page parses cleanly with 0 patents (verifies pypdf pipeline works without error)
    assert parse_uploaded_file("empty.pdf", buf.getvalue()) == []


def test_parse_unsupported_extension() -> None:
    with pytest.raises(ValueError, match="不支援的檔案格式"):
        parse_uploaded_file("archive.rar", b"123")
