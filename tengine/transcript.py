"""Transcript model, speaker-turn parsing for plain text, storage under data/transcripts/<TICKER>/.

A parsed transcript (internal) is a dict:
  {ticker, company, event_type, date, title, source_url, source_kind,
   speakers:[{name, role, firm}], turns:[{speaker, role, firm, section (prepared|qa), text}]}
The stored JSON follows the output contract in the design doc (turns live in the text file at text_path).
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

from .config import Settings, load_json, save_json

EVENT_TYPES = ("earnings", "conference", "fireside", "investor_day", "interview", "podcast", "testimony")
SOURCE_KINDS = ("ir", "sec_8k", "sec_filing", "web_transcript", "quartr_app", "audio_transcribed", "user_provided")

EXEC_ROLE = re.compile(r"chief|ceo|cfo|coo|cto|president|chair|founder|officer|vice president|\bvp\b|head of|"
                       r"treasurer|controller|director|general manager|investor relations|executive", re.I)
# Q&A starts when someone actually opens it ("we will now begin the question-and-answer session", "your first
# question comes from", "for our first question, we'll go to"); a welcome line that only announces a later Q&A
# ("after the presentation there will be a question-and-answer session") does not count.
QA_START = re.compile(r"(first question|next question|question comes from|questions? (is|are) from|"
                      r"\b(now|ready to)\b.{0,30}\b(begin|open|start|take|conduct|move|transition|go)\w*\b.{0,30}"
                      r"(q\s*&\s*a\b|question)|open (the call|the line|it) (up )?(for|to) (your )?questions)", re.I)
QA_START_EXEC = QA_START
ASKER = re.compile(r"(?:(?:question|line)\s+(?:comes|is coming)?\s*from(?: the line of)?|go to|followed by|"
                   r"we'll take|next up is)\s+(?P<name>[A-Z][\w.'\- ]+?)"
                   r"\s+(?:with|from|of|at)\s+(?P<firm>[A-Z][\w&.,'\- ]+?)(?:[.,;]|\s+(?:please|your line)|$)",
                   re.I)


def slugify(s: str, n: int = 60) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")
    return s[:n].strip("-") or "event"


def classify_role(role: str) -> str:
    if not role:
        return "unknown"
    if re.search(r"analyst", role, re.I):
        return "analyst"
    if re.search(r"operator", role, re.I):
        return "operator"
    return "executive" if EXEC_ROLE.search(role) else "other"


def assign_sections(turns: list[dict]) -> list[dict]:
    """Mark prepared vs qa. Q&A starts at the first operator/IR turn that opens questions, or at the first
    analyst turn. Also fills analyst name/firm from 'question comes from X with Y'."""
    in_qa = False
    askers: dict[str, str] = {}
    for t in turns:
        txt = t.get("text", "")
        for m in ASKER.finditer(txt):
            askers[m.group("name").strip()] = m.group("firm").strip()
        opens = (QA_START.search(txt) if t.get("role_class") == "operator" or t.get("speaker") == "Operator"
                 else QA_START_EXEC.search(txt) if t.get("role_class") in ("executive", "unknown", "other") else None)
        if not in_qa and (t.get("role_class") == "analyst" or opens):
            in_qa = True
            t["section"] = "prepared" if t.get("role_class") != "analyst" else "qa"
            continue
        t["section"] = "qa" if in_qa else "prepared"
    for t in turns:
        sp = t.get("speaker", "")
        if sp in askers or _fuzzy_in(sp, askers):
            t["role"] = t.get("role") or "Analyst"
            t["role_class"] = "analyst"
            t["firm"] = t.get("firm") or askers.get(sp) or askers.get(_fuzzy_in(sp, askers) or "", "")
    return turns


def _fuzzy_in(name: str, d: dict) -> str | None:
    last = (name or "").split()[-1:] or [""]
    for k in d:
        if last[0] and k.split()[-1:] == last:
            return k
    return None


SPEAKER_LINE = re.compile(
    r"^(?P<name>[A-Z][A-Za-z.'\-]+(?:\s+[A-Z][A-Za-z.'\-]+){0,3})"
    r"(?:\s*(?:--|—|–|,|\()\s*(?P<role>[^:\n)]{2,80}?)\)?)?\s*:\s*(?P<rest>.*)$")
SPEAKER_ALONE = re.compile(r"^(?P<name>[A-Z][A-Za-z.'\-]+(?:\s+[A-Z][A-Za-z.'\-]+){0,3})\s*(?:--|—|–)\s*"
                           r"(?P<role>[^\n]{2,80})$")
NOT_NAMES = {"Note", "Source", "Forward", "Safe Harbor", "Q", "A", "Date", "Time", "Revenue", "Total", "Image Source"}


def parse_plain(text: str, known_roles: dict[str, str] | None = None) -> list[dict]:
    """Generic speaker-turn parser for pasted text / PDFs: 'Name: text', 'Name -- Role: text',
    or a line 'Name -- Role' followed by paragraphs. Text without speakers becomes one 'Unknown' turn."""
    known_roles = dict(known_roles or {})
    turns: list[dict] = []
    cur = None
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        m = SPEAKER_LINE.match(line)
        m2 = None if m else SPEAKER_ALONE.match(line)
        if (m and m.group("name") not in NOT_NAMES and len(m.group("name")) < 40
                and (m.group("rest") or m.group("role")) and not re.match(r"^\d", m.group("rest") or "x")):
            name, role, rest = m.group("name").strip(), (m.group("role") or "").strip(), m.group("rest").strip()
            if role and re.search(r"\d", role) and len(role) > 40:
                m = None
            else:
                role = role or known_roles.get(name, "")
                known_roles.setdefault(name, role)
                cur = {"speaker": name, "role": role, "firm": "", "text": rest}
                turns.append(cur)
                continue
        if m2 and m2.group("name") not in NOT_NAMES:
            name, role = m2.group("name").strip(), m2.group("role").strip()
            known_roles.setdefault(name, role)
            cur = {"speaker": name, "role": role, "firm": "", "text": ""}
            turns.append(cur)
            continue
        if cur is None:
            cur = {"speaker": "Unknown", "role": "", "firm": "", "text": ""}
            turns.append(cur)
        cur["text"] = (cur["text"] + "\n" + line).strip()
    for t in turns:
        if not t["role"]:
            t["role"] = known_roles.get(t["speaker"], "")
        t["role_class"] = "operator" if t["speaker"].lower() == "operator" else classify_role(t["role"])
    return assign_sections([t for t in turns if t["text"]])


def speakers_of(turns: list[dict]) -> list[dict]:
    seen, out = set(), []
    for t in turns:
        if t["speaker"] in seen or t["speaker"] in ("Operator", "Unknown"):
            continue
        seen.add(t["speaker"])
        out.append({"name": t["speaker"], "role": t.get("role", ""), "firm": t.get("firm", "")})
    return out


def to_text(tr: dict) -> str:
    head = [f"# {tr.get('title', '')}", f"# {tr.get('ticker')} | {tr.get('date')} | {tr.get('event_type')} | "
            f"{tr.get('source_kind')} | {tr.get('source_url', '')}", ""]
    body, sec = [], None
    for t in tr["turns"]:
        if t.get("section") != sec:
            sec = t.get("section")
            body.append(f"\n=== {'Q&A' if sec == 'qa' else 'Prepared remarks'} ===\n")
        who = t["speaker"] + (f" ({t['role']}{', ' + t['firm'] if t.get('firm') else ''})" if t.get("role") else "")
        body.append(f"{who}: {t['text']}\n")
    return "\n".join(head + body)


# ---------------------------------------------------------------- storage

def stem(tr: dict) -> str:
    return f"{tr['date']}_{slugify(tr.get('title') or tr['event_type'])}"


def paths(cfg: Settings, tr: dict) -> tuple[Path, Path]:
    d = cfg.transcripts / tr["ticker"].upper()
    s = stem(tr)
    return d / f"{s}.json", d / f"{s}.txt"


def contract_record(tr: dict, text_path: str, signals: list | None = None, extra: dict | None = None) -> dict:
    rec = {
        "ticker": tr["ticker"].upper(),
        "company": tr.get("company", ""),
        "event_type": tr.get("event_type", "earnings"),
        "date": tr["date"],
        "title": tr.get("title", ""),
        "source_url": tr.get("source_url", ""),
        "source_kind": tr.get("source_kind", "web_transcript"),
        "speakers": tr.get("speakers") or speakers_of(tr.get("turns", [])),
        "text_path": text_path,
        "signals": signals or [],
        "metrics_added": [],
        "metrics_dropped": [],
        "drift": [],
        "analyst_topics": {},
        "processed_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
    }
    if extra:
        rec.update({k: v for k, v in extra.items() if k in rec})
    return rec


def save(cfg: Settings, tr: dict, signals: list | None = None, extra: dict | None = None) -> Path:
    jp, tp = paths(cfg, tr)
    tp.parent.mkdir(parents=True, exist_ok=True)
    tp.write_text(to_text(tr), encoding="utf-8")
    rel = str(tp.relative_to(cfg.root)).replace("/", "\\")
    rec = contract_record(tr, rel, signals, extra)
    # parsed turns kept OUTSIDE data/transcripts (other systems read every *.json there as a contract record)
    save_json(turns_path(cfg, tr), {"turns": tr["turns"]})
    return save_json(jp, rec)


def turns_path(cfg: Settings, tr: dict) -> Path:
    return cfg.data / "turns" / tr["ticker"].upper() / f"{stem(tr)}.json"


def load_turns(cfg: Settings, rec: dict) -> list[dict]:
    return (load_json(turns_path(cfg, rec), {}) or {}).get("turns", [])


def index(cfg: Settings) -> list[dict]:
    """All stored transcript records (contract JSON), newest first."""
    out = []
    for p in cfg.transcripts.glob("*/*.json"):
        rec = load_json(p)
        if rec and "ticker" in rec:
            rec["_path"] = str(p)
            out.append(rec)
    return sorted(out, key=lambda r: (r["date"], r["ticker"]), reverse=True)
