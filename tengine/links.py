"""Read-only context from the other systems for linking signals: open X calls, X theses, theme board."""

from __future__ import annotations

import re
from datetime import date, datetime, timezone

from . import universe as U
from .config import Settings, load_json


class Context:
    def __init__(self, cfg: Settings, today: date | None = None):
        self.cfg = cfg
        today = today or datetime.now(timezone.utc).date()
        self.calls = [c for c in U.x_calls(cfg) if U.call_is_open(c, today, cfg["call_default_days"])]
        self.theses = (load_json(cfg.x_root / "reports" / "theses.json", {}) or {}).get("theses", [])
        _, self.board = U.latest_board(cfg)
        self.board = self.board or {"themes": [], "radar": []}
        tags = load_json(cfg.themes_root / "config" / "tags.json", {}) or {}
        self.tag_keywords: dict[str, list[str]] = {k: v for k, v in (tags.get("keywords") or {}).items()}
        self.tag_aliases: dict[str, str] = tags.get("aliases") or {}
        self.context_tags = set(tags.get("context") or [])
        self.tag_labels: dict[str, str] = tags.get("labels") or {}

    # ------------------------------------------------------------ X
    def calls_for(self, ticker: str) -> list[dict]:
        return [c for c in self.calls if ticker.upper() in U.split_tickers(c.get("ticker", ""))]

    def call_bias(self, ticker: str) -> int:
        """+1 net long, -1 net short, 0 none/mixed."""
        n = sum(1 if c.get("direction") == "long" else -1 if c.get("direction") == "short" else 0
                for c in self.calls_for(ticker))
        return (n > 0) - (n < 0)

    def theses_for(self, ticker: str, company: str = "") -> list[str]:
        out = []
        words = [re.escape(ticker.upper())]
        first = re.sub(r"[^A-Za-z ]", " ", company or "").split()
        if first and len(first[0]) >= 4 and first[0].lower() not in ("the", "international"):
            words.append(re.escape(first[0]))
        rx = re.compile(r"\b(" + "|".join(words) + r")\b", re.I if len(words) > 1 else 0)
        for t in self.theses:
            hay = " ".join([t.get("id", ""), t.get("title", "")] + [str(e) for e in t.get("evidence", [])])
            if re.search(rf"\b{re.escape(ticker.upper())}\b", hay) or (len(words) > 1 and rx.search(hay)):
                out.append(t["id"])
        return out

    # ------------------------------------------------------------ themes
    def themes_for(self, ticker: str = "", tag: str = "") -> list[str]:
        out = []
        for th in self.board.get("themes", []):
            if th.get("status") == "dead":
                continue
            tickers = {t.upper() for t in (th.get("first_order") or []) + (th.get("second_order") or [])}
            if (ticker and ticker.upper() in tickers) or (tag and (tag == th["key"] or tag in th.get("tags", []))):
                out.append(th["key"])
        return out

    def canonical_tag(self, tag: str) -> str:
        return self.tag_aliases.get(tag, tag)
