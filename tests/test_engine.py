import json
import shutil
from datetime import date
from pathlib import Path

import pytest

from tengine import calendar as C
from tengine import transcript as T
from tengine import universe as U
from tengine.config import Settings, load_json
from tengine.extract import extract, short_quote
from tengine.links import Context
from tengine.process import process
from tengine.sources import fool, inbox, ir, sec, yahoo

FX = Path(__file__).parent / "fixtures"
TODAY = date(2026, 11, 30)


@pytest.fixture()
def cfg(tmp_path):
    root = tmp_path / "Transcripts"
    (root / "config").mkdir(parents=True)
    (root / "config" / "settings.json").write_text(json.dumps({"x_root": "../X", "themes_root": "../Themes",
                                                               "sec_contact_email": "a@b.c"}))
    # fake X folder
    xr = tmp_path / "X" / "reports"
    xr.mkdir(parents=True)
    (xr / "2026-11-28_WEEKEND.calls.json").write_text(json.dumps({"report": "r", "calls": [
        {"handle": "Jin", "ticker": "ASTS", "direction": "long", "horizon": "structural",
         "made_at": "2026-11-27T10:00:00Z", "expires_days": 30},
        {"handle": "Bento", "ticker": "SPY", "direction": "short", "horizon": "tactical",
         "made_at": "2026-11-28T10:00:00Z", "expires_days": 7},
        {"handle": "Old", "ticker": "MU", "direction": "long", "horizon": "tactical",
         "made_at": "2026-10-01T10:00:00Z", "expires_days": 5}]}))
    (xr / "2026-11-28_WEEKEND.json").write_text(json.dumps({"sections": [
        {"heading": "4. Week ahead (MYT)", "blocks": [{"type": "table", "columns": ["When", "Event", "Angle"], "rows": [
            ["Wed 2 Dec 06:00", "CrowdStrike, Okta earnings", "x"], ["Tue 1 Dec 23:00", "ISM manufacturing", "y"]]}]},
        {"heading": "5. Ticker matrix", "blocks": [{"type": "table", "columns": ["Ticker", "Stance"], "rows": [
            ["COHR / LITE / MRVL", "Mixed"], ["XLP (staples)", "Bear"], ["Data-centre power (Texas)", "Bull"]]}]}]}))
    (xr / "theses.json").write_text(json.dumps({"theses": [
        {"id": "d2d-ramp", "title": "ASTS service launch", "evidence": ["ASTS BlueBirds"]}]}))
    # fake Themes folder
    th = tmp_path / "Themes"
    (th / "data" / "boards").mkdir(parents=True)
    (th / "data" / "sources").mkdir(parents=True)
    (th / "config").mkdir(parents=True)
    (th / "data" / "boards" / "2026-11-28.json").write_text(json.dumps({"themes": [
        {"key": "satellite", "tags": ["satellite"], "status": "steady", "score": 33, "first_order": ["ASTS"],
         "second_order": []},
        {"key": "cyber", "tags": ["cyber"], "status": "steady", "score": 41, "first_order": ["PANW", "CRWD"],
         "second_order": []},
        {"key": "dead", "tags": [], "status": "dead", "score": 99, "first_order": ["ZZZZ"], "second_order": []}],
        "radar": [{"ticker": "BORR", "red_flag": False}, {"ticker": "AREC", "red_flag": True}]}))
    (th / "data" / "sources" / "company_tickers.json").write_text(json.dumps({str(i): v for i, v in enumerate([
        {"cik_str": 1045810, "ticker": "NVDA", "title": "NVIDIA CORP"},
        {"cik_str": 1327567, "ticker": "PANW", "title": "Palo Alto Networks Inc"},
        {"cik_str": 1535527, "ticker": "CRWD", "title": "CrowdStrike Holdings, Inc."},
        {"cik_str": 1780312, "ticker": "ASTS", "title": "AST SpaceMobile, Inc."},
        {"cik_str": 820318, "ticker": "COHR", "title": "COHERENT CORP."},
        {"cik_str": 1633917, "ticker": "LITE", "title": "Lumentum Holdings Inc."},
        {"cik_str": 1058057, "ticker": "MRVL", "title": "Marvell Technology, Inc."},
        {"cik_str": 1660280, "ticker": "OKTA", "title": "Okta, Inc."},
        {"cik_str": 1772177, "ticker": "BORR", "title": "Borr Drilling Ltd"},
        {"cik_str": 723125, "ticker": "MU", "title": "MICRON TECHNOLOGY INC"},
        {"cik_str": 1812727, "ticker": "EZRA", "title": "Reliance Global Group, Inc."}])}))
    (th / "config" / "tags.json").write_text(json.dumps({"keywords": {
        "satellite": ["satellite", "orbit", "bluebird"], "cyber": ["cyber", "security"]},
        "context": ["capex"], "aliases": {}}))
    (th / "config" / "universe.json").write_text(json.dumps({"index_like": ["SPY"], "ai_basket": ["MRVL", "COHR"],
                                                              "ticker_aliases": {}}))
    return Settings.load(root)


