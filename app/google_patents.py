"""Async Google Patents client for finding JP family counterparts and downloading PDFs."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from typing import Optional

import httpx
from bs4 import BeautifulSoup, Tag

GOOGLE_PATENTS_BASE = "https://patents.google.com"

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ja,zh-TW;q=0.9,en-US;q=0.8,en;q=0.7",
}

JP_PUB_RE = re.compile(r"\b(JP[A-Z]?\d{5,12}[A-Z]\d?|JP\d{6,12})\b", re.IGNORECASE)
JP_HREF_RE = re.compile(r"/patent/(JP[A-Za-z0-9]+)(?:/|$)", re.IGNORECASE)
JP_KIND_RE = re.compile(r"([A-Z]\d?)$")

# Citation sections in Google Patents HTML that must be excluded when searching family members
CITATION_ITEMPROPS = {
    "backwardReferencesOrig",
    "backwardReferencesFamily",
    "forwardReferencesOrig",
    "forwardReferencesFamily",
    "citations",
    "citedBy",
    "detailedNonPatentLiterature",
}


@dataclass
class PatentPageData:
    publication_number: str
    title: Optional[str] = None
    pdf_url: Optional[str] = None
    jp_family_members: list[str] = field(default_factory=list)
    page_url: str = ""


def _clean_jp_id(raw: str) -> Optional[str]:
    """Normalize and validate a JP publication number."""
    if not raw:
        return None
    cleaned = re.sub(r"[\s\-/,_]+", "", raw.strip()).upper()
    if not cleaned.startswith("JP"):
        return None
    # Must contain at least 5 digits after JP
    digits = re.sub(r"\D", "", cleaned)
    if len(digits) < 5:
        return None
    # Skip PCT-style or application-only numbers that are not publications if possible,
    # while keeping valid JP publication IDs (e.g., JP2020123456A, JP6789012B2, JPWO2019123456A1)
    return cleaned


def rank_jp_candidates(candidates: list[str], prefer_granted: bool = True) -> list[str]:
    """Sort JP publication candidates by kind code preference and recency."""
    unique: list[str] = []
    seen: set[str] = set()
    for c in candidates:
        norm = _clean_jp_id(c)
        if norm and norm not in seen:
            seen.add(norm)
            unique.append(norm)

    if prefer_granted:
        kind_priority = {
            "B2": 0,
            "B1": 1,
            "B": 2,
            "A": 3,
            "A1": 4,
            "A2": 5,
            "A5": 6,
            "U": 7,
            "Y2": 8,
            "Y1": 9,
            "Y": 10,
        }
    else:
        kind_priority = {
            "A": 0,
            "A1": 1,
            "A2": 2,
            "A5": 3,
            "B2": 4,
            "B1": 5,
            "B": 6,
            "U": 7,
            "Y2": 8,
            "Y1": 9,
            "Y": 10,
        }

    def _sort_key(pub: str) -> tuple[int, int, int]:
        m = JP_KIND_RE.search(pub)
        kind = m.group(1) if m else ""
        prio = kind_priority.get(kind, 50)
        # Prefer standard JP publications over JPWO if same kind priority
        is_jpwo = 1 if pub.startswith("JPWO") else 0
        # Higher numeric value (generally newer) sorts earlier
        digits = re.sub(r"\D", "", pub)
        num_val = int(digits) if digits.isdigit() else 0
        return (prio, is_jpwo, -num_val)

    return sorted(unique, key=_sort_key)


def _is_inside_citation(tag: Tag) -> bool:
    for parent in [tag, *tag.parents]:
        if isinstance(parent, Tag):
            itemprop = parent.get("itemprop")
            if isinstance(itemprop, str) and itemprop in CITATION_ITEMPROPS:
                return True
            if isinstance(itemprop, list) and any(p in CITATION_ITEMPROPS for p in itemprop):
                return True
    return False


def _extract_jp_from_element(el: Tag, out: list[str]) -> None:
    """Extract JP publication numbers from a family/application HTML element."""
    if _is_inside_citation(el):
        return

    # 1. Explicit hrefs like /patent/JP2020123456A/en
    for a_tag in el.find_all("a", href=True):
        if _is_inside_citation(a_tag):
            continue
        m = JP_HREF_RE.search(a_tag["href"])
        if m:
            jp_id = _clean_jp_id(m.group(1))
            if jp_id:
                out.append(jp_id)

    # 2. Structured microdata fields inside the element
    for itemprop_name in ("representativePublication", "documentId", "publicationNumber"):
        for sub in el.find_all(attrs={"itemprop": itemprop_name}):
            if _is_inside_citation(sub):
                continue
            text = sub.get_text(" ", strip=True)
            for m in JP_PUB_RE.finditer(text):
                jp_id = _clean_jp_id(m.group(1))
                if jp_id:
                    out.append(jp_id)

    # 3. Direct text of the element itself (e.g. <dd itemprop="alsoPublishedAs">JP2020123456A</dd>)
    if el.get("itemprop") in {"alsoPublishedAs", "representativePublication", "documentId"}:
        for m in JP_PUB_RE.finditer(el.get_text(" ", strip=True)):
            jp_id = _clean_jp_id(m.group(1))
            if jp_id:
                out.append(jp_id)


def parse_google_patents_html(html: str, requested_patent: str, page_url: str = "") -> PatentPageData:
    """Parse title, PDF URL, publication number, and JP family members from Google Patents HTML."""
    soup = BeautifulSoup(html, "lxml")

    # Publication number
    pub_num = requested_patent
    dd_pub = soup.find("dd", attrs={"itemprop": "publicationNumber"})
    if dd_pub and dd_pub.get_text(strip=True):
        pub_num = dd_pub.get_text(strip=True).upper()
    else:
        meta_id = soup.find("meta", attrs={"name": "DC.identifier"})
        if meta_id and meta_id.get("content"):
            pub_num = str(meta_id["content"]).strip().upper()

    # Title
    title: Optional[str] = None
    meta_title = soup.find("meta", attrs={"name": "DC.title"})
    if meta_title and meta_title.get("content"):
        title = " ".join(str(meta_title["content"]).split())
    if not title:
        span_title = soup.find(attrs={"itemprop": "title"})
        if span_title:
            title = " ".join(span_title.get_text(" ", strip=True).split())

    # PDF URL
    pdf_url: Optional[str] = None
    meta_pdf = soup.find("meta", attrs={"name": "citation_pdf_url"})
    if meta_pdf and meta_pdf.get("content"):
        pdf_url = str(meta_pdf["content"]).strip()
    if not pdf_url:
        a_pdf = soup.find("a", attrs={"itemprop": "pdfLink"}, href=True)
        if a_pdf:
            pdf_url = str(a_pdf["href"]).strip()
    if not pdf_url:
        for a_tag in soup.find_all("a", href=True):
            href = str(a_tag["href"])
            if "patentimages.storage.googleapis.com" in href and href.lower().endswith(".pdf"):
                pdf_url = href
                break
    if pdf_url and pdf_url.startswith("//"):
        pdf_url = "https:" + pdf_url

    # JP family members
    raw_jp: list[str] = []

    # Primary sources: family section, worldwide applications rows, alsoPublishedAs
    family_selectors = [
        {"itemprop": "family"},
        {"itemprop": "application"},
        {"itemprop": "alsoPublishedAs"},
        {"itemprop": "countryStatus"},
    ]
    for attrs in family_selectors:
        for el in soup.find_all(attrs=attrs):
            _extract_jp_from_element(el, raw_jp)

    # Deduplicate preserving order
    jp_family: list[str] = []
    seen: set[str] = set()
    for item in raw_jp:
        if item not in seen:
            seen.add(item)
            jp_family.append(item)

    return PatentPageData(
        publication_number=pub_num,
        title=title,
        pdf_url=pdf_url,
        jp_family_members=jp_family,
        page_url=page_url or f"{GOOGLE_PATENTS_BASE}/patent/{pub_num}/en",
    )


class GooglePatentsClient:
    """Async HTTP client for querying Google Patents and downloading patent PDFs."""

    def __init__(
        self,
        timeout: float = 30.0,
        max_retries: int = 2,
        client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self._external_client = client is not None
        self._client = client or httpx.AsyncClient(
            headers=DEFAULT_HEADERS,
            timeout=httpx.Timeout(timeout, connect=15.0),
            follow_redirects=True,
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
        )
        self.max_retries = max_retries

    async def aclose(self) -> None:
        if not self._external_client:
            await self._client.aclose()

    async def _get_with_retry(self, url: str) -> httpx.Response:
        last_exc: Optional[Exception] = None
        for attempt in range(self.max_retries + 1):
            try:
                resp = await self._client.get(url)
                if resp.status_code in {429, 500, 502, 503, 504} and attempt < self.max_retries:
                    await asyncio.sleep(1.0 * (2**attempt))
                    continue
                return resp
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = exc
                if attempt < self.max_retries:
                    await asyncio.sleep(1.0 * (2**attempt))
                    continue
                raise
        assert last_exc is not None
        raise last_exc

    async def fetch_patent_page(self, patent_number: str, lang: str = "en") -> Optional[PatentPageData]:
        """Fetch and parse a Google Patents page. Returns None on 404."""
        url = f"{GOOGLE_PATENTS_BASE}/patent/{patent_number}/{lang}"
        resp = await self._get_with_retry(url)
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        return parse_google_patents_html(resp.text, patent_number, page_url=str(resp.url))

    async def download_pdf(self, pdf_url: str) -> bytes:
        """Download PDF binary content and verify PDF magic header."""
        resp = await self._get_with_retry(pdf_url)
        resp.raise_for_status()
        data = resp.content
        if not data or not data[:5].startswith(b"%PDF"):
            raise ValueError("下載的檔案不是有效的 PDF 格式")
        return data
