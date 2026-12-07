"""Made-up feeds used by the tests and by the preview renderer."""

from __future__ import annotations

import datetime as dt
from email.utils import format_datetime
from urllib.parse import unquote as requests_unquote
from xml.sax.saxutils import escape

LOREM = (
    "Officials said the decision followed weeks of talks and would take effect early next "
    "year, although critics warned that the timetable was ambitious and details remained "
    "unclear. Further announcements are expected later this week."
)

STORIES = {
    "https://example.com/world.xml": ("World Wire", [
        "Leaders agree framework for new climate finance fund after marathon summit",
        "Central bank holds interest rates steady as inflation eases for third month",
        "Rescue teams reach remote villages cut off by landslides",
        "Parliament approves budget after late-night vote",
        "Shipping firms reroute vessels as tensions rise in key strait",
        "Historic peace talks resume in neutral capital",
        "Record turnout reported in regional elections",
        "Space agency confirms date for crewed lunar flyby",
    ]),
    "https://example.com/tech.xml": ("Tech Daily", [
        "Open-weight AI model matches commercial rivals on coding benchmarks",
        "Major browser ships passkeys by default for all users",
        "Chipmaker unveils low-power processor aimed at on-device AI",
        "Regulators publish draft rules for AI systems in hiring",
        "Critical router vulnerability patched; owners urged to update firmware",
        "Cloud provider outage disrupts thousands of websites for three hours",
        "New programming language release focuses on memory safety",
        "Researchers show AI agents can automate routine IT helpdesk tickets",
    ]),
    "https://example.com/local.xml": ("Local Herald", [
        "Planned power outage for maintenance in northern suburbs on Thursday",
        "Water supply restored after main burst; boil water notice lifted",
        "Energy bills set to rise 6% from January, regulator confirms",
        "Supermarket issues recall of peanut butter over contamination fears",
        "Storm warning issued as forecasters predict 90 km/h gusts",
        "Council opens new library extension",
        "Phishing scam impersonating parcel couriers spreads by text message",
        "Fuel prices drop for the second month running",
        "Local football club wins cup final",
    ]),
}


def rss(url: str, now: dt.datetime | None = None) -> str:
    now = now or dt.datetime.now(dt.timezone.utc)
    title, heads = STORIES[url]
    items = []
    for i, h in enumerate(heads):
        pub = format_datetime(now - dt.timedelta(hours=i * 2 + 1))
        items.append(
            f"<item><title>{escape(h)}</title><link>{url}#{i}</link>"
            f"<description>&lt;p&gt;{escape(LOREM)}&lt;/p&gt;</description>"
            f"<pubDate>{pub}</pubDate></item>"
        )
    return (
        '<?xml version="1.0"?><rss version="2.0"><channel>'
        f"<title>{title} - Latest</title><link>{url}</link>{''.join(items)}</channel></rss>"
    )


WEATHER_JSON = {
    "daily": {
        "time": ["2026-12-07", "2026-12-08"],
        "weather_code": [61, 3],
        "temperature_2m_max": [7.2, 6.0],
        "temperature_2m_min": [1.4, -1.8],
        "precipitation_sum": [4.2, 0.0],
        "precipitation_probability_max": [70, 10],
        "wind_gusts_10m_max": [72.0, 30.0],
        "uv_index_max": [1.0, 1.2],
        "sunrise": ["2026-12-07T07:51", "2026-12-08T07:52"],
        "sunset": ["2026-12-07T15:52", "2026-12-08T15:52"],
    }
}


def yahoo_chart(symbol: str) -> dict:
    """A fake Yahoo Finance chart response with a gentle random walk."""
    import random

    rng = random.Random(symbol)
    base = {"AAPL": 231.4, "^GSPC": 6050.0, "VOD.L": 72.5}.get(symbol, 100.0)
    closes, price = [], base
    for _ in range(22):
        price *= 1 + rng.uniform(-0.02, 0.021)
        closes.append(round(price, 2))
    closes[5] = None  # Yahoo sometimes has gaps
    start = 1_762_000_000
    return {"chart": {"result": [{
        "meta": {
            "currency": "GBp" if symbol.endswith(".L") else "USD",
            "symbol": symbol,
            "regularMarketPrice": closes[-1],
            "regularMarketTime": start + 21 * 86400,
            "shortName": {"AAPL": "Apple Inc.", "VOD.L": "Vodafone Group Plc"}.get(symbol),
        },
        "timestamp": [start + i * 86400 for i in range(22)],
        "indicators": {"quote": [{"close": closes}]},
    }], "error": None}}


def sample_config(tmp_dir: str = "output") -> dict:
    from a4newsbot.config import normalise

    return normalise({
        "newspaper": {"timezone": "Europe/London"},
        "weather": {"enabled": True, "location_name": "Hometown", "latitude": 51.5, "longitude": -0.1},
        "sections": [
            {"title": "Top headlines", "max_items": 7, "feeds": ["https://example.com/world.xml"]},
            {"title": "AI & IT", "max_items": 7, "feeds": ["https://example.com/tech.xml"]},
            {
                "title": "Household resilience", "max_items": 6, "weather_alerts": True,
                "feeds": ["https://example.com/local.xml", "https://example.com/tech.xml"],
                "include_keywords": [
                    "power outage*", "water supply", "boil water", "energy bill*", "recall*",
                    "storm*", "scam*", "phishing", "fuel price*", "router", "outage*",
                ],
                "exclude_keywords": ["football"],
            },
        ],
        "stocks": {"enabled": True, "symbols": [
            {"symbol": "^GSPC", "name": "S&P 500"}, "AAPL", "VOD.L",
        ]},
        "output": {"dir": tmp_dir},
    })


class FakeResponse:
    def __init__(self, content=b"", json_data=None, status=200):
        self.content = content if isinstance(content, bytes) else content.encode()
        self._json = json_data
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(str(self.status_code))

    def json(self):
        return self._json


def fake_get(url, *args, **kwargs):
    if "open-meteo" in url:
        return FakeResponse(json_data=WEATHER_JSON)
    if "finance.yahoo.com" in url:
        symbol = requests_unquote(url.rsplit("/", 1)[-1])
        return FakeResponse(json_data=yahoo_chart(symbol))
    if url in STORIES:
        return FakeResponse(rss(url))
    return FakeResponse(status=404)
