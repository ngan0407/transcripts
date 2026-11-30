"""Universe for routine runs: union of the theme engine's top themes + radar, the X reports' open calls and
ticker matrix, and the user watchlist; deduplicated and capped. All other-system files are read-only.

Priority tiers: 1 = earnings/event in the next `upcoming_days` days, 2 = recent event not yet processed,
3 = the rest. Within a tier: more independent reasons first, then theme score.
"""

from __future__ import annotations

import glob
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .config import Settings, load_json, save_json

# never companies: indices, futures, ETFs, commodities (a SEC-map check drops most ETFs as well)
INDEX_LIKE = {
    "SPY", "QQQ", "IWM", "DIA", "SPX", "NDX", "NQ", "ES", "RTY", "YM", "VIX", "DXY", "TNX", "10Y", "BTC", "ETH",
    "GC", "CL", "SI", "SMH", "SOXX", "SOXL", "TQQQ", "SQQQ", "XLK", "XLE", "XLF", "XLP", "XLU", "XLV", "XLY",
    "XLI", "XLB", "XLRE", "XLC", "GLD", "SLV", "TLT", "IEF", "HYG", "LQD", "ITB", "XHB", "MTUM", "KRE", "ARKK",
    "UST", "VIX3M", "VVIX", "IGV", "KWEB", "FXI", "EWJ", "EWY", "EWT", "USO", "UNG", "GDX", "IBIT",
}
TICKER_RE = re.compile(r"^[A-Z][A-Z0-9]{0,5}(?:[.\-][A-Z0-9]{1,3})?$")
# names on the theme board that are not US-listed (no SEC filings, no US earnings-call coverage)
# (they win over a same-named US ticker: AMS on the X reports is ams-OSRAM, not American Shared Hospital Services)
NON_US_DEFAULT = {"SAMSUNG": "Samsung Electronics", "SKHY": "SK hynix", "KIOXIA": "Kioxia", "ROHM": "Rohm",
                  "MEDIATEK": "MediaTek", "OPENAI": "OpenAI (private)", "XAI": "xAI (private)",
                  "AMS": "ams-OSRAM (SIX: AMS)"}


# ---------------------------------------------------------------- SEC ticker map

def sec_map(cfg: Settings) -> dict[str, dict]:
    """ticker -> {cik, title, rank}. Own cache first, then the theme engine's copy (read-only).
    rank = position in SEC company_tickers.json (ordered roughly by market value)."""
    for p in (cfg.data / "sec" / "company_tickers.json",
              cfg.themes_root / "data" / "sources" / "company_tickers.json"):
        raw = load_json(p)
        if raw:
            out = {}
            for i, v in enumerate(raw.values() if isinstance(raw, dict) else raw):
                t = str(v.get("ticker", "")).upper()
                if t and t not in out:
                    out[t] = {"cik": int(v["cik_str"]), "title": v.get("title", ""), "rank": i}
            return out
    return {}


def split_tickers(cell: str) -> list[str]:
    """'COHR / LITE / MRVL' -> [COHR, LITE, MRVL]; 'XLP (staples)' -> [XLP]; prose -> []."""
    cell = re.sub(r"\(.*?\)", " ", cell or "")
    out = []
    for tok in re.split(r"[\s/,&+]+", cell):
        tok = tok.strip().lstrip("$")
        if tok and TICKER_RE.match(tok):          # tickers are written in capitals; prose words are not
            out.append(tok)
    return out


# ---------------------------------------------------------------- inputs

def latest_board(cfg: Settings) -> tuple[Path | None, dict | None]:
    files = sorted(glob.glob(str(cfg.themes_root / "data" / "boards" / "*.json")))
    for f in reversed(files):
        b = load_json(Path(f))
        if b and "themes" in b:
            return Path(f), b
    return None, None


def themes_inputs(cfg: Settings) -> tuple[dict[str, list[str]], dict]:
    """ticker -> reasons from the theme board; plus meta."""
    path, board = latest_board(cfg)
    reasons: dict[str, list[str]] = {}
    meta = {"board": str(path) if path else None, "themes": [], "theme_score": {}}
    if not board:
        return reasons, meta
    live = [t for t in board["themes"] if t.get("status") != "dead"]
    live.sort(key=lambda t: t.get("score", 0), reverse=True)
    for t in live[: cfg["top_themes"]]:
        meta["themes"].append(t["key"])
        for order in ("first_order", "second_order"):
            for tk in t.get(order) or []:
                reasons.setdefault(tk.upper(), []).append(f"theme:{t['key']}:{order.split('_')[0]}")
                meta["theme_score"][tk.upper()] = max(meta["theme_score"].get(tk.upper(), 0), t.get("score", 0))
    radar = [r for r in board.get("radar", []) if not r.get("red_flag")]
    for r in radar[: cfg["radar_names"]]:
        reasons.setdefault(r["ticker"].upper(), []).append("theme:smart_money_radar")
    return reasons, meta


def x_calls(cfg: Settings) -> list[dict]:
    calls = []
    for f in sorted(glob.glob(str(cfg.x_root / "reports" / "*.calls.json"))):
        data = load_json(Path(f)) or {}
        for c in data.get("calls", []):
            c = dict(c)
            c["_file"] = Path(f).name
            calls.append(c)
    return calls


def call_is_open(c: dict, today: date, default_days: dict) -> bool:
    status = (c.get("status") or "open").lower()
    if status not in ("open", "working", "active", ""):
        return False
    try:
        made = datetime.fromisoformat(str(c["made_at"]).replace("Z", "+00:00"))
    except (KeyError, ValueError):
        return False
    days = c.get("expires_days") or default_days.get(c.get("horizon", "tactical"), 30)
    return (made + timedelta(days=int(days))).date() >= today


