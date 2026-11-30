"""Coverage table (markdown) from data/coverage/<date>.json."""

from __future__ import annotations

from pathlib import Path

from .config import Settings, load_json


def table(cov: dict) -> str:
    lines = ["| Ticker | Motley Fool | SEC 8-K EX-99 | IR documents | Yahoo (Quartr) | Usable now |",
             "|---|---|---|---|---|---|"]
    tot = {"fool": 0, "sec": 0, "ir": 0, "yahoo": 0, "any": 0}
    for tk, row in cov["names"].items():
        f, s, i, y = (row.get(k, {}) for k in ("fool", "sec", "ir", "yahoo"))
        cell_f = f"{f.get('available', 0)} (latest {f.get('latest') or '—'})" if not f.get("error") else f"error: {f['error'][:40]}"
        cell_s = f"{s.get('available', 0)} filings, {len(s.get('exhibits', []))} ex." if not s.get("error") else s["error"][:40]
        kinds = i.get("kinds", {})
        cell_i = ", ".join(f"{k} {v}" for k, v in kinds.items()) or (i.get("error") or "—")[:40]
        cell_y = f"{y.get('available', 0)} listed" if not y.get("error") else f"error: {y['error'][:30]}"
        usable = []
        if f.get("fetched"):
            usable.append("full call + Q&A")
        if s.get("fetched"):
            usable.append("press release/remarks")
        if i.get("fetched"):
            usable.append("IR text")
        for k, ok in (("fool", f.get("available")), ("sec", s.get("available")), ("ir", i.get("available")),
                      ("yahoo", y.get("available"))):
            tot[k] += 1 if ok else 0
        tot["any"] += 1 if usable else 0
        lines.append(f"| {tk} | {cell_f} | {cell_s} | {cell_i} | {cell_y} | {', '.join(usable) or 'none'} |")
    n = len(cov["names"]) or 1
    lines.append("")
    lines.append(f"Names with coverage: Motley Fool {tot['fool']}/{n}, SEC {tot['sec']}/{n}, IR text {tot['ir']}/{n}, "
                 f"Yahoo list {tot['yahoo']}/{n}; usable text fetched for {tot['any']}/{n}.")
    return "\n".join(lines)


def write(cfg: Settings, day: str) -> Path | None:
    cov = load_json(cfg.data / "coverage" / f"{day}.json")
    if not cov:
        return None
    out = cfg.reports / f"{day}_coverage.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(f"# Transcript coverage {day}\n\n" + table(cov) + "\n", encoding="utf-8")
    return out
