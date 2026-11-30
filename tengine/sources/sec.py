"""SEC EDGAR (free; requires a contact email in the User-Agent, else www.sec.gov answers 403).

- submissions JSON (data.sec.gov) -> 8-K / 6-K filings; results filings = 8-K Item 2.02 (and 7.01 for
  investor-day / conference remarks), 6-K for foreign issuers
- filing index page -> exhibit documents (EX-99.x: press release, prepared remarks, CFO commentary, letters)
- full-text search (efts.sec.gov) for the theme deep dive: every filer, 8-K/10-K/10-Q text since 2001
Parsers are pure functions over downloaded text and are tested offline on fixtures.
"""

from __future__ import annotations

import html as htmllib
import json
import re
from datetime import date
from html.parser import HTMLParser
from urllib.parse import urlencode

from .. import http
from ..config import Settings

ARCHIVES = "https://www.sec.gov/Archives/edgar/data"


class NoContact(Exception):
    """sec_contact_email missing: SEC would answer 403, so no request is made."""


def _ua(cfg: Settings) -> str:
    ua = cfg.sec_user_agent()
    if not ua:
        raise NoContact("set sec_contact_email in config/settings.json (or the theme engine's config/sources.json)")
    return ua


def doc_url(cik: int | str, adsh: str, filename: str) -> str:
    return f"{ARCHIVES}/{int(cik)}/{adsh.replace('-', '')}/{filename}"


# ---------------------------------------------------------------- text extraction

class _Text(HTMLParser):
    BLOCK = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "table", "td", "section"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self._skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")
        if tag == "td":
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head") and self._skip:
            self._skip -= 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_text(doc: str) -> str:
    if not re.search(r"<(html|p|div|body|table)\b", doc[:5000], re.I):
        return doc
    p = _Text()
    p.feed(doc)
    text = "".join(p.parts).replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


# ---------------------------------------------------------------- submissions / filings

def parse_submissions(js: dict, forms=("8-K", "6-K"), since: str = "1900-01-01") -> list[dict]:
    r = (js.get("filings") or {}).get("recent") or {}
    out = []
    for i, form in enumerate(r.get("form", [])):
        if form not in forms:
            continue
        d = r["filingDate"][i]
        if d < since:
            continue
        out.append({"form": form, "date": d, "adsh": r["accessionNumber"][i],
                    "primary": r["primaryDocument"][i], "items": r.get("items", [""] * (i + 1))[i] or "",
                    "report_date": (r.get("reportDate") or [""] * (i + 1))[i]})
    return out


def is_results(f: dict) -> bool:
    if f["form"] == "6-K":
        return True
    return "2.02" in f["items"] or "7.01" in f["items"]


def submissions(cfg: Settings, cik: int) -> dict:
    url = f"https://data.sec.gov/submissions/CIK{int(cik):010d}.json"
    return json.loads(http.get(cfg, url, ua=_ua(cfg), max_age_s=6 * 3600, accept="application/json"))


