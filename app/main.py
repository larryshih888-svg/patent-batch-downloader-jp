"""FastAPI entrypoint for the Patent Batch Downloader (JP Counterpart Finder) web app."""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.job_manager import JobManager
from app.models import (
    CreateJobRequest,
    ExtractFileSummary,
    ExtractResponse,
    JobSummaryResponse,
)
from app.parser import deduplicate_patents, extract_patents_from_text, parse_uploaded_file

MAX_PATENTS_PER_JOB = int(os.getenv("MAX_PATENTS_PER_JOB", "100"))
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_BYTES", str(20 * 1024 * 1024)))  # 20 MB

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"

job_manager = JobManager()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    yield
    job_manager.shutdown()


app = FastAPI(
    title="專利批次下載（自動找日文對應案）",
    description="從 DOCX / XLSX / PDF / 文字擷取專利案號，自動透過 Google Patents 尋找日文（JP）同族對應案並批次打包下載 PDF。",
    version=__version__,
    lifespan=lifespan,
)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
async def index() -> FileResponse:
    index_file = STATIC_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=404, detail="Frontend index.html not found")
    return FileResponse(index_file)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "version": __version__}


@app.post("/api/extract", response_model=ExtractResponse)
async def extract_patents(
    files: list[UploadFile] = File(default=[]),
    text: Optional[str] = Form(default=None),
) -> ExtractResponse:
    """Extract and normalize patent numbers from uploaded DOCX/XLSX/PDF/CSV/TXT files and/or text."""
    all_patents: list[str] = []
    file_summaries: list[ExtractFileSummary] = []

    if text:
        extracted_text = extract_patents_from_text(text)
        all_patents.extend(extracted_text)

    for upload in files:
        filename = upload.filename or "uploaded_file"
        data = await upload.read()
        if len(data) > MAX_UPLOAD_BYTES:
            file_summaries.append(
                ExtractFileSummary(
                    filename=filename,
                    count=0,
                    error=f"檔案超過上限（{MAX_UPLOAD_BYTES // (1024 * 1024)} MB）",
                )
            )
            continue
        try:
            parsed = parse_uploaded_file(filename, data)
            all_patents.extend(parsed)
            file_summaries.append(ExtractFileSummary(filename=filename, count=len(parsed)))
        except Exception as exc:
            file_summaries.append(ExtractFileSummary(filename=filename, count=0, error=str(exc)))

    deduped = deduplicate_patents(all_patents)
    return ExtractResponse(patents=deduped, total=len(deduped), files=file_summaries)


@app.post("/api/jobs", response_model=JobSummaryResponse)
async def create_job(payload: CreateJobRequest) -> JobSummaryResponse:
    """Start an asynchronous batch download job."""
    cleaned = deduplicate_patents(payload.patents)
    if not cleaned:
        raise HTTPException(status_code=400, detail="未偵測到有效的專利案號，請檢查輸入內容。")
    if len(cleaned) > MAX_PATENTS_PER_JOB:
        raise HTTPException(
            status_code=400,
            detail=f"單次批次最多支援 {MAX_PATENTS_PER_JOB} 件專利（目前輸入 {len(cleaned)} 件）。",
        )

    normalized_req = payload.model_copy(update={"patents": cleaned})
    job = job_manager.create_job(normalized_req)
    return job.to_summary()


@app.get("/api/jobs/{job_id}", response_model=JobSummaryResponse)
async def get_job_status(job_id: str) -> JobSummaryResponse:
    """Poll the live progress and per-item results of a batch job."""
    job = job_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="找不到指定的下載任務或任務已過期。")
    return job.to_summary()


@app.post("/api/jobs/{job_id}/cancel", response_model=JobSummaryResponse)
async def cancel_job(job_id: str) -> JobSummaryResponse:
    """Request cancellation of a running batch job."""
    job = job_manager.cancel_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="找不到指定的下載任務。")
    return job.to_summary()


@app.get("/api/jobs/{job_id}/download")
async def download_job_zip(job_id: str) -> FileResponse:
    """Download the packaged ZIP archive containing all PDFs and summary.csv."""
    job = job_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="找不到指定的下載任務或任務已過期。")
    if not job.zip_path or not job.zip_path.exists():
        raise HTTPException(status_code=409, detail="ZIP 壓縮檔尚未準備完成。")

    timestamp = job.created_at.strftime("%Y%m%d_%H%M%S")
    return FileResponse(
        path=job.zip_path,
        media_type="application/zip",
        filename=f"patents_jp_{timestamp}.zip",
    )


@app.get("/api/jobs/{job_id}/files/{filename}")
async def download_single_pdf(job_id: str, filename: str) -> FileResponse:
    """Download an individual PDF from a job."""
    job = job_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="找不到指定的下載任務或任務已過期。")

    # Prevent path traversal
    safe_name = Path(filename).name
    target = (job.pdf_dir / safe_name).resolve()
    if target.parent != job.pdf_dir.resolve() or not target.exists():
        raise HTTPException(status_code=404, detail="找不到指定的 PDF 檔案。")

    return FileResponse(
        path=target,
        media_type="application/pdf",
        filename=safe_name,
    )
