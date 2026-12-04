"""Async batch job manager for resolving JP patent counterparts and building ZIP archives."""

from __future__ import annotations

import asyncio
import csv
import io
import os
import re
import shutil
import tempfile
import uuid
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

from app.google_patents import GooglePatentsClient, PatentPageData, rank_jp_candidates
from app.models import (
    CreateJobRequest,
    DownloadedFileInfo,
    ItemStatus,
    JobStatus,
    JobSummaryResponse,
    PatentItemResult,
)

JOB_TTL = timedelta(hours=1)
MAX_STORED_JOBS = 20
SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._\-]+")


def _sanitize_filename(name: str) -> str:
    return SAFE_FILENAME_RE.sub("_", name).strip("_") or "patent"


@dataclass
class BatchJob:
    job_id: str
    request: CreateJobRequest
    work_dir: Path
    status: JobStatus = JobStatus.QUEUED
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    finished_at: Optional[datetime] = None
    items: list[PatentItemResult] = field(default_factory=list)
    zip_path: Optional[Path] = None
    zip_size_bytes: int = 0
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    task: Optional[asyncio.Task[None]] = None

    @property
    def pdf_dir(self) -> Path:
        return self.work_dir / "pdfs"

    def to_summary(self) -> JobSummaryResponse:
        terminal_statuses = {
            ItemStatus.SUCCESS,
            ItemStatus.FALLBACK_SUCCESS,
            ItemStatus.NOT_FOUND,
            ItemStatus.NO_PDF,
            ItemStatus.ERROR,
            ItemStatus.CANCELLED,
        }
        completed = sum(1 for it in self.items if it.status in terminal_statuses)
        succeeded = sum(
            1 for it in self.items if it.status in {ItemStatus.SUCCESS, ItemStatus.FALLBACK_SUCCESS}
        )
        not_found = sum(1 for it in self.items if it.status == ItemStatus.NOT_FOUND)
        failed = sum(1 for it in self.items if it.status in {ItemStatus.NO_PDF, ItemStatus.ERROR})
        pdf_count = sum(len(it.downloaded_files) for it in self.items)

        return JobSummaryResponse(
            job_id=self.job_id,
            status=self.status,
            created_at=self.created_at,
            finished_at=self.finished_at,
            total=len(self.items),
            completed=completed,
            succeeded=succeeded,
            not_found=not_found,
            failed=failed,
            pdf_count=pdf_count,
            zip_ready=bool(self.zip_path and self.zip_path.exists()),
            zip_size_bytes=self.zip_size_bytes,
            items=self.items,
        )


