(() => {
  const dropzone = document.getElementById("dropzone");
  const fileInput = document.getElementById("fileInput");
  const uploadLog = document.getElementById("uploadLog");
  const patentTextarea = document.getElementById("patentTextarea");
  const patentCountBadge = document.getElementById("patentCountBadge");
  const sampleBtn = document.getElementById("sampleBtn");
  const normalizeBtn = document.getElementById("normalizeBtn");
  const clearBtn = document.getElementById("clearBtn");

  const preferGranted = document.getElementById("preferGranted");
  const downloadAllJp = document.getElementById("downloadAllJp");
  const fallbackOriginal = document.getElementById("fallbackOriginal");
  const concurrencyRange = document.getElementById("concurrencyRange");
  const concurrencyValue = document.getElementById("concurrencyValue");

  const startBtn = document.getElementById("startBtn");
  const cancelBtn = document.getElementById("cancelBtn");
  const errorBanner = document.getElementById("errorBanner");

  const downloadZipBtn = document.getElementById("downloadZipBtn");
  const emptyState = document.getElementById("emptyState");
  const jobArea = document.getElementById("jobArea");
  const jobStatusLabel = document.getElementById("jobStatusLabel");
  const progressText = document.getElementById("progressText");
  const progressFill = document.getElementById("progressFill");
  const statTotal = document.getElementById("statTotal");
  const statSucceeded = document.getElementById("statSucceeded");
  const statNotFound = document.getElementById("statNotFound");
  const statFailed = document.getElementById("statFailed");
  const resultTbody = document.getElementById("resultTbody");

  let activeJobId = null;
  let pollTimer = null;

  const STATUS_MAP = {
    pending: { label: "等待中", cls: "pill-pending" },
    running: { label: "查詢中...", cls: "pill-running" },
    success: { label: "已下載 JP", cls: "pill-success" },
    fallback_success: { label: "已下載原案", cls: "pill-fallback" },
    not_found: { label: "無日文對應", cls: "pill-not_found" },
    no_pdf: { label: "無 PDF", cls: "pill-error" },
    error: { label: "失敗", cls: "pill-error" },
    cancelled: { label: "已取消", cls: "pill-pending" },
  };

  const JOB_STATUS_LABEL = {
    queued: "排隊中...",
    running: "正在查詢 Google Patents 並下載 PDF...",
    completed: "批次下載完成！",
    cancelled: "任務已取消",
    failed: "任務執行失敗",
  };

  function showError(msg) {
    if (!msg) {
      errorBanner.classList.add("hidden");
      errorBanner.textContent = "";
      return;
    }
    errorBanner.textContent = msg;
    errorBanner.classList.remove("hidden");
  }

  function getLinesFromTextarea() {
    return patentTextarea.value
      .split(/[\r\n,;]+/)
      .map((s) => s.trim())
      .filter(Boolean);
  }

  function updateCountBadge() {
    const count = getLinesFromTextarea().length;
    patentCountBadge.textContent = `${count} 件`;
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function formatKB(bytes) {
    if (!bytes) return "";
    if (bytes >= 1024 * 1024) {
      return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
    }
    return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  }

  async function extractFromFilesOrText(files, extraText) {
    showError("");
    const formData = new FormData();
    if (extraText) {
      formData.append("text", extraText);
    }
    for (const f of files || []) {
      formData.append("files", f);
    }

    const resp = await fetch("/api/extract", {
      method: "POST",
      body: formData,
    });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      throw new Error(err.detail || "解析檔案失敗");
    }
    return resp.json();
  }

  async function handleFiles(fileList) {
    if (!fileList || fileList.length === 0) return;
    try {
      uploadLog.classList.remove("hidden");
      uploadLog.innerHTML = "<div>正在解析檔案...</div>";

      const data = await extractFromFilesOrText(fileList, patentTextarea.value);
      patentTextarea.value = data.patents.join("\n");
      updateCountBadge();

      if (data.files && data.files.length > 0) {
        uploadLog.innerHTML = data.files
          .map((f) => {
            if (f.error) {
              return `<div><span>${escapeHtml(f.filename)}</span><span class="file-err">${escapeHtml(f.error)}</span></div>`;
            }
            return `<div><span>${escapeHtml(f.filename)}</span><span>擷取 ${f.count} 件</span></div>`;
          })
          .join("");
      }
    } catch (err) {
      showError(err.message);
      uploadLog.classList.add("hidden");
    } finally {
      fileInput.value = "";
    }
  }

  // Dropzone interactions
  dropzone.addEventListener("click", () => fileInput.click());
  dropzone.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      fileInput.click();
    }
  });
  fileInput.addEventListener("change", () => handleFiles(fileInput.files));

  dropzone.addEventListener("dragover", (e) => {
    e.preventDefault();
    dropzone.classList.add("dragover");
  });
  dropzone.addEventListener("dragleave", () => dropzone.classList.remove("dragover"));
  dropzone.addEventListener("drop", (e) => {
    e.preventDefault();
    dropzone.classList.remove("dragover");
    handleFiles(e.dataTransfer.files);
  });

  // Textarea helpers
  patentTextarea.addEventListener("input", updateCountBadge);

  sampleBtn.addEventListener("click", () => {
    patentTextarea.value = [
      "US10000000B2",
      "US9500000B2",
      "EP2568621B1",
      "WO2018123456A1",
    ].join("\n");
    updateCountBadge();
    showError("");
  });

  normalizeBtn.addEventListener("click", async () => {
    const raw = patentTextarea.value.trim();
    if (!raw) return;
    try {
      const data = await extractFromFilesOrText([], raw);
      patentTextarea.value = data.patents.join("\n");
      updateCountBadge();
    } catch (err) {
      showError(err.message);
    }
  });

  clearBtn.addEventListener("click", () => {
    patentTextarea.value = "";
    uploadLog.classList.add("hidden");
    uploadLog.innerHTML = "";
    updateCountBadge();
    showError("");
  });

  concurrencyRange.addEventListener("input", () => {
    concurrencyValue.textContent = concurrencyRange.value;
  });

  function renderJob(job) {
    emptyState.classList.add("hidden");
    jobArea.classList.remove("hidden");

    const pct = job.total > 0 ? Math.round((job.completed / job.total) * 100) : 0;
    jobStatusLabel.textContent = JOB_STATUS_LABEL[job.status] || job.status;
    progressText.textContent = `${job.completed} / ${job.total} (${pct}%)`;
    progressFill.style.width = `${pct}%`;

    statTotal.textContent = job.total;
    statSucceeded.textContent = job.succeeded;
    statNotFound.textContent = job.not_found;
    statFailed.textContent = job.failed;

    if (job.zip_ready) {
      downloadZipBtn.classList.remove("hidden");
      const sizeStr = job.zip_size_bytes ? ` (${formatKB(job.zip_size_bytes)})` : "";
      downloadZipBtn.textContent = `⬇ 下載 ZIP（${job.pdf_count} 份 PDF + 報表）${sizeStr}`;
      downloadZipBtn.onclick = async () => {
        const url = `/api/jobs/${job.job_id}/download`;
        const origText = downloadZipBtn.textContent;
        downloadZipBtn.disabled = true;
        downloadZipBtn.textContent = "準備下載中...";
        try {
          const resp = await fetch(url);
          if (!resp.ok) throw new Error("下載 ZIP 失敗");
          const blob = await resp.blob();
          const blobUrl = URL.createObjectURL(blob);
          const a = document.createElement("a");
          a.href = blobUrl;
          a.download = `patents_jp_${job.job_id}.zip`;
          document.body.appendChild(a);
          a.click();
          a.remove();
          setTimeout(() => URL.revokeObjectURL(blobUrl), 5000);
        } catch (_err) {
          window.open(url, "_blank", "noopener");
        } finally {
          downloadZipBtn.disabled = false;
          downloadZipBtn.textContent = origText;
        }
      };
    } else {
      downloadZipBtn.classList.add("hidden");
    }

    resultTbody.innerHTML = job.items
      .map((item, idx) => {
        const st = STATUS_MAP[item.status] || { label: item.status, cls: "pill-pending" };

        let jpCell = `<span class="msg-text">—</span>`;
        if (item.jp_patent) {
          const jpUrl = `https://patents.google.com/patent/${encodeURIComponent(item.jp_patent)}/ja`;
          const others = (item.jp_candidates || []).filter((c) => c !== item.jp_patent);
          const othersHtml = others.length
            ? `<div class="candidates-sub">其他同族：${escapeHtml(others.slice(0, 3).join(", "))}${others.length > 3 ? ` 等 ${others.length} 件` : ""}</div>`
            : "";
          jpCell = `<a class="jp-link mono" href="${jpUrl}" target="_blank" rel="noopener">${escapeHtml(item.jp_patent)}</a>${othersHtml}`;
        }

        const pdfCell =
          item.downloaded_files && item.downloaded_files.length > 0
            ? `<div class="pdf-links">${item.downloaded_files
                .map(
                  (f) =>
                    `<a class="pdf-btn" href="/api/jobs/${job.job_id}/files/${encodeURIComponent(f.filename)}" target="_blank">PDF (${formatKB(f.size_bytes)})</a>`
                )
                .join("")}</div>`
            : `<span class="msg-text">—</span>`;

        const inputUrl = `https://patents.google.com/patent/${encodeURIComponent(item.input_patent)}/en`;
        return `
          <tr>
            <td>${idx + 1}</td>
            <td class="mono"><a class="jp-link" href="${inputUrl}" target="_blank" rel="noopener">${escapeHtml(item.input_patent)}</a></td>
            <td>${jpCell}</td>
            <td class="title-cell">
              ${item.title ? `<div class="title-text">${escapeHtml(item.title)}</div>` : ""}
              ${item.message ? `<div class="msg-text">${escapeHtml(item.message)}</div>` : ""}
            </td>
            <td><span class="pill ${st.cls}">${escapeHtml(st.label)}</span></td>
            <td>${pdfCell}</td>
          </tr>
        `;
      })
      .join("");

    const isDone = ["completed", "cancelled", "failed"].includes(job.status);
    startBtn.disabled = !isDone;
    cancelBtn.classList.toggle("hidden", isDone);
    if (isDone && pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  async function pollJob(jobId) {
    try {
      const resp = await fetch(`/api/jobs/${jobId}`);
      if (!resp.ok) {
        clearInterval(pollTimer);
        pollTimer = null;
        startBtn.disabled = false;
        cancelBtn.classList.add("hidden");
        return;
      }
      const data = await resp.json();
      renderJob(data);
    } catch (err) {
      showError(`查詢進度發生錯誤：${err.message}`);
    }
  }

  startBtn.addEventListener("click", async () => {
    showError("");
    const rawLines = getLinesFromTextarea();
    if (rawLines.length === 0) {
      showError("請先上傳檔案或輸入至少一件專利案號。");
      return;
    }

    startBtn.disabled = true;
    downloadZipBtn.classList.add("hidden");

    try {
      const resp = await fetch("/api/jobs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          patents: rawLines,
          prefer_granted: preferGranted.checked,
          download_all_jp: downloadAllJp.checked,
          fallback_to_original: fallbackOriginal.checked,
          concurrency: Number(concurrencyRange.value),
        }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        throw new Error(data.detail || "建立下載任務失敗");
      }

      activeJobId = data.job_id;
      renderJob(data);

      if (pollTimer) clearInterval(pollTimer);
      pollTimer = setInterval(() => pollJob(activeJobId), 1200);
    } catch (err) {
      showError(err.message);
      startBtn.disabled = false;
    }
  });

  cancelBtn.addEventListener("click", async () => {
    if (!activeJobId) return;
    cancelBtn.disabled = true;
    try {
      await fetch(`/api/jobs/${activeJobId}/cancel`, { method: "POST" });
    } finally {
      cancelBtn.disabled = false;
    }
  });

  updateCountBadge();
})();
