"""Processing step shared by fetch, inbox and re-processing: extraction + linking + drift vs the previous event."""

from __future__ import annotations

from . import transcript as T
from .config import Settings, load_json, save_json
from .extract import extract, sentences, short_quote, supply_label, SUPPLY, GUIDE
from .links import Context

_CTX: dict[str, Context] = {}


def ctx(cfg: Settings) -> Context:
    key = str(cfg.root)
    if key not in _CTX:
        _CTX[key] = Context(cfg)
    return _CTX[key]


def family(tr: dict) -> str:
    """Events compare only within the same kind of source (a call vs a call, a press release vs a press release)."""
    kind = tr.get("source_kind", "")
    if kind in ("web_transcript", "quartr_app", "user_provided", "audio_transcribed"):
        return "call"
    return f"{kind}:{tr.get('exhibit_kind', '')}"


def previous(cfg: Settings, tr: dict) -> dict | None:
    """Most recent stored record of the same ticker, event type and source family, before this date."""
    best = None
    for rec in T.index(cfg):
        if rec["ticker"] != tr["ticker"].upper() or rec["date"] >= tr["date"]:
            continue
        side = load_json(sidecar_path(cfg, rec), {}) or {}
        if side.get("family") != family(tr) or rec.get("event_type") != tr.get("event_type"):
            continue
        if best is None or rec["date"] > best[0]["date"]:
            best = (rec, side)
    return best


def sidecar_path(cfg: Settings, rec: dict):
    return cfg.data / "meta" / rec["ticker"].upper() / f"{T.stem(rec)}.json"


def _key_lines(tr: dict) -> dict[str, str]:
    """tag -> first executive sentence for supply/guidance wording (for drift)."""
    out: dict[str, str] = {}
    for t in tr.get("turns", []):
        if t.get("role_class") in ("analyst", "operator"):
            continue
        for s in sentences(t.get("text", "")):
            m = SUPPLY.search(s)
            if m:
                out.setdefault(f"supply:{supply_label(m.group(0))}", short_quote(s, SUPPLY))
    return out


def prepared_words(tr: dict) -> int:
    return sum(len(t.get("text", "").split()) for t in tr.get("turns", [])
               if t.get("section") == "prepared" and t.get("role_class") not in ("operator", "analyst"))


def process(cfg: Settings, tr: dict) -> tuple[list[dict], dict]:
    sigs, extra = extract(tr, ctx(cfg))
    key_lines = _key_lines(tr)
    out_extra = {"analyst_topics": extra["analyst_topics"], "metrics_added": [], "metrics_dropped": [], "drift": []}
    prev = previous(cfg, tr)
    if prev:
        rec, side = prev
        before, now = set(side.get("metrics_seen", [])), set(extra["metrics_seen"])
        # compare like with like: a Q&A-only follow-up call vs a full call would 'drop' every prepared metric
        w_prev, w_now = side.get("prepared_words", 0), prepared_words(tr)
        comparable = not w_prev or not w_now or min(w_prev, w_now) / max(w_prev, w_now) >= 0.4
        if comparable:
            out_extra["metrics_added"] = sorted(now - before)
            out_extra["metrics_dropped"] = sorted(before - now)
        old = side.get("key_lines", {})
        for k, q_prev in old.items():
            kind = k.split(":", 1)[0]
            if k in key_lines:
                continue
            k_now = next((kk for kk in key_lines if kk.startswith(kind + ":")), None)
            out_extra["drift"].append({"from": k.split(":", 1)[1],
                                       "to": k_now.split(":", 1)[1] if k_now else "(not repeated)",
                                       "quote_prev": q_prev, "quote_now": key_lines[k_now] if k_now else ""})
        for d in out_extra["drift"][:5]:
            sigs.append({"type": "drift", "tag": f"{d['from']} -> {d['to']}", "quote": d["quote_now"],
                         "speaker": "", "position": "", "direction": "new", "confidence": "Medium",
                         "reason": f"wording changed vs {rec['date']}: was '{d['quote_prev']}'",
                         "links": {"x_calls": [], "theses": [], "themes": []}})
        for m in out_extra["metrics_dropped"][:5]:
            sigs.append({"type": "metric_change", "tag": f"dropped: {m}", "quote": "", "speaker": "",
                         "position": "", "direction": "new", "confidence": "Low",
                         "reason": f"'{m}' mentioned on {rec['date']} but not in this event (check if it was hidden)",
                         "links": {"x_calls": [], "theses": [], "themes": []}})
    save_json(sidecar_path(cfg, tr), {"family": family(tr), "metrics_seen": extra["metrics_seen"],
                                      "key_lines": key_lines, "prepared_words": prepared_words(tr)})
    return sigs, out_extra


def reprocess_all(cfg: Settings, log=print) -> int:
    """Re-run extraction on every stored transcript (oldest first, so drift compares in order)."""
    n = 0
    for rec in sorted(T.index(cfg), key=lambda r: r["date"]):
        turns = T.load_turns(cfg, rec)
        if not turns:
            continue
        tr = dict(rec)
        tr["turns"] = turns
        side = load_json(sidecar_path(cfg, rec), {}) or {}
        if side.get("family", "").startswith("sec_8k:"):
            tr["exhibit_kind"] = side["family"].split(":", 1)[1]
        sigs, extra = process(cfg, tr)
        T.save(cfg, tr, sigs, extra)
        n += 1
        log(f"  {rec['ticker']:6} {rec['date']} {len(sigs)} signals")
    return n