# ---------------------------------------------------------------- universe / calendar

def test_split_tickers():
    assert U.split_tickers("COHR / LITE / MRVL") == ["COHR", "LITE", "MRVL"]
    assert U.split_tickers("XLP (staples)") == ["XLP"]
    assert U.split_tickers("Data-centre power (Texas)") == []


def test_universe_union_filters_and_tiers(cfg):
    cal = [{"ticker": "CRWD", "event_type": "earnings", "date_utc": "2026-12-01T22:00:00Z", "time_note": "", "source": "x"}]
    uni = U.build(cfg, today=TODAY, calendar=cal)
    tks = [n["ticker"] for n in uni["names"]]
    assert "SPY" not in tks and "XLP" not in tks and "ZZZZ" not in tks     # index, ETF, dead theme
    assert "AREC" not in tks and "BORR" in tks                             # red flag radar dropped
    assert "MU" not in tks                                                  # expired call
    assert {"ASTS", "PANW", "CRWD", "COHR", "LITE", "MRVL"} <= set(tks)
    assert tks[0] == "CRWD" and uni["names"][0]["tier"] == 1               # upcoming earnings first
    asts = next(n for n in uni["names"] if n["ticker"] == "ASTS")
    assert any(w.startswith("x_call:Jin") for w in asts["why"]) and any(w.startswith("theme:satellite") for w in asts["why"])


def test_universe_cap_and_missing_inputs(tmp_path):
    root = tmp_path / "T"
    (root / "config").mkdir(parents=True)
    (root / "config" / "settings.json").write_text(json.dumps({"x_root": "../nope", "themes_root": "../nope2",
                                                               "max_names": 2}))
    (root / "config" / "watchlist.json").write_text(json.dumps(["SAMSUNG", "AAA"]))
    uni = U.build(Settings.load(root), today=TODAY)
    assert [n["ticker"] for n in uni["names"]] == ["SAMSUNG"]               # unknown AAA dropped without a SEC map
    assert uni["names"][0]["coverage_gap"]


def test_calendar_from_x_report_and_estimates(cfg):
    cal = C.build(cfg, {"CRWD": "CrowdStrike Holdings, Inc.", "OKTA": "Okta, Inc.", "ASTS": "AST SpaceMobile, Inc."},
                  {"ASTS": "2026-11-09", "CRWD": "2026-09-01"}, today=TODAY)
    crwd = [e for e in cal if e["ticker"] == "CRWD"]
    assert len(crwd) == 1 and crwd[0]["source"].startswith("x_report") and crwd[0]["date_utc"] == "2026-12-01T22:00:00Z"
    okta = next(e for e in cal if e["ticker"] == "OKTA")
    assert okta["time_note"] == "06:00 MYT"
    asts = next(e for e in cal if e["ticker"] == "ASTS")
    assert asts["source"] == "estimate" and asts["date_utc"].startswith("2027-02-08")
    assert set(cal[0]) == {"ticker", "event_type", "date_utc", "time_note", "source"}
    cal = C.build(cfg, {"CRWD": "CrowdStrike Holdings, Inc."}, {"CRWD": "2026-11-23"}, today=TODAY)
    assert "CHECK: results already out 2026-11-23" in cal[0]["time_note"]


