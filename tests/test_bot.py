import datetime as dt
import io
import struct
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from zoneinfo import ZoneInfo

import pytest
from pypdf import PdfReader

from a4newsbot import app, fetch, printers, stocks, sudoku, weather
from a4newsbot.config import ConfigError, load_config, normalise
from a4newsbot.render import render_pdf

from sample_data import WEATHER_JSON, fake_get, sample_config, yahoo_chart


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setattr(fetch.requests, "get", fake_get)
    monkeypatch.setattr(weather.requests, "get", fake_get)
    monkeypatch.setattr(stocks.requests, "get", fake_get)


# ---- sudoku ---------------------------------------------------------------

@pytest.mark.parametrize("difficulty", ["easy", "medium", "hard"])
def test_sudoku_unique_and_valid(difficulty):
    puzzle, solution = sudoku.for_date(dt.date(2026, 12, 7), difficulty)
    assert sudoku.is_valid_solution(solution)
    assert sudoku.count_solutions([r[:] for r in puzzle]) == 1
    for r in range(9):
        for c in range(9):
            assert puzzle[r][c] in (0, solution[r][c])


def test_sudoku_is_deterministic_per_day():
    a = sudoku.for_date(dt.date(2026, 1, 1))
    assert a == sudoku.for_date(dt.date(2026, 1, 1))
    assert a != sudoku.for_date(dt.date(2026, 1, 2))


# ---- config ---------------------------------------------------------------

def test_example_config_loads():
    cfg = load_config("config.example.yaml")
    assert len(cfg["sections"]) == 3
    assert cfg["printer"]["backend"] == "file"


def test_env_expansion(monkeypatch, tmp_path):
    monkeypatch.setenv("MY_PW", "s3cret")
    p = tmp_path / "c.yaml"
    p.write_text(
        "sections: [{title: X, feeds: [http://x]}]\n"
        "printer: {email: {password: '${MY_PW}', from: '${NOPE:-me@x}'}}\n"
    )
    cfg = load_config(p)
    assert cfg["printer"]["email"]["password"] == "s3cret"
    assert cfg["printer"]["email"]["from"] == "me@x"


def test_bad_config_rejected():
    with pytest.raises(ConfigError):
        normalise({"sections": [{"title": "x"}]})
    with pytest.raises(ConfigError):
        normalise({"printer": {"backend": "fax"}})
    with pytest.raises(ConfigError):
        normalise({"schedule": {"times": ["7am"]}})


# ---- selection --------------------------------------------------------------

def test_keyword_filter_and_dedupe():
    cfg = sample_config()
    now = dt.datetime.now(dt.timezone.utc)
    sections = fetch.gather_sections(cfg, now)
    top, tech, res = sections
    assert len(top.items) == 7
    titles = [i.title for i in res.items]
    assert all("football" not in t.lower() for t in titles)
    assert any("power outage" in t.lower() for t in titles)
    # Tech stories already used in "AI & IT" must not repeat in resilience.
    tech_titles = {i.title for i in tech.items}
    assert not tech_titles & set(titles)


def test_wildcard_keyword():
    pat = fetch.keyword_pattern(["flood*", "grid"])
    assert pat.search("Flooding expected")
    assert pat.search("national grid strain")
    assert not pat.search("gridlock downtown")


def test_old_items_dropped():
    item = fetch.NewsItem("Old", "l", "", "s", dt.datetime(2020, 1, 1, tzinfo=dt.timezone.utc), "f")
    out = fetch.select_items([item], {}, dt.datetime.now(dt.timezone.utc), 36, set())
    assert out == []


# ---- weather ----------------------------------------------------------------

def test_weather_alerts():
    w = weather.summarise(WEATHER_JSON, {"location_name": "Town", "alerts": {}})
    assert w.line.startswith("Town: Light rain")
    assert any(a.startswith("Frost") for a in w.alerts)
    assert any(a.startswith("Wind") for a in w.alerts)


# ---- stocks -----------------------------------------------------------------

def test_parse_chart():
    q = stocks.parse_chart(yahoo_chart("AAPL"), "AAPL")
    assert q.ok and q.name == "Apple Inc." and q.currency == "USD"
    assert len(q.closes) == 21  # the gap was skipped
    assert q.change_pct == pytest.approx((q.closes[-1] / q.closes[-2] - 1) * 100)
    assert q.price_text().startswith("$")


def test_price_formats():
    assert stocks.Quote("VOD.L", "Vodafone", 72.46, currency="GBp").price_text() == "72.5p"
    assert stocks.Quote("^GSPC", "S&P", 6050.12, currency="USD").price_text() == "$6,050.12"
    assert stocks.Quote("BTC-USD", "BTC", 98765.4, currency="USD").price_text() == "$98,765"
    assert stocks.Quote("X", "X").price_text() == "n/a"


