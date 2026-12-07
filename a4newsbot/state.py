"""A little memory between editions, kept as ``state.json`` in the output folder.

It remembers:

* when each story without a date was first seen, so it ages out like the rest;
* which sudoku difficulty was printed each day, so the next edition prints the
  solution to the puzzle people actually got.

Losing the file is harmless: the bot just starts remembering again.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
from pathlib import Path

log = logging.getLogger(__name__)

KEEP_DAYS = 30


class State:
    def __init__(self, path: Path | None = None):
        self.path = path
        self.first_seen: dict[str, str] = {}
        self.puzzles: dict[str, str] = {}  # ISO date -> difficulty
        if path and path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                self.first_seen = dict(data.get("first_seen") or {})
                self.puzzles = dict(data.get("puzzles") or {})
            except (OSError, ValueError, TypeError) as exc:
                log.warning("ignoring unreadable %s (%s)", path, exc)

    def prune(self, now: dt.datetime) -> None:
        cutoff = now - dt.timedelta(days=KEEP_DAYS)
        keep = {}
        for key, when in self.first_seen.items():
            try:
                if dt.datetime.fromisoformat(when) >= cutoff:
                    keep[key] = when
            except ValueError:
                pass
        self.first_seen = keep
        day_cutoff = cutoff.date().isoformat()
        self.puzzles = {d: v for d, v in self.puzzles.items() if d >= day_cutoff}

    def save(self) -> None:
        if not self.path:
            return
        tmp = self.path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps({"first_seen": self.first_seen, "puzzles": self.puzzles},
                                      indent=1, sort_keys=True), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as exc:
            log.warning("could not save %s (%s)", self.path, exc)
