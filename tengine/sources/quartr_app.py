"""Quartr mobile app on the user's Android emulator (v1b). Approved by Quartr Support for the user's account
(30 Nov 2026, personal non-commercial research; see the design doc). UI-level automation only: the
extractor reads what the app shows (uiautomator2 dump of on-screen text) and scrolls. It never calls the app's
private API, intercepts traffic or modifies the app, and never signs in: the user does all sign-ins.

Pace and per-run cap come from config/quartr.json. Every screen it reads is dumped to data/raw/quartr/_dumps/
so selectors can be checked; it stops on a login prompt or error screen. Raw transcripts are cached in
data/raw/quartr/<TICKER>/<date>_<slug>.txt and never fetched twice.

Pure parts (dump parsing, page merging, event-list parsing) are tested offline on fixtures.
"""

from __future__ import annotations

import random
import re
import shutil
import subprocess
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from ..config import Settings, load_json, save_json

DEFAULTS = {
    "package": "",                 # filled by doctor when it finds the installed Quartr package
    "device_serial": "",           # empty = the only connected emulator
    "pause_s": [2.0, 5.0],         # random pause between screens
    "scroll_pause_s": [0.8, 1.6],
    "per_run_cap": 100,            # transcripts per run
    "max_scrolls": 400,            # per transcript
    "event_types": ["earnings", "conference", "fireside", "investor_day"],
    "use_phone": True,             # read from the user's own phone over USB (adb); never start the emulator then
    "avd": "Pixel_7",              # emulator phone started/stopped by the extractor when none is running
    "auto_start": True,            # start the emulator if no device is connected
    "auto_stop": True,             # shut it down after the run (only if the extractor started it)
    "headless": True,              # start without a window (no screen needed for reading the app)
    "emulator_args": ["-no-boot-anim", "-no-audio"],
    "boot_timeout_s": 300,
    "selectors": {                 # matched case-insensitively against text / content-desc / resource-id
        "search": ["companies & transcripts", "search"],
        "explore_tab": ["explore"],
        "transcript_tab": ["transcript"],
        "login_words": ["log in", "sign in", "create account", "continue with google", "enter your email"],
        "error_words": ["something went wrong", "no internet", "try again later", "error"],
        "paywall_words": ["upgrade", "subscribe to", "unlock with pro", "start free trial"],
    },
}
EVENT_RX = re.compile(r"\b(Q[1-4]\s*(?:FY)?\s*'?\d{2,4}|FY\s*\d{2,4}|earnings call|conference|fireside|investor day|"
                      r"capital markets day|analyst day|keynote|summit)\b", re.I)
DATE_RX = re.compile(r"\b(\d{1,2}\s+[A-Z][a-z]{2,8}\.?\s+\d{4}|[A-Z][a-z]{2,8}\.?\s+\d{1,2},\s+\d{4}|\d{4}-\d{2}-\d{2})\b")


def settings(cfg: Settings) -> dict:
    conf = dict(DEFAULTS)
    user = load_json(cfg.root / "config" / "quartr.json", {}) or {}
    conf.update({k: v for k, v in user.items() if k != "selectors"})
    conf["selectors"] = {**DEFAULTS["selectors"], **(user.get("selectors") or {})}
    return conf


# ---------------------------------------------------------------- pure helpers (tested offline)

@dataclass
class Node:
    text: str
    desc: str
    rid: str
    cls: str
    bounds: tuple[int, int, int, int]
    clickable: bool
    scrollable: bool

    @property
    def label(self) -> str:
        return (self.text or self.desc or "").strip()

    @property
    def center(self) -> tuple[int, int]:
        x0, y0, x1, y1 = self.bounds
        return (x0 + x1) // 2, (y0 + y1) // 2


def parse_dump(xml: str) -> list[Node]:
    """uiautomator hierarchy XML -> visible nodes in screen order (top to bottom, left to right)."""
    out = []
    root = ET.fromstring(xml)
    for el in root.iter("node"):
        b = re.findall(r"\d+", el.get("bounds", "[0,0][0,0]"))
        bounds = tuple(int(x) for x in b[:4]) if len(b) >= 4 else (0, 0, 0, 0)
        out.append(Node(el.get("text", ""), el.get("content-desc", ""), el.get("resource-id", ""),
                        el.get("class", ""), bounds, el.get("clickable") == "true", el.get("scrollable") == "true"))
    return sorted(out, key=lambda n: (n.bounds[1], n.bounds[0]))


