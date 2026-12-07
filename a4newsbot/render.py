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
    sources: list[str] = field(default_factory=list)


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
        meta_bits = [b for b in (it.source, _age(it.published, self.ed.generated_at)) if b]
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
            reserve = 0
            if i == 0:
                reserve = self.sudoku_h
            elif i == 1:
                reserve = self.mini_h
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
        if self.ed.puzzle:
            self._sudoku(c)
        if self.mini_h:
            self._mini_solution(c)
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

    def _sudoku(self, c):
        size = self.sudoku_size
        x = MARGIN + (self.col_w - size) / 2
        y = self.body_bottom + 4
        c.setLineWidth(1.4)
        c.line(MARGIN, y + size + 13, MARGIN + self.col_w, y + size + 13)
        c.setFont(self.f.sans_bold, self.fs + 2.6)
        c.drawString(MARGIN, y + size + 4, "SUDOKU")
        c.setFont(self.f.sans, self.fs - 0.6)
        c.setFillColor(GREY)
        c.drawRightString(MARGIN + self.col_w, y + size + 4, self.ed.difficulty.capitalize())
        c.setFillColor(colors.black)
        self._grid(c, self.ed.puzzle, x, y, size, size / 9 * 0.62, self.f.sans_bold, 0.35, 1.3)

    def _mini_solution(self, c):
        size = self.mini_size
        x0 = MARGIN + self.col_w + GUTTER
        y = self.body_bottom + 4
        c.setLineWidth(0.6)
        c.line(x0, y + size + 10, x0 + self.col_w, y + size + 10)
        c.setFont(self.f.sans_bold, self.fs - 1)
        c.drawString(x0, y + size + 3, "YESTERDAY'S SOLUTION")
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


def render_pdf(cfg: dict, edition: Edition) -> bytes:
    fonts = setup_fonts(cfg["newspaper"].get("fonts", "auto"))
    layout = _Layout(cfg, edition, fonts)
    paper = cfg["newspaper"]
    limits = [min(len(s.items), s.max_items) for s in edition.sections]
    summary_chars = int(paper.get("summary_chars", 260))

    for _ in range(500):
        pdf, pages = _build(layout, limits, summary_chars)
        if pages <= 1:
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
