"""Event calendar -> data/calendar.json: [{ticker, event_type, date_utc, time_note, source}].

Free sources, best first (one entry per ticker/event within 10 days; the better source wins):
  manual    config/calendar_manual.json (user-added; same shape)
  x_report  the X reports' "Week ahead" table (read-only), earnings rows matched to universe companies
  estimate  last results date + 91 days (time_note says it is an estimate; replaced once a real date appears)
"""

from __future__ import annotations

import glob
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .config import Settings, load_json, save_json

RANK = {"manual": 0, "ir": 1, "x_report": 2, "sec": 3, "estimate": 9}
MYT = timezone(timedelta(hours=8))
MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                       "dec"], 1)}
_WHEN = re.compile(r"(?:mon|tue|wed|thu|fri|sat|sun)\w*\s+(\d{1,2})\s+([A-Za-z]{3})\w*(?:\s+(\d{1,2}):(\d{2}))?", re.I)
_EARN = re.compile(r"earnings|results|reports?\b", re.I)


def _norm(s: str) -> str:
    s = re.sub(r"[^a-z0-9 ]", " ", (s or "").lower())
    s = re.sub(r"\b(inc|corp|corporation|holdings|group|co|ltd|plc|nv|n v|the|technologies|technology|company|class a)\b",
               " ", s)
    return re.sub(r"\s+", " ", s).strip()


def parse_when(text: str, year: int) -> tuple[str | None, str]:
    """'Wed 2 Dec 06:00' (MYT) -> (UTC ISO, note)."""
    m = _WHEN.search(text or "")
    if not m:
        return None, ""
    day, mon = int(m.group(1)), MONTHS.get(m.group(2).lower()[:3])
    if not mon:
        return None, ""
    if m.group(3):
        dt = datetime(year, mon, day, int(m.group(3)), int(m.group(4)), tzinfo=MYT).astimezone(timezone.utc)
        return dt.isoformat().replace("+00:00", "Z"), f"{m.group(3)}:{m.group(4)} MYT"
    return date(year, mon, day).isoformat() + "T00:00:00Z", "date only (MYT)"


def from_x_reports(cfg: Settings, companies: dict[str, str], n_reports: int = 3) -> list[dict]:
    """companies: ticker -> company name (from the universe). Read-only on the X folder."""
    files = sorted((p for p in glob.glob(str(cfg.x_root / "reports" / "*.json"))
                    if re.match(r"\d{4}-\d{2}-\d{2}", Path(p).name)
                    and not re.search(r"\.(calls|insights)\.json$", p)), key=lambda p: Path(p).name)[-n_reports:]
    names = {tk: _norm(c) for tk, c in companies.items() if c}
    out = []
    for f in files:
        rep = load_json(Path(f)) or {}
        year = int(Path(f).name[:4])
        for sec in rep.get("sections", []):
            if not re.search(r"week ahead|coming up|calendar", str(sec.get("heading", "")), re.I):
                continue
            for b in sec.get("blocks", []):
                if b.get("type") != "table":
                    continue
                for row in b.get("rows", []):
                    when, event = str(row[0]), " ".join(str(c) for c in row[1:])
                    if not _EARN.search(event):
                        continue
                    iso, note = parse_when(when, year)
                    if not iso:
                        continue
                    ev_norm = " " + _norm(event) + " "
                    for tk, nm in names.items():
                        first = nm.split(" ")[0] if nm else ""
                        hit = (re.search(rf"\b{re.escape(tk)}\b", event) or
                               (first and len(first) >= 4 and f" {first} " in ev_norm))
                        if hit:
                            out.append({"ticker": tk, "event_type": "earnings", "date_utc": iso,
                                        "time_note": note, "source": f"x_report:{Path(f).name}"})
    return out


def estimates(last_results: dict[str, str], today: date) -> list[dict]:
    """last_results: ticker -> YYYY-MM-DD of the latest results event seen. Next = +91 days (rolled forward)."""
    out = []
    for tk, d in last_results.items():
        try:
            nxt = date.fromisoformat(d[:10]) + timedelta(days=91)
        except ValueError:
            continue
        while nxt < today - timedelta(days=3):
            nxt += timedelta(days=91)
        out.append({"ticker": tk, "event_type": "earnings", "date_utc": nxt.isoformat() + "T00:00:00Z",
                    "time_note": f"estimate: last results {d[:10]} + 91 days", "source": "estimate"})
    return out


def merge(events: list[dict]) -> list[dict]:
    def rank(e):
        return RANK.get(str(e.get("source", "")).split(":")[0], 5)

    kept: list[dict] = []
    for e in sorted(events, key=rank):
        try:
            d = datetime.fromisoformat(e["date_utc"].replace("Z", "+00:00"))
        except (KeyError, ValueError):
            continue
        dup = False
        for k in kept:
            if k["ticker"] == e["ticker"] and k["event_type"] == e["event_type"]:
                kd = datetime.fromisoformat(k["date_utc"].replace("Z", "+00:00"))
                if abs((kd - d).days) <= 10:
                    dup = True
                    break
        if not dup:
            kept.append({k: e.get(k) for k in ("ticker", "event_type", "date_utc", "time_note", "source")})
    return sorted(kept, key=lambda e: (e["date_utc"], e["ticker"]))


def build(cfg: Settings, companies: dict[str, str], last_results: dict[str, str], today: date | None = None,
          extra: list[dict] | None = None) -> list[dict]:
    today = today or datetime.now(timezone.utc).date()
    manual = load_json(cfg.root / "config" / "calendar_manual.json", []) or []
    for m in manual:
        m.setdefault("source", "manual")
    events = list(manual) + list(extra or []) + from_x_reports(cfg, companies) + estimates(last_results, today)
    events = [e for e in events if e.get("ticker") in companies or e.get("source") == "manual"]
    return flag_conflicts(merge(events), last_results)


def flag_conflicts(cal: list[dict], last_results: dict[str, str]) -> list[dict]:
    """An earnings date less than 45 days after a results filing/transcript we already have is suspect
    (e.g. a calendar row copied from an old schedule): keep it, but say so in time_note."""
    for e in cal:
        last = last_results.get(e["ticker"])
        if e["event_type"] != "earnings" or not last or e["source"] == "estimate":
            continue
        try:
            gap = (date.fromisoformat(e["date_utc"][:10]) - date.fromisoformat(last[:10])).days
        except ValueError:
            continue
        if 0 <= gap < 45:
            e["time_note"] = (e["time_note"] + f"; CHECK: results already out {last[:10]}").strip("; ")
    return cal


def save(cfg: Settings, cal: list[dict]) -> Path:
    return save_json(cfg.data / "calendar.json", cal)
