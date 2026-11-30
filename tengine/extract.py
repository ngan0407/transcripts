"""Signal extraction from executive remarks (rule-based, standard library). Exact short quotes only.

Signal types (contract): guidance | supply_demand | theme | metric_change | evasion | drift
Each signal: {type, tag, quote, speaker, position, direction (confirms|challenges|new), confidence
(High|Medium|Low), reason, links:{x_calls, theses, themes}}. No numeric scores are shown to the user.

Direction is judged against the X system's open calls on the same ticker (net long / short); without
calls, against linked themes (a positive or neutral on-record mention confirms the theme, a negative one
challenges it); otherwise the signal is 'new'.
"""

from __future__ import annotations

import re

from .links import Context

GUIDE = re.compile(r"\b(expect|expects|expected|guid(e|ance|ing)|outlook|forecast|anticipat\w+|target(s|ing)?|"
                   r"project(s|ed|ing)?|plan(s|ned)? to|on track|full[- ]year|next quarter|fourth quarter|"
                   r"first quarter|fiscal (year )?20\d\d|range of|reaffirm\w*|rais(e|ed|ing) (our|the)|"
                   r"lower(ed|ing)? (our|the)|reiterat\w+)\b", re.I)
NUMBER = re.compile(r"(\$\s?\d[\d,.]*\s?(?:million|billion|trillion|[mbk]\b)?|\d[\d,.]*\s?(?:%|percent|basis points|bps|"
                    r"million|billion|units|x\b|gigawatts?|gw\b|megawatts?|mw\b|satellites|per month|per quarter)|"
                    r"\b(?:double|triple|tenfold|10x)\b)", re.I)
SUPPLY = re.compile(r"\b(sold out|supply[- ]constrain\w*|constrain\w*|tight(ness|er|ening)?|shortage\w*|on allocation|"
                    r"allocat\w+ (of )?(our )?(supply|capacity|wafers|units|product|parts|output)|"
                    r"lead[- ]times?|backlog|capacity (is |remains )?(fully )?(booked|reserved|sold)|demand (exceeds|"
                    r"outstrips|outpac\w+|well ahead of) supply|eas(e|ing) (of )?(supply|constraints|tightness)|"
                    r"(capacity|supply|constraints?|tightness|shortages?) (is |are |has |have )?(been )?eas(e|es|ed|ing)|"
                    r"oversuppl\w+|inventory (build|correction|digestion|burn)|digestion|bottleneck\w*|"
                    r"booked (out|through)|wait(ing)? lists?|pricing power|price increases?)\b", re.I)
METRIC = re.compile(r"\b(increas\w+|decreas\w+|grew|grow(th|ing)?|declin\w+|rose|fell|up|down)\b[^.]{0,40}?"
                    r"\d[\d,.]*\s?(%|percent|basis points)[^.]{0,30}?(year[- ]over[- ]year|sequential\w*|"
                    r"quarter[- ]over[- ]quarter|from (the )?(prior|previous|last) (year|quarter))", re.I)
EVADE = re.compile(r"\b(not going to (break|comment|provide|give|get into|disclose)|won'?t (comment|break|provide|"
                   r"give|get into|disclose|speculate)|(do not|don't) (break out|guide|disclose|provide|comment)|"
                   r"too early to (say|tell|comment)|at the appropriate time|more (color|detail) (later|in the future|"
                   r"at)|not (in a position|prepared) to|we'?ll (share|give|provide) more|decline to|"
                   r"(no|not) (going to )?(addressing|taking questions))\b", re.I)
POS = re.compile(r"\b(record|strong(er|est)?|rais(e|ed|ing)|accelerat\w+|exceed\w*|ahead of|beat|upside|"
                 r"robust|tight\w*|sold out|above|expand\w*|outperform\w*|momentum|demand (exceeds|outstrips)|"
                 r"higher|improv\w+|growth|grew|increas\w+|on track|best)\b", re.I)
NEG = re.compile(r"\b(declin\w+|weak\w*|lower(ed)?|cut|below|headwind\w*|soft(ness|er)?|eas(e|ing)|delay\w*|"
                 r"pressure\w*|correction|miss(ed)?|reduc\w+|slow\w*|challeng\w+|uncertain\w*|digestion|"
                 r"oversuppl\w+|decreas\w+|fell|down|impair\w*|risk)\b", re.I)
SENT_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z$\"'(])")
TOPICS = {
    "guidance": r"guid|outlook|next quarter|full[- ]year|forecast",
    "margins": r"margin|gross profit|opex|operating expense",
    "demand": r"demand|orders|bookings|pipeline|customers?",
    "supply": r"supply|capacity|lead time|constrain|shortage|allocation",
    "pricing": r"pric(e|ing)|asp\b",
    "capex": r"capex|capital expenditure|capital spending",
    "competition": r"compet|share loss|market share|rival",
    "china/export": r"china|export|tariff",
    "ai": r"\bai\b|artificial intelligence|inference|training|gpu|accelerator",
    "inventory": r"inventor",
    "capital return/balance sheet": r"buyback|repurchase|dividend|balance sheet|debt|convert|cash",
    "m&a": r"acqui|merger|m&a",
    "leadership/governance": r"ceo|board|resign|succession|investigation",
}
METRIC_NAMES = ["revenue", "gross margin", "operating margin", "operating income", "eps", "earnings per share",
                "free cash flow", "operating cash flow", "capex", "capital expenditures", "backlog", "rpo",
                "remaining performance obligation", "arr", "annual recurring revenue", "net retention",
                "bookings", "billings", "subscribers", "arpu", "inventory", "lead time", "utilization",
                "units", "shipments", "average selling price", "asp", "headcount", "net new arr", "deferred revenue"]
