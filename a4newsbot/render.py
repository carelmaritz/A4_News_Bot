"""Lay out one A4 page as a PDF with ReportLab.

The page is a masthead, three newspaper-style columns that the sections flow
through, the sudoku in the bottom-left corner and, optionally, yesterday's
solution at the bottom of the middle column. If the news doesn't fit, the
renderer shortens summaries and then drops the least important items until
everything fits on exactly one page.
"""

from __future__ import annotations

import datetime as dt
import io
import logging
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_JUSTIFY, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    KeepTogether,
    PageTemplate,
    Paragraph,
    Spacer,
)
from reportlab.platypus.flowables import HRFlowable

from .fetch import NewsItem, Section
from .stocks import Quote
from .sudoku import Grid
from .weather import Weather

log = logging.getLogger(__name__)

PAGE_W, PAGE_H = A4
MARGIN = 10 * mm
GUTTER = 5 * mm
FOOTER_H = 5 * mm
GREY = colors.Color(0.35, 0.35, 0.35)
LIGHT = colors.Color(0.6, 0.6, 0.6)

FONT_DIRS = [
    Path("/usr/share/fonts/truetype/liberation"),
    Path("/usr/share/fonts/truetype/liberation2"),
    Path("/usr/share/fonts/liberation"),
]


@dataclass
class Fonts:
    serif: str = "Times-Roman"
    serif_bold: str = "Times-Bold"
    serif_italic: str = "Times-Italic"
    sans: str = "Helvetica"
    sans_bold: str = "Helvetica-Bold"
    unicode: bool = False


@dataclass
class Edition:
    day: dt.date
    generated_at: dt.datetime
    sections: list[Section]
    weather: Weather | None = None
    puzzle: Grid | None = None
    difficulty: str = "medium"
    yesterday_solution: Grid | None = None
    solution_day: dt.date | None = None  # the day yesterday_solution belongs to
    sources: list[str] = field(default_factory=list)
    quotes: list[Quote] | None = None  # None = markets box turned off
    markets_title: str = "Markets"


_FONTS_CACHE: dict[str, Fonts] = {}


def setup_fonts(mode: str | dict = "auto") -> Fonts:
    """Register TTF fonts if available (full Unicode), else use PDF built-ins."""
    key = repr(mode)
    if key in _FONTS_CACHE:
        return _FONTS_CACHE[key]
    fonts = Fonts()
    files: dict[str, Path] | None = None
    if isinstance(mode, dict):
        files = {k: Path(v) for k, v in mode.items()}
    elif mode == "auto":
        for d in FONT_DIRS:
            cand = {
                "serif": d / "LiberationSerif-Regular.ttf",
                "serif_bold": d / "LiberationSerif-Bold.ttf",
                "serif_italic": d / "LiberationSerif-Italic.ttf",
                "sans": d / "LiberationSans-Regular.ttf",
                "sans_bold": d / "LiberationSans-Bold.ttf",
            }
            if all(p.is_file() for p in cand.values()):
                files = cand
                break
    if files:
        try:
            for role, path in files.items():
                pdfmetrics.registerFont(TTFont(f"NB-{role}", str(path)))
            pdfmetrics.registerFontFamily(
                "NB-serif", normal="NB-serif", bold="NB-serif_bold",
                italic="NB-serif_italic", boldItalic="NB-serif_bold",
            )
            pdfmetrics.registerFontFamily(
                "NB-sans", normal="NB-sans", bold="NB-sans_bold",
                italic="NB-sans", boldItalic="NB-sans_bold",
            )
            fonts = Fonts("NB-serif", "NB-serif_bold", "NB-serif_italic",
                          "NB-sans", "NB-sans_bold", unicode=True)
        except Exception as exc:  # bad font file: fall back rather than fail
            log.warning("could not load fonts (%s); using built-in fonts", exc)
    _FONTS_CACHE[key] = fonts
    return fonts


