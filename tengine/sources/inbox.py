"""User drop-ins: any transcript text / HTML / PDF saved to inbox\\ (e.g. copied from a phone app).

Tell the engine what it is in either way (both optional; missing fields are guessed and flagged):
  file name   TICKER_YYYY-MM-DD_title-words.ext       e.g. ASTS_2026-11-09_q3-call.txt
  header      first lines 'key: value' (ticker, company, date, event_type, title, source_url)
Processed files move to inbox\\processed\\ (never deleted). Tagged source_kind = user_provided.
"""

from __future__ import annotations

import re
import shutil
from datetime import date
from pathlib import Path

from ..config import Settings
from ..transcript import EVENT_TYPES, parse_plain, speakers_of

NAME_RE = re.compile(r"^(?P<ticker>[A-Za-z][A-Za-z0-9.\-]{0,9})_(?P<date>\d{4}-\d{2}-\d{2})(?:_(?P<title>.+))?$")
HEADER_RE = re.compile(r"^(ticker|company|date|event_type|title|source_url)\s*:\s*(.+)$", re.I)
EXTS = {".txt", ".md", ".html", ".htm", ".pdf"}


def read_file(path: Path) -> str:
    if path.suffix.lower() == ".pdf":
        from .ir import pdf_text
        return pdf_text(path.read_bytes())
    raw = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix.lower() in (".html", ".htm"):
        from .sec import html_to_text
        return html_to_text(raw)
    return raw


def parse_file(path: Path, text: str | None = None) -> dict:
    text = read_file(path) if text is None else text
    meta: dict[str, str] = {}
    m = NAME_RE.match(path.stem)
    if m:
        meta.update({"ticker": m.group("ticker").upper(), "date": m.group("date"),
                     "title": (m.group("title") or "").replace("-", " ").replace("_", " ")})
    lines = text.splitlines()
    body_start = 0
    for i, line in enumerate(lines[:12]):
        h = HEADER_RE.match(line.strip())
        if h:
            meta[h.group(1).lower()] = h.group(2).strip()
            body_start = i + 1
        elif line.strip():
            break
    body = "\n".join(lines[body_start:])
    flags = []
    if "ticker" not in meta:
        flags.append("no ticker: add TICKER_YYYY-MM-DD_ to the file name or a 'ticker:' line")
    if "date" not in meta:
        meta["date"] = date.today().isoformat()
        flags.append("no date: used today")
    ev = (meta.get("event_type") or "").lower()
    if ev not in EVENT_TYPES:
        ev = "conference" if re.search(r"conference|summit|fireside", body[:3000], re.I) else "earnings"
    turns = parse_plain(body)
    return {"ticker": meta.get("ticker", "UNKNOWN").upper(), "company": meta.get("company", ""),
            "event_type": ev, "date": meta["date"][:10],
            "title": meta.get("title") or path.stem, "source_url": meta.get("source_url", f"inbox/{path.name}"),
            "source_kind": "user_provided", "source": "inbox", "speakers": speakers_of(turns), "turns": turns,
            "flags": flags}


def pending(cfg: Settings) -> list[Path]:
    if not cfg.inbox.exists():
        return []
    return sorted(p for p in cfg.inbox.iterdir() if p.is_file() and p.suffix.lower() in EXTS)


def archive(cfg: Settings, path: Path) -> Path:
    dest = cfg.inbox / "processed" / path.name
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest = dest.with_name(f"{path.stem}_{int(path.stat().st_mtime)}{path.suffix}")
    shutil.move(str(path), str(dest))
    return dest