# ---------------------------------------------------------------- sources

def test_fool_listing_and_page():
    links = fool.list_links((FX / "fool_quote_asts.html").read_text(), "ASTS")
    assert [l["published"] for l in links] == ["2026-11-10", "2026-08-11"] and links[0]["fiscal"] == "Q3 2026"
    url = "https://www.fool.com" + "/earnings/call-transcripts/2026/11/10/ast-spacemobile-asts-q3-2026-earnings-call-transcript/"
    tr = fool.parse_page((FX / "fool_asts.html").read_text(), url, "ASTS", "AST SpaceMobile")
    assert tr["date"] == "2026-11-09" and tr["title"].startswith("AST SpaceMobile (ASTS) Q3 2026")
    sp = {t["speaker"]: t for t in tr["turns"]}
    assert sp["Abel Avellan"]["role_class"] == "executive" and sp["Abel Avellan"]["section"] == "prepared"
    assert "upside from recent contract" in sp["Abel Avellan"]["text"]        # continuation paragraph joined
    assert sp["Chris Quilty"]["role_class"] == "analyst" and sp["Chris Quilty"]["firm"] == "Quilty Space"
    assert sp["Ryan Koontz"]["firm"].startswith("Needham")
    assert sp["Scott Wisniewski"]["section"] == "qa"
    assert not any("Read Next" in t["text"] or "Motley Fool" in t["text"] for t in tr["turns"])
    assert "Maxwell Colbert" in {s["name"] for s in tr["speakers"]}


def test_sec_parsers():
    subs = json.loads((FX / "sec_submissions.json").read_text())
    fl = sec.parse_submissions(subs, since="2026-01-01")
    assert [f["form"] for f in fl] == ["8-K", "8-K", "8-K"]
    res = [f for f in fl if sec.is_results(f)]
    assert [f["date"] for f in res] == ["2026-11-23", "2026-11-17", "2026-08-26"]   # 7.01 counts, Form 4 not
    rows = sec.parse_index((FX / "sec_index.htm").read_text())
    ex = [r for r in rows if r["type"].startswith("EX-99")]
    assert [r["document"] for r in ex] == ["nov23pressrelease.htm", "q3fy27cfocommentary.htm"]
    assert ex[0]["url"] == "https://www.sec.gov/Archives/edgar/data/1045810/000104581026000090/nov23pressrelease.htm"
    main = rows[0]
    assert main["url"].endswith("/nvda-20261122.htm") and "ix?doc" not in main["url"]
    assert sec.exhibit_kind("CFO COMMENTARY") == "cfo_commentary"
    assert sec.exhibit_kind("EX-99.1", "NVIDIA Announces Financial Results for Third Quarter") == "press_release"
    text = sec.html_to_text((FX / "sec_ex99_cfo.htm").read_text())
    assert "Supply remains tight through fiscal 2028." in text
    total, hits = sec.parse_efts(json.loads((FX / "efts_pqc.json").read_text()), "post-quantum")
    assert total == 2 and hits[0]["ticker"] == "EZRA" and hits[0]["cik"] == 1812727
    assert hits[0]["url"] == "https://www.sec.gov/Archives/edgar/data/1812727/000149315226007959/ex99-1.htm"
    assert hits[1]["ticker"] == "IBM" and hits[1]["form"] == "10-K"
    assert "efts.sec.gov" in sec.efts_url('"PQC"', ["8-K"], "2025-01-01", "2026-11-30")
    qs = sec.sentences_with("Intro. We shipped our first post-quantum secure element to a tier-1 customer. End.",
                            ["post-quantum"])
    assert qs == ["We shipped our first post-quantum secure element to a tier-1 customer."]


def test_sec_requires_contact(tmp_path):
    root = tmp_path / "T"
    (root / "config").mkdir(parents=True)
    (root / "config" / "settings.json").write_text(json.dumps({"themes_root": "../none"}))
    with pytest.raises(sec.NoContact):
        sec._ua(Settings.load(root))