def call_id(c: dict) -> str:
    return f"{c.get('handle')}:{c.get('ticker')}:{c.get('made_at')}"


def x_inputs(cfg: Settings, today: date) -> tuple[dict[str, list[str]], dict]:
    reasons: dict[str, list[str]] = {}
    calls = [c for c in x_calls(cfg) if call_is_open(c, today, cfg["call_default_days"])]
    for c in calls:
        for tk in split_tickers(c.get("ticker", "")):
            reasons.setdefault(tk, []).append(f"x_call:{c.get('handle')}:{c.get('direction')}")
    reports = sorted(
        (p for p in glob.glob(str(cfg.x_root / "reports" / "*.json"))
         if not re.search(r"\.(calls|insights)\.json$|theses\.json$", p)
         and re.match(r"\d{4}-\d{2}-\d{2}", Path(p).name)),
        key=lambda p: Path(p).stat().st_mtime)
    used = []
    for p in reports[-cfg["x_reports_for_matrix"]:]:
        rep = load_json(Path(p)) or {}
        for sec in rep.get("sections", []):
            if "ticker matrix" not in str(sec.get("heading", "")).lower():
                continue
            used.append(Path(p).name)
            for b in sec.get("blocks", []):
                if b.get("type") == "table":
                    for row in b.get("rows", []):
                        stance = row[1] if len(row) > 1 else ""
                        for tk in split_tickers(str(row[0])):
                            reasons.setdefault(tk, []).append(f"x_matrix:{stance}")
    return reasons, {"open_calls": len(calls), "matrix_reports": used}


def watchlist(cfg: Settings) -> dict[str, list[str]]:
    wl = load_json(cfg.root / "config" / "watchlist.json", []) or []
    if isinstance(wl, dict):
        wl = wl.get("tickers", [])
    return {str(t).upper(): ["watchlist"] for t in wl}


# ---------------------------------------------------------------- build

def build(cfg: Settings, today: date | None = None, calendar: list[dict] | None = None,
          processed: dict[str, str] | None = None) -> dict:
    """processed: ticker -> latest processed event date (YYYY-MM-DD) in data/transcripts."""
    today = today or datetime.now(timezone.utc).date()
    secm = sec_map(cfg)
    th_r, th_meta = themes_inputs(cfg)
    x_r, x_meta = x_inputs(cfg, today)
    wl_r = watchlist(cfg)
    aliases = (load_json(cfg.themes_root / "config" / "universe.json", {}) or {}).get("ticker_aliases", {})
    index_like = INDEX_LIKE | set((load_json(cfg.themes_root / "config" / "universe.json", {}) or {}).get("index_like", []))
    non_us = dict(NON_US_DEFAULT)
    non_us.update(cfg.get("non_us", {}) or {})

    merged: dict[str, list[str]] = {}
    for src in (th_r, x_r, wl_r):
        for tk, rs in src.items():
            tk = aliases.get(tk, tk).upper()
            merged.setdefault(tk, []).extend(rs)

    calendar = calendar or []
    processed = processed or {}
    upcoming = {}
    for ev in calendar:
        try:
            d = datetime.fromisoformat(ev["date_utc"].replace("Z", "+00:00")).date()
        except (KeyError, ValueError):
            continue
        if today <= d <= today + timedelta(days=cfg["upcoming_days"]):
            upcoming.setdefault(ev["ticker"], ev)
    recent = {}
    for ev in calendar:
        try:
            d = datetime.fromisoformat(ev["date_utc"].replace("Z", "+00:00")).date()
        except (KeyError, ValueError):
            continue
        if today - timedelta(days=45) <= d < today and processed.get(ev["ticker"], "") < d.isoformat():
            recent.setdefault(ev["ticker"], ev)

    names, dropped = [], []
    for tk, rs in merged.items():
        if tk in index_like or tk.endswith("=F"):
            dropped.append([tk, "index/ETF/future"])
            continue
        info = None if tk in non_us else secm.get(tk)
        if info is None and tk not in non_us:
            dropped.append([tk, "not a known company ticker"])
            continue
        kinds = {r.split(":")[0] for r in rs}
        tier = 1 if tk in upcoming else 2 if tk in recent else 3
        names.append({
            "ticker": tk,
            "company": info["title"] if info else non_us[tk],
            "cik": info["cik"] if info else None,
            "size_rank": info["rank"] if info else None,
            "us_filer": bool(info),
            "coverage_gap": None if info else "non-US or private: no SEC filings or US call coverage",
            "why": sorted(set(rs)),
            "n_kinds": len(kinds),
            "theme_score": round(th_meta["theme_score"].get(tk, 0), 1),
            "tier": tier,
            "next_event": upcoming.get(tk) or None,
        })
    names.sort(key=lambda n: (n["tier"], -n["n_kinds"], -len(n["why"]), -n["theme_score"], n["ticker"]))
    cap = int(cfg["max_names"])
    out = {
        "as_of": today.isoformat(),
        "inputs": {"themes": th_meta, "x": x_meta, "watchlist": len(wl_r)},
        "cap": cap,
        "names": names[:cap],
        "over_cap": [n["ticker"] for n in names[cap:]],
        "dropped": sorted(dropped),
    }
    return out


def save(cfg: Settings, uni: dict) -> Path:
    return save_json(cfg.data / "universe.json", uni)