def find(nodes: list[Node], words: list[str], clickable_only: bool = False) -> Node | None:
    for n in nodes:
        hay = f"{n.text} {n.desc} {n.rid}".lower()
        if any(w.lower() in hay for w in words) and (n.clickable or not clickable_only):
            return n
    return None


def screen_text(nodes: list[Node]) -> list[str]:
    """Text lines on screen in reading order (empty labels and duplicates in a row dropped)."""
    lines, last = [], None
    for n in nodes:
        t = n.label
        if t and t != last:
            lines.append(t)
            last = t
    return lines


def merge_pages(pages: list[list[str]], min_overlap: int = 2) -> list[str]:
    """Join successive scroll pages, dropping the lines each page repeats from the end of the previous one.
    Finds the longest suffix of the merged text that equals a prefix of the new page."""
    merged: list[str] = []
    for page in pages:
        if not merged:
            merged = list(page)
            continue
        best = 0
        for k in range(min(len(merged), len(page)), 0, -1):
            if merged[-k:] == page[:k]:
                best = k
                break
        if best == 0:
            # partial first line (scrolled mid-paragraph): match on the longest common line run anywhere near the end
            tail = merged[-40:]
            for i, line in enumerate(page):
                if line in tail and len(line) > 30:
                    best = i + 1
                    break
        merged += page[best:]
    return merged


def is_blocked(lines: list[str], sel: dict) -> str | None:
    low = " | ".join(l for l in lines[:60] if len(l) <= 40).lower()      # buttons/titles, not transcript text
    for kind in ("login_words", "paywall_words", "error_words"):
        if any(w in low for w in sel.get(kind, [])) and (kind != "error_words" or len(lines) < 25):
            return kind.split("_")[0]
    return None


def parse_events(lines: list[str]) -> list[dict]:
    """Event list on a company page -> [{title, date, event_type}] (title lines followed by a date)."""
    out = []
    for i, line in enumerate(lines):
        if not EVENT_RX.search(line):
            continue
        near = " ".join(lines[i:i + 3])
        d = DATE_RX.search(near)
        out.append({"title": line, "date": _iso(d.group(1)) if d else "", "event_type": event_type(line)})
    return out


def event_type(title: str) -> str:
    t = title.lower()
    if "fireside" in t:
        return "fireside"
    if any(w in t for w in ("investor day", "capital markets", "analyst day")):
        return "investor_day"
    if any(w in t for w in ("conference", "summit", "keynote")):
        return "conference"
    return "earnings"


def _iso(s: str) -> str:
    for fmt in ("%d %B %Y", "%d %b %Y", "%B %d, %Y", "%b %d, %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s.replace(".", ""), fmt).date().isoformat()
        except ValueError:
            continue
    return ""


GEO = {"k": 1.0, "W": 1080, "H": 2400}     # screen geometry; offsets were measured on a 1080x2400, 2.625x screen


def g(v: float) -> float:
    """Pixels measured on the reference screen -> pixels on this device (scaled by display density)."""
    return v * GEO["k"]


def set_geometry(width: int, height: int, width_dp: float | None = None):
    GEO["W"], GEO["H"] = int(width), int(height)
    GEO["k"] = (width / width_dp / 2.625) if width_dp else width / 1080


MON = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)"
ROW_DATE = re.compile(rf"^(\d{{1,2}}) ({MON})[a-z]*\.?(?:,? (\d{{4}}))?$")
NOT_TITLE = {"transcript", "slides", "report", "play", "menu", "audio"}


def event_kind(title: str) -> str:
    t = title.lower()
    if re.search(r"\b(q[1-4]|h[12]|fy|half[- ]year|full[- ]year|quarter|earnings|results)\b", t):
        return "earnings"
    if "fireside" in t:
        return "fireside"
    if any(w in t for w in ("investor day", "capital markets", "analyst day", "investor update")):
        return "investor_day"
    return "conference"          # conferences, briefings, product events


