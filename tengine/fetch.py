"""Fetch + coverage for a list of names (laptop: needs internet). One failing source never stops the others.

For each ticker and source it records what is available and fetches the latest `n` events:
  fool  : earnings-call transcripts (prepared remarks + Q&A)
  sec   : 8-K Item 2.02 / 7.01 (6-K for foreign issuers) EX-99 exhibits
  ir    : IR documents listed on the pages in config/ir.json (transcripts, prepared remarks, letters)
  yahoo : list count only (supplied by Quartr; bodies not fetched while Quartr is on hold)
Results: data/transcripts/<T>/*.json (+ .txt), data/coverage/<date>.json, data/state.json (last results dates).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import transcript as T
from .config import Settings, load_json, save_json
from .sources import fool, inbox, ir, sec, yahoo


def _err(e: Exception) -> str:
    return f"{type(e).__name__}: {str(e)[:200]}"


def state(cfg: Settings) -> dict:
    return load_json(cfg.data / "state.json", {"last_results": {}}) or {"last_results": {}}


def _bump_last(st: dict, ticker: str, d: str):
    if d and d > st["last_results"].get(ticker, ""):
        st["last_results"][ticker] = d


def run(cfg: Settings, names: list[dict], n: int = 1, sources=("fool", "sec", "ir", "yahoo"),
        process=None, log=print) -> dict:
    """names: universe entries ({ticker, company, cik}). process: optional callable(tr) -> (signals, extra)."""
    today = datetime.now(timezone.utc).date()
    since = (today - timedelta(days=400)).isoformat()
    st = state(cfg)
    cov = {"as_of": today.isoformat(), "names": {}}
    for nm in names:
        tk, company, cik = nm["ticker"], nm.get("company", ""), nm.get("cik")
        row: dict = {}
        cov["names"][tk] = row
        # ------------------------------------------------ Motley Fool
        if "fool" in sources:
            r = row["fool"] = {"available": 0, "latest": None, "fetched": [], "error": None}
            try:
                links = fool.list_for_ticker(cfg, tk)
                r["available"], r["latest"] = len(links), (links[0]["published"] if links else None)
                if links:
                    _bump_last(st, tk, links[0]["published"])
                for l in links[:n]:
                    tr = fool.fetch(cfg, l["url"], tk, company)
                    r["fetched"].append(_save(cfg, tr, process))
                    r.setdefault("turns", []).append(len(tr["turns"]))
                    r.setdefault("qa_turns", []).append(sum(1 for t in tr["turns"] if t["section"] == "qa"))
            except Exception as e:  # noqa: BLE001
                r["error"] = _err(e)
            log(f"  {tk:6} fool  {r['available']:>3} avail, latest {r['latest']}, fetched {len(r['fetched'])}"
                f"{'  ERROR ' + r['error'] if r['error'] else ''}")
        # ------------------------------------------------ SEC 8-K EX-99
        if "sec" in sources:
            r = row["sec"] = {"available": 0, "latest": None, "fetched": [], "exhibits": [], "error": None}
            if not cik:
                r["error"] = "no CIK (non-US or private)"
            else:
                try:
                    filings = [f for f in sec.parse_submissions(sec.submissions(cfg, cik), since=since) if sec.is_results(f)]
                    r["available"] = len(filings)
                    r["latest"] = filings[0]["date"] if filings else None
                    res = [f for f in filings if "2.02" in f["items"] or f["form"] == "6-K"]
                    if res:
                        _bump_last(st, tk, res[0]["date"])
                    for f in res[:n]:
                        for ex in sec.exhibits_99(cfg, cik, f["adsh"]):
                            tr = sec.exhibit_transcript(cfg, tk, company, f, ex)
                            r["exhibits"].append(f"{f['date']} {ex['type']} {tr['exhibit_kind']}")
                            r["fetched"].append(_save(cfg, tr, process))
                except Exception as e:  # noqa: BLE001
                    r["error"] = _err(e)
            log(f"  {tk:6} sec   {r['available']:>3} results/7.01 filings, latest {r['latest']}, "
                f"exhibits {len(r['exhibits'])}{'  ERROR ' + r['error'] if r['error'] else ''}")
        # ------------------------------------------------ IR documents
        if "ir" in sources:
            r = row["ir"] = {"available": 0, "kinds": {}, "fetched": [], "error": None}
            try:
                docs = ir.list_for_ticker(cfg, tk)
                errs = [d for d in docs if d["kind"] == "error"]
                docs = [d for d in docs if d["kind"] != "error"]
                if errs:
                    r["error"] = "; ".join(d["text"] for d in errs)[:300]
                if not docs and not errs:
                    conf = (load_json(cfg.root / "config" / "ir.json", {}) or {}).get(tk)
                    r["error"] = ("no documents found on the IR page (it may need JavaScript)" if conf
                                  else "no IR page configured (config/ir.json)")
                for d in docs:
                    r["kinds"][d["kind"]] = r["kinds"].get(d["kind"], 0) + 1
                r["available"] = sum(v for k, v in r["kinds"].items() if k != "webcast")
                text_docs = [d for d in docs if d["kind"] in ("transcript", "prepared_remarks", "cfo_commentary",
                                                             "shareholder_letter")]
                for d in text_docs[:n]:
                    tr = _ir_record(cfg, tk, company, d, st["last_results"].get(tk))
                    dup = duplicate_call(cfg, tr)
                    if dup:
                        r.setdefault("skipped", []).append(f"{d['kind']} duplicates {dup}")
                        continue
                    r["fetched"].append(_save(cfg, tr, process))
            except Exception as e:  # noqa: BLE001
                r["error"] = _err(e)
            log(f"  {tk:6} ir    {r['kinds']} fetched {len(r['fetched'])}{'  ERROR ' + r['error'] if r['error'] else ''}")
        # ------------------------------------------------ Yahoo (count only)
        if "yahoo" in sources:
            r = row["yahoo"] = {"available": 0, "latest": None, "supplier": "", "error": None}
            try:
                lst, sup = yahoo.list_for_ticker(cfg, tk)
                r.update({"available": len(lst), "latest": lst[0]["fiscal"] if lst else None, "supplier": sup})
            except Exception as e:  # noqa: BLE001
                r["error"] = _err(e)
            log(f"  {tk:6} yahoo {r['available']:>3} listed ({r['supplier'] or '?'}){'  ERROR ' + r['error'] if r['error'] else ''}")
    save_json(cfg.data / "state.json", st)
    # merge into the day's coverage file: a partial rerun (one source, two names) must not wipe the rest
    path = cfg.data / "coverage" / f"{today.isoformat()}.json"
    day = load_json(path, {"as_of": today.isoformat(), "names": {}}) or {"as_of": today.isoformat(), "names": {}}
    for tk, row in cov["names"].items():
        day["names"].setdefault(tk, {}).update(row)
    save_json(path, day)
    return day


def duplicate_call(cfg: Settings, tr: dict) -> str | None:
    """An IR call transcript of an event we already hold as a Motley Fool call (same ticker, within 3 days)
    would double-count every signal for the readers of data/transcripts: keep one."""
    if tr.get("source_kind") != "ir" or "transcript" not in tr.get("title", "").lower():
        return None
    for rec in T.index(cfg):
        if (rec["ticker"] == tr["ticker"] and rec["source_kind"] == "web_transcript"
                and abs((date.fromisoformat(rec["date"]) - date.fromisoformat(tr["date"])).days) <= 3):
            return Path(rec["_path"]).name
    return None


def clean(cfg: Settings, log=print) -> int:
    """Remove broken or duplicate records (binary text from an unread PDF; IR transcripts that duplicate a call)."""
    n = 0
    for rec in T.index(cfg):
        txt = cfg.root / rec["text_path"].replace("\\", "/")
        head = txt.read_text(encoding="utf-8", errors="replace")[:3000] if txt.exists() else ""
        why = "binary text (unread PDF)" if "%PDF-" in head else duplicate_call(cfg, rec)
        if not why:
            continue
        for p in (Path(rec["_path"]), txt, T.turns_path(cfg, rec), cfg.data / "meta" / rec["ticker"] / f"{T.stem(rec)}.json"):
            p.unlink(missing_ok=True)
        n += 1
        log(f"  removed {Path(rec['_path']).name}: {why if why.startswith('binary') else 'duplicates ' + why}")
    return n


def _ir_record(cfg: Settings, tk: str, company: str, d: dict, last_results: str | None = None) -> dict:
    text = ir.fetch_text(cfg, d["url"])
    turns = T.parse_plain(text) if d["kind"] in ("transcript", "prepared_remarks") else [
        {"speaker": company or tk, "role": f"Company ({d['kind'].replace('_', ' ')})", "firm": "",
         "role_class": "executive", "section": "prepared", "text": text}]
    when = _date_from(d) or last_results or date.today().isoformat()
    return {"ticker": tk, "company": company, "event_type": "earnings", "date": when,
            "title": f"{company or tk} {d['fiscal'] or ''} {d['kind'].replace('_', ' ')}".replace("  ", " ").strip(),
            "source_url": d["url"], "source_kind": "ir", "source": "ir", "speakers": T.speakers_of(turns),
            "turns": turns}


def _date_from(d: dict) -> str:
    import re
    m = re.search(r"(20\d\d)[-_/]?(\d\d)[-_/]?(\d\d)", d["url"])
    if m and 1 <= int(m.group(2)) <= 12 and 1 <= int(m.group(3)) <= 31:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    return ""      # undated link: the caller uses the latest results date (IR pages list the newest first)


def _save(cfg: Settings, tr: dict, process=None) -> str:
    signals, extra = process(cfg, tr) if process else ([], None)
    p = T.save(cfg, tr, signals, extra)
    return str(Path(p).relative_to(cfg.root))


def run_inbox(cfg: Settings, process=None, log=print) -> list[str]:
    out = []
    for p in inbox.pending(cfg):
        try:
            tr = inbox.parse_file(p)
            saved = _save(cfg, tr, process)
            inbox.archive(cfg, p)
            out.append(saved)
            log(f"  inbox {p.name} -> {saved} ({len(tr['turns'])} turns){' | ' + '; '.join(tr['flags']) if tr['flags'] else ''}")
        except Exception as e:  # noqa: BLE001
            log(f"  inbox {p.name} ERROR {_err(e)}")
    return out