def test_failed_quote_is_marked_unavailable(monkeypatch):
    cfg = sample_config()
    cfg["stocks"]["symbols"] = ["NOPE"]
    monkeypatch.setattr(stocks.requests, "get", lambda *a, **k: (_ for _ in ()).throw(
        stocks.requests.ConnectionError("down")))
    (q,) = stocks.fetch_quotes(cfg)
    assert q.symbol == "NOPE" and not q.ok


def test_stocks_config_limits():
    with pytest.raises(ConfigError):
        normalise({"stocks": {"symbols": [{"name": "no symbol"}]}})
    with pytest.raises(ConfigError):
        normalise({"stocks": {"symbols": list("ABCDEFG")}})


# ---- rendering --------------------------------------------------------------

def _pages(pdf: bytes) -> int:
    return len(PdfReader(io.BytesIO(pdf)).pages)


def test_render_fits_one_page(tmp_path):
    cfg = sample_config(str(tmp_path))
    edition = app.make_edition(cfg)
    pdf = render_pdf(cfg, edition)
    assert pdf.startswith(b"%PDF")
    assert _pages(pdf) == 1
    text = PdfReader(io.BytesIO(pdf)).pages[0].extract_text()
    assert "SUDOKU" in text and "HOUSEHOLD RESILIENCE" in text
    assert "Frost" in text  # weather alert landed in the resilience section
    assert "MARKETS" in text and "AAPL" in text and "S&P 500" in text


@pytest.mark.parametrize("columns", [1, 2, 3])
def test_render_any_column_count(tmp_path, columns):
    cfg = sample_config(str(tmp_path))
    cfg["newspaper"]["columns"] = columns
    assert _pages(render_pdf(cfg, app.make_edition(cfg))) == 1


def test_render_shrinks_when_overfull(tmp_path):
    cfg = sample_config(str(tmp_path))
    for s in cfg["sections"]:
        s["max_items"] = 50
    cfg["newspaper"]["font_size"] = 9.5
    pdf = render_pdf(cfg, app.make_edition(cfg))
    assert _pages(pdf) == 1


def test_render_builtin_fonts(tmp_path):
    cfg = sample_config(str(tmp_path))
    cfg["newspaper"]["fonts"] = "builtin"
    edition = app.make_edition(cfg)
    edition.sections[0].items[0].title = "Ünïcode “quotes” — and 漢字 survive"
    assert _pages(render_pdf(cfg, edition)) == 1


def test_run_once_writes_file(tmp_path):
    cfg = sample_config(str(tmp_path))
    path = app.run_once(cfg, do_print=True)  # backend "file": no printing
    assert path.exists() and path.parent == tmp_path


# ---- scheduling ---------------------------------------------------------------

def test_next_run():
    cfg = normalise({"schedule": {"times": ["06:30", "18:00"], "days": ["mon", "wed"]}})
    tz = ZoneInfo("Europe/London")
    mon_7am = dt.datetime(2026, 12, 7, 7, 0, tzinfo=tz)  # a Monday
    assert app.next_run(cfg, mon_7am) == dt.datetime(2026, 12, 7, 18, 0, tzinfo=tz)
    mon_7pm = dt.datetime(2026, 12, 7, 19, 0, tzinfo=tz)
    assert app.next_run(cfg, mon_7pm) == dt.datetime(2026, 12, 9, 6, 30, tzinfo=tz)


# ---- printing ---------------------------------------------------------------

def test_ipp_url():
    assert printers.ipp_http_url("ipp://10.0.0.5/ipp/print") == "http://10.0.0.5:631/ipp/print"
    assert printers.ipp_http_url("ipps://printer.local:443/x") == "https://printer.local:443/x"


def test_ipp_print_job_against_fake_printer(monkeypatch):
    received = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            received["body"] = body
            received["ctype"] = self.headers["Content-Type"]
            version, op, req_id = struct.unpack(">HHI", body[:8])
            received["op"] = op
            resp = struct.pack(">HHI", version, 0x0000, req_id) + b"\x01\x03"
            self.send_response(200)
            self.send_header("Content-Type", "application/ipp")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.handle_request, daemon=True).start()
    monkeypatch.delenv("HTTP_PROXY", raising=False)
    monkeypatch.delenv("http_proxy", raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    cfg = normalise({"printer": {"backend": "ipp", "ipp": {"uri": f"ipp://127.0.0.1:{server.server_port}/ipp/print"}}})
    printers.print_ipp(b"%PDF-1.4 test", "job", cfg)
    server.server_close()

    assert received["ctype"] == "application/ipp"
    assert received["op"] == printers.OP_PRINT_JOB
    assert b"application/pdf" in received["body"]
    assert received["body"].endswith(b"%PDF-1.4 test")
