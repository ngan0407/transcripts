"""Theme deep dive: find every company that talks about a theme on the record and separate obvious from hidden
beneficiaries and companies at risk.

Request: config/deepdive/<slug>.json
  {slug, theme, thesis, status, source:{who, date, url, summary}, confirmed:[...], interpretation:[...],
   cohort_context:[...], search_terms:[...], risk_terms:[...], candidates:{obvious:[], hidden:[], at_risk:[]},
   quarters: 8, max_docs: 160}
Stages (each saved under data/deepdive/<slug>/ so a stage can be rerun alone):
  search  SEC full-text search per term (8-K, 10-K, 10-Q, 6-K, 20-F) + local transcripts store  -> hits.json
  quotes  open the best documents per company and keep the sentences that use a term          -> quotes.json
  rank    score, classify, cross-check with the theme engine's records (read-only)            -> dossier JSON + PDF
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

from . import http
from . import transcript as T
from . import universe as U
from .config import Settings, load_json, save_json
from .sources import sec

FORMS = ["8-K", "10-K", "10-Q", "6-K", "20-F"]
SPECIFIC = re.compile(r"(\$\s?\d[\d,.]*\s?(million|billion)?|\d[\d,.]*\s?%|sold out|backlog|customers?\b|contract|"
                      r"award|order|design win|shipp\w+|revenue|bookings|launched|general availability|deployed|"
                      r"partnership|agreement|certif\w+|validated|FIPS|CNSA|government|federal|mandate)", re.I)
BOILER = re.compile(r"(could|may|might) (be )?(adversely|materially|negatively)|risk factors?|no assurance|"
                    r"forward-looking|we cannot (assure|guarantee)|risks? (relating|related) to|uncertaint|"
                    r"\((?:[ivx]{1,5})\)|could (expose|render|result)|may (render|become obsolete)", re.I)
SHELL = re.compile(r"\b(acquisition|capital corp|spac|blank check|fund|trust|etf)\b", re.I)


def readable(q: str) -> bool:
    """Drop quotes made of binary debris (PDFs embedded in filings): too few plain letters."""
    if not q:
        return False
    plain = sum(1 for ch in q if ch.isascii() and (ch.isalnum() or ch in " .,;:%$()-'\"/"))
    return plain / len(q) > 0.85 and "\ufffd" not in q
REVENUE_LINK = re.compile(r"(\$\s?\d[\d,.]*\s?(million|billion)|\d[\d,.]*\s?%)[^.]{0,80}(revenue|sales|bookings|orders?|"
                          r"backlog|pipeline|contract)|(revenue|sales|bookings|orders?|backlog|pipeline|contract)[^.]{0,80}"
                          r"(\$\s?\d[\d,.]*\s?(million|billion)|\d[\d,.]*\s?%)", re.I)


def request(cfg: Settings, slug: str) -> dict:
    req = load_json(cfg.root / "config" / "deepdive" / f"{slug}.json")
    if not req:
        raise FileNotFoundError(f"config/deepdive/{slug}.json not found")
    req.setdefault("slug", slug)
    return req


def workdir(cfg: Settings, slug: str) -> Path:
    return cfg.data / "deepdive" / slug


# ---------------------------------------------------------------- stage 1: search

def search(cfg: Settings, req: dict, log=print) -> dict:
    end = date.today()
    start = end - timedelta(days=int(req.get("quarters", cfg["deepdive_quarters"])) * 92)
    terms = list(dict.fromkeys(req["search_terms"] + req.get("risk_terms", [])))
    hits, totals, errors = [], {}, {}
    for term in terms:
        try:
            total, hs = sec.efts(cfg, f'"{term}"', FORMS, start.isoformat(), end.isoformat(),
                                 max_hits=int(req.get("max_hits_per_term", 100)))
            totals[term] = total
            for h in hs:
                h["term"] = term
                h["risk"] = term in req.get("risk_terms", [])
            hits += hs
            log(f"  sec  {term!r}: {total} documents ({len(hs)} kept)")
        except Exception as e:  # noqa: BLE001
            errors[term] = f"{type(e).__name__}: {str(e)[:160]}"
            log(f"  sec  {term!r}: ERROR {errors[term]}")
    # the 100-300 newest hits per term crowd out large filers: search each candidate company directly too
    secm = U.sec_map(cfg)
    ben_q = " OR ".join(f'"{t}"' for t in req.get("candidate_query_terms", req["search_terms"][:8]))
    risk_q = req.get("risk_query", "quantum")
    cands = req.get("candidates", {})
    for group, tickers in cands.items():
        for tk in tickers:
            info = secm.get(tk.upper())
            if not info:
                errors[f"candidate {tk}"] = "no CIK (non-US or unknown ticker)"
                continue
            q = risk_q if group == "at_risk" else ben_q
            try:
                total, hs = sec.efts(cfg, q, FORMS, start.isoformat(), end.isoformat(), max_hits=20, ciks=[info["cik"]])
                for h in hs:
                    h["term"], h["risk"], h["candidate"] = (risk_q if group == "at_risk" else "candidate"), group == "at_risk", True
                    h["ticker"] = h.get("ticker") or tk.upper()
                hits += hs
                log(f"  sec  candidate {tk}: {total} documents")
            except Exception as e:  # noqa: BLE001
                errors[f"candidate {tk}"] = f"{type(e).__name__}: {str(e)[:160]}"
    local = search_local(cfg, terms, req, start.isoformat())
    log(f"  transcripts store: {len(local)} hits")
    out = {"start": start.isoformat(), "end": end.isoformat(), "totals": totals, "errors": errors,
           "sec_hits": hits, "transcript_hits": local}
    save_json(workdir(cfg, req["slug"]) / "hits.json", out)
    return out


def search_local(cfg: Settings, terms: list[str], req: dict, since: str) -> list[dict]:
    out = []
    for rec in T.index(cfg):
        if rec["date"] < since:
            continue
        turns = T.load_turns(cfg, rec)
        for i, t in enumerate(turns):
            for s in sec.sentences_with(t.get("text", ""), terms, max_n=2):
                term = next((x for x in terms if x.lower() in s.lower()), terms[0])
                out.append({"term": term, "risk": term in req.get("risk_terms", []), "ticker": rec["ticker"],
                            "company": rec.get("company", ""), "date": rec["date"], "form": rec["event_type"],
                            "source_kind": rec["source_kind"], "url": rec.get("source_url", ""),
                            "quote": s, "speaker": t.get("speaker", ""), "section": t.get("section", ""),
                            "role_class": t.get("role_class", "")})
    return out


# ---------------------------------------------------------------- stage 2: quotes

def pick_docs(hits: list[dict], per_company: int = 3, max_docs: int = 160) -> list[dict]:
    """Best documents per company: 8-K exhibits first, then newest; one per document."""
    by_co: dict[int, list[dict]] = defaultdict(list)
    seen = set()
    for h in hits:
        key = (h["adsh"], h["filename"])
        if key in seen or not h.get("url"):
            continue
        seen.add(key)
        by_co[h["cik"]].append(h)
    picked = []
    for cik, hs in by_co.items():
        hs.sort(key=lambda h: h["date"], reverse=True)                 # newest first ...
        hs.sort(key=lambda h: 0 if h["form"] in ("8-K", "6-K") else 1)  # ... management exhibits before 10-K/Q
        picked += hs[:per_company]
    # breadth first: companies with more distinct terms first, so the cap keeps variety
    terms_per = defaultdict(set)
    for h in hits:
        terms_per[h["cik"]].add(h["term"])
    picked.sort(key=lambda h: h["date"], reverse=True)
    picked.sort(key=lambda h: -len(terms_per[h["cik"]]))
    return picked[:max_docs]


def quotes(cfg: Settings, req: dict, log=print) -> dict:
    hits = load_json(workdir(cfg, req["slug"]) / "hits.json") or {}
    terms = list(dict.fromkeys(req["search_terms"] + req.get("risk_terms", [])))
    all_hits = hits.get("sec_hits", [])
    docs = pick_docs([h for h in all_hits if not h.get("candidate")], int(req.get("docs_per_company", 2)),
                     int(req.get("max_docs", 250)))
    docs += pick_docs([h for h in all_hits if h.get("candidate")], 2, 200)     # candidates always opened
    seen, uniq = set(), []
    for h in docs:
        if (h["adsh"], h["filename"]) not in seen:
            seen.add((h["adsh"], h["filename"]))
            uniq.append(h)
    docs = uniq
    risk_q = req.get("risk_query", "quantum")
    exclude = req.get("exclude_context")
    out, errors = [], []
    for i, h in enumerate(docs):
        try:
            text = sec.html_to_text(http.get(cfg, h["url"], ua=sec._ua(cfg)))
            look = terms + ([risk_q] if h.get("risk") else [])
            qs = sec.sentences_with(text, look, max_n=3, exclude=exclude)
            low = text.lower()
            out.append({**{k: h[k] for k in ("cik", "company", "ticker", "form", "file_type", "date", "url", "adsh")},
                        "terms": sorted({t for t in look if t.lower() in low}), "quotes": qs,
                        "risk": bool(h.get("risk")), "candidate": bool(h.get("candidate"))})
        except Exception as e:  # noqa: BLE001
            errors.append(f"{h['url']}: {type(e).__name__}: {str(e)[:120]}")
        if (i + 1) % 20 == 0:
            log(f"  opened {i + 1}/{len(docs)} documents")
    res = {"docs": out, "errors": errors}
    save_json(workdir(cfg, req["slug"]) / "quotes.json", res)
    log(f"  quotes from {len(out)} documents ({len(errors)} errors)")
    return res


# ---------------------------------------------------------------- stage 3: rank, classify, check

def _checks(cfg: Settings, ticker: str, ctx_tickers: set[str], ai_basket: set[str], events: list[dict]) -> dict:
    ev = [e for e in events if (e.get("ticker") or "").upper() == ticker]
    def lines(kind):
        return [f"{e['day']} {e.get('actor') or ''} {('$' + format(int(e['amount_usd']), ',')) if e.get('amount_usd') else ''}".strip()
                for e in ev if e.get("kind") == kind][:3]
    return {"insider": lines("insider_buy") or None, "stake_13d": lines("holder_stake") or None,
            "contracts": lines("contract") or None, "red_flags": lines("restatement") or None,
            "ai_basket_corr": "in AI/semis basket (high)" if ticker in ai_basket else "not in AI/semis basket (low, no price check)",
            "crowding": "on the cohort / theme radar" if ticker in ctx_tickers else "not on the cohort / theme radar"}


def _score(entry: dict, today: date) -> tuple[float, list[str]]:
    qs = [q for d in entry["docs"] for q in d["quotes"]] + [h["quote"] for h in entry["tr_hits"]]
    spec = sum(1 for q in qs if SPECIFIC.search(q) and not BOILER.search(q))
    boiler = sum(1 for q in qs if BOILER.search(q))
    rev = sum(1 for q in qs if REVENUE_LINK.search(q))
    dates = sorted({d["date"] for d in entry["docs"]} | {h["date"] for h in entry["tr_hits"]} | set(entry["hit_dates"]))
    recent_cut = (today - timedelta(days=183)).isoformat()
    recent = sum(1 for d in entry["hit_dates"] if d >= recent_cut)
    older = len(entry["hit_dates"]) - recent
    accel = recent > older
    forms = {d["form"] for d in entry["docs"]} | ({"transcript"} if entry["tr_hits"] else set())
    analyst = sum(1 for h in entry["tr_hits"] if h.get("role_class") == "analyst")
    exec8k = sum(1 for d in entry["docs"] if d["form"] in ("8-K", "6-K") and d["quotes"])
    score = (2.0 * spec + 2.5 * rev + 1.5 * exec8k + 1.0 * len(entry["terms"]) + (2 if accel else 0)
             + 1.5 * analyst + 0.8 * len(forms) + (1 if dates and dates[-1] >= recent_cut else 0) - 1.0 * boiler)
    why = []
    if rev:
        why.append(f"puts numbers on it ({rev} quote{'s' if rev > 1 else ''})")
    if spec:
        why.append(f"{spec} specific mention{'s' if spec > 1 else ''}")
    if exec8k:
        why.append("in an 8-K/6-K exhibit (management statement)")
    if accel:
        why.append(f"accelerating ({recent} filings in the last 6 months vs {older} before)")
    if analyst:
        why.append(f"analysts asked about it ({analyst})")
    why.append(f"{len(entry['terms'])} term{'s' if len(entry['terms']) > 1 else ''}: {', '.join(sorted(entry['terms'])[:4])}")
    if boiler and not spec:
        why.append("mostly risk-factor boilerplate")
    return round(score, 2), why


def rank(cfg: Settings, req: dict, today: date | None = None) -> dict:
    today = today or date.today()
    wd = workdir(cfg, req["slug"])
    hits = load_json(wd / "hits.json") or {}
    qdocs = (load_json(wd / "quotes.json") or {}).get("docs", [])
    secm = U.sec_map(cfg)
    cik_to_tk = {v["cik"]: (tk, v) for tk, v in secm.items()}
    risk_terms = set(req.get("risk_terms", []))
    cands = req.get("candidates", {})
    # context: tickers already on the X / theme radar (read-only)
    th_r, _ = U.themes_inputs(cfg)
    x_r, _ = U.x_inputs(cfg, today)
    ctx_tickers = set(th_r) | set(x_r) | {t.upper() for t in cands.get("obvious", [])}
    uni_cfg = load_json(cfg.themes_root / "config" / "universe.json", {}) or {}
    ai_basket = set(uni_cfg.get("ai_basket", []))
    events = []
    ev_path = cfg.themes_root / "data" / "sources" / "events.jsonl"
    if ev_path.exists():
        import json
        for line in ev_path.read_text(encoding="utf-8").splitlines():
            try:
                events.append(json.loads(line))
            except ValueError:
                continue

    cos: dict[str, dict] = {}

    def entry(key, company, ticker, cik):
        if key not in cos:
            cos[key] = {"ticker": ticker, "company": company, "cik": cik, "terms": set(), "risk_terms": set(),
                        "docs": [], "tr_hits": [], "hit_dates": [], "n_hits": 0}
        return cos[key]

    for h in hits.get("sec_hits", []):
        if h.get("candidate"):
            continue            # counted through the opened documents (their real terms), not the OR query
        tk = (h.get("ticker") or (cik_to_tk.get(h["cik"], ("", {}))[0])).upper()
        e = entry(tk or f"CIK{h['cik']}", h["company"], tk, h["cik"])
        (e["risk_terms"] if h.get("risk") else e["terms"]).add(h["term"])
        e["hit_dates"].append(h["date"])
        e["n_hits"] += 1
    risk_set = set(req.get("risk_terms", [])) | {req.get("risk_query", "quantum")}
    for d in qdocs:
        d["quotes"] = [q for q in d.get("quotes", []) if readable(q)]
        tk = (d.get("ticker") or (cik_to_tk.get(d["cik"], ("", {}))[0])).upper()
        e = entry(tk or f"CIK{d['cik']}", d["company"], tk, d["cik"])
        e["docs"].append(d)
        for t in d.get("terms", []):
            (e["risk_terms"] if t in risk_set else e["terms"]).add(t)
    for h in hits.get("transcript_hits", []):
        e = entry(h["ticker"], h.get("company", ""), h["ticker"], (secm.get(h["ticker"]) or {}).get("cik"))
        (e["risk_terms"] if h.get("risk") else e["terms"]).add(h["term"])
        e["tr_hits"].append(h)

    companies = []
    for key, e in cos.items():
        if not any(d["quotes"] for d in e["docs"]) and not e["tr_hits"]:
            continue          # no usable quote (never opened, or only excluded contexts): cannot be ranked
        score, why = _score(e, today)
        tk = e["ticker"]
        size_rank = (secm.get(tk) or {}).get("rank")
        all_q = [(q, d["date"], "sec_8k" if d["form"] in ("8-K", "6-K") else "sec_filing", d["url"])
                 for d in e["docs"] for q in d["quotes"]]
        all_q += [(h["quote"], h["date"], h["source_kind"], h["url"]) for h in e["tr_hits"]]
        all_q.sort(key=lambda x: x[1], reverse=True)
        all_q.sort(key=lambda x: 0 if (SPECIFIC.search(x[0]) and not BOILER.search(x[0])) else 1)
        ben_terms = [t.lower() for t in req["search_terms"]]
        ben_specific = [q for q in all_q if SPECIFIC.search(q[0]) and not BOILER.search(q[0])
                        and any(t in q[0].lower() for t in ben_terms)]
        if tk in {t.upper() for t in cands.get("at_risk", [])} or (e["risk_terms"] and not ben_specific):
            cls = "at_risk"
        elif SHELL.search(e["company"] or ""):
            cls = "passing"     # SPAC / fund / trust: a shell talking about its merger target, not an operator
        elif tk in ctx_tickers or (size_rank is not None and size_rank < int(req.get("large_rank", 300))):
            cls = "obvious"
        else:
            cls = "hidden"
        if cls == "at_risk":   # show the company's own words on the risk first (e.g. its quantum risk factor)
            rq = req.get("risk_query", "quantum").lower()
            all_q.sort(key=lambda q: 0 if rq in q[0].lower() else 1)
        spec_q = [q for q in all_q if SPECIFIC.search(q[0]) and not BOILER.search(q[0])]
        if cls == "hidden" and not spec_q:
            cls = "passing"     # only boilerplate / passing mentions: listed, not a hidden beneficiary
        companies.append({
            "ticker": tk or key, "company": e["company"], "class": cls,
            "score_reason": "; ".join(why), "_score": score, "size_rank": size_rank,
            "quotes": [{"quote": q[0][:400], "date": q[1], "source_kind": q[2], "url": q[3]} for q in all_q[:3]],
            "checks": _checks(cfg, tk, ctx_tickers, ai_basket, events) if tk else
                      {"insider": None, "stake_13d": None, "contracts": None, "red_flags": None,
                       "ai_basket_corr": "no ticker", "crowding": "no ticker"},
        })
    companies.sort(key=lambda c: c["_score"], reverse=True)
    # at risk: the biggest exposures first (size rank), the theme's losers list is about who has most to lose
    risk = sorted([c for c in companies if c["class"] == "at_risk"],
                  key=lambda c: (c["size_rank"] if c["size_rank"] is not None else 10 ** 6))
    companies = [c for c in companies if c["class"] != "at_risk"] + risk
    found = {c["ticker"] for c in companies}
    dropped = sorted({t.upper() for grp in cands.values() for t in grp} - found)
    gaps = [
        "Free sources cover US filings fully but earnings-call Q&A only partly (Motley Fool archive, mostly larger "
        "US companies); non-US companies (except US listings), micro-caps without calls and non-English remarks are "
        "gaps unless a paid feed or translation is added.",
        "SEC full-text search sees filings, not conference or podcast remarks (v3 adds audio).",
    ]
    if dropped:
        gaps.append("Candidates from general knowledge with no on-record quote found in the window (dropped, not "
                    "disproved): " + ", ".join(dropped))
    if hits.get("errors"):
        gaps.append("Search errors: " + "; ".join(f"{k}: {v}" for k, v in hits["errors"].items())[:400])
    dossier = {
        "theme": req["theme"], "thesis": req["thesis"], "status": req.get("status", "unconfirmed"),
        "sources": [req.get("source", {})] + [{"kind": "sec_efts", "window": f"{hits.get('start')} to {hits.get('end')}",
                                                "documents_per_term": hits.get("totals", {})}],
        "search_terms": req["search_terms"] + req.get("risk_terms", []),
        "companies": [{k: v for k, v in c.items() if not k.startswith("_") and k != "size_rank"} for c in companies
                      if c["class"] != "passing"],
        "gaps": gaps,
        "kill_criteria": req.get("kill_criteria", []),
    }
    passing = [c["ticker"] for c in companies if c["class"] == "passing"]
    extra = {"card": {k: req.get(k) for k in ("confirmed", "interpretation", "cohort_context", "source")},
             "passing_mentions": passing, "candidates": cands}
    return dossier, extra


def write(cfg: Settings, req: dict, today: date | None = None) -> tuple[Path, Path]:
    today = today or date.today()
    dossier, extra = rank(cfg, req, today)
    base = cfg.reports / "deepdive" / f"{today.isoformat()}_{req['slug']}"
    jp = save_json(base.with_suffix(".json"), dossier)
    from .deepdive_pdf import render
    pp = render(dossier, extra, base.with_suffix(".pdf"), load_json(workdir(cfg, req["slug"]) / "analysis.json", {}))
    return jp, pp