def test_ir_and_yahoo_parsers():
    page = ('<a href="/files/NVDA-3Q27-Earnings-Transcript.pdf">Transcript of Third Quarter 2027</a>'
            '<a href="https://x/Q4-FY26-Prepared-Remarks.pdf">Prepared remarks of Q4 2026 Earnings</a>'
            '<a href="https://events.q4inc.com/attendee/1">Webcast of Third Quarter 2027</a>'
            '<a href="/about">About</a><a href="https://a/Nebius-SHL-2026-Q3.pdf">Letter to shareholders</a>')
    docs = ir.find_docs(page, "https://investor.nvidia.com/financial-info/quarterly-results/default.aspx")
    kinds = [(d["kind"], d["fiscal"]) for d in docs]
    assert kinds == [("transcript", "Q3 2027"), ("prepared_remarks", "Q4 2026"), ("webcast", "Q3 2027"),
                     ("shareholder_letter", "Q3 2026")]
    assert docs[0]["url"] == "https://investor.nvidia.com/files/NVDA-3Q27-Earnings-Transcript.pdf"
    ylist = '<a href="/quote/NVDA/earnings/NVDA-Q3-2027-earnings_call-739383">x</a> Quartr'
    lst = yahoo.parse_list(ylist * 2, "NVDA")
    assert len(lst) == 1 and lst[0]["fiscal"] == "Q3 2027" and yahoo.supplier(ylist) == "Quartr"


def test_plain_parser_and_inbox(cfg, tmp_path):
    text = ("ticker: ASTS\nevent_type: conference\n\n"
            "Abel Avellan -- Chief Executive Officer: We are sold out of launch capacity through 2027.\n"
            "More detail here.\n"
            "Operator: Our first question comes from Jane Doe with Big Bank.\n"
            "Jane Doe: What is the capex for Blacklift?\n"
            "Abel Avellan: We won't break that out today.\n")
    p = cfg.inbox / "ASTS_2026-11-20_quartr-copy.txt"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    tr = inbox.parse_file(p)
    assert tr["ticker"] == "ASTS" and tr["date"] == "2026-11-20" and tr["event_type"] == "conference"
    assert tr["source_kind"] == "user_provided"
    roles = {t["speaker"]: t for t in tr["turns"]}
    assert roles["Abel Avellan"]["role_class"] == "executive"
    assert roles["Jane Doe"]["role_class"] == "analyst" and roles["Jane Doe"]["firm"] == "Big Bank"
    assert tr["turns"][0]["text"].endswith("More detail here.")
    assert inbox.pending(cfg) == [p]
    inbox.archive(cfg, p)
    assert not p.exists() and (cfg.inbox / "processed" / p.name).exists()


# ---------------------------------------------------------------- extraction, contract, drift

def _asts(cfg):
    url = "https://www.fool.com/earnings/call-transcripts/2026/11/10/ast-spacemobile-asts-q3-2026-earnings-call-transcript/"
    return fool.parse_page((FX / "fool_asts.html").read_text(), url, "ASTS", "AST SpaceMobile")


def test_extract_signals_and_links(cfg):
    ctx = Context(cfg, TODAY)
    sigs, extra = extract(_asts(cfg), ctx)
    types = {s["type"] for s in sigs}
    assert {"guidance", "supply_demand", "evasion", "theme"} <= types
    g = next(s for s in sigs if s["type"] == "guidance" and "$150 million to $200 million" in s["quote"])
    assert g["speaker"] == "Abel Avellan" and g["direction"] == "confirms"     # positive wording vs Jin's long
    assert g["links"]["x_calls"] == ["Jin:ASTS:2026-11-27T10:00:00Z"]
    assert g["links"]["theses"] == ["d2d-ramp"] and "satellite" in g["links"]["themes"]
    capex = next(s for s in sigs if s["type"] == "guidance" and "$400 million to $500 million" in s["quote"])
    assert capex["confidence"] == "High"                                       # CFO + number
    ev = next(s for s in sigs if s["type"] == "evasion")
    assert ev["speaker"] == "Andrew Johnson" and "Quilty Space" in ev["reason"]
    sd = next(s for s in sigs if s["type"] == "supply_demand")
    assert "tight" in sd["tag"]
    assert extra["analyst_topics"].get("capex") == 1
    for s in sigs:
        assert set(s) == {"type", "tag", "quote", "speaker", "position", "direction", "confidence", "reason", "links"}
        assert s["confidence"] in ("High", "Medium", "Low") and s["direction"] in ("confirms", "challenges", "new")
        assert set(s["links"]) == {"x_calls", "theses", "themes"}