class _IndexTable(HTMLParser):
    """Rows of the filing index 'Document Format Files' table: [seq, description, document(href), type, size]."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows, self._row, self._cell, self._href = [], None, None, None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell, self._href = "", None
        elif tag == "a" and self._cell is not None:
            self._href = dict(attrs).get("href")

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._row is not None and self._cell is not None:
            self._row.append((self._cell.strip(), self._href))
            self._cell = None
        elif tag == "tr" and self._row:
            self.rows.append(self._row)
            self._row = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell += data


def parse_index(index_html: str) -> list[dict]:
    p = _IndexTable()
    p.feed(index_html)
    out = []
    for row in p.rows:
        if len(row) < 4:
            continue
        typ = row[3][0]
        href = row[2][1] or ""
        if href.startswith("/ix?doc="):
            href = href[len("/ix?doc="):]
        if not href:
            continue
        out.append({"description": row[1][0], "document": row[2][0], "url": "https://www.sec.gov" + href
                    if href.startswith("/") else href, "type": typ})
    return out


def exhibits_99(cfg: Settings, cik: int, adsh: str) -> list[dict]:
    url = f"{ARCHIVES}/{int(cik)}/{adsh.replace('-', '')}/{adsh}-index.htm"
    rows = parse_index(http.get(cfg, url, ua=_ua(cfg)))
    return [r for r in rows if r["type"].upper().startswith("EX-99")]


EXHIBIT_KIND = [
    (re.compile(r"transcript", re.I), "transcript"),
    (re.compile(r"prepared remarks|remarks", re.I), "prepared_remarks"),
    (re.compile(r"cfo commentary|commentary", re.I), "cfo_commentary"),
    (re.compile(r"letter", re.I), "shareholder_letter"),
    (re.compile(r"presentation|slides|deck", re.I), "presentation"),
    (re.compile(r"press release|news release|earnings release|results", re.I), "press_release"),
]


def exhibit_kind(desc: str, text_head: str = "") -> str:
    for rx, kind in EXHIBIT_KIND:
        if rx.search(desc or ""):
            return kind
    for rx, kind in EXHIBIT_KIND:
        if rx.search(text_head[:600]):
            return kind
    return "exhibit"


def exhibit_transcript(cfg: Settings, ticker: str, company: str, filing: dict, ex: dict) -> dict:
    """An EX-99 document as a transcript record (one 'company statement' turn per paragraph block)."""
    from ..transcript import parse_plain, speakers_of   # local import: avoids a cycle in tests
    raw = http.get(cfg, ex["url"], ua=_ua(cfg))
    text = html_to_text(raw)
    kind = exhibit_kind(ex["description"], text)
    if kind in ("transcript", "prepared_remarks"):
        turns = parse_plain(text)
    else:
        turns = [{"speaker": company or ticker, "role": f"Company ({kind.replace('_', ' ')})", "firm": "",
                  "role_class": "executive", "section": "prepared", "text": text}]
    ev = "earnings" if "2.02" in filing.get("items", "") or filing["form"] == "6-K" else "conference"
    return {"ticker": ticker.upper(), "company": company, "event_type": ev, "date": filing["date"],
            "title": f"{company or ticker} {filing['form']} {ex['type']} {kind.replace('_', ' ')}",
            "source_url": ex["url"], "source_kind": "sec_8k", "source": "sec", "exhibit_kind": kind,
            "speakers": speakers_of(turns), "turns": turns}


# ---------------------------------------------------------------- full-text search

def efts_url(q: str, forms: list[str] | None = None, start: str | None = None, end: str | None = None,
             frm: int = 0, ciks: list[int] | None = None) -> str:
    params = {"q": q}
    if forms:
        params["forms"] = ",".join(forms)
    if start or end:
        params.update({"dateRange": "custom", "startdt": start or "2001-01-01", "enddt": end or date.today().isoformat()})
    if ciks:
        params["ciks"] = ",".join(f"{int(c):010d}" for c in ciks)
    if frm:
        params["from"] = str(frm)
    return "https://efts.sec.gov/LATEST/search-index?" + urlencode(params)


_DISPLAY = re.compile(r"^(?P<name>.*?)\s*(?:\((?P<tickers>[A-Z0-9.,\- ]+)\))?\s*\(CIK (?P<cik>\d+)\)\s*$")


def parse_efts(js: dict, term: str = "") -> tuple[int, list[dict]]:
    hits = js.get("hits") or {}
    total = (hits.get("total") or {}).get("value", 0)
    out = []
    for h in hits.get("hits", []):
        s = h.get("_source", {})
        adsh, _, filename = h.get("_id", "").partition(":")
        name = (s.get("display_names") or [""])[0]
        m = _DISPLAY.match(name)
        tickers = [t.strip() for t in (m.group("tickers") or "").split(",") if t.strip()] if m else []
        cik = (s.get("ciks") or ["0"])[0]
        out.append({"term": term, "adsh": adsh, "filename": filename, "cik": int(cik),
                    "company": (m.group("name").strip() if m else name), "ticker": tickers[0] if tickers else "",
                    "form": s.get("form") or (s.get("root_forms") or [""])[0], "file_type": s.get("file_type", ""),
                    "date": s.get("file_date", ""), "items": s.get("items") or [], "sics": s.get("sics") or [],
                    "url": doc_url(cik, adsh, filename) if filename else ""})
    return total, out


def efts(cfg: Settings, q: str, forms=None, start=None, end=None, max_hits: int = 200, ciks=None) -> tuple[int, list[dict]]:
    total, out, frm = 0, [], 0
    while True:
        url = efts_url(q, forms, start, end, frm, ciks)
        js = json.loads(http.get(cfg, url, ua=_ua(cfg), max_age_s=24 * 3600, accept="application/json"))
        total, hits = parse_efts(js, q)
        out += hits
        frm += len(hits)
        if not hits or frm >= min(total, max_hits):
            return total, out


_DOC_JUNK = re.compile(r"(?:(?<=\s)|^)(?:EX-\d+(?:\.\d+)?|[\w\-]+\.html?|Exhibit \d+(?:\.\d+)?|\d{1,2})(?=\s)")


def clean_doc_text(text: str) -> str:
    """Drop EDGAR wrapper debris ('EX-99.1 3 ex99-1.htm Exhibit 99.1') that sits before the real text."""
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", " ", text)
    text = re.sub(r"\s+", " ", text)
    head, rest = text[:400], text[400:]
    return (_DOC_JUNK.sub(" ", head) + rest).strip()


_BOUND = re.compile(r"(?<=[.!?])\s+(?=[A-Z\"'(“])|\s[•●▪■]\s|\s[-–]\s(?=[A-Z])")


def sentences_with(text: str, terms: list[str], max_n: int = 3, width: int = 420,
                   exclude: str | None = None) -> list[str]:
    """Whole sentences (or bullet items) that use a term, at most `width` characters, cut at word
    boundaries with an ellipsis when longer. `exclude`: regex for contexts to skip (e.g. option models)."""
    text = clean_doc_text(text)
    bounds = [0] + [m.end() for m in _BOUND.finditer(text)] + [len(text)]
    out = []
    for t in terms:
        for m in re.finditer(re.escape(t), text, re.I):
            # sentence that contains the match
            a = max(b for b in bounds if b <= m.start())
            b = min((x for x in bounds if x > m.end()), default=len(text))
            s = text[a:b].strip(" •●▪■-–")
            if len(s) > width:
                lo = max(0, m.start() - a - width // 2)
                piece = s[lo:lo + width]
                if lo:
                    piece = "…" + piece[piece.find(" ") + 1:]
                if lo + width < len(s):
                    piece = piece[: piece.rfind(" ")] + "…"
                s = piece
            s = htmllib.unescape(s.strip())
            if exclude and re.search(exclude, s, re.I):
                continue
            if s and s not in out:
                out.append(s)
            if len(out) >= max_n:
                return out
    return out
