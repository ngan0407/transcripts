"""Company IR pages (free): transcripts, prepared remarks, CFO commentary and shareholder letters (PDF/HTML).
Webcast replays are audio (v3, Groq) and only listed here.

config/ir.json: {"NVDA": {"pages": ["https://investor.nvidia.com/financial-info/quarterly-results/default.aspx"]}, ...}
Only pages listed there are read (one request per page, cached 12 h), plus the documents they link to.
"""

from __future__ import annotations

import io
import re
from html.parser import HTMLParser
from urllib.parse import urljoin

from .. import http
from ..config import Settings, load_json

DOC_KIND = [
    (re.compile(r"transcript", re.I), "transcript"),
    (re.compile(r"prepared[ _-]?remarks", re.I), "prepared_remarks"),
    (re.compile(r"cfo[ _-]?commentary", re.I), "cfo_commentary"),
    (re.compile(r"(shareholder|stockholder)[ _-]?letter|letter[ _-]to[ _-](share|stock)holders|\bSHL\b", re.I),
     "shareholder_letter"),
]
WEBCAST = re.compile(r"webcast|replay", re.I)
QTR = re.compile(r"\b(?:Q([1-4])[ _'-]?(?:FY)?[ _'-]?(20\d\d|\d\d)|(?:FY)?(20\d\d|\d\d)[ _/-]?Q([1-4])|"
                 r"(first|second|third|fourth) quarter (?:fiscal )?(20\d\d))\b", re.I)
WORDQ = {"first": 1, "second": 2, "third": 3, "fourth": 4}


class _Links(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links, self._href, self._text = [], None, ""

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href, self._text = dict(attrs).get("href"), ""

    def handle_data(self, data):
        if self._href is not None:
            self._text += data

    def handle_endtag(self, tag):
        if tag == "a" and self._href:
            self.links.append((re.sub(r"\s+", " ", self._text).strip(), self._href))
            self._href = None


def fiscal_label(s: str) -> str:
    m = QTR.search(s or "")
    if not m:
        return ""
    if m.group(1):
        q, y = m.group(1), m.group(2)
    elif m.group(4):
        q, y = m.group(4), m.group(3)
    else:
        q, y = str(WORDQ[m.group(5).lower()]), m.group(6)
    y = y if len(y) == 4 else "20" + y
    return f"Q{q} {y}"


def find_docs(page_html: str, base_url: str) -> list[dict]:
    p = _Links()
    p.feed(page_html or "")
    out, seen = [], set()
    for text, href in p.links:
        url = urljoin(base_url, href)
        hay = f"{text} {href}"
        kind = next((k for rx, k in DOC_KIND if rx.search(hay)), None)
        if not kind and WEBCAST.search(hay):
            kind = "webcast"
        if not kind or url in seen:
            continue
        seen.add(url)
        out.append({"kind": kind, "text": text, "url": url, "fiscal": fiscal_label(hay)})
    return out


def pdf_text(data: bytes) -> str:
    try:
        from pypdf import PdfReader   # optional dependency (requirements.txt)
    except ImportError as e:  # pragma: no cover - laptop has it
        raise RuntimeError("pypdf not installed: pip install -r requirements.txt") from e
    reader = PdfReader(io.BytesIO(data))
    return "\n".join((pg.extract_text() or "") for pg in reader.pages)


def list_for_ticker(cfg: Settings, ticker: str) -> list[dict]:
    conf = (load_json(cfg.root / "config" / "ir.json", {}) or {}).get(ticker.upper()) or {}
    docs = []
    for page in conf.get("pages", []):
        try:
            docs += find_docs(http.get(cfg, page, max_age_s=12 * 3600), page)
        except Exception as e:  # noqa: BLE001 - report per page, never stop the run
            docs.append({"kind": "error", "text": str(e)[:200], "url": page, "fiscal": ""})
    return docs


def fetch_text(cfg: Settings, url: str) -> str:
    """IR links often hide PDFs behind extension-less URLs (/static-files/<id>): decide by content."""
    data = http.get(cfg, url, binary=True)
    if data[:5] == b"%PDF-":
        return pdf_text(data)
    from .sec import html_to_text
    return html_to_text(data.decode("utf-8", errors="replace"))