def test_short_quote():
    s = " ".join(f"w{i}" for i in range(80)) + " sold out " + " ".join(f"z{i}" for i in range(20))
    from tengine.extract import SUPPLY
    q = short_quote(s, SUPPLY)
    assert "sold out" in q and q.startswith("…") and len(q.split()) <= 42


CONTRACT_KEYS = {"ticker", "company", "event_type", "date", "title", "source_url", "source_kind", "speakers",
                 "text_path", "signals", "metrics_added", "metrics_dropped", "drift", "analyst_topics", "processed_at"}


def test_save_contract_and_drift(cfg):
    tr = _asts(cfg)
    sigs, extra = process(cfg, tr)
    p = T.save(cfg, tr, sigs, extra)
    rec = load_json(p)
    assert set(rec) == CONTRACT_KEYS
    assert p.parent.name == "ASTS" and p.name == "2026-11-09_ast-spacemobile-asts-q3-2026-earnings-call-transcript.json"
    assert rec["text_path"].startswith("data\\transcripts\\ASTS\\") and (cfg.root / rec["text_path"].replace("\\", "/")).exists()
    assert rec["event_type"] in T.EVENT_TYPES and rec["source_kind"] in T.SOURCE_KINDS
    # nothing but contract records inside data/transcripts (other systems read every *.json there)
    assert all(set(load_json(x)) == CONTRACT_KEYS for x in cfg.transcripts.rglob("*.json"))
    # next quarter: supply wording changes and a metric disappears
    tr2 = json.loads(json.dumps(tr))
    tr2["date"], tr2["title"] = "2027-02-09", "AST SpaceMobile (ASTS) Q4 2026 Earnings Call Transcript"
    for t in tr2["turns"]:
        t["text"] = t["text"].replace("Launch capacity remains tight through 2027.", "Launch capacity is easing as new providers return.")
        t["text"] = t["text"].replace("Capital expenditures were", "Spending was")
    sigs2, extra2 = process(cfg, tr2)
    assert "capital expenditures" in extra2["metrics_dropped"]
    assert any(d["quote_prev"].startswith("Launch capacity remains tight") for d in extra2["drift"])
    assert any(s["type"] == "drift" for s in sigs2)
    T.save(cfg, tr2, sigs2, extra2)
    assert len(T.index(cfg)) == 2


