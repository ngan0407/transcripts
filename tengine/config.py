"""Settings and paths. Standard library only.

Folder layout (root = the folder holding run.py, E:\\Claude_Projects\\Transcripts on the laptop):
  config/settings.json   run settings (cap, priorities, rate limits, SEC contact)
  config/watchlist.json  user watchlist (list of tickers)
  config/ir.json         per-ticker IR page URLs
  config/calendar_manual.json  user-added events
  config/deepdive/*.json theme deep-dive requests
  inbox/                 user drop-ins (txt, md, html, pdf)
  data/                  private: caches, transcripts, universe, calendar (git-ignored)
  reports/               private: PDFs and report JSON (git-ignored)

Other systems are read-only inputs and optional: missing folders never stop a run.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

DEFAULTS = {
    "max_names": 60,
    "upcoming_days": 14,
    "top_themes": 8,
    "radar_names": 10,
    "x_reports_for_matrix": 2,
    "call_default_days": {"tactical": 10, "structural": 60},
    "x_root": "../X",
    "themes_root": "../Themes",
    "sec_contact_name": "TranscriptEngine research",
    "sec_contact_email": "",
    "min_interval_s": {"www.fool.com": 4.0, "www.sec.gov": 0.25, "efts.sec.gov": 0.25, "data.sec.gov": 0.25,
                       "default": 3.0},
    "deepdive_quarters": 8,
}


@dataclass
class Settings:
    root: Path = ROOT
    raw: dict = field(default_factory=dict)

    @classmethod
    def load(cls, root: Path | None = None) -> "Settings":
        root = Path(root) if root else ROOT
        raw = dict(DEFAULTS)
        p = root / "config" / "settings.json"
        if p.exists():
            raw.update(json.loads(p.read_text(encoding="utf-8")))
        return cls(root=root, raw=raw)

    def __getitem__(self, k):
        return self.raw[k]

    def get(self, k, default=None):
        return self.raw.get(k, default)

    # ------------------------------------------------------------ paths
    @property
    def data(self) -> Path:
        return self.root / "data"

    @property
    def reports(self) -> Path:
        return self.root / "reports"

    @property
    def inbox(self) -> Path:
        return self.root / "inbox"

    @property
    def transcripts(self) -> Path:
        return self.data / "transcripts"

    def other(self, key: str) -> Path:
        """Path of another system's folder (read-only). Relative paths resolve against this root."""
        p = Path(self.raw[key])
        return p if p.is_absolute() else (self.root / p).resolve()

    @property
    def x_root(self) -> Path:
        return self.other("x_root")

    @property
    def themes_root(self) -> Path:
        return self.other("themes_root")

    def sec_user_agent(self) -> str | None:
        """SEC rejects requests whose User-Agent has no email. Own setting first, then the theme engine's
        contact (read-only) so the user does not have to type it twice."""
        email = (self.raw.get("sec_contact_email") or "").strip()
        name = self.raw.get("sec_contact_name") or "TranscriptEngine research"
        if not email:
            src = self.themes_root / "config" / "sources.json"
            if src.exists():
                try:
                    email = (json.loads(src.read_text(encoding="utf-8")).get("sec_contact_email") or "").strip()
                except (OSError, ValueError):
                    email = ""
        return f"{name} {email}" if email else None


def load_json(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def save_json(path: Path, obj) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
    return path
