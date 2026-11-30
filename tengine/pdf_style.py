"""House PDF style, copied from the X consensus system's report renderer (xconsensus/report_pdf.py) so both
systems' reports read the same. A copy, not an import: the transcript engine never depends on or changes X's or the theme engine's code.

Report JSON shape:
{
  "title": "...", "subtitle": "...", "meta": [["Window", "..."], ...],
  "summary": ["bullet", ...],
  "sections": [
    {"heading": "1. ...", "blocks": [
        {"type": "para", "text": "..."},
        {"type": "bullets", "items": ["...", ...]},
        {"type": "table", "columns": [...], "rows": [[...], ...], "widths": [0.2, ...], "stance_col": 1},
        {"type": "callout", "title": "...", "text": "...", "tone": "warn|info|good|bad"},
        {"type": "subheading", "text": "..."}
    ]}
  ],
  "sources": [["label", "url"], ...]
}
Inline markup allowed in text: <b>, <i>, <font color="#hex">.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    Image as RLImage,
    KeepTogether,
    ListFlowable,
    ListItem,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

NAVY = colors.HexColor("#14213D")
INK = colors.HexColor("#1F2328")
MUTED = colors.HexColor("#5B6470")
RULE = colors.HexColor("#D0D7DE")
ZEBRA = colors.HexColor("#F6F8FA")
TONES = {
    "info": (colors.HexColor("#EAF2FB"), colors.HexColor("#2F6FB3")),
    "warn": (colors.HexColor("#FFF6E5"), colors.HexColor("#B7791F")),
    "good": (colors.HexColor("#EAF7EF"), colors.HexColor("#2F855A")),
    "bad": (colors.HexColor("#FDECEC"), colors.HexColor("#C53030")),
}
STANCE_COLORS = {"long": "#2F855A", "bull": "#2F855A", "short": "#C53030", "bear": "#C53030",
                 "mixed": "#B7791F", "neutral": "#5B6470", "closed": "#5B6470", "wait": "#B7791F"}


def _register_fonts() -> tuple[str, str]:
    candidates = [
        Path("/usr/share/fonts/truetype/dejavu"),
        Path("C:/Windows/Fonts"),
    ]
    for d in candidates:
        reg, bold = d / "DejaVuSans.ttf", d / "DejaVuSans-Bold.ttf"
        if reg.exists() and bold.exists():
            pdfmetrics.registerFont(TTFont("Body", str(reg)))
            pdfmetrics.registerFont(TTFont("Body-Bold", str(bold)))
            pdfmetrics.registerFontFamily("Body", normal="Body", bold="Body-Bold", italic="Body", boldItalic="Body-Bold")
            return "Body", "Body-Bold"
    return "Helvetica", "Helvetica-Bold"


FONT, FONT_B = _register_fonts()

S = {
    "title": ParagraphStyle("title", fontName=FONT_B, fontSize=20, leading=24, textColor=NAVY, spaceAfter=2),
    "subtitle": ParagraphStyle("subtitle", fontName=FONT, fontSize=10, leading=13, textColor=MUTED, spaceAfter=8),
    "h1": ParagraphStyle("h1", fontName=FONT_B, fontSize=13.5, leading=17, textColor=NAVY, spaceBefore=12, spaceAfter=6, keepWithNext=1),
    "h2": ParagraphStyle("h2", fontName=FONT_B, fontSize=10.5, leading=13, textColor=INK, spaceBefore=6, spaceAfter=3, keepWithNext=1),
    "body": ParagraphStyle("body", fontName=FONT, fontSize=9, leading=12.5, textColor=INK, alignment=TA_LEFT),
    "cell": ParagraphStyle("cell", fontName=FONT, fontSize=7.6, leading=9.8, textColor=INK),
    "cellh": ParagraphStyle("cellh", fontName=FONT_B, fontSize=7.6, leading=9.8, textColor=colors.white),
    "small": ParagraphStyle("small", fontName=FONT, fontSize=7.5, leading=10, textColor=MUTED),
}


def _register_cjk() -> str | None:
    """Embed a TrueType Chinese font (wqy-zenhei on Linux; SimHei / Microsoft YaHei on Windows).
    Falls back to the Adobe CID font, which needs the viewer's Asian font pack."""
    for path, idx in [("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 0), ("C:/Windows/Fonts/simhei.ttf", 0),
                      ("C:/Windows/Fonts/msyh.ttc", 0), ("C:/Windows/Fonts/simsun.ttc", 0)]:
        if Path(path).exists():
            try:
                pdfmetrics.registerFont(TTFont("CJK", path, subfontIndex=idx))
                return "CJK"
            except Exception:  # noqa: BLE001 - try the next candidate
                continue
    try:
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
        pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
        return "STSong-Light"
    except Exception:  # noqa: BLE001 - fall back to the body font
        return None


CJK_FONT = _register_cjk()
_CJK_RUN = re.compile(r"[\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uff00-\uffef\u201c\u201d]+")


def _cjk(text: str) -> str:
    """Wrap runs of Chinese characters in the CJK font (DejaVu has no CJK glyphs)."""
    if not CJK_FONT or not _CJK_RUN.search(text):
        return text
    return _CJK_RUN.sub(lambda m: f'<font face="{CJK_FONT}">{m.group(0)}</font>', text)


GREEN, RED, INK, QUOTE = "#2F855A", "#C53030", "#14213D", "#6B3FA0"
_TAG = re.compile(r"(<[^>]+>)")
# signed numbers: +1.2%, −0.4%, -21bp, +$150B (not dates like 2026-11-17 or ranges like 7,220–7,260)
_SIGNED = re.compile(r"(?<![\w.,/])([+\u2212-])(\$?\d[\d,]*(?:\.\d+)?(?:%|bp|pp|pts?|x|[BMTK]\b)?)")
# notable unsigned values: $ amounts, percentages, bp, multiples, thousands, decimals
_VALUE = re.compile(r"(?<![\w.,/:+\u2212-])(\$\d[\d,]*(?:\.\d+)?[BMTK]?|\d[\d,]*(?:\.\d+)?(?:%|bp|pp|x|\u00d7)|\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+\.\d+)(?![\w.]*\d)")
_KEY = {
    re.compile(r"\b(Bear(?:ish)?|bear(?:ish)?|Short|Weakened|Broken|not met)\b"): RED,
    re.compile(r"(?<!not )(?<!\x00N)\b(Bull(?:ish)?|bull(?:ish)?|Long|Strengthened|Holds|met)\b"): GREEN,
}
# quoted speech: 'text' or “text” (apostrophes inside words are left alone)
_QUOTE = re.compile(r"(?:(?<=^)|(?<=[\s(\[]))('[^'<>]{3,}?'|\u201c[^\u201d<>]{2,}?\u201d)(?=[\s.,;:)\]!?]|$)")
PLAIN_STYLES = {"small", "title", "subtitle", "h1", "h2", "cellh"}


def _emphasise(text: str, style: str) -> str:
    """Colour signed numbers (+ green, − red), bold key values, colour stance words, grey quotes.
    Works only on text between tags, so existing markup (<b>, links, fonts) is untouched."""
    if style in PLAIN_STYLES:
        return text
    cell = style == "cell"
    out = []
    for part in _TAG.split(text):
        if not part or part.startswith("<"):
            out.append(part)
            continue
        part = _QUOTE.sub(lambda m: f'\x00Q{m.group(1)}\x00E', part)
        part = _SIGNED.sub(lambda m: f'\x00{"G" if m.group(1) == "+" else "R"}{m.group(1)}{m.group(2)}\x00E', part)
        if not cell:
            part = _VALUE.sub(lambda m: f"\x00B{m.group(1)}\x00E", part)
        for rx, colour in _KEY.items():
            part = rx.sub(lambda m, c=colour: f'\x00{"K" if c == GREEN else "N"}{m.group(1)}\x00E', part)
        out.append(part)
    s = "".join(out)
    # resolve markers (nested markers inside quotes are allowed; close tags in LIFO order)
    stack, res, i = [], [], 0
    open_tag = {"Q": f'<font color="{QUOTE}">', "G": f'<font color="{GREEN}"><b>', "R": f'<font color="{RED}"><b>',
                "B": f'<font color="{INK}"><b>', "K": f'<font color="{GREEN}"><b>', "N": f'<font color="{RED}"><b>'}
    close_tag = {"Q": "</font>", "G": "</b></font>", "R": "</b></font>", "B": "</b></font>", "K": "</b></font>", "N": "</b></font>"}
    while i < len(s):
        ch = s[i]
        if ch == "\x00":
            code = s[i + 1]
            if code == "E":
                if stack:
                    res.append(close_tag[stack.pop()])
            else:
                stack.append(code)
                res.append(open_tag[code])
            i += 2
            continue
        res.append(ch)
        i += 1
    while stack:
        res.append(close_tag[stack.pop()])
    return "".join(res)


_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _p(text: str, style: str = "body") -> Paragraph:
    # U+2B50 has no glyph in DejaVu; use the black star the font does have.
    t = str(text).replace("\u2b50", "\u2605").replace("\n", "<br/>")
    # a bare "&" (S&P, P&L) is read by ReportLab as an entity and printed as "&P;": escape it unless it already is one
    t = re.sub(r"&(?!(?:[a-zA-Z]+|#\d+|#x[0-9a-fA-F]+);)", "&amp;", t)
    t = _CTRL.sub(" ", t)          # control characters from extracted PDFs/HTML (NUL would clash with the markers)
    return Paragraph(_cjk(_emphasise(t, style)), S[style])


def _stance(text: str) -> str:
    low = str(text).lower()
    for key, col in STANCE_COLORS.items():
        if low.startswith(key):
            return f'<font color="{col}"><b>{text}</b></font>'
    return str(text)


def _bullets(items: list[str]) -> ListFlowable:
    return ListFlowable(
        [ListItem(_p(t), leftIndent=10, value="•") for t in items],
        bulletType="bullet", bulletFontName=FONT, bulletFontSize=8, leftIndent=10, spaceBefore=1, spaceAfter=4,
    )


def _table(block: dict, avail: float) -> Table:
    cols = block["columns"]
    widths = block.get("widths") or [1 / len(cols)] * len(cols)
    stance_col = block.get("stance_col")
    header = block.get("header", True)
    data = [[_p(c, "cellh") for c in cols]] if header else []
    for row in block["rows"]:
        data.append([
            _p(_stance(v) if i == stance_col else v, "cell") for i, v in enumerate(row)
        ])
    t = Table(data, colWidths=[w * avail for w in widths], repeatRows=1 if header else 0)
    style = [
        ("BACKGROUND", (0, 0), (-1, 0), NAVY if header else colors.white),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LINEBELOW", (0, 0), (-1, -1), 0.4, RULE),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]
    for r in range(1 if header else 0, len(data)):
        if (r % 2 == 0) == header:
            style.append(("BACKGROUND", (0, r), (-1, r), ZEBRA))
    t.setStyle(TableStyle(style))
    return t


def _callout(block: dict, avail: float) -> Table:
    bg, edge = TONES.get(block.get("tone", "info"), TONES["info"])
    content = []
    if block.get("title"):
        content.append(_p(f"<b>{block['title']}</b>"))
    if block.get("text"):
        content.append(_p(block["text"]))
    if block.get("items"):
        content.append(_bullets(block["items"]))
    t = Table([[content]], colWidths=[avail])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), bg),
        ("LINEBEFORE", (0, 0), (0, -1), 3, edge),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    return t


