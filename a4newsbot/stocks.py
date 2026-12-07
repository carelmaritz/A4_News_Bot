"""Stock, index, currency and crypto prices for the "Markets" box.

Uses Yahoo Finance's public chart endpoint, which needs no API key and covers
almost every exchange. Symbols use Yahoo's format, e.g. ``AAPL``, ``^GSPC``
(S&P 500), ``VOD.L`` (London), ``NPN.JO`` (Johannesburg), ``SAP.DE``
(Frankfurt), ``BTC-USD`` (Bitcoin) or ``EURUSD=X`` (exchange rate).

This endpoint is unofficial and could change; if it fails, the box says
"unavailable" and the rest of the paper prints as normal.
"""

from __future__ import annotations

import datetime as dt
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

import requests

log = logging.getLogger(__name__)

HOSTS = ("https://query1.finance.yahoo.com", "https://query2.finance.yahoo.com")

CURRENCY_SYMBOLS = {
    "USD": "$", "EUR": "€", "GBP": "£", "JPY": "¥", "CNY": "¥", "INR": "₹",
    "ZAR": "R", "AUD": "A$", "CAD": "C$", "NZD": "NZ$", "CHF": "CHF ", "HKD": "HK$",
    "SEK": "kr ", "NOK": "kr ", "DKK": "kr ",
}


@dataclass
class Quote:
    symbol: str
    name: str
    price: float | None = None
    change_pct: float | None = None
    currency: str = ""
    closes: list[float] = field(default_factory=list)
    as_of: dt.date | None = None
    label: str = ""  # shown in bold instead of the symbol, e.g. "VGLS80A"

    @property
    def display(self) -> str:
        return self.label or self.symbol.lstrip("^")

    @property
    def ok(self) -> bool:
        return self.price is not None

    def price_text(self) -> str:
        if self.price is None:
            return "n/a"
        p = self.price
        if self.currency == "GBp":  # London prices are quoted in pence
            return f"{p:,.0f}p" if p >= 100 else f"{p:,.1f}p"
        decimals = 0 if p >= 10000 else 2 if p >= 1 else 4
        return CURRENCY_SYMBOLS.get(self.currency, "") + f"{p:,.{decimals}f}"


def _spec(entry: Any) -> tuple[str, str | None]:
    if isinstance(entry, dict):
        return str(entry["symbol"]), entry.get("name")
    return str(entry), None


def _label(entry: Any) -> str:
    return str(entry.get("label") or "") if isinstance(entry, dict) else ""


def parse_chart(data: dict, symbol: str, name: str | None = None) -> Quote:
    result = data["chart"]["result"][0]
    meta = result.get("meta", {})
    stamps = result.get("timestamp") or []
    raw = result["indicators"]["quote"][0].get("close") or []
    series = [(t, c) for t, c in zip(stamps, raw) if c is not None]
    closes = [c for _, c in series]

    def day(ts: int | None) -> dt.date | None:
        return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).date() if ts else None

    # Use whichever is newer: the headline price or the last daily close.
    # Yahoo's headline price for UK funds can lag the history by days.
    meta_price, meta_day = meta.get("regularMarketPrice"), day(meta.get("regularMarketTime"))
    last_day = day(series[-1][0]) if series else None
    if closes and (meta_price is None or meta_day is None or last_day > meta_day):
        price, as_of = closes[-1], last_day
        prev = closes[-2] if len(closes) >= 2 else meta.get("chartPreviousClose")
    elif closes and meta_day > last_day:
        # Today's price isn't in the daily history yet: compare with the last close.
        price, as_of, prev = meta_price, meta_day, closes[-1]
        closes = closes + [meta_price]
    else:
        # Same day (a market that's open: the headline price is the freshest).
        price, as_of = meta_price, meta_day
        prev = closes[-2] if len(closes) >= 2 else meta.get("chartPreviousClose")
    change = (price / prev - 1) * 100 if price is not None and prev else None

    return Quote(
        symbol=symbol,
        name=name or meta.get("shortName") or meta.get("longName") or symbol,
        price=price,
        change_pct=change,
        currency=meta.get("currency") or "",
        closes=closes,
        as_of=as_of,
    )


def fetch_quote(entry: Any, cfg: dict) -> Quote:
    symbol, name = _spec(entry)
    days = int(cfg["stocks"].get("trend_days", 30))
    rng = "1mo" if days <= 31 else "3mo" if days <= 92 else "6mo"
    params = {"range": rng, "interval": "1d"}
    headers = {"User-Agent": cfg["http"]["user_agent"], "Accept": "application/json"}
    for host in HOSTS:
        try:
            resp = requests.get(
                f"{host}/v8/finance/chart/{requests.utils.quote(symbol)}",
                params=params, headers=headers, timeout=cfg["http"]["timeout"],
            )
            resp.raise_for_status()
            quote = parse_chart(resp.json(), symbol, name)
            quote.closes = quote.closes[-days:]
            quote.label = _label(entry)
            return quote
        except (requests.RequestException, KeyError, IndexError, TypeError, ValueError) as exc:
            log.warning("quote failed for %s via %s: %s", symbol, host, exc)
    return Quote(symbol=symbol, name=name or symbol, label=_label(entry))


def fetch_quotes(cfg: dict) -> list[Quote] | None:
    scfg = cfg["stocks"]
    if not scfg.get("enabled") or not scfg.get("symbols"):
        return None
    with ThreadPoolExecutor(max_workers=6) as pool:
        return list(pool.map(lambda s: fetch_quote(s, cfg), scfg["symbols"]))
