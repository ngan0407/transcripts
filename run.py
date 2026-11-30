"""Transcript engine CLI (on demand; no schedules).

  python run.py doctor                      what inputs and settings are visible
  python run.py universe                    build data/universe.json (reads X + Themes read-only)
  python run.py calendar                    build data/calendar.json
  python run.py fetch [--tickers A,B] [--n 1] [--sources fool,sec,ir,yahoo] [--top 10]
                                            fetch + process the latest event(s); writes data/coverage/<date>.json
  python run.py inbox                       process files dropped into inbox\\
  python run.py process                     re-run extraction on every stored transcript
  python run.py clean                       remove broken records and IR transcripts that duplicate a call
  python run.py reparse                     re-parse cached Motley Fool pages (after a parser fix), then process
  python run.py coverage [--date D]         coverage table -> reports/<date>_coverage.md
  python run.py report [--date D] [--days 7]   PDF + JSON -> reports/<date>_transcripts.pdf
  python run.py deepdive <slug> [--stage search|quotes|rank|all]
                                            theme dossier -> reports/deepdive/<date>_<slug>.pdf + .json
  python run.py backfill [--tickers ..]     v2: previous call + results filing per name (drift base)
  python run.py quartr-doctor | quartr-dry-run --ticker T | quartr-pull --tickers .. / --deepdive slug   (v1b)
  python run.py audio --source URL|file --ticker T --event-type conference --title .. --date D   (v3, Groq)
  python run.py preview | scorecard | calls [--tickers ..]   (v4)
  python run.py v0 [--top 10]               universe + calendar + inbox + fetch + coverage in one go
Laptop: fetch, v0 and deepdive search/quotes need internet. Everything else runs offline.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from datetime import datetime, timezone

from tengine import calendar as C
from tengine import coverage, deepdive, fetch, report
from tengine import transcript as T
from tengine import universe as U
from tengine.config import Settings, load_json
from tengine.process import process, reprocess_all


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def cmd_doctor(cfg: Settings, a):
    if getattr(a, "android", False):
        from tengine import android
        if getattr(a, "move_to", ""):          # same as android-move (usable before the desk restarts)
            ok = android.move(a.move_to)
            print("move done" if ok else "move not done (see above)")
        if getattr(a, "fix_avds", False):
            android.fix_avds()
        if getattr(a, "clean", False):
            android.clean()
            return
        android.doctor()
        return
    print(f"root         {cfg.root}")
    for label, p in (("X folder", cfg.x_root), ("Themes folder", cfg.themes_root)):
        print(f"{label:12} {p} {'[OK]' if p.exists() else '[missing: carry on without it]'}")
    board_path, _ = U.latest_board(cfg)
    print(f"theme board  {board_path or '—'}")
    print(f"X calls      {len(U.x_calls(cfg))} in calls files")
    print(f"SEC map      {len(U.sec_map(cfg))} tickers")
    ua = cfg.sec_user_agent()
    print(f"SEC contact  {'[OK] set' if ua else '[missing] set sec_contact_email in config/settings.json'}")
    try:
        import pypdf  # noqa: F401
        print("pypdf        [OK]")
    except ImportError:
        print("pypdf        [missing] pip install -r requirements.txt (needed for PDF transcripts / IR PDFs)")
    try:
        import reportlab  # noqa: F401
        print("reportlab    [OK]")
    except ImportError:
        print("reportlab    [missing] pip install -r requirements.txt (needed for PDF reports)")
    ir = load_json(cfg.root / "config" / "ir.json", {}) or {}
    ir = {k: v for k, v in ir.items() if isinstance(v, dict)}
    print(f"IR pages     {sum(len(v.get('pages', [])) for v in ir.values())} for {len(ir)} tickers")
    print(f"transcripts  {len(T.index(cfg))} stored; inbox {len(fetch.inbox.pending(cfg))} waiting")


def _universe(cfg: Settings) -> dict:
    st = fetch.state(cfg)
    cal = load_json(cfg.data / "calendar.json", []) or []
    processed = {}
    for r in T.index(cfg):
        processed[r["ticker"]] = max(processed.get(r["ticker"], ""), r["date"])
    uni = U.build(cfg, calendar=cal, processed=processed)
    U.save(cfg, uni)
    # calendar needs the universe's companies; universe tiers need the calendar: build both, then re-tier
    cal = C.build(cfg, {n["ticker"]: n["company"] for n in uni["names"]}, st.get("last_results", {}))
    C.save(cfg, cal)
    uni = U.build(cfg, calendar=cal, processed=processed)
    U.save(cfg, uni)
    return uni


def cmd_universe(cfg: Settings, a):
    uni = _universe(cfg)
    print(f"universe {len(uni['names'])} names (cap {uni['cap']}; {len(uni['over_cap'])} over cap; "
          f"{len(uni['dropped'])} dropped as non-company)")
    for n in uni["names"][: a.show]:
        nxt = n["next_event"]["date_utc"][:10] if n["next_event"] else ""
        print(f"  T{n['tier']} {n['ticker']:8} {n['company'][:34]:34} {nxt:10} {', '.join(n['why'][:4])}")


def cmd_calendar(cfg: Settings, a):
    _universe(cfg)
    cal = load_json(cfg.data / "calendar.json", []) or []
    print(f"calendar {len(cal)} events -> data/calendar.json")
    for e in cal[:40]:
        print(f"  {e['date_utc'][:16]} {e['ticker']:7} {e['event_type']:9} {e['source']} {e['time_note']}")


def _names(cfg: Settings, a) -> list[dict]:
    uni = load_json(cfg.data / "universe.json") or _universe(cfg)
    by = {n["ticker"]: n for n in uni["names"]}
    if a.tickers:
        secm = U.sec_map(cfg)
        out = []
        for tk in [t.strip().upper() for t in a.tickers.split(",") if t.strip()]:
            n = by.get(tk) or {"ticker": tk, "company": (secm.get(tk) or {}).get("title", ""),
                               "cik": (secm.get(tk) or {}).get("cik")}
            out.append(n)
        return out
    return uni["names"][: a.top]


def cmd_fetch(cfg: Settings, a):
    names = _names(cfg, a)
    print(f"fetching {len(names)} names: {', '.join(n['ticker'] for n in names)}")
    fetch.run(cfg, names, n=a.n, sources=tuple(a.sources.split(",")), process=process)
    _universe(cfg)                         # calendar again, now with the results dates just seen
    p = coverage.write(cfg, _today())
    print(f"coverage -> {p}")


def cmd_inbox(cfg: Settings, a):
    out = fetch.run_inbox(cfg, process=process)
    print(f"inbox: {len(out)} processed")


def cmd_reparse(cfg: Settings, a):
    """Re-parse stored Motley Fool transcripts from the cache (after a parser fix), then re-extract all."""
    from tengine import http
    from tengine.sources import fool
    n = 0
    for rec in T.index(cfg):
        if rec["source_kind"] != "web_transcript":
            continue
        page = http.cached(cfg, rec["source_url"])
        if not page:
            print(f"  {rec['ticker']}: not in cache, skipped")
            continue
        tr = fool.parse_page(page, rec["source_url"], rec["ticker"], rec.get("company", ""))
        old_turns = T.turns_path(cfg, rec)
        if T.stem(tr) != T.stem(rec):          # name changed: remove the old files so nothing is duplicated
            for p in (cfg.root / rec["text_path"].replace("\\", "/"), cfg.root / rec["_path"], old_turns):
                Path(p).unlink(missing_ok=True)
        T.save(cfg, tr)
        n += 1
    print(f"re-parsed {n} call transcripts")
    cmd_process(cfg, a)


def cmd_clean(cfg: Settings, a):
    print(f"cleaned {fetch.clean(cfg)} records")


def cmd_process(cfg: Settings, a):
    print(f"reprocessed {reprocess_all(cfg)} transcripts")


def cmd_coverage(cfg: Settings, a):
    p = coverage.write(cfg, a.date or _today())
    print(p.read_text(encoding="utf-8") if p else "no coverage file for that date (run fetch first)")


def cmd_report(cfg: Settings, a):
    p = report.render(cfg, a.date or _today(), a.days)
    print(f"report -> {p}")


def cmd_deepdive(cfg: Settings, a):
    req = deepdive.request(cfg, a.slug)
    if a.stage in ("search", "all"):
        deepdive.search(cfg, req)
    if a.stage in ("quotes", "all"):
        deepdive.quotes(cfg, req)
    if a.stage in ("rank", "all"):
        jp, pp = deepdive.write(cfg, req)
        print(f"dossier -> {jp}\n          {pp}")


def cmd_backfill(cfg: Settings, a):
    """v2: fetch the previous call / results filing too (n=2) so drift and metrics added/dropped have a base."""
    names = _names(cfg, a)
    print(f"backfilling {len(names)} names (latest {a.n} events per source)")
    fetch.run(cfg, names, n=a.n, sources=("fool", "sec"), process=process)
    cmd_process(cfg, a)


def _quartr_wanted(cfg: Settings, a) -> list[dict]:
    if a.deepdive:
        dossiers = sorted((cfg.reports / "deepdive").glob(f"*_{a.deepdive}.json"))
        if not dossiers:
            raise SystemExit(f"no dossier for {a.deepdive}: run deepdive first")
        d = load_json(dossiers[-1])
        have_call = {r["ticker"] for r in T.index(cfg) if r["source_kind"] in ("web_transcript", "quartr_app")}
        out = []
        for cls in ("hidden", "obvious", "at_risk"):
            for c in [c for c in d["companies"] if c["class"] == cls][: a.per_class]:
                if c["ticker"] and c["ticker"] not in have_call and not c["ticker"].startswith("CIK"):
                    out.append({"ticker": c["ticker"], "company": c["company"], "max_events": 2})
        req = deepdive.request(cfg, a.deepdive)
        found = {c["ticker"] for c in d["companies"]}
        for grp in req.get("candidates", {}).values():
            for tk in grp:
                if tk.upper() not in found and tk.upper() not in have_call:
                    out.append({"ticker": tk.upper(), "company": "", "max_events": 2})
        return out
    secm = U.sec_map(cfg)
    return [{"ticker": t.strip().upper(), "company": (secm.get(t.strip().upper()) or {}).get("title", ""),
             "max_events": a.n} for t in a.tickers.split(",") if t.strip()]


def cmd_quartr_doctor(cfg: Settings, a):
    from tengine.sources import quartr_app
    print("ready" if quartr_app.doctor(cfg) else "not ready (see the lines above)")


def cmd_quartr_dry_run(cfg: Settings, a):
    from tengine.sources import quartr_app
    if getattr(a, "probe", ""):               # calibration steps (usable before the desk restarts)
        quartr_app.probe(cfg, a.probe)
        return
    secm = U.sec_map(cfg)
    tk = a.ticker.upper()
    done = quartr_app.pull(cfg, [{"ticker": tk, "company": (secm.get(tk) or {}).get("title", "")}], dry_run=True)
    print(f"dry run read {len(done)} transcript(s): {done}")


def cmd_quartr_pull(cfg: Settings, a):
    from tengine.sources import quartr_app
    wanted = _quartr_wanted(cfg, a)
    print(f"Quartr pull for {len(wanted)} names: {', '.join(w['ticker'] for w in wanted)}")
    done = quartr_app.pull(cfg, wanted, process=process)
    print(f"pulled {len(done)} transcripts")
    if a.deepdive and done:                    # fold the new transcripts straight into the dossier
        a.slug, a.stage = a.deepdive, "all"
        cmd_deepdive(cfg, a)


def cmd_audio(cfg: Settings, a):
    from tengine import audio
    tr = audio.run(cfg, a.source, a.ticker, a.event_type, a.title, a.date, a.company, a.speaker)
    sigs, extra = process(cfg, tr)
    p = T.save(cfg, tr, sigs, extra)
    print(f"saved {p} ({len(tr['turns'])} paragraphs, {len(sigs)} signals)")


def cmd_preview(cfg: Settings, a):
    from tengine import earnings
    out = earnings.previews(cfg, [t for t in a.tickers.split(",") if t] or None, a.days)
    print("\n".join(f"preview -> {p}" for p in out) or "no upcoming events with stored transcripts")


def cmd_scorecard(cfg: Settings, a):
    from tengine import earnings
    out = earnings.scorecards(cfg, [t for t in a.tickers.split(",") if t] or None, a.days)
    print("\n".join(f"scorecard -> {p}" for p in out) or "no recent events")


def cmd_calls(cfg: Settings, a):
    from tengine import earnings
    path, n = earnings.calls_file(cfg, a.days)
    print(f"calls file -> {path} ({n} management calls; the X system imports it only if you choose)")


def cmd_android_doctor(cfg: Settings, a):
    from tengine import android
    android.doctor()


def cmd_android_move(cfg: Settings, a):
    from tengine import android
    ok = android.move(a.to)
    print("move done" if ok else "move not done (see above)")
    if ok:
        android.doctor()


def cmd_v0(cfg: Settings, a):
    uni = _universe(cfg)
    print(f"universe {len(uni['names'])} names; calendar written")
    fetch.run_inbox(cfg, process=process)
    a.tickers = a.tickers or None
    cmd_fetch(cfg, a)


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):    # live logs on the desk (output goes to a file there)
        try:
            stream.reconfigure(line_buffering=True)
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(description="Transcript engine")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("doctor"); s.add_argument("--android", action="store_true", help="Android emulator check")
    s.add_argument("--clean", action="store_true", help="with --android: emulator to the Recycle Bin, keep adb")
    s.add_argument("--fix-avds", action="store_true", help="with --android: point the phones at the SDK's new place")
    s.add_argument("--move-to", default="", help="with --android: move the SDK and phones there (e.g. E:\\Android)")
    sub.add_parser("android-doctor")
    s = sub.add_parser("android-move"); s.add_argument("--to", default="E:\\Android")
    s = sub.add_parser("universe"); s.add_argument("--show", type=int, default=60)
    sub.add_parser("calendar")
    for name in ("fetch", "v0"):
        s = sub.add_parser(name)
        s.add_argument("--tickers", default="")
        s.add_argument("--top", type=int, default=10)
        s.add_argument("--n", type=int, default=1)
        s.add_argument("--sources", default="fool,sec,ir,yahoo")
    s = sub.add_parser("backfill"); s.add_argument("--tickers", default=""); s.add_argument("--top", type=int, default=10)
    s.add_argument("--n", type=int, default=2)
    sub.add_parser("quartr-doctor")
    s = sub.add_parser("quartr-dry-run"); s.add_argument("--ticker", default="NVDA"); s.add_argument("--probe", default="")
    s = sub.add_parser("quartr-pull"); s.add_argument("--tickers", default=""); s.add_argument("--deepdive", default="")
    s.add_argument("--n", type=int, default=1); s.add_argument("--per-class", type=int, default=12)
    s = sub.add_parser("audio"); s.add_argument("--source", required=True); s.add_argument("--ticker", required=True)
    s.add_argument("--event-type", default="conference",
                   choices=["earnings", "conference", "fireside", "investor_day", "interview", "podcast", "testimony"])
    s.add_argument("--title", required=True); s.add_argument("--date", required=True)
    s.add_argument("--company", default=""); s.add_argument("--speaker", default="")
    for name, d in (("preview", 14), ("scorecard", 7), ("calls", 14)):
        s = sub.add_parser(name); s.add_argument("--tickers", default=""); s.add_argument("--days", type=int, default=d)
    sub.add_parser("inbox")
    sub.add_parser("process")
    sub.add_parser("reparse")
    sub.add_parser("clean")
    s = sub.add_parser("coverage"); s.add_argument("--date", default="")
    s = sub.add_parser("report"); s.add_argument("--date", default=""); s.add_argument("--days", type=int, default=7)
    s = sub.add_parser("deepdive"); s.add_argument("slug"); s.add_argument("--stage", default="all",
                                                                           choices=["search", "quotes", "rank", "all"])
    a = ap.parse_args(argv)
    cfg = Settings.load()
    {"doctor": cmd_doctor, "universe": cmd_universe, "calendar": cmd_calendar, "fetch": cmd_fetch,
     "inbox": cmd_inbox, "process": cmd_process, "reparse": cmd_reparse, "clean": cmd_clean, "coverage": cmd_coverage, "report": cmd_report,
     "deepdive": cmd_deepdive, "v0": cmd_v0, "backfill": cmd_backfill,
     "quartr-doctor": cmd_quartr_doctor, "quartr-dry-run": cmd_quartr_dry_run, "quartr-pull": cmd_quartr_pull,
     "audio": cmd_audio, "android-doctor": cmd_android_doctor, "android-move": cmd_android_move, "preview": cmd_preview, "scorecard": cmd_scorecard, "calls": cmd_calls}[a.cmd](cfg, a)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:                     # readable one-line stops for known device problems
        if type(e).__name__ == "Stop":
            print(f"STOP: {e}")
            sys.exit(2)
        raise
