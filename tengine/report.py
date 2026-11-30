"""Daily transcript report: reports/YYYY-MM-DD_transcripts.pdf + .json, X house style (plain language,
purple single-quoted quotes, MYT times, no retail disclaimers). Optional Claude analysis in
data/analysis/<date>.json: {summary_points:[...], notes:{TICKER: "..."}, caveats:[...]} (inline <b> allowed).
"""

from __future__ import annotations

import html
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import transcript as T
from .config import Settings, load_json, save_json

MYT = timezone(timedelta(hours=8))
DIR_COL = {"confirms": "#2F855A", "challenges": "#C53030", "new": "#2F6FB3"}


def _e(x) -> str:
    return html.escape(str(x or ""), quote=False)


def _q(text: str) -> str:
    """Quote in the house style: single quotes (the renderer colours them purple)."""
    t = _e(text).replace("'", "’")
    return f"'{t}'" if t else ""


def _dir(d: str) -> str:
    return f'<font color="{DIR_COL.get(d, "#5B6470")}"><b>{_e(d)}</b></font>'


def _myt(iso: str) -> str:
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(MYT)
    except ValueError:
        return iso
    return dt.strftime("%a %d %b") + ("" if dt.hour == 8 and dt.minute == 0 else dt.strftime(" %H:%M MYT"))


def pick_signals(r: dict) -> list[dict]:
    """A readable mix per event: calls up to 7 signals, documents up to 3; Low only if nothing else;
    at most 3 guidance lines, then supply/demand, evasions, drift, themes."""
    cap = 7 if r["source_kind"] in ("web_transcript", "quartr_app", "user_provided", "audio_transcribed") else 3
    sigs = [s for s in r.get("signals", []) if s["confidence"] != "Low"] or r.get("signals", [])[:2]
    order = {"evasion": 0, "drift": 1, "supply_demand": 2, "guidance": 3, "theme": 4, "metric_change": 5}
    out, per = [], {}
    limit = {"guidance": 3, "supply_demand": 2, "theme": 2, "metric_change": 1, "evasion": 2, "drift": 2}
    for s in sorted(sigs, key=lambda x: ({"High": 0, "Medium": 1, "Low": 2}[x["confidence"]], order.get(x["type"], 9))):
        if per.get(s["type"], 0) < limit.get(s["type"], 2):
            per[s["type"]] = per.get(s["type"], 0) + 1
            out.append(s)
    return out[:cap]


