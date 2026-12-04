# 專利批次下載（自動找日文對應案）

一個基於 **FastAPI** 的 Web 應用程式，可從 **DOCX / XLSX / PDF / CSV / TXT** 或純文字中自動擷取各國專利案號，透過 **Google Patents** 查詢專利家族並自動尋找 **日文（JP）同族對應案**，最後將下載的 PDF 與中文對照報表（`summary.csv`）批次打包成 ZIP 供一鍵下載。

## 主要功能

- **多格式檔案解析**：支援拖曳上傳 `.docx`（含段落與表格）、`.xlsx`（全工作表）、`.pdf`、`.csv`、`.txt`，自動擷取與去重各國專利案號（US / EP / WO / JP / CN / TW / KR 等），並支援日文原生格式（如 `特開2020-123456`、`特許第6789012号`）。
- **自動尋找日文（JP）同族對應案**：解析 Google Patents 專利家族表（排除引證案干擾），自動挑選對應的日文專利；可設定：
  - 優先下載核准公告（`B2` / `B1` 優先於公開案 `A`）
  - 下載全部日文同族案，或每案僅下載最佳 1 件
  - 查無日文對應案時改下載原案 PDF
- **即時進度與批次打包 ZIP**：支援非同步並發下載（1–5 條連線）、取消任務、單檔 PDF 下載，以及一鍵下載包含 `pdfs/` 與 `summary.csv`（UTF-8 BOM，Excel 開啟不亂碼）的 ZIP 壓縮檔。
- **即開即用部署**：內建 `Dockerfile` 與 `render.yaml`，可直接部署至 Render.com。

## 本機開發與執行

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

uvicorn app.main:app --reload --port 8000
```

開啟瀏覽器前往 `http://localhost:8000`（API 文件：`http://localhost:8000/docs`）。

## 執行測試

```bash
pip install pytest
pytest -v
```

## Docker 執行

```bash
docker build -t patent-batch-downloader-jp .
docker run -p 8000:8000 patent-batch-downloader-jp
```

## 部署至 Render

1. 登入 [Render](https://render.com/)，選擇 **New → Blueprint**。
2. 連接此 GitHub 儲存庫 `larryshih888-svg/patent-batch-downloader-jp`。
3. Render 會自動讀取 `render.yaml` 與 `Dockerfile` 並建立 Web Service（健康檢查路徑：`/health`）。

## 環境變數

| 變數名稱 | 預設值 | 說明 |
| --- | --- | --- |
| `PORT` | `8000` | Uvicorn 監聽連接埠 |
| `MAX_PATENTS_PER_JOB` | `100` | 單次批次任務最大專利件數 |
| `MAX_UPLOAD_BYTES` | `20971520` | 單一上傳檔案大小上限（20 MB） |
