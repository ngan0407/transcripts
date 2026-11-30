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
    "avd": "Pixel_7",              # emulator phone started/stopped by the extractor when none is running
    "auto_start": True,            # start the emulator if no device is connected
    "auto_stop": True,             # shut it down after the run (only if the extractor started it)
    "headless": True,              # start without a window (no screen needed for reading the app)
    "emulator_args": ["-no-boot-anim", "-no-audio"],
    "boot_timeout_s": 300,
    "selectors": {                 # matched case-insensitively against text / content-desc / resource-id
        "search": ["search"],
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
    low = " ".join(lines[:60]).lower()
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


def to_transcript(ticker: str, company: str, event: dict, lines: list[str]) -> dict:
    from ..transcript import parse_plain, speakers_of
    turns = parse_plain("\n".join(lines))
    return {"ticker": ticker.upper(), "company": company, "event_type": event.get("event_type", "earnings"),
            "date": event.get("date") or date.today().isoformat(), "title": event.get("title", f"{ticker} event"),
            "source_url": f"quartr-app://{ticker.upper()}/{event.get('date', '')}", "source_kind": "quartr_app",
            "source": "quartr", "speakers": speakers_of(turns), "turns": turns}


# ---------------------------------------------------------------- device side (laptop only)

class Stop(Exception):
    """Login prompt, paywall, error screen or missing tool: stop and tell the user (never work around it)."""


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
        self.d = u2.connect(self.conf["device_serial"] or None)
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

    def open(self):
        pkg = self.conf["package"]
        if not pkg:
            raise Stop("config/quartr.json has no package: run `python run.py quartr-doctor` first")
        self.d.app_start(pkg, stop=False)
        self.pause()
        return self.read("home")

    def open_company(self, ticker: str, company: str = "") -> list[Node]:
        nodes = self.read("before_search")
        box = find(nodes, self.conf["selectors"]["search"])
        if not box:
            raise Stop("search box not found (see the dump); update selectors.search in config/quartr.json")
        self.tap(box, "search")
        self.d.send_keys(ticker, clear=True)
        self.pause()
        nodes = self.read(f"search_{ticker}")
        hit = next((n for n in nodes if n.label and re.search(rf"\b{re.escape(ticker)}\b", n.label)
                    and n.bounds[1] > box.bounds[3]), None)
        if not hit and company:
            hit = find([n for n in nodes if n.bounds[1] > box.bounds[3]], [company.split()[0]])
        if not hit:
            raise Stop(f"{ticker}: no search result")
        self.tap(hit, f"result_{ticker}")
        return self.read(f"company_{ticker}")

    def events(self, nodes: list[Node]) -> list[tuple[dict, Node]]:
        out = []
        for n in nodes:
            evs = parse_events([n.label])
            if evs:
                ev = evs[0]
                if not ev["date"]:
                    i = nodes.index(n)
                    d = DATE_RX.search(" ".join(m.label for m in nodes[i:i + 4]))
                    ev["date"] = _iso(d.group(1)) if d else ""
                out.append((ev, n))
        return out

    def read_transcript(self, tag: str) -> list[str]:
        nodes = self.read(f"event_{tag}")
        tab = find(nodes, self.conf["selectors"]["transcript_tab"])
        if not tab:
            raise Stop(f"{tag}: no transcript button/tab on the event screen (see the dump)")
        self.tap(tab, f"transcript_{tag}")
        pages, same = [], 0
        for i in range(int(self.conf["max_scrolls"])):
            nodes = self.read(f"t_{tag}_{i:03d}") if i % 10 == 0 else parse_dump(self.d.dump_hierarchy())
            page = [ln for ln in screen_text(nodes) if len(ln) > 1]
            if pages and page == pages[-1]:
                same += 1
                if same >= 2:
                    break
            else:
                same = 0
                pages.append(page)
            self.d.swipe_ext("up", scale=0.8)
            self.pause("scroll_pause_s")
        return merge_pages(pages)

    def back(self, n: int = 1):
        for _ in range(n):
            self.d.press("back")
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


def devices(adb: str) -> list[str]:
    out = subprocess.run([adb, "devices"], capture_output=True, text=True, timeout=30).stdout
    return [l.split()[0] for l in out.splitlines()[1:] if len(l.split()) >= 2 and l.split()[-1] == "device"]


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
        if devs:
            self.serial = self.conf["device_serial"] or devs[0]
            self.log(f"emulator     using the running phone {self.serial}")
            return self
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

    def __exit__(self, *exc):
        if self.started and self.conf["auto_stop"] and self.adb:
            subprocess.run([self.adb, "-s", self.serial or "emulator-5554", "emu", "kill"], capture_output=True,
                           timeout=60)
            self.log("emulator     shut down (sign-ins kept)")
        return False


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
    log(f"devices      {devs or '[none] start Pixel 7 (quartr-pull starts it by itself)'}")
    if not devs:
        return False
    serial = settings(cfg)["device_serial"] or devs[0]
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
    app.open()
    cap = 1 if dry_run else int(app.conf["per_run_cap"])
    types = set(app.conf["event_types"])
    done: list[str] = []
    for w in wanted:
        if len(done) >= cap:
            log(f"per-run cap {cap} reached")
            break
        tk = w["ticker"]
        try:
            nodes = app.open_company(tk, w.get("company", ""))
        except Stop as e:
            log(f"  {tk}: {e}")
            if "stopped:" in str(e):
                raise
            continue
        evs = [(ev, n) for ev, n in app.events(nodes) if ev["event_type"] in types]
        if w.get("since"):
            evs = [(ev, n) for ev, n in evs if not ev["date"] or ev["date"] >= w["since"]]
        log(f"  {tk}: {len(evs)} events on screen")
        for ev, node in evs[: w.get("max_events", 1)]:
            path = raw_path(cfg, tk, ev)
            if path.exists():
                log(f"    cached {path.name}")
                lines = path.read_text(encoding="utf-8").splitlines()[2:]
            else:
                app.tap(node, f"event_{tk}")
                lines = app.read_transcript(f"{tk}_{ev['date']}")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(f"# {ev['title']} | {ev['date']} | {ev['event_type']}\n\n" + "\n".join(lines),
                                encoding="utf-8")
                app.back(2)
            tr = to_transcript(tk, w.get("company", ""), ev, lines)
            log(f"    read {ev['title']} ({ev['date']}): {len(lines)} lines, {len(tr['turns'])} turns, "
                f"{sum(1 for t in tr['turns'] if t.get('section') == 'qa')} in Q&A")
            if not dry_run:
                sigs, extra = process(cfg, tr) if process else ([], None)
                T.save(cfg, tr, sigs, extra)
            done.append(str(path))
            if len(done) >= cap:
                break
        app.back(1)
    return done