def _image(block: dict, avail: float, base_dir: Path) -> list | None:
    """An original chart from X or a chart generated for the report, with a caption.

    block: {"type": "image", "path": "...", "caption": "...", "width": 0.0-1.0, "max_height_mm": 110}
    """
    p = Path(block["path"])
    if not p.is_absolute():
        p = base_dir / p
    if not p.exists():
        return [_p(f"[image missing: {block['path']}]", "small")]
    from reportlab.lib.utils import ImageReader

    iw, ih = ImageReader(str(p)).getSize()
    width = avail * float(block.get("width", 1.0))
    height = width * ih / iw
    max_h = float(block.get("max_height_mm", 115)) * mm
    if height > max_h:
        height, width = max_h, max_h * iw / ih
    img = RLImage(str(p), width=width, height=height)
    img.hAlign = "LEFT"
    out = [img]
    if block.get("caption"):
        out.append(_p(block["caption"], "small"))
    out.append(Spacer(1, 8))
    return [KeepTogether(out)]


def render(report: dict, out_path: Path, base_dir: Path | None = None) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    base_dir = base_dir or out_path.parent
    margin = 16 * mm
    doc = SimpleDocTemplate(
        str(out_path), pagesize=A4, leftMargin=margin, rightMargin=margin, topMargin=16 * mm, bottomMargin=16 * mm,
        title=report.get("title", "Transcript Engine Report"), author="Transcript Engine",
    )
    avail = A4[0] - 2 * margin
    story: list = [_p(report["title"], "title")]
    if report.get("subtitle"):
        story.append(_p(report["subtitle"], "subtitle"))
    if report.get("meta"):
        meta = Table([[_p(f"<b>{k}</b>", "cell"), _p(v, "cell")] for k, v in report["meta"]],
                     colWidths=[0.18 * avail, 0.82 * avail])
        meta.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.4, RULE),
                                  ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
        story += [meta, Spacer(1, 8)]
    if report.get("summary"):
        story.append(_callout({"title": "Executive summary", "items": report["summary"], "tone": "info"}, avail))

    for sec in report.get("sections", []):
        heading = _p(sec["heading"], "h1")
        pending: list = []  # a subheading waits here so it stays on the page of the block that follows it
        for i, b in enumerate(sec.get("blocks", [])):
            kind = b["type"]
            flows: list = []
            if kind == "para":
                flows += [_p(b["text"]), Spacer(1, 4)]
            elif kind == "subheading":
                flows.append(_p(b["text"], "h2"))
            elif kind == "bullets":
                flows.append(_bullets(b["items"]))
            elif kind == "table":
                if b.get("title"):
                    flows.append(_p(b["title"], "h2"))
                flows += [_table(b, avail), Spacer(1, 3)]
                if b.get("note"):
                    flows.append(_p(b["note"], "small"))
                flows.append(Spacer(1, 5))
            elif kind == "callout":
                flows += [_callout(b, avail), Spacer(1, 6)]
            elif kind == "image":
                img = _image(b, avail, base_dir)
                if img:
                    flows += img
            if kind == "subheading":
                pending += flows
                if i == 0:
                    pending.insert(0, heading)
                continue
            if pending:
                # heading and/or subheadings stay with the first flowable of this block
                story.append(KeepTogether(pending + flows[:1]))
                story += flows[1:]
                pending = []
                continue
            if i == 0:
                # Keep the section heading on the same page as its first block (avoid orphans).
                # Long tables still split: only the heading + table title + first rows are kept.
                if kind == "table" and len(b.get("rows", [])) > 8:
                    # A long table can't be kept with its heading as one block (it would jump to the next
                    # page). Split off the first rows so the heading stays with them; the rest continues.
                    head_tbl = _table(dict(b, rows=b["rows"][:6]), avail)
                    rest_tbl = _table(dict(b, rows=b["rows"][6:]), avail)
                    title = [_p(b["title"], "h2")] if b.get("title") else []
                    story.append(KeepTogether([heading] + title + [head_tbl]))
                    story.append(rest_tbl)
                    story += flows[len(title) + 1:]  # spacer / note that followed the original table
                else:
                    story.append(KeepTogether([heading] + flows))
            elif kind == "callout":
                story.append(KeepTogether(flows))
            else:
                story += flows
        if pending:
            story += pending
        if not sec.get("blocks"):
            story.append(heading)

    if report.get("sources"):
        story.append(_p("Sources", "h1"))
        for label, url in report["sources"]:
            story.append(_p(f'{label}: <link href="{url}" color="#2F6FB3">{url}</link>', "small"))

    def _footer(canvas, doc_):
        canvas.saveState()
        canvas.setFont(FONT, 7)
        canvas.setFillColor(MUTED)
        canvas.drawString(margin, 9 * mm, report.get("footer", "Transcript Engine · private"))
        canvas.drawRightString(A4[0] - margin, 9 * mm, f"Page {doc_.page}")
        canvas.restoreState()

    doc.build(story, onFirstPage=_footer, onLaterPages=_footer)
    return out_path
