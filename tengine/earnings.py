"""v4: pre-earnings previews, post-event scorecards and the optional management 'calls' file.

  preview   reports/earnings/<TICKER>_<date>_preview.pdf|json  for events in the next N days (or --tickers):
            what management guided last time (exact quotes), supply/demand wording, questions they dodged,
            what analysts focused on, wording drift, open X calls and theses, linked themes, what to watch.
  scorecard reports/earnings/<TICKER>_<date>_scorecard.pdf|json  after an event: this event's guidance lines
            against the previous event's (raised / lowered / reaffirmed / new), and whether management's
            direction agrees with each open X call on the ticker.
  calls     reports/earnings-YYYY-MM-DD.calls.json  in the X CallsFile schema, handle "transcript": one
            structural call per explicit raise/lower of guidance by management. Kept in this folder; the X
            system imports it only if the user chooses.
"""

from __future__ import annotations

import html
import re
from datetime import date, datetime, timedelta, timezone

from . import transcript as T
from .config import Settings, load_json, save_json
from .links import Context

GUIDE_WORD = re.compile(r"\b(expect|guid|outlook|forecast|now see|target)", re.I)
RAISE = re.compile(r"\b(rais(e|ed|ing) (our|the|its)?\s*[\w' -]{0,30}(guidance|outlook|forecast|range|target)|"
                   r"increas(e|ed|ing) (our|the) (outlook|guidance|forecast)|beat(ing)? the high end|"
                   r"above (our|the) (prior|previous) (outlook|guidance|range))\b", re.I)
UP_FROM = re.compile(r"\bup from\b(?![^.]{0,40}\b(today|a year ago|last year|year[- ]over[- ]year)\b)", re.I)
LOWER = re.compile(r"\b((lower|cut|reduc|trim)\w* (our|the|its) [\w' -]{0,30}(outlook|guidance|forecast|range|target)|"
                   r"compared (with|to) our previous range|below (our|the) (prior|previous) (outlook|guidance|range)|"
                   r"down from (our|the) (prior|previous))\b", re.I)
KEEP = re.compile(r"\b(reaffirm\w*|reiterat\w*|maintain\w* (our|the)|remain on (track|target)|unchanged|consistent "
                  r"with the outlook)\b", re.I)
COST_LINE = re.compile(r"\b(capex|capital expenditure|operating expense|opex|tax rate|share count|interest expense)\b", re.I)


def _e(x) -> str:
    return html.escape(str(x or ""), quote=False)


def _q(t: str) -> str:
    t = _e(t).replace("'", "’")
    return f"'{t}'" if t else "—"


def guidance_move(quote: str) -> str:
    if LOWER.search(quote):
        return "lowered"
    if RAISE.search(quote) or (UP_FROM.search(quote) and GUIDE_WORD.search(quote)):
        return "raised"
    if KEEP.search(quote):
        return "reaffirmed"
    return "stated"


def latest_events(cfg: Settings, ticker: str, families=("call",)) -> list[dict]:
    from .process import family
    out = []
    for r in T.index(cfg):
        if r["ticker"] != ticker.upper():
            continue
        if family(r) in families or (r["source_kind"] == "sec_8k" and "sec" in families):
            out.append(r)
    return sorted(out, key=lambda r: r["date"], reverse=True)


# ---------------------------------------------------------------- preview