def test_report_and_deepdive_offline(cfg, monkeypatch):
    pytest.importorskip("reportlab")
    from tengine import deepdive, report
    tr = _asts(cfg)
    sigs, extra = process(cfg, tr)
    T.save(cfg, tr, sigs, extra)
    day = date.today().isoformat()
    out = report.render(cfg, day)
    assert out.exists() and out.with_suffix(".json").exists()
    rep = load_json(out.with_suffix(".json"))
    assert rep["sections"][0]["blocks"][0]["rows"][0][0] == "ASTS"
    # deep dive from saved stage files (no network)
    req = {"slug": "t", "theme": "PQC", "thesis": "x", "status": "unconfirmed", "search_terms": ["post-quantum"],
           "risk_terms": ["bitcoin treasury"], "candidates": {"obvious": ["IBM"], "hidden": ["LAES"], "at_risk": []},
           "kill_criteria": ["k"], "large_rank": 3}
    wd = deepdive.workdir(cfg, "t")
    wd.mkdir(parents=True)
    _, hits = sec.parse_efts(json.loads((FX / "efts_pqc.json").read_text()), "post-quantum")
    for h in hits:
        h["risk"] = False
    (wd / "hits.json").write_text(json.dumps({"start": "2024-12-01", "end": "2026-11-30", "totals": {"post-quantum": 2},
                                              "errors": {}, "sec_hits": hits, "transcript_hits": []}))
    (wd / "quotes.json").write_text(json.dumps({"docs": [
        {**{k: hits[0][k] for k in ("cik", "company", "ticker", "form", "file_type", "date", "url", "adsh")},
         "terms": ["post-quantum"], "quotes": ["We signed a $12 million contract for post-quantum secure elements with a federal customer."]},
        {**{k: hits[1][k] for k in ("cik", "company", "ticker", "form", "file_type", "date", "url", "adsh")},
         "terms": ["post-quantum"], "quotes": ["Advances in post-quantum computing could adversely affect our business."]}]}))
    dossier, extra = deepdive.rank(cfg, req, TODAY)
    by = {c["ticker"]: c for c in dossier["companies"]}
    assert by["EZRA"]["class"] == "hidden" and "puts numbers on it" in by["EZRA"]["score_reason"]
    assert by["IBM"]["class"] == "obvious"
    assert set(by["EZRA"]) == {"ticker", "company", "class", "score_reason", "quotes", "checks"}
    assert set(by["EZRA"]["checks"]) == {"insider", "stake_13d", "contracts", "red_flags", "ai_basket_corr", "crowding"}
    assert set(dossier) == {"theme", "thesis", "status", "sources", "search_terms", "companies", "gaps", "kill_criteria"}
    assert any("LAES" in g for g in dossier["gaps"])                         # candidate without a quote is dropped
    jp, pp = deepdive.write(cfg, req, TODAY)
    assert jp.exists() and pp.exists()


def test_qa_start_needs_real_opening():
    turns = [{"speaker": "Operator", "role_class": "operator",
              "text": "Welcome. After the presentation there will be a question-and-answer session."},
             {"speaker": "Jane CEO", "role_class": "executive", "text": "Thanks. Revenue grew. Our Q&A section follows."},
             {"speaker": "Jane CEO", "role_class": "executive", "text": "More prepared remarks."},
             {"speaker": "Hamza IR", "role_class": "executive",
              "text": "For our first question, we'll go to Saket Kalia from Barclays."},
             {"speaker": "Saket Kalia", "role_class": "unknown", "text": "How is demand?"}]
    out = T.assign_sections(turns)
    assert [t["section"] for t in out] == ["prepared", "prepared", "prepared", "prepared", "qa"]
    assert out[4]["role_class"] == "analyst" and out[4]["firm"] == "Barclays"


def test_quote_cleaning_and_exclusion():
    text = ("EX-99.1 3 ex99-1.htm Exhibit 99.1 Acme Signs Deal. Acme ships post-quantum secure elements to a "
            "federal customer. We value options with a lattice-based binomial model.")
    qs = sec.sentences_with(text, ["post-quantum", "lattice-based"], exclude="binomial")
    assert qs == ["Acme ships post-quantum secure elements to a federal customer."]


def test_ir_detects_pdf_by_content(cfg, monkeypatch):
    from tengine import http
    monkeypatch.setattr(http, "get", lambda c, u, **k: b"<html><p>Prepared remarks text.</p></html>")
    assert ir.fetch_text(cfg, "https://x/static-files/abc") == "Prepared remarks text."
    monkeypatch.setattr(http, "get", lambda c, u, **k: b"%PDF-1.6 ...")
    monkeypatch.setattr(ir, "pdf_text", lambda data: "from pdf")
    assert ir.fetch_text(cfg, "https://x/static-files/abc") == "from pdf"


def test_pdf_cell_survives_control_characters(tmp_path):
    pytest.importorskip("reportlab")
    from tengine.pdf_style import render
    rep = {"title": "t", "sections": [{"heading": "h", "blocks": [
        {"type": "table", "columns": ["a"], "rows": [["bad\x00Stext \x07 'quote' +5%"]]}]}]}
    assert render(rep, tmp_path / "x.pdf").exists()