def build(cfg: Settings, day: str, since_days: int = 7) -> dict:
    recs = [r for r in T.index(cfg) if r["processed_at"][:10] >= (date.fromisoformat(day) - timedelta(days=since_days)).isoformat()]
    cov = load_json(cfg.data / "coverage" / f"{day}.json") or {}
    cal = load_json(cfg.data / "calendar.json", []) or []
    uni = load_json(cfg.data / "universe.json", {}) or {}
    ana = load_json(cfg.data / "analysis" / f"{day}.json", {}) or {}
    today = date.fromisoformat(day)
    upcoming = [e for e in cal if today.isoformat() <= e["date_utc"][:10] <= (today + timedelta(days=14)).isoformat()]

    all_sigs = [(r, s) for r in recs for s in r.get("signals", [])]
    n_conf = sum(1 for _, s in all_sigs if s["direction"] == "confirms")
    n_chal = sum(1 for _, s in all_sigs if s["direction"] == "challenges")
    summary = list(ana.get("summary_points") or [])
    if not summary:
        summary = [f"<b>{len(recs)} events</b> processed for {len({r['ticker'] for r in recs})} companies; "
                   f"{len(all_sigs)} signals ({n_conf} confirm, {n_chal} challenge the X calls / themes).",
                   f"<b>Next 14 days:</b> {len(upcoming)} events on the calendar"
                   f"{' (' + ', '.join(sorted({e['ticker'] for e in upcoming})[:12]) + ')' if upcoming else ''}."]
        seen_tk, hi = set(), []
        for r, s in all_sigs:
            if s["confidence"] == "High" and r["ticker"] not in seen_tk and r["source_kind"] == "web_transcript":
                seen_tk.add(r["ticker"])
                hi.append((r, s))
        hi = hi[:4]
        for r, s in hi:
            summary.append(f"<b>{r['ticker']}</b> ({s['type'].replace('_', ' ')}): {_q(s['quote'])} — {_e(s['speaker'])}")

    sections = []
    # 1. events
    rows = [[r["ticker"], r["date"], _e(r["title"])[:70], r["source_kind"], str(len(r.get("signals", [])))] for r in recs]
    sections.append({"heading": "1. Events processed", "blocks": [
        {"type": "table", "columns": ["Ticker", "Date", "Event", "Source", "Signals"], "rows": rows or [["—"] * 5],
         "widths": [0.09, 0.11, 0.52, 0.16, 0.12]}]})
    # 2. key signals per ticker
    blocks = []
    for r in recs:
        sigs = pick_signals(r)
        if not sigs:
            continue
        note = (ana.get("notes") or {}).get(r["ticker"])
        blocks.append({"type": "subheading", "text": f"{r['ticker']} · {r['date']} · {r['title'][:80]}"})
        if note:
            blocks.append({"type": "para", "text": note})
        blocks.append({"type": "table", "columns": ["Signal", "Quote", "Who", "Read", "Confidence (why)"],
                       "widths": [0.13, 0.42, 0.11, 0.12, 0.22],
                       "rows": [[_e(s['type'].replace('_', ' ') + ('' if s['tag'] in (s['type'], 'guidance', 'evasion') else ': ' + s['tag']))[:40],
                                 _q(s["quote"]),
                                 _e(s["speaker"]), _dir(s["direction"]), f"{s['confidence']} ({_e(s['reason'])[:90]})"]
                                for s in sigs]})
    sections.append({"heading": "2. What management said (key signals)",
                     "blocks": blocks or [{"type": "para", "text": "No signals in this window."}]})
    # 3. confirms / challenges
    rows = []
    for r, s in all_sigs:
        if s["direction"] in ("confirms", "challenges") and s["confidence"] in ("High", "Medium"):
            links = s.get("links", {})
            who = ", ".join(sorted({c.split(":")[0] for c in links.get("x_calls", [])})) or "—"
            rows.append([r["ticker"], _dir(s["direction"]), _q(s["quote"]), who,
                         ", ".join(links.get("theses", [])[:2] + links.get("themes", [])[:2]) or "—"])
    sections.append({"heading": "3. Against the X calls and the theme board", "blocks": [
        {"type": "para", "text": "Management's own words set against open X calls on the same ticker (net long/short) "
                                 "and the theme engine's board. Confidence is High/Medium/Low with the reason shown."},
        {"type": "table", "columns": ["Ticker", "Read", "Quote", "X callers", "Theses / themes"],
         "widths": [0.08, 0.1, 0.5, 0.14, 0.18], "rows": rows[:30] or [["—"] * 5]}]})
    # 4. evasions, drift, analyst focus
    ev = [[r["ticker"], _q(s["quote"]), _e(s["speaker"]), _e(s["reason"])[:120]] for r, s in all_sigs if s["type"] == "evasion"]
    dr = [[r["ticker"], _e(s["tag"]), _q(s["quote"]), _e(s["reason"])[:120]] for r, s in all_sigs if s["type"] == "drift"]
    topics = [[r["ticker"], ", ".join(f"{k} {v}" for k, v in list(r.get("analyst_topics", {}).items())[:6])]
              for r in recs if r.get("analyst_topics")]
    blk = [{"type": "subheading", "text": "Questions not answered"},
           {"type": "table", "columns": ["Ticker", "Answer", "Who", "Question"], "widths": [0.08, 0.42, 0.14, 0.36],
            "rows": ev or [["—"] * 4]},
           {"type": "subheading", "text": "Wording changes vs the previous event"},
           {"type": "table", "columns": ["Ticker", "Change", "Now", "Before"], "widths": [0.08, 0.2, 0.36, 0.36],
            "rows": dr or [["—"] * 4]},
           {"type": "subheading", "text": "What analysts asked about most"},
           {"type": "table", "columns": ["Ticker", "Topics (count of questions)"], "widths": [0.1, 0.9],
            "rows": topics or [["—", "—"]]}]
    sections.append({"heading": "4. Evasions, wording drift, analyst focus", "blocks": blk})
    # 5. calendar
    sections.append({"heading": "5. Coming up (next 14 days, MYT)", "blocks": [
        {"type": "table", "columns": ["When (MYT)", "Ticker", "Event", "Source / note"],
         "widths": [0.2, 0.1, 0.15, 0.55],
         "rows": [[_myt(e["date_utc"]), e["ticker"], e["event_type"], _e(f"{e['source']} {e['time_note']}")]
                  for e in upcoming] or [["—"] * 4]}]})
    # 6. coverage
    if cov:
        rows = []
        for tk, row in cov.get("names", {}).items():
            f, s, i, y = (row.get(k, {}) for k in ("fool", "sec", "ir", "yahoo"))
            rows.append([tk, str(f.get("available", 0)) if not f.get("error") else "error",
                         str(s.get("available", 0)) if not s.get("error") else _e(s["error"])[:30],
                         ", ".join(f"{k} {v}" for k, v in i.get("kinds", {}).items()) or _e(i.get("error") or "—")[:30],
                         str(y.get("available", 0))])
        sections.append({"heading": "6. Source coverage", "blocks": [
            {"type": "table", "columns": ["Ticker", "Motley Fool calls", "SEC results filings", "IR documents",
                                          "Yahoo list (Quartr)"], "rows": rows,
             "widths": [0.1, 0.17, 0.2, 0.35, 0.18]}]})
    caveats = list(ana.get("caveats") or []) + [
        "Free sources cover US filings fully but earnings-call Q&A only partly (Motley Fool covers mostly larger US "
        "companies); non-US companies, micro-caps without calls and non-English remarks are gaps.",
        "Signals are found by wording rules and checked by Claude; quotes are exact but short.",
    ]
    sections.append({"heading": "Limits", "blocks": [{"type": "bullets", "items": caveats}]})
    now = datetime.now(MYT)
    return {
        "title": f"Transcript engine · {today.strftime('%a %d %b %Y')}",
        "subtitle": "What executives said on the record, set against the X cohort's calls and the theme board",
        "meta": [["Generated", now.strftime("%a %d %b %Y %H:%M MYT")],
                 ["Universe", f"{len(uni.get('names', []))} names (cap {uni.get('cap', '—')})"],
                 ["Window", f"events processed in the last {since_days} days"]],
        "summary": summary,
        "sections": sections,
        "sources": sorted({(r["ticker"] + " " + r["date"], r["source_url"]) for r in recs if r.get("source_url", "").startswith("http")})[:40],
    }


def render(cfg: Settings, day: str, since_days: int = 7) -> Path:
    from .pdf_style import render as pdf
    rep = build(cfg, day, since_days)
    out = cfg.reports / f"{day}_transcripts.pdf"
    save_json(out.with_suffix(".json"), rep)
    return pdf(rep, out)
