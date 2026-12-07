"""Configuration loading.

Configuration lives in a single YAML file (see ``config.example.yaml``).
Any string value may reference environment variables as ``${NAME}`` or
``${NAME:-default}`` so secrets (SMTP passwords etc.) never need to be
written into the file itself.
"""

from __future__ import annotations

import copy
import os
import re
from pathlib import Path
from typing import Any

import yaml

DEFAULT_CONFIG_PATHS = (
    "/config/config.yaml",
    "config.yaml",
)

DEFAULTS: dict[str, Any] = {
    "newspaper": {
        "title": "The Daily Page",
        "subtitle": "News that fits on one sheet of paper",
        "timezone": "UTC",
        "date_format": "%A, %-d %B %Y",
        "columns": 3,
        "font_size": 7.6,
        "show_summaries": True,
        "summary_chars": 260,
        "max_age_hours": 36,
        "fonts": "auto",
    },
    "schedule": {
        "times": ["06:30"],
        "days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
        "run_on_start": False,
    },
    "weather": {
        "enabled": False,
        "location_name": "",
        "latitude": None,
        "longitude": None,
        "units": "metric",
        "alerts": {
            "heat_c": 32,
            "frost_c": 0,
            "gust_kmh": 65,
            "rain_mm": 25,
            "uv_index": 8,
        },
    },
    "sections": [],
    "sudoku": {
        "enabled": True,
        "difficulty": "medium",
        "show_yesterdays_solution": True,
    },
    "stocks": {
        "enabled": False,
        "title": "Markets",
        "symbols": [],
        "trend_days": 30,
    },
    "printer": {
        "backend": "file",
        "copies": 1,
        "cups": {"printer": "", "server": "", "options": {}},
        "ipp": {"uri": "", "verify_tls": False, "sides": "one-sided", "color": False},
        "email": {
            "to": "",
            "from": "",
            "smtp_host": "",
            "smtp_port": 587,
            "username": "",
            "password": "",
            "starttls": True,
            "subject": "Daily newspaper",
        },
    },
    "output": {
        "dir": "/output",
        "keep_days": 14,
    },
    "http": {
        "timeout": 15,
        "user_agent": "A4NewsBot/0.1 (+https://github.com/carelmaritz/A4_News_Bot)",
    },
}

SECTION_DEFAULTS: dict[str, Any] = {
    "title": "News",
    "feeds": [],
    "max_items": 6,
    "include_keywords": [],
    "exclude_keywords": [],
    "show_summaries": None,  # None -> inherit newspaper.show_summaries
    "max_age_hours": None,  # None -> inherit newspaper.max_age_hours
    "weather_alerts": False,  # show weather-based alerts at the top of this section
}

_ENV_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


class ConfigError(ValueError):
    pass


def _expand_env(value: Any) -> Any:
    if isinstance(value, str):
        return _ENV_RE.sub(lambda m: os.environ.get(m.group(1), m.group(2) or ""), value)
    if isinstance(value, list):
        return [_expand_env(v) for v in value]
    if isinstance(value, dict):
        return {k: _expand_env(v) for k, v in value.items()}
    return value


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, val in (override or {}).items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], val)
        else:
            out[key] = val
    return out


def find_config_path(explicit: str | None = None) -> Path:
    candidates = [explicit, os.environ.get("A4NB_CONFIG"), *DEFAULT_CONFIG_PATHS]
    for c in candidates:
        if c and Path(c).is_file():
            return Path(c)
    raise ConfigError(
        "No config file found. Copy config.example.yaml to config.yaml "
        "or point A4NB_CONFIG / --config at your file."
    )


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    cfg_path = find_config_path(str(path) if path else None)
    with open(cfg_path, encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}
    if not isinstance(raw, dict):
        raise ConfigError(f"{cfg_path}: top level must be a mapping")
    return normalise(_expand_env(raw))


def normalise(raw: dict[str, Any]) -> dict[str, Any]:
    cfg = _merge(DEFAULTS, raw)

    # Environment overrides that are handy in docker-compose.
    if os.environ.get("A4NB_PRINTER_BACKEND"):
        cfg["printer"]["backend"] = os.environ["A4NB_PRINTER_BACKEND"]
    if os.environ.get("A4NB_OUTPUT_DIR"):
        cfg["output"]["dir"] = os.environ["A4NB_OUTPUT_DIR"]

    sections = []
    for i, sec in enumerate(cfg.get("sections") or []):
        if not isinstance(sec, dict):
            raise ConfigError(f"sections[{i}] must be a mapping")
        s = _merge(SECTION_DEFAULTS, sec)
        if isinstance(s["feeds"], str):
            s["feeds"] = [s["feeds"]]
        if not s["feeds"]:
            raise ConfigError(f"section '{s['title']}' has no feeds")
        s["include_keywords"] = [str(k) for k in s["include_keywords"] or []]
        s["exclude_keywords"] = [str(k) for k in s["exclude_keywords"] or []]
        sections.append(s)
    cfg["sections"] = sections

    sched = cfg["schedule"]
    if isinstance(sched["times"], str):
        sched["times"] = [sched["times"]]
    for t in sched["times"]:
        if not re.fullmatch(r"\d{1,2}:\d{2}", str(t)):
            raise ConfigError(f"schedule time '{t}' must look like HH:MM")
    sched["days"] = [str(d)[:3].lower() for d in sched["days"]]

    backend = cfg["printer"]["backend"]
    if backend not in ("file", "none", "cups", "ipp", "email"):
        raise ConfigError(f"unknown printer backend '{backend}'")

    w = cfg["weather"]
    if w["enabled"] and (w["latitude"] is None or w["longitude"] is None):
        raise ConfigError("weather.enabled needs latitude and longitude")

    st = cfg["stocks"]
    if isinstance(st["symbols"], str):
        st["symbols"] = [st["symbols"]]
    for i, sym in enumerate(st["symbols"] or []):
        if isinstance(sym, dict) and "symbol" not in sym:
            raise ConfigError(f"stocks.symbols[{i}] needs a 'symbol'")
    if len(st["symbols"] or []) > 6:
        raise ConfigError("stocks.symbols: at most 6 fit in the box")

    if cfg["sudoku"]["difficulty"] not in ("easy", "medium", "hard"):
        raise ConfigError("sudoku.difficulty must be easy, medium or hard")
    return cfg