EXEC_TITLES = re.compile(r"chief executive|ceo|chief financial|cfo|president|chair", re.I)


def sentences(text: str) -> list[str]:
    out = []
    for para in (text or "").split("\n"):
        out += [s.strip() for s in SENT_SPLIT.split(para) if s.strip()]
    return out


def short_quote(s: str, key: re.Pattern | None = None, max_words: int = 40) -> str:
    words = s.split()
    if len(words) <= max_words:
        return s
    if key:
        m = key.search(s)
        if m:
            pre = len(s[: m.start()].split())
            a = max(0, pre - max_words // 2)
            b = a + max_words
            return ("…" if a else "") + " ".join(words[a:b]) + ("…" if b < len(words) else "")
    return " ".join(words[:max_words]) + "…"


def tone(s: str) -> int:
    p, n = len(POS.findall(s)), len(NEG.findall(s))
    return (p > n) - (n > p)


SUPPLY_LABELS = [("sold out", r"sold out|booked (out|through)"), ("constrained", r"constrain"), ("tight", r"tight"),
                 ("shortage", r"shortage|bottleneck"), ("allocation", r"allocat"), ("lead times", r"lead[- ]time"),
                 ("backlog", r"backlog"), ("easing", r"eas(e|es|ed|ing)"), ("oversupply", r"oversuppl"),
                 ("inventory correction", r"inventory|digestion"), ("pricing", r"pric")]


def supply_label(match: str) -> str:
    for label, rx in SUPPLY_LABELS:
        if re.search(rx, match, re.I):
            return label
    return match.lower()


# tags whose keywords are too generic on their own: the sentence must also carry one of these words
TAG_REQUIRES = {"ai-capex": r"\bai\b|hyperscal|data ?cent|gpu|accelerat", "semi-equipment": r"wafer|fab\b|equipment|lithograph|etch",
                "power": r"grid|gigawatt|\bgw\b|megawatt|utilit|electric|data ?cent"}

GENERIC_KW = {"launch", "power", "board", "ceo", "security", "orbit", "cloud", "memory", "flash", "china", "policy",
              "chip", "chips", "optics", "data", "model", "models", "ai"}


def _theme_hits(s: str, ctx: Context) -> list[str]:
    """A tag counts when its own name (or a long, specific keyword) appears, or when two of its keywords do:
    the theme engine's keyword lists include generic words ('launch', 'power') that alone mislead."""
    low = s.lower()
    out = []
    for tag, kws in ctx.tag_keywords.items():
        if tag in ctx.context_tags:
            continue
        hits = []
        for kw in kws:
            kw_l = kw.lower()
            if (len(kw_l) <= 4 and re.search(rf"\b{re.escape(kw_l)}\b", low)) or (len(kw_l) > 4 and kw_l in low):
                hits.append(kw_l)
        strong = [h for h in hits if h not in GENERIC_KW and (h == tag or h in tag or len(h) >= 8)]
        need = TAG_REQUIRES.get(ctx.canonical_tag(tag))
        if need and not re.search(need, low):
            continue
        if strong or len(set(hits)) >= 2:
            out.append(ctx.canonical_tag(tag))
    return out


def _direction(sig_tone: int, ticker: str, themes: list[str], ctx: Context) -> tuple[str, str]:
    bias = ctx.call_bias(ticker)
    if bias:
        side = "long" if bias > 0 else "short"
        if sig_tone == 0:
            return "new", f"neutral wording vs open X {side} calls"
        agrees = (sig_tone > 0) == (bias > 0)
        return ("confirms" if agrees else "challenges",
                f"{'positive' if sig_tone > 0 else 'negative'} wording vs open X {side} calls")
    if themes:
        if sig_tone < 0:
            return "challenges", f"negative wording on theme {themes[0]}"
        return "confirms", f"on-record mention supports theme {themes[0]}"
    return "new", "no open X call or board theme on this ticker"


def _confidence(kind: str, s: str, turn: dict) -> tuple[str, str]:
    has_num = bool(NUMBER.search(s))
    senior = bool(EXEC_TITLES.search(turn.get("role", ""))) or turn.get("role", "").startswith("Company (")
    if kind in ("guidance", "supply_demand") and has_num and senior:
        return "High", "quantified, said by a senior executive"
    if kind == "evasion":
        return "Medium", "answer deflected an analyst question"
    if has_num or (kind == "supply_demand" and senior):
        return "Medium", "quantified" if has_num else "specific supply wording by a senior executive"
    return "Low", "qualitative mention"


PER_TAG_CAP = {"theme": 2, "supply_demand": 3, "metric_change": 4, "guidance": 12}


def extract(tr: dict, ctx: Context, max_signals: int = 30) -> tuple[list[dict], dict]:
    """Returns (signals, extra) where extra holds analyst_topics and metrics_seen for drift checks."""
    tk = tr["ticker"].upper()
    x_calls = [f"{c.get('handle')}:{c.get('ticker')}:{c.get('made_at')}" for c in ctx.calls_for(tk)]
    theses = ctx.theses_for(tk, tr.get("company", ""))
    ticker_themes = ctx.themes_for(ticker=tk)
    sigs: list[dict] = []
    seen_q: set[str] = set()
    topics: dict[str, int] = {}
    metrics: set[str] = set()
    turns = tr.get("turns", [])
    for i, t in enumerate(turns):
        rc = t.get("role_class", "unknown")
        if rc == "analyst":
            low = t.get("text", "").lower()
            for topic, rx in TOPICS.items():
                if re.search(rx, low):
                    topics[topic] = topics.get(topic, 0) + 1
            for tag in _theme_hits(t.get("text", ""), ctx):
                topics[f"theme:{tag}"] = topics.get(f"theme:{tag}", 0) + 1
            # evasion: the next executive answer deflects
            ans = next((u for u in turns[i + 1:i + 3] if u.get("role_class") in ("executive", "unknown", "other")), None)
            if ans and EVADE.search(ans.get("text", "")):
                s = next((x for x in sentences(ans["text"]) if EVADE.search(x)), ans["text"][:200])
                q = short_quote(s, EVADE)
                if q not in seen_q:
                    seen_q.add(q)
                    conf, why = _confidence("evasion", s, ans)
                    asked = short_quote(sentences(t["text"])[0] if sentences(t["text"]) else t["text"], None, 25)
                    sigs.append({"type": "evasion", "tag": "evasion", "quote": q, "speaker": ans["speaker"],
                                 "position": f"{ans.get('section', 'qa')}:{turns.index(ans)}",
                                 "direction": "new", "confidence": conf,
                                 "reason": f"{why}; asked by {t['speaker']}{' (' + t['firm'] + ')' if t.get('firm') else ''}: "
                                           f"'{asked}'",
                                 "links": {"x_calls": x_calls, "theses": theses, "themes": ticker_themes}})
            continue
        if rc == "operator" or t.get("speaker") == "Operator":
            continue
        for j, s in enumerate(sentences(t.get("text", ""))):
            if len(s.split()) < 6 or re.search(r"forward-looking|safe harbor|non-gaap financial measures|risks and "
                                               r"uncertainties|securities and exchange commission|form 10-[kq]", s, re.I):
                continue
            low = s.lower()
            for m in METRIC_NAMES:
                if re.search(rf"\b{re.escape(m)}\b", low):
                    metrics.add(m)
            kinds = []
            if GUIDE.search(s) and NUMBER.search(s):
                kinds.append(("guidance", "guidance", GUIDE))
            if SUPPLY.search(s):
                kinds.append(("supply_demand", supply_label(SUPPLY.search(s).group(0)), SUPPLY))
            if not kinds and METRIC.search(s):
                kinds.append(("metric_change", "reported change", METRIC))
            for tag in _theme_hits(s, ctx):
                kinds.append(("theme", tag, None))
            for kind, tag, key in kinds:
                q = short_quote(s, key)
                dedup = f"{kind}|{tag}|{q}"
                if dedup in seen_q:
                    continue
                seen_q.add(dedup)
                themes = sorted(set(ticker_themes + (ctx.themes_for(tag=tag) if kind == "theme" else [])))
                direction, dreason = _direction(tone(s), tk, themes, ctx)
                conf, creason = _confidence(kind, s, t)
                sigs.append({"type": kind, "tag": tag, "quote": q, "speaker": t["speaker"],
                             "position": f"{t.get('section', 'prepared')}:{i}.{j}", "direction": direction,
                             "confidence": conf, "reason": f"{creason}; {dreason}",
                             "links": {"x_calls": x_calls, "theses": theses, "themes": themes}})
    order = {"High": 0, "Medium": 1, "Low": 2}
    kind_order = {"guidance": 0, "supply_demand": 1, "evasion": 2, "theme": 3, "metric_change": 4}
    sigs.sort(key=lambda x: (order[x["confidence"]], kind_order.get(x["type"], 9)))
    # keep the best few per (type, tag) so one repeated word cannot flood an event
    kept, per = [], {}
    for x in sigs:
        k = (x["type"], x["tag"] if x["type"] != "guidance" else "")
        if per.get(k, 0) >= PER_TAG_CAP.get(x["type"], 99):
            continue
        per[k] = per.get(k, 0) + 1
        kept.append(x)
    return kept[:max_signals], {"analyst_topics": dict(sorted(topics.items(), key=lambda kv: -kv[1])),
                                "metrics_seen": sorted(metrics)}
