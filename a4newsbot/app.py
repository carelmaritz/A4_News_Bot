"""Putting it together: build an edition, save it, print it, and schedule it."""

from __future__ import annotations

import datetime as dt
import logging
import signal
import sys
import tempfile
import time
from pathlib import Path
from zoneinfo import ZoneInfo

from . import sudoku
from .fetch import Section, gather_sections
from .printers import deliver
from .render import Edition, render_pdf
from .stocks import fetch_quotes
from .weather import fetch_weather

log = logging.getLogger(__name__)

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def local_now(cfg: dict) -> dt.datetime:
    return dt.datetime.now(ZoneInfo(cfg["newspaper"]["timezone"]))


def make_edition(cfg: dict, now: dt.datetime | None = None) -> Edition:
    now = now or local_now(cfg)
    sections = gather_sections(cfg, now.astimezone(dt.timezone.utc))
    weather = fetch_weather(cfg)

    if weather and weather.alerts:
        targets = [s for s, sc in zip(sections, cfg["sections"]) if sc.get("weather_alerts")]
        if targets:
            targets[0].notes.extend(weather.alerts)
        else:
            sections.insert(0, Section("Weather alerts", [], 0, False, list(weather.alerts)))

    sources = []
    for s in sections:
        for it in s.items:
            if it.source not in sources:
                sources.append(it.source)

    puzzle = solution_y = None
    sc = cfg["sudoku"]
    if sc["enabled"]:
        puzzle, _ = sudoku.for_date(now.date(), sc["difficulty"])
        if sc.get("show_yesterdays_solution", True):
            _, solution_y = sudoku.for_date(now.date() - dt.timedelta(days=1), sc["difficulty"])

    return Edition(
        day=now.date(), generated_at=now, sections=sections, weather=weather,
        puzzle=puzzle, difficulty=sc["difficulty"], yesterday_solution=solution_y,
        sources=sources,
        quotes=fetch_quotes(cfg),
        markets_title=cfg["stocks"].get("title") or "Markets",
    )


def output_dir(cfg: dict) -> Path:
    d = Path(cfg["output"]["dir"])
    try:
        d.mkdir(parents=True, exist_ok=True)
        return d
    except OSError:
        fallback = Path(tempfile.gettempdir()) / "a4newsbot"
        log.warning("cannot write to %s, using %s instead", d, fallback.resolve())
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def cleanup(directory: Path, keep_days: int) -> None:
    if not keep_days or keep_days <= 0:
        return
    cutoff = time.time() - keep_days * 86400
    for f in directory.glob("a4news-*.pdf"):
        if f.stat().st_mtime < cutoff:
            f.unlink(missing_ok=True)


def run_once(cfg: dict, do_print: bool = True, out_file: str | None = None) -> Path:
    now = local_now(cfg)
    edition = make_edition(cfg, now)
    pdf = render_pdf(cfg, edition)
    if out_file:
        path = Path(out_file)
        path.parent.mkdir(parents=True, exist_ok=True)
    else:
        directory = output_dir(cfg)
        path = directory / f"a4news-{now:%Y-%m-%d-%H%M}.pdf"
        cleanup(directory, cfg["output"].get("keep_days", 14))
    path.write_bytes(pdf)
    log.info("saved %s (%d bytes)", path, len(pdf))
    if do_print:
        deliver(pdf, path, cfg)
    return path


def next_run(cfg: dict, now: dt.datetime) -> dt.datetime:
    sched = cfg["schedule"]
    days = set(sched["days"])
    for offset in range(8):
        day = now.date() + dt.timedelta(days=offset)
        if DAYS[day.weekday()] not in days:
            continue
        for t in sorted(sched["times"], key=lambda s: tuple(map(int, s.split(":")))):
            hh, mm = map(int, t.split(":"))
            candidate = dt.datetime.combine(day, dt.time(hh, mm), tzinfo=now.tzinfo)
            if candidate > now:
                return candidate
    raise ValueError("schedule has no valid days")


def _stop(signum, frame):  # pragma: no cover - signal handler
    log.info("received signal %s, exiting", signum)
    sys.exit(0)


def run_forever(cfg: dict) -> None:
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    if cfg["schedule"].get("run_on_start"):
        _safe_run(cfg)
    while True:
        now = local_now(cfg)
        target = next_run(cfg, now)
        log.info("next edition at %s", target.isoformat(timespec="minutes"))
        # Sleep in short steps so clock changes (DST, NTP, suspend) are handled.
        while (remaining := (target - local_now(cfg)).total_seconds()) > 0:
            time.sleep(min(remaining, 60))
        _safe_run(cfg)


def _safe_run(cfg: dict) -> None:
    try:
        run_once(cfg)
    except Exception:  # keep the daemon alive; tomorrow is another day
        log.exception("edition failed")