def test_runner_allows_only_engine_commands():
    import runner
    argv = runner._argv("fetch --tickers NVDA,MU")
    assert argv[1:] == ["run.py", "fetch", "--tickers", "NVDA,MU"]
    for bad in ["del /q *", "fetch & del x", "python evil.py", ""]:
        with pytest.raises(ValueError):
            runner._argv(bad)


def test_runner_http_origin_check(tmp_path):
    import threading, urllib.request, urllib.error, runner
    from http.server import ThreadingHTTPServer
    srv = ThreadingHTTPServer(("127.0.0.1", 0), runner.Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        st = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status").read())
        assert "runs" in st
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/run", data=b'{"cmd":"doctor"}', method="POST",
                                     headers={"Origin": "https://evil.example", "Content-Type": "application/json"})
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req)
        assert e.value.code == 403
    finally:
        srv.shutdown()


def test_quartr_dump_events_and_merge():
    from tengine.sources import quartr_app as Q
    nodes = Q.parse_dump((FX / "quartr_dump.xml").read_text())
    assert Q.find(nodes, ["search"]).rid == "app:id/search_bar"
    lines = Q.screen_text(nodes)
    evs = Q.parse_events(lines)
    assert [(e["title"], e["date"], e["event_type"]) for e in evs] == [
        ("Q3 2026 Earnings Call", "2026-11-09", "earnings"), ("Morgan Stanley TMT Conference", "2026-03-04", "conference")]
    sel = Q.DEFAULTS["selectors"]
    assert Q.is_blocked(["Welcome back", "Log in", "Continue with Google"], sel) == "login"
    assert Q.is_blocked(lines, sel) is None
    p1 = ["Abel Avellan -- CEO", "We are on track.", "Revenue was $42 million in the quarter, ahead of plan."]
    p2 = ["We are on track.", "Revenue was $42 million in the quarter, ahead of plan.", "Andrew Johnson -- CFO", "Capex was $310m."]
    p3 = ["Andrew Johnson -- CFO", "Capex was $310m.", "Operator: Our first question comes from Jane Doe with Big Bank."]
    merged = Q.merge_pages([p1, p2, p3])
    assert merged == p1 + ["Andrew Johnson -- CFO", "Capex was $310m.",
                           "Operator: Our first question comes from Jane Doe with Big Bank."]
    tr = Q.to_transcript("ASTS", "AST SpaceMobile", {"title": "Q3 2026 Earnings Call", "date": "2026-11-09",
                                                      "event_type": "earnings"}, merged)
    assert tr["source_kind"] == "quartr_app" and tr["turns"][0]["speaker"] == "Abel Avellan"
    assert tr["source_kind"] in T.SOURCE_KINDS


def test_audio_helpers(tmp_path, cfg):
    from tengine import audio
    with pytest.raises(audio.NoKey):
        audio.groq_key(cfg)
    (cfg.root / "api_key.env").write_text("GROQ_API_KEY=gsk_test\n")
    assert audio.groq_key(cfg) == "gsk_test"
    segs = [{"start": 0, "end": 4, "text": " Thanks for joining."}, {"start": 4.2, "end": 8, "text": " Demand is strong."},
            {"start": 12, "end": 15, "text": " Next topic."}]
    assert audio.paragraphs(segs) == ["Thanks for joining. Demand is strong.", "Next topic."]
    f = tmp_path / "a.mp3"; f.write_bytes(b"ID3")
    body, ctype = audio.multipart({"model": "m"}, "file", f)
    assert ctype.startswith("multipart/form-data; boundary=") and b'name="model"' in body and b"ID3" in body


def test_v4_preview_scorecard_calls(cfg):
    pytest.importorskip("reportlab")
    from tengine import earnings
    assert earnings.guidance_move("We now expect revenue of $3.0 to $3.2 billion compared with our previous range") == "lowered"
    assert earnings.guidance_move("we're raising our FY '27 net new ARR guidance by 790 basis points") == "raised"
    assert earnings.guidance_move("We remain on target for our full year revenue guidance") == "reaffirmed"
    tr = _asts(cfg)
    sigs, extra = process(cfg, tr)
    T.save(cfg, tr, sigs, extra)
    out = earnings.previews(cfg, ["ASTS"])
    assert out and out[0].exists()
    rep = load_json(out[0].with_suffix(".json"))
    assert rep["sections"][1]["blocks"][0]["rows"][0][0] == "Jin"          # open X call shown
    sc = earnings.scorecards(cfg, ["ASTS"])
    assert sc and sc[0].exists()
    path, n = earnings.calls_file(cfg, days=10000)
    calls = load_json(path)["calls"]
    assert all(c["handle"] == "transcript" and c["direction"] in ("long", "short") for c in calls)


