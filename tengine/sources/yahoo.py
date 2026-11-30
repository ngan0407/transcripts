"""Yahoo Finance: coverage check only.

Finding (30 Nov 2026): https://finance.yahoo.com/quote/<T>/earnings-calls/ lists earnings-call transcripts
for most US names, but they are labelled as supplied by Quartr. Quartr is on hold (user decision), so
transcript bodies are NOT fetched from Yahoo; only the list is counted (`yahoo_bodies` stays false until the
user decides). Transcript pages also failed to load in the browser on 30 Nov.
"""

from __future__ import annotations

import re

from .. import http
from ..config import Settings


def parse_list(page_html: str, ticker: str) -> list[dict]:
    rx = re.compile(rf"/quote/{re.escape(ticker)}/earnings/({re.escape(ticker)}-Q([1-4])-(\d{{4}})-earnings_call-\d+)")
    seen, out = set(), []
    for m in rx.finditer(page_html or ""):
        if m.group(1) in seen:
            continue
        seen.add(m.group(1))
        out.append({"id": m.group(1), "fiscal": f"Q{m.group(2)} {m.group(3)}",
                    "url": f"https://finance.yahoo.com/quote/{ticker}/earnings/{m.group(1)}"})
    return out


def supplier(page_html: str) -> str:
    return "Quartr" if "Quartr" in (page_html or "") else ""


def list_for_ticker(cfg: Settings, ticker: str) -> tuple[list[dict], str]:
    page = http.get(cfg, f"https://finance.yahoo.com/quote/{ticker.upper()}/earnings-calls/", max_age_s=24 * 3600)
    return parse_list(page, ticker.upper()), supplier(page)