def _safe(text: str, fonts: Fonts) -> str:
    """Escape for Paragraph markup and strip glyphs the font can't draw."""
    if not fonts.unicode:
        out = []
        for ch in text:
            try:
                ch.encode("cp1252")
                out.append(ch)
            except UnicodeEncodeError:
                out.append(unicodedata.normalize("NFKD", ch).encode("cp1252", "ignore").decode("cp1252"))
        text = "".join(out)
    return escape(text)


def _truncate(text: str, limit: int) -> str:
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0].rstrip(",;:-–— ")
    return cut + "…"


def _age(published: dt.datetime | None, now: dt.datetime) -> str:
    if not published:
        return ""
    hours = (now - published).total_seconds() / 3600
    if hours < 1:
        return "just now"
    if hours < 24:
        return f"{int(hours)}h ago"
    return f"{int(hours // 24)}d ago"


class _Layout:
    def __init__(self, cfg: dict, edition: Edition, fonts: Fonts):
        self.cfg = cfg
        self.ed = edition
        self.f = fonts
        paper = cfg["newspaper"]
        self.ncols = max(1, int(paper.get("columns", 3)))
        self.fs = float(paper.get("font_size", 7.6))
        self.col_w = (PAGE_W - 2 * MARGIN - (self.ncols - 1) * GUTTER) / self.ncols
        self.masthead_h = 47 + (13 if edition.weather else 0)
        self.body_top = PAGE_H - MARGIN - self.masthead_h
        self.body_bottom = MARGIN + FOOTER_H

        self.sudoku_size = min(self.col_w, 58 * mm) if edition.puzzle else 0
        self.sudoku_h = self.sudoku_size + 16 if edition.puzzle else 0
        self.mini_size = 22 * mm
        show_mini = edition.yesterday_solution is not None and self.ncols >= 2
        self.mini_h = self.mini_size + 14 if show_mini else 0
        self.row_h = 10.5 * mm
        n_quotes = len(edition.quotes or [])
        self.stocks_h = 20 + max(n_quotes, 1) * self.row_h if edition.quotes is not None else 0

        # Boxes pinned to the bottom of a column, stacked upwards in this order.
        self.boxes: dict[int, list] = {}
        if edition.puzzle:
            self.boxes.setdefault(0, []).append((self.sudoku_h, self._sudoku))
        if self.mini_h:
            self.boxes.setdefault(min(1, self.ncols - 1), []).append((self.mini_h, self._mini_solution))
        if self.stocks_h:
            self.boxes.setdefault(self.ncols - 1, []).append((self.stocks_h, self._stocks))

        fs = self.fs
        self.st_section = ParagraphStyle(
            "section", fontName=fonts.sans_bold, fontSize=fs + 2.6, leading=fs + 4,
            spaceBefore=1, spaceAfter=3, textColor=colors.black,
        )
        self.st_lead = ParagraphStyle(
            "lead", fontName=fonts.serif_bold, fontSize=fs + 5.5, leading=fs + 7.5, spaceAfter=1.5,
        )
        self.st_head = ParagraphStyle(
            "head", fontName=fonts.serif_bold, fontSize=fs + 1.4, leading=(fs + 1.4) * 1.13,
            spaceAfter=0.8,
        )
        self.st_body = ParagraphStyle(
            "body", fontName=fonts.serif, fontSize=fs, leading=fs * 1.2, alignment=TA_JUSTIFY,
        )
        self.st_note = ParagraphStyle(
            "note", fontName=fonts.sans, fontSize=fs - 0.4, leading=(fs - 0.4) * 1.25,
            leftIndent=7, firstLineIndent=-7, spaceAfter=2, alignment=TA_LEFT,
        )
        self.st_empty = ParagraphStyle(
            "empty", fontName=fonts.serif_italic, fontSize=fs, leading=fs * 1.2, textColor=GREY,
        )

    # ---- flowables -------------------------------------------------------

    def _item(self, it: NewsItem, show_summary: bool, summary_chars: int, lead: bool):
        age = _age(it.published, self.ed.generated_at) if it.dated else ""
        meta_bits = [b for b in (it.source, age) if b]
        meta = (
            f' <font name="{self.f.sans}" size="{self.fs - 1.6:.1f}" color="#595959">'
            f"{_safe(' · '.join(meta_bits), self.f)}</font>"
        )
        parts = [Paragraph(_safe(it.title, self.f), self.st_lead if lead else self.st_head)]
        summary = _truncate(it.summary, summary_chars) if show_summary else ""
        parts.append(Paragraph(_safe(summary, self.f) + meta, self.st_body))
        parts.append(Spacer(0, 4.5))
        return parts

    def flowables(self, limits: list[int], summary_chars: int) -> list:
        story: list = []
        first = True
        for sec, limit in zip(self.ed.sections, limits):
            head = [
                HRFlowable(width="100%", thickness=1.4, color=colors.black, spaceBefore=2, spaceAfter=2),
                Paragraph(_safe(sec.title.upper(), self.f), self.st_section),
            ]
            for note in sec.notes:
                head.append(Paragraph("» " + _safe(note, self.f), self.st_note))
            items = sec.items[:limit]
            if not items:
                if not sec.notes:
                    head.append(Paragraph("Nothing to report today.", self.st_empty))
                head.append(Spacer(0, 4))
                story.append(KeepTogether(head))
                continue
            # Keep the section header together with its first item.
            story.append(KeepTogether(head + self._item(items[0], sec.show_summaries, summary_chars, first)))
            first = False
            for it in items[1:]:
                story.append(KeepTogether(self._item(it, sec.show_summaries, summary_chars, False)))
        return story

    def frames(self) -> list[Frame]:
        frames = []
        for i in range(self.ncols):
            x = MARGIN + i * (self.col_w + GUTTER)
            reserve = sum(h for h, _ in self.boxes.get(i, []))
            y = self.body_bottom + reserve
            h = self.body_top - y - 3
            frames.append(Frame(x, y, self.col_w, h, leftPadding=0, rightPadding=0,
                                topPadding=0, bottomPadding=0, id=f"col{i}"))
        return frames

    # ---- fixed page furniture -------------------------------------------

    def draw_page(self, c, doc):
        c.saveState()
        self._masthead(c)
        self._column_rules(c)
        self._footer(c)
        for col, boxes in self.boxes.items():
            x = MARGIN + col * (self.col_w + GUTTER)
            y = self.body_bottom
            for height, draw in boxes:
                draw(c, x, y)
                y += height
        c.restoreState()

    def _masthead(self, c):
        paper = self.cfg["newspaper"]
        top = PAGE_H - MARGIN
        left, right = MARGIN, PAGE_W - MARGIN
        c.setFont(self.f.serif_bold, 30)
        c.drawCentredString(PAGE_W / 2, top - 24, self._plain(paper["title"]))
        c.setLineWidth(0.5)
        c.line(left, top - 31, right, top - 31)
        c.setFont(self.f.sans, 7.5)
        # "%-d" (day without zero) isn't portable to Windows, so handle it here.
        fmt = paper["date_format"].replace("%-d", str(self.ed.day.day))
        c.drawString(left, top - 39, self._plain(self.ed.day.strftime(fmt)))
        c.drawCentredString(PAGE_W / 2, top - 39, self._plain(paper.get("subtitle", "")))
        c.drawRightString(
            right, top - 39,
            f"No. {self.ed.day.timetuple().tm_yday} · {self.ed.generated_at:%H:%M}",
        )
        c.setLineWidth(1.6)
        c.line(left, top - 43, right, top - 43)
        c.setLineWidth(0.4)
        c.line(left, top - 45, right, top - 45)
        if self.ed.weather:
            c.setFont(self.f.sans, 7.5)
            c.drawCentredString(PAGE_W / 2, top - 54, self._plain(self.ed.weather.line))
            c.setLineWidth(0.4)
            c.line(left, top - 58, right, top - 58)

    def _column_rules(self, c):
        c.setStrokeColor(LIGHT)
        c.setLineWidth(0.3)
        for i in range(1, self.ncols):
            x = MARGIN + i * (self.col_w + GUTTER) - GUTTER / 2
            c.line(x, self.body_bottom + 2, x, self.body_top - 2)
        c.setStrokeColor(colors.black)

    def _footer(self, c):
        c.setStrokeColor(colors.black)
        c.setLineWidth(0.4)
        c.line(MARGIN, self.body_bottom - 1, PAGE_W - MARGIN, self.body_bottom - 1)
        c.setFont(self.f.sans, 5.5)
        c.setFillColor(GREY)
        srcs = ", ".join(self.ed.sources)
        text = f"Sources: {srcs}" if srcs else ""
        max_w = PAGE_W - 2 * MARGIN - 90
        text = self._plain(text)
        if c.stringWidth(text, self.f.sans, 5.5) > max_w:
            while text and c.stringWidth(text + "…", self.f.sans, 5.5) > max_w:
                text = text[:-1]
            text = text.rstrip(", ") + "…"
        c.drawString(MARGIN, MARGIN + 0.5, text)
        c.drawRightString(PAGE_W - MARGIN, MARGIN + 0.5, "Printed by A4 News Bot")
        c.setFillColor(colors.black)

    def _grid(self, c, grid: Grid, x: float, y: float, size: float, font_size: float,
              font: str, thin: float, thick: float):
        cell = size / 9
        c.setStrokeColor(colors.black)
        for i in range(10):
            c.setLineWidth(thick if i % 3 == 0 else thin)
            c.line(x + i * cell, y, x + i * cell, y + size)
            c.line(x, y + i * cell, x + size, y + i * cell)
        c.setFont(font, font_size)
        for r in range(9):
            for col in range(9):
                v = grid[r][col]
                if v:
                    cx = x + (col + 0.5) * cell
                    cy = y + size - (r + 0.5) * cell - font_size * 0.35
                    c.drawCentredString(cx, cy, str(v))

    def _sudoku(self, c, x0: float, y0: float):
        size = self.sudoku_size
        x = x0 + (self.col_w - size) / 2
        y = y0 + 4
        c.setLineWidth(1.4)
        c.line(x0, y + size + 13, x0 + self.col_w, y + size + 13)
        c.setFont(self.f.sans_bold, self.fs + 2.6)
        c.drawString(x0, y + size + 4, "SUDOKU")
        c.setFont(self.f.sans, self.fs - 0.6)
        c.setFillColor(GREY)
        c.drawRightString(x0 + self.col_w, y + size + 4, self.ed.difficulty.capitalize())
        c.setFillColor(colors.black)
        self._grid(c, self.ed.puzzle, x, y, size, size / 9 * 0.62, self.f.sans_bold, 0.35, 1.3)

    def _mini_solution(self, c, x0: float, y0: float):
        size = self.mini_size
        y = y0 + 4
        c.setLineWidth(0.6)
        c.line(x0, y + size + 10, x0 + self.col_w, y + size + 10)
        c.setFont(self.f.sans_bold, self.fs - 1)
        c.drawString(x0, y + size + 3, self._solution_label())
        self._grid(c, self.ed.yesterday_solution, x0, y, size, 4.6, self.f.sans, 0.2, 0.7)
        # Short how-to text next to the mini grid.
        tx = x0 + size + 4
        st = ParagraphStyle("howto", fontName=self.f.serif_italic, fontSize=self.fs - 0.6,
                            leading=(self.fs - 0.6) * 1.25, textColor=GREY)
        p = Paragraph(
            "How to play: fill every row, column and 3×3 box with the digits 1 to 9. "
            "Each digit appears once per row, column and box.",
            st,
        )
        w, h = p.wrap(self.col_w - size - 4, size)
        p.drawOn(c, tx, y + size - h)

    def _solution_label(self) -> str:
        day = self.ed.solution_day
        if day is None or day == self.ed.day - dt.timedelta(days=1):
            return "YESTERDAY'S SOLUTION"
        return f"{day:%A}'S SOLUTION".upper()

    def _stocks(self, c, x0: float, y0: float):
        quotes = self.ed.quotes or []
        w = self.col_w
        top = y0 + self.stocks_h - 2
        c.setStrokeColor(colors.black)
        c.setLineWidth(1.4)
        c.line(x0, top, x0 + w, top)
        c.setFont(self.f.sans_bold, self.fs + 2.6)
        c.drawString(x0, top - 9, self._plain(self.ed.markets_title.upper()))
        dates = [q.as_of for q in quotes if q.as_of]
        if dates:
            c.setFont(self.f.sans, self.fs - 0.6)
            c.setFillColor(GREY)
            days = int(self.cfg["stocks"].get("trend_days", 30))
            last = max(dates)
            c.drawRightString(x0 + w, top - 9, f"{last.day} {last:%b} · {days}-day trend")
            c.setFillColor(colors.black)

        big, small = self.fs + 0.8, self.fs - 1.2
        name_w = w * 0.40
        spark_x0, spark_x1 = x0 + w * 0.43, x0 + w * 0.69
        row_top = top - 14
        if not quotes:
            return
        for i, q in enumerate(quotes):
            if i:
                c.setStrokeColor(LIGHT)
                c.setLineWidth(0.3)
                c.line(x0, row_top + 2, x0 + w, row_top + 2)
                c.setStrokeColor(colors.black)
            c.setFont(self.f.sans_bold, big)
            c.drawString(x0, row_top - 9, self._fit(q.display, self.f.sans_bold, big, name_w))
            name = q.name if q.name not in (q.symbol, q.display) else ""
            stale = ""
            if q.ok and q.as_of and dates and q.as_of < max(dates):
                # Older than the date in the box's header (e.g. a fund priced late).
                stale = f"{q.as_of.day} {q.as_of:%b}"
            if name or stale:
                # Shorten the name, never the date.
                tail = (" · " if name and stale else "") + stale
                room = name_w - pdfmetrics.stringWidth(self._plain(tail), self.f.sans, small)
                sub = (self._fit(name, self.f.sans, small, room) if name else "") + self._plain(tail)
                c.setFont(self.f.sans, small)
                c.setFillColor(GREY)
                c.drawString(x0, row_top - 18, sub)
                c.setFillColor(colors.black)
            if not q.ok:
                c.setFont(self.f.serif_italic, self.fs)
                c.setFillColor(GREY)
                c.drawRightString(x0 + w, row_top - 9, "unavailable")
                c.setFillColor(colors.black)
            else:
                self._sparkline(c, q.closes, spark_x0, row_top - 22, spark_x1 - spark_x0, 17)
                c.setFont(self.f.sans_bold, big)
                c.drawRightString(x0 + w, row_top - 9, self._plain(q.price_text()))
                if q.change_pct is not None:
                    change = round(q.change_pct, 2)
                    pct = f"{'+' if change > 0 else '-' if change < 0 else ''}{abs(change):.2f}%"
                    c.setFont(self.f.sans, small + 0.4)
                    c.drawRightString(x0 + w, row_top - 18, pct)
                    if change:
                        tw = c.stringWidth(pct, self.f.sans, small + 0.4)
                        self._arrow(c, x0 + w - tw - 5, row_top - 17.5, change > 0)
            row_top -= self.row_h

    def _sparkline(self, c, values: list[float], x: float, y: float, w: float, h: float):
        if len(values) < 2:
            return
        lo, hi = min(values), max(values)
        span = (hi - lo) or 1.0
        pts = [(x + i * w / (len(values) - 1), y + (v - lo) / span * h) for i, v in enumerate(values)]
        # Dotted line at the starting price shows whether it is up or down over the period.
        c.setStrokeColor(LIGHT)
        c.setLineWidth(0.3)
        c.setDash(1, 1.5)
        c.line(x, pts[0][1], x + w, pts[0][1])
        c.setDash()
        c.setStrokeColor(colors.black)
        c.setLineWidth(0.7)
        path = c.beginPath()
        path.moveTo(*pts[0])
        for p in pts[1:]:
            path.lineTo(*p)
        c.drawPath(path, stroke=1, fill=0)
        c.circle(pts[-1][0], pts[-1][1], 0.9, stroke=0, fill=1)

    def _arrow(self, c, x: float, y: float, up: bool):
        s = 2.6
        path = c.beginPath()
        if up:
            path.moveTo(x - s, y)
            path.lineTo(x + s, y)
            path.lineTo(x, y + s * 1.6)
        else:
            path.moveTo(x - s, y + s * 1.6)
            path.lineTo(x + s, y + s * 1.6)
            path.lineTo(x, y)
        path.close()
        c.drawPath(path, stroke=0, fill=1)

    def _fit(self, text: str, font: str, size: float, max_w: float) -> str:
        text = self._plain(text)
        if pdfmetrics.stringWidth(text, font, size) <= max_w:
            return text
        while text and pdfmetrics.stringWidth(text + "…", font, size) > max_w:
            text = text[:-1]
        return text.rstrip() + "…"

    def _plain(self, text: str) -> str:
        if self.f.unicode:
            return text
        return unicodedata.normalize("NFKD", text).encode("cp1252", "ignore").decode("cp1252")


