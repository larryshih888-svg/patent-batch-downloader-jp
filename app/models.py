"""Pydantic models for API requests, responses, and batch job state."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field


class ItemStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    FALLBACK_SUCCESS = "fallback_success"
    NOT_FOUND = "not_found"
    NO_PDF = "no_pdf"
    ERROR = "error"
    CANCELLED = "cancelled"


class JobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    FAILED = "failed"


class ExtractFileSummary(BaseModel):
    filename: str
    count: int
    error: Optional[str] = None


class ExtractResponse(BaseModel):
    patents: list[str]
    total: int
    files: list[ExtractFileSummary] = Field(default_factory=list)


class CreateJobRequest(BaseModel):
    patents: list[str] = Field(..., min_length=1)
    prefer_granted: bool = Field(
        default=True,
        description="Prefer JP granted patents (B2/B1/B) over published applications (A).",
    )
    download_all_jp: bool = Field(
        default=False,
        description="Download all JP family counterparts instead of only the best match.",
    )
    fallback_to_original: bool = Field(
        default=False,
        description="If no JP counterpart is found, download the original patent PDF instead.",
    )
    concurrency: int = Field(default=3, ge=1, le=5)


class DownloadedFileInfo(BaseModel):
    patent_number: str
    filename: str
    size_bytes: int
    google_patents_url: str


class PatentItemResult(BaseModel):
    input_patent: str
    status: ItemStatus = ItemStatus.PENDING
    jp_patent: Optional[str] = None
    jp_candidates: list[str] = Field(default_factory=list)
    title: Optional[str] = None
    google_patents_url: Optional[str] = None
    downloaded_files: list[DownloadedFileInfo] = Field(default_factory=list)
    message: Optional[str] = None


class JobSummaryResponse(BaseModel):
    job_id: str
    status: JobStatus
    created_at: datetime
    finished_at: Optional[datetime] = None
    total: int
    completed: int
    succeeded: int
    not_found: int
    failed: int
    pdf_count: int
    zip_ready: bool
    zip_size_bytes: int = 0
    items: list[PatentItemResult]