def preview_report(cfg: Settings, ticker: str, event: dict | None = None) -> dict | None:
    calls = latest_events(cfg, ticker, ("call",))
    docs = latest_events(cfg, ticker, ("sec",))
    last = calls[0] if calls else (docs[0] if docs else None)
    if not last:
        return None
    ctx = Context(cfg)
    sig = last.get("signals", [])
    guid = [s for s in sig if s["type"] == "guidance"][:8]
    supply = [s for s in sig if s["type"] == "supply_demand"][:5]
    evas = [s for s in sig if s["type"] == "evasion"][:4]
    x_calls = ctx.calls_for(ticker)
    theses = ctx.theses_for(ticker, last.get("company", ""))
    themes = ctx.themes_for(ticker=ticker)
    side = load_json(cfg.data / "meta" / ticker.upper() / f"{T.stem(last)}.json", {}) or {}
    watch = [f"Guidance lines above: does management repeat, raise or cut them?"]
    if supply:
        watch.append("Supply wording: " + ", ".join(sorted({s['tag'] for s in supply})) + " - same words again?")
    if evas:
        watch.append("Questions dodged last time: " + "; ".join(s["reason"].split("asked by")[-1][:90] for s in evas))
    if side.get("metrics_seen"):
        watch.append("Metrics they discussed last time (a dropped one is a tell): " + ", ".join(side["metrics_seen"][:12]))
    when = event["date_utc"][:10] if event else "next event"
    sections = [
        {"heading": "1. What management said last time", "blocks": [
            {"type": "para", "text": f"Source: {_e(last['title'])} ({last['date']}, {last['source_kind']})."},
            {"type": "table", "columns": ["Guidance", "Who", "Confidence"], "widths": [0.66, 0.16, 0.18],
             "rows": [[_q(s["quote"]), _e(s["speaker"]), s["confidence"]] for s in guid] or [["—"] * 3]},
            {"type": "subheading", "text": "Supply / demand wording"},
            {"type": "table", "columns": ["Wording", "Quote"], "widths": [0.18, 0.82],
             "rows": [[_e(s["tag"]), _q(s["quote"])] for s in supply] or [["—", "—"]]},
            {"type": "subheading", "text": "Questions not answered"},
            {"type": "table", "columns": ["Answer", "Asked"], "widths": [0.5, 0.5],
             "rows": [[_q(s["quote"]), _e(s["reason"])[:160]] for s in evas] or [["—", "—"]]},
            {"type": "para", "text": "<b>Analyst focus:</b> " + _e(", ".join(f"{k} {v}" for k, v in
                                                                         list(last.get("analyst_topics", {}).items())[:8]) or "—")}]},
        {"heading": "2. Against the X cohort and the theme board", "blocks": [
            {"type": "table", "columns": ["Who", "Direction", "Horizon", "Made", "Entry / target / stop", "Quote"],
             "widths": [0.12, 0.08, 0.1, 0.12, 0.16, 0.42],
             "rows": [[_e(c.get("handle")), _e(c.get("direction")), _e(c.get("horizon")), str(c.get("made_at", ""))[:10],
                       _e(f"{c.get('entry') or '—'} / {c.get('target') or '—'} / {c.get('stop') or '—'}"),
                       _q(str(c.get("quote", ""))[:200])] for c in x_calls] or [["—"] * 6]},
            {"type": "para", "text": f"<b>Theses:</b> {_e(', '.join(theses) or '—')} · <b>Themes:</b> {_e(', '.join(themes) or '—')}"}]},
        {"heading": "3. What to watch", "blocks": [{"type": "bullets", "items": [_e(w) for w in watch]}]},
    ]
    return {"title": f"Earnings preview · {ticker.upper()} · {when}",
            "subtitle": "What management said last time, and what to check on the next call",
            "meta": [["Generated", datetime.now(timezone(timedelta(hours=8))).strftime("%a %d %b %Y %H:%M MYT")],
                     ["Event", _e(f"{event['event_type']} {event['date_utc']} ({event['source']}; {event['time_note']})")
                      if event else "—"]],
            "summary": [f"<b>Last time ({last['date']}):</b> {len(guid)} guidance lines, {len(supply)} supply/demand lines, "
                        f"{len(evas)} dodged questions.", f"<b>Open X calls:</b> {len(x_calls)}."],
            "sections": sections}


def previews(cfg: Settings, tickers: list[str] | None = None, days: int = 14) -> list:
    from .pdf_style import render
    cal = load_json(cfg.data / "calendar.json", []) or []
    today = datetime.now(timezone.utc).date()
    todo = []
    if tickers:
        for tk in tickers:
            ev = next((e for e in cal if e["ticker"] == tk.upper() and e["date_utc"][:10] >= today.isoformat()), None)
            todo.append((tk.upper(), ev))
    else:
        for e in cal:
            d = date.fromisoformat(e["date_utc"][:10])
            if today <= d <= today + timedelta(days=days) and "CHECK" not in e.get("time_note", ""):
                todo.append((e["ticker"], e))
    out = []
    for tk, ev in todo:
        rep = preview_report(cfg, tk, ev)
        if not rep:
            continue
        day = ev["date_utc"][:10] if ev else today.isoformat()
        path = cfg.reports / "earnings" / f"{tk}_{day}_preview.pdf"
        save_json(path.with_suffix(".json"), rep)
        out.append(render(rep, path))
    return out


# ---------------------------------------------------------------- scorecard

def _metric_key(q: str) -> str:
    for m in ("revenue", "gross margin", "operating margin", "eps", "capex", "capital expenditure", "free cash flow",
              "arr", "operating expenses", "tax rate", "bookings", "backlog", "units"):
        if m in q.lower():
            return m
    return "other"