def _build(layout: _Layout, limits: list[int], summary_chars: int) -> tuple[bytes, int]:
    buf = io.BytesIO()
    doc = BaseDocTemplate(
        buf, pagesize=A4, leftMargin=MARGIN, rightMargin=MARGIN, topMargin=MARGIN,
        bottomMargin=MARGIN, title=layout.cfg["newspaper"]["title"],
        author="A4 News Bot", creator="A4 News Bot",
    )
    doc.addPageTemplates([PageTemplate(id="page", frames=layout.frames(), onPage=layout.draw_page)])
    doc.build(layout.flowables(limits, summary_chars))
    return buf.getvalue(), doc.page


def _fill(layout: _Layout, limits: list[int], summary_chars: int, pdf: bytes) -> tuple[bytes, int]:
    """Nothing had to be cut, so use the spare room for longer summaries.

    Longest that still fits wins (binary search, ~5 builds). Summaries the
    feed itself keeps short simply stay short.
    """
    longest = max((len(it.summary) for s in layout.ed.sections for it in s.items), default=0)
    lo, hi = summary_chars, min(longest, summary_chars * 3)
    while hi - lo > 20:
        mid = (lo + hi) // 2
        trial, pages = _build(layout, limits, mid)
        if pages <= 1:
            lo, pdf = mid, trial
        else:
            hi = mid
    return pdf, lo


def render_pdf(cfg: dict, edition: Edition) -> bytes:
    fonts = setup_fonts(cfg["newspaper"].get("fonts", "auto"))
    layout = _Layout(cfg, edition, fonts)
    paper = cfg["newspaper"]
    limits = [min(len(s.items), s.max_items) for s in edition.sections]
    summary_chars = int(paper.get("summary_chars", 260))

    for _ in range(500):
        pdf, pages = _build(layout, limits, summary_chars)
        if pages <= 1:
            if paper.get("fill_page", True) and summary_chars == int(paper.get("summary_chars", 260)):
                pdf, summary_chars = _fill(layout, limits, summary_chars, pdf)
            log.info("layout fits: items=%s summary_chars=%d", limits, summary_chars)
            return pdf
        if summary_chars > 140:
            summary_chars -= 30
            continue
        # Trim the longest section; on a tie trim the later (less important) one.
        idx = max(range(len(limits)), key=lambda i: (limits[i], i), default=None)
        if idx is None or limits[idx] == 0:
            break
        limits[idx] -= 1
    log.warning("could not fit content on one page; output has %d pages", pages)
    return pdf