class JobManager:
    """Manages in-memory batch patent download jobs and temporary files."""

    def __init__(
        self,
        client_factory: Callable[[], GooglePatentsClient] = GooglePatentsClient,
    ) -> None:
        self._jobs: dict[str, BatchJob] = {}
        self._client_factory = client_factory

    def cleanup_expired(self) -> None:
        now = datetime.now(timezone.utc)
        expired_ids = [
            jid
            for jid, job in self._jobs.items()
            if job.finished_at and (now - job.finished_at) > JOB_TTL
        ]
        for jid in expired_ids:
            self._remove_job(jid)

        # Enforce max stored jobs (evict oldest finished jobs first)
        if len(self._jobs) > MAX_STORED_JOBS:
            finished_jobs = sorted(
                (j for j in self._jobs.values() if j.finished_at is not None),
                key=lambda j: j.created_at,
            )
            for job in finished_jobs[: max(0, len(self._jobs) - MAX_STORED_JOBS)]:
                self._remove_job(job.job_id)

    def _remove_job(self, job_id: str) -> None:
        job = self._jobs.pop(job_id, None)
        if job:
            shutil.rmtree(job.work_dir, ignore_errors=True)

    def shutdown(self) -> None:
        for job_id in list(self._jobs.keys()):
            job = self._jobs.get(job_id)
            if job and job.task and not job.task.done():
                job.cancel_event.set()
                job.task.cancel()
            self._remove_job(job_id)

    def get_job(self, job_id: str) -> Optional[BatchJob]:
        self.cleanup_expired()
        return self._jobs.get(job_id)

    def create_job(self, request: CreateJobRequest) -> BatchJob:
        self.cleanup_expired()
        job_id = uuid.uuid4().hex[:12]
        work_dir = Path(tempfile.mkdtemp(prefix=f"patent_jp_{job_id}_"))
        (work_dir / "pdfs").mkdir(parents=True, exist_ok=True)

        items = [PatentItemResult(input_patent=pat) for pat in request.patents]
        job = BatchJob(job_id=job_id, request=request, work_dir=work_dir, items=items)
        self._jobs[job_id] = job
        job.task = asyncio.create_task(self._run_job(job))
        return job

    def cancel_job(self, job_id: str) -> Optional[BatchJob]:
        job = self._jobs.get(job_id)
        if not job:
            return None
        job.cancel_event.set()
        return job

    async def _run_job(self, job: BatchJob) -> None:
        job.status = JobStatus.RUNNING
        sem = asyncio.Semaphore(job.request.concurrency)
        client = self._client_factory()
        try:
            async def _worker(item: PatentItemResult) -> None:
                if job.cancel_event.is_set():
                    item.status = ItemStatus.CANCELLED
                    item.message = "工作已取消"
                    return
                async with sem:
                    if job.cancel_event.is_set():
                        item.status = ItemStatus.CANCELLED
                        item.message = "工作已取消"
                        return
                    await self._process_item(job, client, item)

            await asyncio.gather(*(_worker(it) for it in job.items))

            # Build ZIP archive even if partially succeeded or cancelled (as long as >= 1 item ran)
            self._build_zip(job)
            job.status = JobStatus.CANCELLED if job.cancel_event.is_set() else JobStatus.COMPLETED
        except Exception as exc:
            job.status = JobStatus.FAILED
            for it in job.items:
                if it.status in {ItemStatus.PENDING, ItemStatus.RUNNING}:
                    it.status = ItemStatus.ERROR
                    it.message = f"系統錯誤：{exc}"
        finally:
            job.finished_at = datetime.now(timezone.utc)
            await client.aclose()

    async def _process_item(
        self,
        job: BatchJob,
        client: GooglePatentsClient,
        item: PatentItemResult,
    ) -> None:
        item.status = ItemStatus.RUNNING
        pat = item.input_patent

        try:
            is_input_jp = pat.upper().startswith("JP")
            first_lang = "ja" if is_input_jp else "en"
            source_page = await client.fetch_patent_page(pat, lang=first_lang)
            if source_page is None and first_lang == "ja":
                source_page = await client.fetch_patent_page(pat, lang="en")

            if source_page is None:
                item.status = ItemStatus.NOT_FOUND
                item.message = "Google Patents 查無此專利案號"
                return

            item.google_patents_url = source_page.page_url
            item.title = source_page.title

            # Determine JP candidates
            if is_input_jp:
                raw_candidates = [source_page.publication_number, *source_page.jp_family_members]
            else:
                raw_candidates = list(source_page.jp_family_members)

            ranked_jp = rank_jp_candidates(raw_candidates, prefer_granted=job.request.prefer_granted)
            item.jp_candidates = ranked_jp

            if not ranked_jp:
                if job.request.fallback_to_original and source_page.pdf_url:
                    await self._download_and_attach(
                        job=job,
                        client=client,
                        item=item,
                        target_pat=source_page.publication_number,
                        pdf_url=source_page.pdf_url,
                        page_url=source_page.page_url,
                        is_fallback=True,
                    )
                    item.status = ItemStatus.FALLBACK_SUCCESS
                    item.message = "查無日文對應案，已改下載原案 PDF"
                    return
                item.status = ItemStatus.NOT_FOUND
                item.message = "此專利家族查無日文（JP）對應案"
                return

            # Try downloading JP counterpart(s)
            targets = ranked_jp if job.request.download_all_jp else ranked_jp
            downloaded_any = False

            for idx, jp_id in enumerate(targets):
                if job.cancel_event.is_set():
                    item.status = ItemStatus.CANCELLED
                    item.message = "工作已取消"
                    return

                # Reuse already fetched page if it's the same JP publication
                jp_page: Optional[PatentPageData]
                if is_input_jp and jp_id == source_page.publication_number:
                    jp_page = source_page
                else:
                    jp_page = await client.fetch_patent_page(jp_id, lang="ja")
                    if jp_page is None:
                        jp_page = await client.fetch_patent_page(jp_id, lang="en")

                if jp_page is None or not jp_page.pdf_url:
                    continue

                try:
                    await self._download_and_attach(
                        job=job,
                        client=client,
                        item=item,
                        target_pat=jp_id,
                        pdf_url=jp_page.pdf_url,
                        page_url=jp_page.page_url,
                        is_fallback=False,
                    )
                    if not downloaded_any:
                        item.jp_patent = jp_id
                        item.google_patents_url = jp_page.page_url
                        if jp_page.title:
                            item.title = jp_page.title
                    downloaded_any = True

                    if not job.request.download_all_jp:
                        break
                except Exception:
                    # Try next JP candidate if this PDF failed to download
                    continue

            if downloaded_any:
                item.status = ItemStatus.SUCCESS
                count = len(item.downloaded_files)
                item.message = (
                    f"已下載 {count} 件日文對應案 PDF"
                    if count > 1
                    else "已找到並下載日文對應案 PDF"
                )
            else:
                item.jp_patent = ranked_jp[0]
                item.status = ItemStatus.NO_PDF
                item.message = f"已找到日文對應案（{ranked_jp[0]}），但 Google Patents 未提供 PDF"

        except Exception as exc:
            item.status = ItemStatus.ERROR
            item.message = f"處理失敗：{exc}"

    async def _download_and_attach(
        self,
        job: BatchJob,
        client: GooglePatentsClient,
        item: PatentItemResult,
        target_pat: str,
        pdf_url: str,
        page_url: str,
        is_fallback: bool,
    ) -> None:
        pdf_bytes = await client.download_pdf(pdf_url)
        if item.input_patent.upper() == target_pat.upper() or is_fallback:
            base_name = _sanitize_filename(target_pat)
        else:
            base_name = _sanitize_filename(f"{item.input_patent}__{target_pat}")
        filename = f"{base_name}.pdf"

        # Avoid filename collisions within the same job
        dest = job.pdf_dir / filename
        counter = 2
        while dest.exists():
            filename = f"{base_name}_{counter}.pdf"
            dest = job.pdf_dir / filename
            counter += 1

        dest.write_bytes(pdf_bytes)
        item.downloaded_files.append(
            DownloadedFileInfo(
                patent_number=target_pat,
                filename=filename,
                size_bytes=len(pdf_bytes),
                google_patents_url=page_url,
            )
        )

    def _build_zip(self, job: BatchJob) -> None:
        zip_path = job.work_dir / f"patents_jp_{job.job_id}.zip"

        # Generate UTF-8 BOM CSV summary report
        csv_buf = io.StringIO()
        writer = csv.writer(csv_buf)
        writer.writerow([
            "輸入專利號",
            "日文對應案",
            "所有日文同族",
            "專利名稱",
            "狀態",
            "下載檔名",
            "檔案大小(KB)",
            "Google Patents 連結",
            "備註",
        ])
        for it in job.items:
            filenames = "; ".join(f.filename for f in it.downloaded_files)
            total_kb = round(sum(f.size_bytes for f in it.downloaded_files) / 1024, 1) if it.downloaded_files else 0
            writer.writerow([
                it.input_patent,
                it.jp_patent or "",
                ", ".join(it.jp_candidates),
                it.title or "",
                it.status.value,
                filenames,
                total_kb if total_kb else "",
                it.google_patents_url or "",
                it.message or "",
            ])

        with zipfile.ZipFile(zip_path, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("summary.csv", csv_buf.getvalue().encode("utf-8-sig"))
            for pdf_file in sorted(job.pdf_dir.glob("*.pdf")):
                zf.write(pdf_file, arcname=f"pdfs/{pdf_file.name}")

        job.zip_path = zip_path
        job.zip_size_bytes = os.path.getsize(zip_path)