def scorecard_report(cfg: Settings, ticker: str) -> dict | None:
    evs = latest_events(cfg, ticker, ("call",))
    if len(evs) < 1:
        return None
    now = evs[0]
    prev = evs[1] if len(evs) > 1 else None
    g_now = [s for s in now.get("signals", []) if s["type"] == "guidance"]
    g_prev = [s for s in (prev or {}).get("signals", []) if s["type"] == "guidance"]
    prev_by = {}
    for s in g_prev:
        prev_by.setdefault(_metric_key(s["quote"]), s)
    rows, net = [], 0
    for s in g_now:
        move = guidance_move(s["quote"])
        if COST_LINE.search(s["quote"]) and move in ("raised", "lowered"):
            move = f"{move} (cost line)"      # a higher capex/opex guide is not a bullish raise: kept out of the net read
        net += {"raised": 1, "lowered": -1}.get(move, 0)
        p = prev_by.get(_metric_key(s["quote"]))
        rows.append([_e(_metric_key(s["quote"])), move, _q(s["quote"]), _q(p["quote"]) if p else "—"])
    ctx = Context(cfg)
    verdict = "raised" if net > 0 else "lowered" if net < 0 else "mixed / reaffirmed"
    call_rows = []
    for c in ctx.calls_for(ticker):
        agree = (c.get("direction") == "long" and net > 0) or (c.get("direction") == "short" and net < 0)
        call_rows.append([_e(c.get("handle")), _e(c.get("direction")), str(c.get("made_at", ""))[:10],
                          "agrees" if agree else ("against" if net else "no clear read")])
    return {"title": f"Post-event scorecard · {ticker.upper()} · {now['date']}",
            "subtitle": "This event's guidance against the previous one, and against the X calls",
            "summary": [f"<b>Management's guidance read: {verdict}</b> ({sum(1 for r in rows if r[1] == 'raised')} raised, "
                        f"{sum(1 for r in rows if r[1] == 'lowered')} lowered, {sum(1 for r in rows if r[1] == 'reaffirmed')} "
                        f"reaffirmed lines).", f"Compared with: {prev['title'] + ' (' + prev['date'] + ')' if prev else 'no previous call stored yet (run backfill)'}."],
            "sections": [
                {"heading": "1. Guidance now vs previous event", "blocks": [
                    {"type": "table", "columns": ["Metric", "Move", "Now", "Previous event"], "widths": [0.12, 0.1, 0.39, 0.39],
                     "rows": rows or [["—"] * 4]}]},
                {"heading": "2. X calls on the ticker", "blocks": [
                    {"type": "table", "columns": ["Who", "Direction", "Made", "Management read"], "widths": [0.25, 0.15, 0.2, 0.4],
                     "rows": call_rows or [["—"] * 4]}]}],
            "_net": net, "_now": now}


def scorecards(cfg: Settings, tickers: list[str] | None = None, days: int = 7) -> list:
    from .pdf_style import render
    since = (datetime.now(timezone.utc).date() - timedelta(days=days)).isoformat()
    tks = tickers or sorted({r["ticker"] for r in T.index(cfg) if r["date"] >= since})
    out = []
    for tk in tks:
        rep = scorecard_report(cfg, tk)
        if not rep:
            continue
        now = rep.pop("_now")
        rep.pop("_net")
        path = cfg.reports / "earnings" / f"{tk.upper()}_{now['date']}_scorecard.pdf"
        save_json(path.with_suffix(".json"), rep)
        out.append(render(rep, path))
    return out


# ---------------------------------------------------------------- optional calls file (X CallsFile schema)

def calls_file(cfg: Settings, days: int = 14) -> tuple[str, int]:
    since = (datetime.now(timezone.utc).date() - timedelta(days=days)).isoformat()
    calls = []
    for r in T.index(cfg):
        if r["date"] < since:
            continue
        for s in r.get("signals", []):
            if s["type"] != "guidance" or s["confidence"] != "High":
                continue
            move = guidance_move(s["quote"])
            if move not in ("raised", "lowered") or COST_LINE.search(s["quote"]):
                continue
            calls.append({"handle": "transcript", "ticker": r["ticker"],
                          "direction": "long" if move == "raised" else "short", "horizon": "structural",
                          "made_at": f"{r['date']}T00:00:00Z", "expires_days": 90, "entry": None, "target": None,
                          "stop": None, "quote": s["quote"], "thesis_check": f"management {move} guidance",
                          "source_post_id": r.get("source_url", ""), "status": "open",
                          "notes": f"{s['speaker']} on {r['title']}"})
            break      # one call per event
    today = datetime.now(timezone.utc).date().isoformat()
    path = cfg.reports / f"earnings-{today}.calls.json"
    save_json(path, {"report": f"reports/{today}_transcripts.pdf", "calls": calls})
    return str(path), len(calls)