def test_guidance_move_precision():
    from tengine import earnings as E
    assert E.guidance_move("We expect revenue to grow approximately 75% year-over-year, up from 70%") == "raised"
    assert E.guidance_move("We continue to expect 5 gigawatts of contracted power by year-end, up from more than 4 gigawatts today.") == "stated"
    assert E.guidance_move("we expect the transaction to lower our operating margin by up to 100 basis points") == "stated"
    assert E.guidance_move("We are lowering our full-year revenue outlook to $2 billion") == "lowered"


def test_quartr_compose_screens():
    from datetime import date
    from tengine.sources import quartr_app as Q

    def node(b, text="", desc="", click=False):
        return (f'<node text="{text}" content-desc="{desc}" resource-id="" class="android.view.View" '
                f'clickable="{str(click).lower()}" scrollable="false" bounds="[{b[0]},{b[1]}][{b[2]},{b[3]}]"/>')
    ev = "".join([node((63, 1680, 150, 1720), "2026"),
                  node((37, 1749, 1043, 1907), click=True), node((786, 1766, 912, 1892), desc="Menu", click=True),
                  node((194, 1778, 600, 1820), "Blacklift Unveiling Event"), node((252, 1831, 330, 1866), "12 Nov"),
                  node((199, 1836, 231, 1868), desc="Transcript"),
                  node((37, 1910, 1043, 2010), click=True), node((194, 1939, 400, 1980), "Q3 2025"),
                  node((352, 1992, 500, 2020), "11 Nov, 2025")])
    rows = Q.parse_event_rows(Q.parse_dump(f"<hierarchy>{ev}</hierarchy>"), date(2026, 11, 30))
    assert [(r["title"], r["date"], r["event_type"], r["transcript"]) for r in rows] == [
        ("Blacklift Unveiling Event", "2026-11-12", "conference", True), ("Q3 2025", "2025-11-11", "earnings", False)]
    assert rows[0]["menu"] == (849, 1829)
    page1 = "".join([node((63, 433, 1017, 1418), click=True), node((210, 482, 416, 523), "Abel Avellan"),
                     node((210, 523, 464, 558), "Chairman and CEO"), node((105, 585, 975, 1376), "We are on track."),
                     node((63, 1439, 1017, 1974), click=True), node((210, 1488, 416, 1529), "Analyst"),
                     node((105, 1591, 975, 1932), "What about capex?")])
    page2 = "".join([node((105, 28, 975, 154), "What about capex?"),
                     node((63, 433, 1017, 1418), click=True), node((210, 482, 416, 523), "Andrew Johnson"),
                     node((210, 523, 464, 558), "CFO"), node((105, 585, 975, 1376), "Capex was $310m.")])
    acc = []
    assert Q.merge_cards(acc, Q.parse_cards(Q.parse_dump(f"<h>{page1}</h>"))) == 2
    assert Q.merge_cards(acc, Q.parse_cards(Q.parse_dump(f"<h>{page2}</h>"))) == 1
    lines = Q.cards_to_lines(acc)
    assert lines[0] == "@@ Abel Avellan | Chairman and CEO" and lines[2] == "@@ Analyst | Analyst"
    tr = Q.to_transcript("ASTS", "AST SpaceMobile", {"title": "Q3 2026", "date": "2026-11-10",
                                                      "event_type": "earnings"}, lines)
    assert [t["speaker"] for t in tr["turns"]] == ["Abel Avellan", "Analyst", "Andrew Johnson"]
    assert Q.is_blocked(["Okay, the ASIC upgrade is on track and we will sign in the new partner next quarter."],
                        Q.DEFAULTS["selectors"]) is None
