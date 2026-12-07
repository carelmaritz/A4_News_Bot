"""Command line interface: ``python -m a4newsbot <command>``."""

from __future__ import annotations

import argparse
import datetime as dt
import logging
import os
import sys

from . import __version__
from .app import local_now, run_forever, run_once
from .config import ConfigError, load_config
from .fetch import fetch_feed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="a4newsbot", description="Print a one-page A4 newspaper.")
    parser.add_argument("--config", "-c", help="path to config.yaml (or set A4NB_CONFIG)")
    parser.add_argument("--verbose", "-v", action="store_true")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("run", help="run on the configured schedule (default)")
    once = sub.add_parser("once", help="make one edition now")
    once.add_argument("--no-print", action="store_true", help="only save the PDF")
    once.add_argument("--output", "-o", help="write the PDF to this path")
    sub.add_parser("check", help="validate the config and test every feed")

    args = parser.parse_args(argv)
    level = logging.DEBUG if args.verbose else getattr(logging, os.environ.get("LOG_LEVEL", "INFO").upper(), logging.INFO)
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    try:
        cfg = load_config(args.config)
    except (ConfigError, OSError) as exc:
        logging.error("%s", exc)
        return 2

    command = args.command or "run"
    if command == "once":
        path = run_once(cfg, do_print=not args.no_print, out_file=args.output)
        print(path)
    elif command == "check":
        return check(cfg)
    else:
        run_forever(cfg)
    return 0


def check(cfg: dict) -> int:
    now = local_now(cfg)
    print(f"Config OK. Local time {now:%Y-%m-%d %H:%M %Z}; printer backend: {cfg['printer']['backend']}")
    bad = 0
    for s in cfg["sections"]:
        print(f"\n[{s['title']}]")
        for f in s["feeds"]:
            items = fetch_feed(f, cfg["http"])
            fresh = [i for i in items if i.published and now - i.published < dt.timedelta(hours=48)]
            status = "OK " if items else "ERR"
            bad += not items
            url = f["url"] if isinstance(f, dict) else f
            print(f"  {status} {len(items):3d} items ({len(fresh)} in last 48h)  {url}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
