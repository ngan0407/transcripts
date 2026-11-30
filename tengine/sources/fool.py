"""Motley Fool earnings-call transcripts (free public archive). Read politely: low rate, cached, private use,
no redistribution. robots.txt (checked 30 Nov 2026) does not disallow /quote/ or /earnings/call-transcripts/.

Listing: the quote page https://www.fool.com/quote/<exchange>/<ticker>/ links the recent transcripts
(/earnings/call-transcripts/YYYY/MM/DD/<company>-<ticker>-qN-YYYY-earnings-call-transcript/).
Page: div.article-body holds h2 sections (DATE, CALL PARTICIPANTS, TAKEAWAYS, ..., Full Conference Call
Transcript) and <p><strong>Name:</strong> text</p> speaker turns; continuation paragraphs have no <strong>.
"""

from __future__ import annotations

import html as htmllib
import re
from datetime import datetime
from html.parser import HTMLParser

from .. import http
from ..config import Settings
from ..transcript import assign_sections, classify_role, speakers_of

BASE = "https://www.fool.com"
LINK_RE = re.compile(r"/earnings/call-transcripts/(\d{4})/(\d{2})/(\d{2})/([a-z0-9-]+)/")
EXCHANGES = ("nasdaq", "nyse", "nysemkt", "otc")