def parse_event_rows(nodes: list[Node], today: date | None = None) -> list[dict]:
    """Company page, Events tab -> [{title, date, event_type, transcript, menu:(x,y), row:(x,y)}] top to bottom.
    A row is a wide clickable box; its labels give title, day-month (year from the section header) and the
    'Transcript' marker; the row's 'Menu' button opens Add to queue / Transcript / Slides / Report."""
    today = today or date.today()
    rows = [n for n in nodes if n.clickable and n.bounds[2] - n.bounds[0] > GEO["W"] - g(180)
            and g(90) <= n.bounds[3] - n.bounds[1] <= g(200) and g(420) <= n.bounds[1] < GEO["H"] - g(380)]          # rows under the sticky company header are skipped
    years = [(n.bounds[1], int(n.label)) for n in nodes if re.fullmatch(r"20\d\d", n.label or "") and n.bounds[0] < g(120)]
    out = []
    for r in rows:
        x0, y0, x1, y1 = r.bounds
        inside = [n for n in nodes if n is not r and x0 <= n.bounds[0] and n.bounds[2] <= x1 + 2
                  and y0 <= n.bounds[1] < y1]
        labels = [n.label for n in inside if n.label]
        menu = next((n for n in inside if n.label == "Menu"), None)
        labels_left = [n.label for n in inside if n.label and n.bounds[0] < g(420)]
        title = next((l for l in labels_left if l.lower() not in NOT_TITLE and not ROW_DATE.match(l)
                      and not re.fullmatch(r"\d{1,2}:\d{2}\s*[AP]M", l)), "")
        dl = next((ROW_DATE.match(l) for l in labels if ROW_DATE.match(l)), None)
        if not title or not dl:
            continue
        year = int(dl.group(3)) if dl.group(3) else next((y for top, y in reversed(years) if top < y0), today.year)
        try:
            d = datetime.strptime(f"{dl.group(1)} {dl.group(2)} {year}", "%d %b %Y").date()
        except ValueError:
            continue
        out.append({"title": title, "date": d.isoformat(), "event_type": event_kind(title),
                    "transcript": "Transcript" in labels, "menu": menu.center if menu else None, "row": r.center,
                    "future": d > today})
    return out


def parse_cards(nodes: list[Node], bottom: int | None = None) -> list[dict]:
    """Transcript screen -> [{speaker, role, text}] for the paragraphs on screen. Each paragraph is one text node
    (full text even when clipped); the name and role lines sit just above it, indented further right."""
    bottom = bottom or GEO["H"] - g(380)
    cards = [n for n in nodes if n.clickable and g(40) <= n.bounds[0] <= g(90) and n.bounds[2] - n.bounds[0] > GEO["W"] - g(180)]
    paras = [n for n in nodes if n.text and g(80) <= n.bounds[0] <= g(140) and n.bounds[2] - n.bounds[0] > g(500)
             and n.bounds[1] < bottom]
    heads = [n for n in nodes if n.text and g(180) <= n.bounds[0] <= g(240) and n.bounds[2] - n.bounds[0] < g(700)]
    out = []
    for p in paras:
        box = min((c for c in cards if c.bounds[1] <= p.bounds[1] < c.bounds[3]),
                  key=lambda c: c.bounds[3] - c.bounds[1], default=None)
        lo, hi = (box.bounds[1], p.bounds[1]) if box else (p.bounds[1] - g(160), p.bounds[1])
        hs = [h.text.strip() for h in heads if lo <= h.bounds[1] < hi]
        if len(hs) >= 2:
            name, role = hs[0], hs[1]
        elif len(hs) == 1:
            name, role = (hs[0], "") if hs[0].lower() not in ("analyst", "operator") else ("", hs[0])
        else:
            name, role = "", ""
        if not name and role.lower() == "operator":
            name, role = "Operator", ""
        out.append({"speaker": name, "role": role, "text": p.text.strip()})
    return out


def merge_cards(acc: list[dict], page: list[dict]) -> int:
    """Append the new paragraphs of a scrolled page to acc (overlap by text); fill missing speakers. -> new count."""
    keys = [c["text"] for c in acc]
    pk = [c["text"] for c in page]
    k = 0
    for n in range(min(len(keys), len(pk)), 0, -1):
        if keys[-n:] == pk[:n]:
            k = n
            break
    if not k and keys:
        idx = [i for i, t in enumerate(pk) if t == keys[-1]]
        k = idx[-1] + 1 if idx else 0
    for i in range(min(k, len(page))):          # speaker seen now but clipped before
        a = acc[len(acc) - k + i]
        if not a["speaker"] and page[i]["speaker"]:
            a["speaker"], a["role"] = page[i]["speaker"], page[i]["role"] or a["role"]
    new = page[k:]
    acc.extend(dict(c) for c in new)
    return len(new)


def cards_to_lines(cards: list[dict]) -> list[str]:
    out, last = [], None
    for c in cards:
        who = c["speaker"] or (last or "Unknown")
        if c["speaker"] == "" and c["role"]:
            who = c["role"]                      # e.g. an analyst whose name line was clipped
        out.append(f"@@ {who} | {c['role']}")
        out.append(c["text"])
        last = who
    return out


