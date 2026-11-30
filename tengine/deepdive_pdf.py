"""Theme dossier PDF (X house style) from the dossier JSON + theme card.
Optional Claude analysis in data/deepdive/<slug>/analysis.json:
  {summary_points:[...], notes:{TICKER: "..."}, verdict: "...", caveats:[...]} (inline <b> allowed)."""

from __future__ import annotations

import html
from datetime import datetime, timedelta, timezone
from pathlib import Path

MYT = timezone(timedelta(hours=8))
CLASS_LABEL = {"obvious": "Obvious beneficiaries (often priced in)", "hidden": "Hidden beneficiaries (main output)",
               "at_risk": "At risk / losers"}


def _e(x) -> str:
    return html.escape(str(x or ""), quote=False)


def _q(text: str, n: int = 260) -> str:
    t = _e(text)[:n].replace("'", "’")
    return f"'{t}'" if t else "—"


def build(dossier: dict, extra: dict, analysis: dict | None = None) -> dict:
    analysis = analysis or {}
    card = extra.get("card", {})
    src = card.get("source") or {}
    by = {k: [c for c in dossier["companies"] if c["class"] == k] for k in CLASS_LABEL}
    summary = list(analysis.get("summary_points") or [])
    if not summary:
        summary = [f"<b>Status: {_e(dossier['status'])}.</b> {_e(dossier['thesis'])}",
                   f"<b>{len(by['hidden'])} hidden</b>, {len(by['obvious'])} obvious and {len(by['at_risk'])} at-risk "
                   f"companies with on-record quotes; {len(extra.get('passing_mentions', []))} more with passing or "
                   f"boilerplate mentions only."]
        if by["hidden"]:
            top = by["hidden"][0]
            summary.append(f"<b>Top hidden name: {top['ticker']}</b> — {_q(top['quotes'][0]['quote'], 180) if top['quotes'] else ''}")
    sections = []
    card_rows = [["Thesis", _e(dossier["thesis"])], ["Status", _e(dossier["status"])]]
    if src:
        card_rows.append(["Source", _e(f"{src.get('who', '')} · {src.get('date', '')} · {src.get('summary', '')}")])
    for k, label in (("confirmed", "Confirmed"), ("interpretation", "Interpretation (not yet confirmed)"),
                     ("cohort_context", "Cohort / Discord context")):
        if card.get(k):
            card_rows.append([label, "<br/>".join(_e(x) for x in card[k])])
    blocks = [{"type": "table", "columns": ["", ""], "rows": card_rows, "widths": [0.22, 0.78]}]
    if analysis.get("verdict"):
        blocks.insert(0, {"type": "callout", "tone": "info", "title": "Read", "text": analysis["verdict"]})
    sections.append({"heading": "1. Theme card", "blocks": blocks})
    for i, (k, label) in enumerate(CLASS_LABEL.items(), start=2):
        rows = []
        for c in by[k][:25]:
            q = c["quotes"][0] if c["quotes"] else {}
            ck = c["checks"]
            flags = [x for x in (("insider buy" if ck.get("insider") else ""), ("13D" if ck.get("stake_13d") else ""),
                                 ("contract" if ck.get("contracts") else ""), ("RED FLAG" if ck.get("red_flags") else ""))
                     if x]
            note = (analysis.get("notes") or {}).get(c["ticker"], "")
            rows.append([f"<b>{_e(c['ticker'])}</b><br/>{_e(c['company'])[:40]}",
                         _q(q.get("quote", "")) + (f"<br/><i>{_e(note)}</i>" if note else ""),
                         _e(f"{q.get('date', '')} {q.get('source_kind', '')}"),
                         _e(c["score_reason"])[:220],
                         _e(", ".join(flags) or "—") + "<br/>" + _e(ck.get("ai_basket_corr", ""))[:40]])
        sections.append({"heading": f"{i}. {label}", "blocks": [
            {"type": "table", "columns": ["Company", "Quote", "Date / source", "Why ranked", "Checks"],
             "widths": [0.14, 0.42, 0.12, 0.2, 0.12], "rows": rows or [["—"] * 5]}]})
    sections.append({"heading": "5. Confirmation checks and crowding", "blocks": [
        {"type": "para", "text": "From the theme engine's public-record pulls (read-only): insider open-market buys, "
                                 "13D stakes, federal contracts, red-flag filings. AI/semis correlation uses basket "
                                 "membership when no price cache is available."},
        {"type": "table", "columns": ["Ticker", "Insider", "13D", "Contracts", "Red flags", "Crowding"],
         "widths": [0.1, 0.2, 0.2, 0.2, 0.12, 0.18],
         "rows": [[c["ticker"], _e("; ".join(c["checks"].get("insider") or []))[:60] or "—",
                   _e("; ".join(c["checks"].get("stake_13d") or []))[:60] or "—",
                   _e("; ".join(c["checks"].get("contracts") or []))[:60] or "—",
                   _e("; ".join(c["checks"].get("red_flags") or []))[:40] or "—", _e(c["checks"].get("crowding"))]
                  for c in dossier["companies"][:30]] or [["—"] * 6]}]})
    sections.append({"heading": "6. Search terms, coverage gaps and kill criteria", "blocks": [
        {"type": "para", "text": "<b>Search terms:</b> " + _e(", ".join(dossier["search_terms"]))},
        {"type": "para", "text": "<b>Passing / boilerplate mentions only:</b> " +
                                 _e(", ".join(extra.get("passing_mentions", [])[:40]) or "none")},
        {"type": "subheading", "text": "Gaps"}, {"type": "bullets", "items": [_e(g) for g in dossier["gaps"]]},
        {"type": "subheading", "text": "Kill criteria"},
        {"type": "bullets", "items": [_e(k) for k in dossier.get("kill_criteria") or ["—"]]}]})
    now = datetime.now(MYT)
    return {"title": f"Theme deep dive · {dossier['theme']}",
            "subtitle": "Who talks about it on the record: obvious vs hidden beneficiaries, and who is at risk",
            "meta": [["Generated", now.strftime("%a %d %b %Y %H:%M MYT")],
                     ["Window", _e(next((s.get("window") for s in dossier["sources"] if s.get("window")), ""))]],
            "summary": summary, "sections": sections,
            "sources": [[f"{c['ticker']} {q['date']}", q["url"]] for c in dossier["companies"][:30]
                        for q in c["quotes"][:1] if q.get("url", "").startswith("http")]}


def render(dossier: dict, extra: dict, out: Path, analysis: dict | None = None) -> Path:
    from .pdf_style import render as pdf
    return pdf(build(dossier, extra, analysis), out)