class _Body(HTMLParser):
    """Blocks inside div.article-body: (tag, text, lead) where lead = text of a leading <strong>."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks: list[dict] = []
        self.h1 = ""
        self._depth = 0          # div depth inside article-body (0 = outside)
        self._cur = None
        self._in_strong = False
        self._lead_open = False
        self._in_h1 = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = a.get("class") or ""
        if tag == "h1" and not self.h1:
            self._in_h1 = True
        if tag == "div":
            if self._depth:
                self._depth += 1
            elif "article-body" in cls.split():
                self._depth = 1
            return
        if not self._depth:
            return
        if tag in ("p", "h2", "h3", "li"):
            self._cur = {"tag": tag, "text": "", "lead": ""}
            self._lead_open = True
        elif tag == "strong" and self._cur is not None:
            self._in_strong = True
        elif tag == "br" and self._cur is not None:
            self._cur["text"] += "\n"

    def handle_endtag(self, tag):
        if tag == "h1":
            self._in_h1 = False
        if tag == "div" and self._depth:
            self._depth -= 1
            return
        if not self._depth:
            return
        if tag == "strong":
            self._in_strong = False
            self._lead_open = False
        elif tag in ("p", "h2", "h3", "li") and self._cur is not None and self._cur["tag"] == tag:
            self._cur["text"] = re.sub(r"[ \t]+", " ", self._cur["text"]).strip()
            self._cur["lead"] = self._cur["lead"].strip()
            if self._cur["text"]:
                self.blocks.append(self._cur)
            self._cur = None

    def handle_data(self, data):
        if self._in_h1:
            self.h1 += data
        if self._cur is None:
            return
        if self._in_strong and self._lead_open and not self._cur["text"].strip():
            self._cur["lead"] += data
        elif data.strip():
            self._lead_open = False
        self._cur["text"] += data


def list_links(page_html: str, ticker: str) -> list[dict]:
    out, seen = [], set()
    for m in LINK_RE.finditer(page_html or ""):
        path = m.group(0)
        slug = m.group(4)
        if f"-{ticker.lower()}-" not in f"-{slug}-" or path in seen:
            continue
        seen.add(path)
        q = re.search(r"-(q\d)-(\d{4})-", slug)
        out.append({"url": BASE + path, "published": f"{m.group(1)}-{m.group(2)}-{m.group(3)}",
                    "fiscal": f"{q.group(1).upper()} {q.group(2)}" if q else ""})
    return sorted(out, key=lambda x: x["published"], reverse=True)


def list_for_ticker(cfg: Settings, ticker: str, max_age_s: float = 12 * 3600) -> list[dict]:
    links: dict[str, dict] = {}
    for ex in EXCHANGES[:2]:
        try:
            page = http.get(cfg, f"{BASE}/quote/{ex}/{ticker.lower()}/", max_age_s=max_age_s)
        except Exception:  # noqa: BLE001 - 404 on the wrong exchange is normal
            continue
        for l in list_links(page, ticker):
            links[l["url"]] = l
    return sorted(links.values(), key=lambda x: x["published"], reverse=True)


_DATE_P = re.compile(r"([A-Z][a-z]+)\.?\s+(\d{1,2}),\s+(\d{4})")


def _call_date(blocks: list[dict], fallback: str) -> str:
    for i, b in enumerate(blocks):
        if b["tag"] == "h2" and b["text"].strip().upper() == "DATE" and i + 1 < len(blocks):
            m = _DATE_P.search(blocks[i + 1]["text"])
            if m:
                for fmt in ("%B %d %Y", "%b %d %Y"):
                    try:
                        return datetime.strptime(f"{m.group(1)[:3] if fmt == '%b %d %Y' else m.group(1)} "
                                                 f"{m.group(2)} {m.group(3)}", fmt).date().isoformat()
                    except ValueError:
                        continue
    return fallback


def parse_page(page_html: str, url: str, ticker: str, company: str = "") -> dict:
    p = _Body()
    p.feed(page_html)
    return parse_blocks(p.blocks, p.h1, url, ticker, company)


def parse_blocks(blocks: list[dict], h1: str, url: str, ticker: str, company: str = "") -> dict:
    """blocks = [{tag, text, lead}] from the HTML parser above or from reader/fool_reader.js (same shape)."""
    m = LINK_RE.search(url)
    published = f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else ""
    roles: dict[str, str] = {}
    # participants: <li>Role - Name</li> after the CALL PARTICIPANTS heading
    in_part = False
    for b in blocks:
        if b["tag"] == "h2":
            in_part = "PARTICIPANTS" in b["text"].upper()
            continue
        if in_part and b["tag"] == "li" and " - " in b["text"]:
            role, name = b["text"].rsplit(" - ", 1)
            roles[name.strip()] = role.strip()
    start = next((i for i, b in enumerate(blocks) if b["tag"] == "h2" and "TRANSCRIPT" in b["text"].upper()), None)
    if start is None:
        start = next((i - 1 for i, b in enumerate(blocks) if b["tag"] == "p" and b["lead"].endswith(":")), 0)
    turns: list[dict] = []
    for b in blocks[start + 1:]:
        if b["tag"] in ("h2", "h3"):
            if turns:
                break
            continue
        if b["tag"] != "p":
            continue
        if b["lead"].endswith(":") and len(b["lead"]) < 60:
            name = b["lead"][:-1].strip()
            text = b["text"][len(b["lead"]):].strip() if b["text"].startswith(b["lead"]) else b["text"]
            role = roles.get(name, "")
            if not role:
                # Fool shortens first names in turns (Christopher vs C.J.): match on surname
                last = name.split()[-1:]
                role = next((r for n, r in roles.items() if n.split()[-1:] == last), "")
            rc = "operator" if name.lower() == "operator" else classify_role(role)
            turns.append({"speaker": name, "role": role, "firm": "", "role_class": rc, "text": text})
        elif turns:
            turns[-1]["text"] += "\n" + b["text"]
    turns = assign_sections(turns)
    # speakers missing from the participants list who talk in Q&A: an analyst asks (question marks, short
    # turns); an executive answers (long turns, no questions) - Fool's list sometimes omits executives
    by_sp: dict[str, list[dict]] = {}
    for t in turns:
        if t["section"] == "qa" and t["role_class"] in ("unknown", "other") and t["speaker"] != "Operator":
            by_sp.setdefault(t["speaker"], []).append(t)
    for sp, ts in by_sp.items():
        asks = sum(1 for t in ts if "?" in t["text"])
        avg = sum(len(t["text"].split()) for t in ts) / len(ts)
        is_analyst = asks >= max(1, len(ts) // 2) or (asks and avg < 120)
        for t in ts:
            t["role_class"] = "analyst" if is_analyst else "executive"
            t["role"] = t["role"] or ("Analyst" if is_analyst else "Executive (not in participant list)")
    title = htmllib.unescape((h1 or "").strip()) or f"{ticker} earnings call"
    return {
        "ticker": ticker.upper(), "company": company, "event_type": "earnings",
        "date": _call_date(blocks, published), "published": published, "title": title,
        "source_url": url, "source_kind": "web_transcript", "source": "fool",
        "speakers": speakers_of(turns), "turns": turns,
    }


def fetch(cfg: Settings, url: str, ticker: str, company: str = "") -> dict:
    return parse_page(http.get(cfg, url), url, ticker, company)
