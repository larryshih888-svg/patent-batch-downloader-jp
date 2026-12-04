"""Integration tests for FastAPI endpoints and batch ZIP creation."""

from __future__ import annotations

import io
import time
import zipfile
from typing import Optional

from docx import Document as DocxDocument
from fastapi.testclient import TestClient

from app.google_patents import PatentPageData
from app.job_manager import JobManager
from app.main import app
import app.main as main_module


class FakeGooglePatentsClient:
    """In-memory mock of GooglePatentsClient for deterministic API testing."""

    PAGES: dict[str, PatentPageData] = {
        "US10123456B2": PatentPageData(
            publication_number="US10123456B2",
            title="Test Semiconductor Device",
            pdf_url="https://example.test/US10123456B2.pdf",
            jp_family_members=["JP2019123456A", "JP6789012B2"],
            page_url="https://patents.google.com/patent/US10123456B2/en",
        ),
        "JP6789012B2": PatentPageData(
            publication_number="JP6789012B2",
            title="半導体装置および製造方法",
            pdf_url="https://example.test/JP6789012B2.pdf",
            jp_family_members=["JP2019123456A"],
            page_url="https://patents.google.com/patent/JP6789012B2/ja",
        ),
        "US9999999B1": PatentPageData(
            publication_number="US9999999B1",
            title="US Only Invention",
            pdf_url="https://example.test/US9999999B1.pdf",
            jp_family_members=[],
            page_url="https://patents.google.com/patent/US9999999B1/en",
        ),
    }

    async def aclose(self) -> None:
        return None

    async def fetch_patent_page(self, patent_number: str, lang: str = "en") -> Optional[PatentPageData]:
        return self.PAGES.get(patent_number)

    async def download_pdf(self, pdf_url: str) -> bytes:
        return f"%PDF-1.4\n% fake pdf for {pdf_url}\n%%EOF\n".encode("utf-8")


def test_health_and_index() -> None:
    with TestClient(app) as client:
        r = client.get("/health")
        assert r.status_code == 200
        assert r.json()["status"] == "ok"

        r_idx = client.get("/")
        assert r_idx.status_code == 200
        assert "專利批次下載" in r_idx.text


def test_extract_endpoint_with_docx_and_text() -> None:
    doc = DocxDocument()
    doc.add_paragraph("US 10,123,456 B2")
    buf = io.BytesIO()
    doc.save(buf)

    with TestClient(app) as client:
        resp = client.post(
            "/api/extract",
            data={"text": "EP 3456789 A1"},
            files={
                "files": (
                    "sample.docx",
                    buf.getvalue(),
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["patents"] == ["EP3456789A1", "US10123456B2"]
        assert body["total"] == 2
        assert body["files"][0]["count"] == 1


def test_batch_job_and_zip_download(monkeypatch) -> None:
    test_manager = JobManager(client_factory=FakeGooglePatentsClient)
    monkeypatch.setattr(main_module, "job_manager", test_manager)

    with TestClient(app) as client:
        create_resp = client.post(
            "/api/jobs",
            json={
                "patents": ["US10123456B2", "US9999999B1"],
                "prefer_granted": True,
                "download_all_jp": False,
                "fallback_to_original": False,
                "concurrency": 2,
            },
        )
        assert create_resp.status_code == 200
        job_id = create_resp.json()["job_id"]

        # Poll until completed
        status_data = None
        for _ in range(50):
            poll = client.get(f"/api/jobs/{job_id}")
            assert poll.status_code == 200
            status_data = poll.json()
            if status_data["status"] == "completed":
                break
            time.sleep(0.05)

        assert status_data is not None
        assert status_data["status"] == "completed"
        assert status_data["succeeded"] == 1
        assert status_data["not_found"] == 1
        assert status_data["zip_ready"] is True

        # Verify JP6789012B2 was selected over JP2019123456A
        item0 = status_data["items"][0]
        assert item0["jp_patent"] == "JP6789012B2"
        assert item0["title"] == "半導体装置および製造方法"
        assert len(item0["downloaded_files"]) == 1
        pdf_name = item0["downloaded_files"][0]["filename"]
        assert pdf_name == "US10123456B2__JP6789012B2.pdf"

        # Single PDF download
        single_resp = client.get(f"/api/jobs/{job_id}/files/{pdf_name}")
        assert single_resp.status_code == 200
        assert single_resp.content.startswith(b"%PDF-1.4")

        # ZIP download
        zip_resp = client.get(f"/api/jobs/{job_id}/download")
        assert zip_resp.status_code == 200
        with zipfile.ZipFile(io.BytesIO(zip_resp.content)) as zf:
            names = zf.namelist()
            assert "summary.csv" in names
            assert f"pdfs/{pdf_name}" in names
            csv_text = zf.read("summary.csv").decode("utf-8-sig")
            assert "US10123456B2" in csv_text
            assert "JP6789012B2" in csv_text

    test_manager.shutdown()