def lines_to_turns(lines: list[str]) -> list[dict]:
    from ..transcript import assign_sections, classify_role
    turns, cur = [], None
    for ln in lines:
        if ln.startswith("@@ "):
            who, _, role = ln[3:].partition(" | ")
            cur = {"speaker": who.strip() or "Unknown", "role": role.strip(), "firm": "", "text": ""}
            turns.append(cur)
        elif cur is not None and ln.strip():
            cur["text"] = (cur["text"] + "\n" + ln.strip()).strip()
    for t in turns:
        t["role_class"] = "operator" if t["speaker"].lower() == "operator" else classify_role(t["role"])
    return assign_sections([t for t in turns if t["text"]])


def to_transcript(ticker: str, company: str, event: dict, lines: list[str]) -> dict:
    from ..transcript import parse_plain, speakers_of
    turns = lines_to_turns(lines) if any(l.startswith("@@ ") for l in lines) else parse_plain("\n".join(lines))
    return {"ticker": ticker.upper(), "company": company, "event_type": event.get("event_type", "earnings"),
            "date": event.get("date") or date.today().isoformat(), "title": event.get("title", f"{ticker} event"),
            "source_url": f"quartr-app://{ticker.upper()}/{event.get('date', '')}", "source_kind": "quartr_app",
            "source": "quartr", "speakers": speakers_of(turns), "turns": turns}


# ---------------------------------------------------------------- device side (laptop only)

class Stop(Exception):
    """Login prompt, paywall, error screen or missing tool: stop and tell the user (never work around it)."""


def type_text(d, text: str, clear: bool = True):
    """Type through `adb shell input` (uiautomator2's key injection fails on Android 17 / API 37)."""
    if clear:
        d.shell("input keyevent KEYCODE_MOVE_END")
        d.shell("input keyevent " + " ".join(["KEYCODE_DEL"] * 40))
    d.shell(["input", "text", text.replace(" ", "%s")])


def key(d, name: str):
    d.shell(f"input keyevent KEYCODE_{name.upper()}")


class App:
    def __init__(self, cfg: Settings, log=print):
        self.cfg, self.log = cfg, log
        self.conf = settings(cfg)
        self.dumps = cfg.data / "raw" / "quartr" / "_dumps"
        self.d = None
        self.step = 0

    # -- environment
    @staticmethod
    def adb_path() -> str | None:
        return adb_path()

    def connect(self):
        try:
            import uiautomator2 as u2   # optional dependency, laptop only
        except ImportError as e:
            raise Stop("uiautomator2 not installed: python -m pip install uiautomator2") from e
        self.d = u2.connect(self.conf["device_serial"] or CURRENT["serial"] or None)
        size = self.d.shell("wm size").output            # d.info fails on some phones (One UI 8)
        dens = self.d.shell("wm density").output
        wh = re.findall(r"(\d+)x(\d+)", size)
        dn = re.findall(r"(\d+)", dens)
        w, h = (int(wh[-1][0]), int(wh[-1][1])) if wh else (1080, 2400)
        dpi = int(dn[-1]) if dn else 420
        set_geometry(w, h, w / (dpi / 160))
        self.log(f"screen       {GEO['W']}x{GEO['H']}, scale {GEO['k']:.2f}")
        return self.d

    def pause(self, key: str = "pause_s"):
        a, b = self.conf[key]
        time.sleep(random.uniform(a, b))

    def read(self, tag: str) -> list[Node]:
        xml = self.d.dump_hierarchy()
        self.step += 1
        self.dumps.mkdir(parents=True, exist_ok=True)
        (self.dumps / f"{self.step:03d}_{tag}.xml").write_text(xml, encoding="utf-8")
        nodes = parse_dump(xml)
        why = is_blocked(screen_text(nodes), self.conf["selectors"])
        if why:
            raise Stop(f"stopped: {why} screen on '{tag}' (see {self.dumps}); sign in / fix it in the app, then rerun")
        return nodes

    def tap(self, node: Node, tag: str):
        x, y = node.center
        self.d.click(x, y)
        self.pause()

    def dump(self) -> list[Node]:
        return parse_dump(self.d.dump_hierarchy())

    def wait_for(self, test, tag: str, tries: int = 8, gap: float = 0.7) -> list[Node]:
        for _ in range(tries):
            nodes = self.dump()
            if test(nodes):
                return nodes
            time.sleep(gap)
        self.read(tag)                         # saves the screen for checking and stops on login/error screens
        raise Stop(f"{tag}: expected screen not reached (see {self.dumps})")

    def click(self, xy, pause: bool = True):
        self.d.click(*xy)
        if pause:
            self.pause()

    def open(self):
        if any(n.label == "Lock screen" or "aodservice" in n.rid for n in self.dump()):
            raise Stop("stopped: the phone is locked; unlock it (and keep it unlocked during the pull), then rerun")
        pkg = self.conf["package"]
        if not pkg:
            raise Stop("config/quartr.json has no package: run `python run.py quartr-doctor` first")
        self.d.app_start(pkg, stop=True)        # fresh start = known screen (Home)
        return self.wait_for(lambda ns: any(n.label == "Explore" and n.bounds[1] > GEO["H"] - g(300) for n in ns), "home", 15, 1.0)

    def open_company(self, ticker: str, company: str = "") -> list[Node]:
        nodes = self.open()
        tab = next(n for n in nodes if n.label == "Explore" and n.bounds[1] > GEO["H"] - g(300))
        self.click(tab.center, False)
        sel = self.conf["selectors"]["search"]
        nodes = self.wait_for(lambda ns: find(ns, sel) is not None, "explore")
        self.click(find(nodes, sel).center, False)
        time.sleep(0.8)
        type_text(self.d, ticker)
        nodes = self.wait_for(lambda ns: any(n.label == "Companies" and n.bounds[1] < g(500) for n in ns), "search")
        self.click(next(n for n in nodes if n.label == "Companies" and n.bounds[1] < g(500)).center, False)
        time.sleep(1.2)
        nodes = self.dump()
        rows = [n for n in nodes if n.clickable and n.bounds[2] - n.bounds[0] > GEO["W"] - g(180)
                and g(450) <= n.bounds[1] < g(1500)]
        hit = None
        for r in rows:
            inside = [n.label for n in nodes if n.label and r.bounds[1] <= n.bounds[1] < r.bounds[3]]
            if ticker.upper() in [l.upper() for l in inside] or (company and inside and
                                                               company.split()[0].lower() in inside[0].lower()):
                hit = r
                break
        if not hit:
            self.read(f"search_{ticker}")
            raise Stop(f"{ticker}: not in Quartr's company results")
        self.click((hit.bounds[0] + int(g(300)), (hit.bounds[1] + hit.bounds[3]) // 2), False)
        nodes = self.wait_for(lambda ns: any(n.label == "Events" and n.bounds[1] < g(900) for n in ns), f"company_{ticker}")
        self.click(next(n for n in nodes if n.label == "Events" and n.bounds[1] < g(900)).center, False)
        return self.wait_for(lambda ns: bool(parse_event_rows(ns)), f"events_{ticker}", 10, 0.8)

    def event_list(self, nodes: list[Node], want: int, since: str = "") -> list[dict]:
        """Past events with a transcript, newest first, scrolling the list a little if needed."""
        seen, out = set(), []
        for _ in range(4):
            for ev in parse_event_rows(nodes):
                k = (ev["title"], ev["date"])
                if k in seen or ev["future"] or not ev["transcript"]:
                    continue
                seen.add(k)
                if since and ev["date"] < since:
                    return out
                out.append(ev)
            if len(out) >= want:
                break
            self.d.swipe_ext("up", scale=0.6)
            time.sleep(0.8)
            nodes = self.dump()
        return out

    def find_row(self, ev: dict) -> dict | None:
        for i in range(8):
            for r in parse_event_rows(self.dump()):
                if (r["title"], r["date"]) == (ev["title"], ev["date"]) and r["menu"]:
                    return r
            self.d.swipe_ext("up" if i < 4 else "down", scale=0.6)
            time.sleep(0.8)
        return None

    def read_transcript(self, ev: dict) -> list[str]:
        row = self.find_row(ev)
        if not row:
            raise Stop(f"{ev['title']}: row not found again")
        self.click(row["menu"], False)
        nodes = self.wait_for(lambda ns: any(n.label == "Transcript" and n.bounds[0] > g(450) for n in ns), "menu", 6, 0.5)
        self.click(next(n for n in nodes if n.label == "Transcript" and n.bounds[0] > g(450)).center, False)
        self.wait_for(lambda ns: any(n.label == "Transcript settings" for n in ns), "transcript", 10, 0.8)
        sp = self.conf["scroll_pause_s"]
        # text renders after the first scroll; then go to the top (the app may open at the audio position)
        self.d.swipe_ext("up", scale=0.3)
        time.sleep(sp[0])
        top, same = None, 0
        for _ in range(int(self.conf["max_scrolls"])):
            cards = parse_cards(self.dump())
            first = cards[0]["text"] if cards else None
            same = same + 1 if first == top else 0
            if same >= 2:
                break
            top = first
            self.d.swipe_ext("down", scale=0.9)
            time.sleep(sp[0] / 2)
        acc: list[dict] = []
        idle = 0
        for _ in range(int(self.conf["max_scrolls"])):
            new = merge_cards(acc, parse_cards(self.dump()))
            idle = idle + 1 if new == 0 else 0
            if idle >= 3:
                break
            self.d.swipe_ext("up", scale=0.8)
            time.sleep(random.uniform(*sp))
        if not acc:
            self.read("transcript_empty")
            raise Stop(f"{ev['title']}: transcript screen had no text")
        return cards_to_lines(acc)

    def back(self, n: int = 1):
        for _ in range(n):
            key(self.d, "back")
            self.pause("scroll_pause_s")


def _sdk() -> Path | None:
    try:
        from .. import android
        return android.sdk_path()
    except Exception:  # noqa: BLE001
        return None


def adb_path() -> str | None:
    """PATH first, then the SDK (the desk may have started before PATH was changed)."""
    p = shutil.which("adb")
    if p:
        return p
    sdk = _sdk()
    for cand in ([sdk / "platform-tools" / "adb.exe", sdk / "platform-tools" / "adb"] if sdk else []):
        if cand.exists():
            return str(cand)
    return None


def wifi_connect(adb: str, log=print) -> list[str]:
    """Reconnect a phone paired for wireless debugging: its port changes each time, so find it via mDNS."""
    out = subprocess.run([adb, "mdns", "services"], capture_output=True, text=True, timeout=30).stdout
    found = re.findall(r"_adb-tls-connect\._tcp\.?\s+(\d+\.\d+\.\d+\.\d+:\d+)", out)
    for addr in found:
        r = subprocess.run([adb, "connect", addr], capture_output=True, text=True, timeout=30)
        log(f"wifi         {r.stdout.strip() or r.stderr.strip()}")
    return found


def devices(adb: str) -> list[str]:
    out = subprocess.run([adb, "devices"], capture_output=True, text=True, timeout=30).stdout
    return [l.split()[0] for l in out.splitlines()[1:] if len(l.split()) >= 2 and l.split()[-1] == "device"]


CURRENT = {"serial": ""}          # device chosen for this run (phone or emulator)


class Emulator:
    """Starts the phone headless when nothing is connected and shuts it down afterwards (quick-boot snapshot keeps
    the user's sign-ins), so the emulator only runs while a pull runs. A phone the user opened is left running."""

    def __init__(self, cfg: Settings, log=print):
        self.conf, self.log = settings(cfg), log
        self.adb = adb_path()
        self.started = False
        self.serial = ""

    def __enter__(self):
        if not self.adb:
            raise Stop("adb not found: add E:\\Android\\Sdk\\platform-tools to PATH")
        subprocess.run([self.adb, "start-server"], capture_output=True, timeout=60)
        devs = devices(self.adb)
        if self.conf["use_phone"]:
            devs = [d for d in devs if not d.startswith("emulator-")]
            if not devs and wifi_connect(self.adb, self.log):
                time.sleep(2)
                devs = [d for d in devices(self.adb) if not d.startswith("emulator-")]
        if devs:
            self.serial = self.conf["device_serial"] or devs[0]
            CURRENT["serial"] = self.serial
            self.log(f"device       using {'your phone' if not self.serial.startswith('emulator-') else 'the emulator'} "
                     f"{self.serial}")
            self._stay_awake(True)
            return self
        if self.conf["use_phone"]:
            raise Stop("phone not found: on the phone turn on Developer options > Wireless debugging (same Wi-Fi as the "
                       "laptop) and unlock it, or plug it in by USB")
        if not self.conf["auto_start"]:
            raise Stop("no phone running and auto_start is off: start Pixel 7 in Android Studio")
        sdk = _sdk()
        emu = sdk / "emulator" / "emulator.exe" if sdk else None
        if not emu or not emu.exists():
            raise Stop("emulator.exe not found in the SDK")
        args = [str(emu), "-avd", self.conf["avd"], *self.conf["emulator_args"]]
        if self.conf["headless"]:
            args.append("-no-window")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
        self.log(f"emulator     starting {self.conf['avd']}{' (no window)' if self.conf['headless'] else ''}")
        t0 = time.time()
        subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                         creationflags=flags)
        self.started = True
        while time.time() - t0 < float(self.conf["boot_timeout_s"]):
            devs = devices(self.adb)
            if devs:
                self.serial = self.conf["device_serial"] or devs[0]
                boot = subprocess.run([self.adb, "-s", self.serial, "shell", "getprop", "sys.boot_completed"],
                                      capture_output=True, text=True, timeout=30).stdout.strip()
                if boot == "1":
                    self.log(f"emulator     ready in {time.time() - t0:.0f} s ({self.serial})")
                    time.sleep(3)
                    return self
            time.sleep(3)
        self.__exit__(None, None, None)
        raise Stop(f"emulator did not boot within {self.conf['boot_timeout_s']} s")

    def _stay_awake(self, on: bool):
        if self.serial and not self.serial.startswith("emulator-"):
            mode = ("usb" if ":" not in self.serial else "true") if on else "false"
            subprocess.run([self.adb, "-s", self.serial, "shell", "svc", "power", "stayon", mode],
                           capture_output=True, timeout=30)
            if on:
                subprocess.run([self.adb, "-s", self.serial, "shell", "input", "keyevent", "KEYCODE_WAKEUP"],
                               capture_output=True, timeout=30)

    def __exit__(self, *exc):
        self._stay_awake(False)
        if self.started and self.conf["auto_stop"] and self.adb:
            subprocess.run([self.adb, "-s", self.serial or "emulator-5554", "emu", "kill"], capture_output=True,
                           timeout=60)
            self.log("emulator     shut down (sign-ins kept)")
        return False


def probe(cfg: Settings, steps: str, log=print):
    """Calibration helper: run 'tap:Label; type:text; back; swipe:up; wait:2; dump:tag' steps on the app and log a
    compact view of each dumped screen (labels with positions). Reads/taps only; never types into sign-in fields."""
    with Emulator(cfg, log):
        app = App(cfg, log)
        app.connect()
        if not app.conf["package"]:
            raise Stop("run quartr-doctor first")
        for raw in [x.strip() for x in steps.split(";") if x.strip()]:
            op, _, arg = raw.partition(":")
            op = op.strip().lower()
            if op == "start":
                app.d.app_start(app.conf["package"], stop=arg.strip() == "fresh")
                time.sleep(2)
            elif op in ("tap", "tapn"):
                label, _, nth = arg.partition("#")
                nodes = parse_dump(app.d.dump_hierarchy())
                hits = [n for n in nodes if label.strip().lower() in f"{n.text} {n.desc}".lower()]
                if not hits:
                    log(f"[{raw}] not found")
                    continue
                n = hits[int(nth) if nth.strip() else 0]
                app.d.click(*n.center)
                log(f"[{raw}] tapped '{n.label}' at {n.center}")
                time.sleep(1.5)
            elif op == "xy":
                x, y = (int(v) for v in arg.split(","))
                app.d.click(x, y)
                time.sleep(1.5)
            elif op == "type":
                if any(w in arg.lower() for w in ("@", "password")):
                    raise Stop("probe never types credentials")
                type_text(app.d, arg)
                time.sleep(2)
            elif op == "enter":
                key(app.d, "enter")
                time.sleep(2)
            elif op == "back":
                key(app.d, "back")
                time.sleep(1.2)
            elif op == "swipe":
                app.d.swipe_ext(arg.strip() or "up", scale=0.8)
                time.sleep(1)
            elif op == "wait":
                time.sleep(float(arg or 2))
            elif op == "dump":
                xml = app.d.dump_hierarchy()
                app.dumps.mkdir(parents=True, exist_ok=True)
                tag = re.sub(r"\W+", "_", arg.strip() or "screen")
                (app.dumps / f"probe_{tag}.xml").write_text(xml, encoding="utf-8")
                log(f"--- screen {tag}")
                for n in parse_dump(xml):
                    if n.label and "systemui" not in n.rid:
                        log(f"  {n.bounds[1]:>4},{n.bounds[0]:<4} {'*' if n.clickable else ' '} {n.label[:110]}")
                    elif n.clickable and n.bounds[3] - n.bounds[1] > 40:
                        log(f"  {n.bounds[1]:>4},{n.bounds[0]:<4} * [box {n.bounds}]")
            else:
                log(f"[{raw}] unknown step")


def raw_path(cfg: Settings, ticker: str, ev: dict) -> Path:
    from ..transcript import slugify
    return cfg.data / "raw" / "quartr" / ticker.upper() / f"{ev.get('date') or 'undated'}_{slugify(ev['title'])}.txt"


def doctor(cfg: Settings, log=print) -> bool:
    ok = True
    adb = App.adb_path()
    log(f"adb          {'[OK] ' + adb if adb else '[missing] install Android platform-tools and add it to PATH'}")
    try:
        import uiautomator2  # noqa: F401
        log("uiautomator2 [OK]")
    except ImportError:
        log("uiautomator2 [missing] python -m pip install uiautomator2")
        ok = False
    if not adb:
        return False
    devs = devices(adb)
    if settings(cfg)["use_phone"] and not [d for d in devs if not d.startswith("emulator-")]:
        wifi_connect(adb, log)
        devs = devices(adb)
    log(f"devices      {devs or '[none] connect your phone (USB, or wireless debugging after pairing)'}")
    if not devs:
        return False
    conf = settings(cfg)
    phones = [d for d in devs if not d.startswith("emulator-")]
    if conf["use_phone"] and not phones:
        log("phone        [none] plug in your phone by USB, unlock it, accept 'Allow USB debugging'")
        return False
    serial = conf["device_serial"] or (phones or devs)[0]
    CURRENT["serial"] = serial
    log(f"using        {serial} ({'phone' if serial in phones else 'emulator'})")
    pk = subprocess.run([adb, "-s", serial, "shell", "pm", "list", "packages"], capture_output=True, text=True).stdout
    pkgs = [l.split(":", 1)[1].strip() for l in pk.splitlines() if "quartr" in l.lower()]
    log(f"Quartr app   {pkgs or '[not installed] install Quartr from the Play Store in the emulator'}")
    if not pkgs:
        return False
    conf_path = cfg.root / "config" / "quartr.json"
    conf = load_json(conf_path, {}) or {}
    if conf.get("package") != pkgs[0]:
        conf["package"] = pkgs[0]
        save_json(conf_path, conf)
        log(f"             saved package {pkgs[0]} to config/quartr.json")
    if not ok:
        return False
    app = App(cfg, log)
    try:
        app.connect()
        nodes = app.open()
        log(f"app opens    [OK] {len(nodes)} screen elements; signed in (no login screen seen)")
    except Stop as e:
        log(f"app          [stop] {e}")
        return False
    return True


def pull(cfg: Settings, wanted: list[dict], dry_run: bool = False, process=None, log=print) -> list[str]:
    """wanted: [{ticker, company, since?}]. Reads the newest event(s) of each allowed type per company.
    dry_run: one transcript only, saved raw + printed summary, not processed into data/transcripts."""
    with Emulator(cfg, log):
        return _pull(cfg, wanted, dry_run, process, log)


def _pull(cfg: Settings, wanted: list[dict], dry_run: bool, process, log) -> list[str]:
    from .. import transcript as T
    app = App(cfg, log)
    app.connect()
    cap = 1 if dry_run else int(app.conf["per_run_cap"])
    types = set(app.conf["event_types"])
    done: list[str] = []
    t0 = time.time()
    for w in wanted:
        if len(done) >= cap:
            log(f"per-run cap {cap} reached")
            break
        tk, want = w["ticker"], int(w.get("max_events", 1))
        try:
            nodes = app.open_company(tk, w.get("company", ""))
            evs = [e for e in app.event_list(nodes, want, w.get("since", "")) if e["event_type"] in types][:want]
        except Stop as e:
            log(f"  {tk}: {e}")
            if "stopped:" in str(e):
                raise
            continue
        log(f"  {tk}: {len(evs)} event(s) with transcripts: " + "; ".join(f"{e['title']} {e['date']}" for e in evs))
        for ev in evs:
            path = raw_path(cfg, tk, ev)
            if path.exists():
                lines = path.read_text(encoding="utf-8").splitlines()[2:]
                log(f"    cached {path.name}")
            else:
                try:
                    lines = app.read_transcript(ev)
                except Stop as e:
                    log(f"    {e}")
                    if "stopped:" in str(e):
                        raise
                    continue
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(f"# {ev['title']} | {ev['date']} | {ev['event_type']}\n\n" + "\n".join(lines),
                                encoding="utf-8")
                key(app.d, "back")
                time.sleep(1.0)
            tr = to_transcript(tk, w.get("company", ""), ev, lines)
            log(f"    read {ev['title']} ({ev['date']}): {len(tr['turns'])} turns, "
                f"{sum(1 for t in tr['turns'] if t.get('section') == 'qa')} in Q&A, "
                f"{sum(len(t['text'].split()) for t in tr['turns'])} words")
            if not dry_run:
                sigs, extra = process(cfg, tr) if process else ([], None)
                T.save(cfg, tr, sigs, extra)
            done.append(str(path))
            if len(done) >= cap:
                break
    log(f"Quartr: {len(done)} transcript(s) in {time.time() - t0:.0f} s")
    return done

