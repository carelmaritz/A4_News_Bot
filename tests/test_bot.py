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
    with pytest.raises(ConfigError):
        normalise({"schedule": {"times": ["25:00"]}})
    with pytest.raises(ConfigError, match="quotes"):
        normalise({"schedule": {"times": [390]}})  # what YAML makes of unquoted 06:30
    with pytest.raises(ConfigError):
        normalise({"schedule": {"days": ["funday"]}})
    with pytest.raises(ConfigError):
        normalise({"schedule": {"days": []}})
    with pytest.raises(ConfigError):
        normalise({"sections": [{"title": "x", "feeds": ["u"], "include_keywords": ["re:("]}]})


def test_schedule_is_normalised():
    cfg = normalise({"schedule": {"times": ["18:00", "6:30"], "days": ["Monday", "TUE"]}})
    assert cfg["schedule"]["times"] == ["06:30", "18:00"]
    assert cfg["schedule"]["days"] == ["mon", "tue"]


def test_unknown_settings_are_reported(caplog):
    normalise({"newspaper": {"titel": "x"}, "sections": [{"title": "s", "feeds": ["u"], "max_item": 3}],
               "printer": {"cups": {"options": {"fit-to-page": "true"}}}})
    msgs = " ".join(r.getMessage() for r in caplog.records)
    assert "newspaper.titel" in msgs and "sections[0].max_item" in msgs
    assert "fit-to-page" not in msgs  # free-form options aren't flagged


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
    out = fetch.select_items([item], {}, dt.datetime.now(dt.timezone.utc), 36)
    assert out == []


def _item(title, link="", summary="", source="s", feed="f", published=None):
    return fetch.NewsItem(title, link, summary, source, published, feed)


def test_near_duplicate_headlines_are_dropped():
    now = dt.datetime.now(dt.timezone.utc)
    items = [
        _item("Tesla and SpaceX call off a merger — at least for now", "a"),
        _item("Tesla, SpaceX call off merger over disagreements on valuation", "b"),
        _item("UK to provide more Storm Shadow missiles to Ukraine, as Zelenskyy meets "
              "with Burnham and Prince of Wales – UK politics live", "c"),
        _item("UK to provide more Storm Shadow missiles to Ukraine as Zelensky meets PM "
              "and Prince William", "d"),
        # Similar topic, different story: must survive.
        _item("Bank of England holds interest rates", "e"),
        _item("US Federal Reserve holds interest rates", "f"),
    ]
    out = fetch.select_items(items, {}, now, 0)
    assert [i.link for i in out] == ["a", "c", "e", "f"]


def test_keywords_ignore_hyphenated_words_and_support_regex():
    pat = fetch.keyword_pattern(["grid", "storm*"])
    assert not pat.search("my off-grid Christmas")
    assert pat.search("grid-scale batteries")
    assert pat.search("Storms ahead")
    live = fetch.keyword_pattern(["re:\\blive$"])
    assert live.search("Election results – live")
    assert not live.search("Live music returns to the park")
    with pytest.raises(ValueError):
        fetch.keyword_pattern(["re:(unclosed"])


def test_live_blogs_excluded_by_headline_only():
    now = dt.datetime.now(dt.timezone.utc)
    items = [_item("Budget day – live", "a"), _item("Budget passes", "b", "Watch it live on our site.")]
    out = fetch.select_items(items, {"exclude_keywords": ["re:\\blive$"]}, now, 0)
    assert [i.link for i in out] == ["b"]


def test_feed_boilerplate_is_stripped():
    hn = ("Article URL: https://www.materia-ui.com/ Comments URL: "
          "https://news.ycombinator.com/item?id=1 Points: 401 # Comments: 86")
    assert fetch.clean_summary(hn) == ""
    wp = "Attackers stole customer data. […] The post Big breach appeared first on Some Site."
    assert fetch.clean_summary(wp) == "Attackers stole customer data."
    assert fetch.clean_summary("Short story here. Continue reading...") == "Short story here."


def test_explicit_source_name_is_kept_whole():
    feed = "<rss><channel><title>BBC News - World</title><item><title>Hi</title></item></channel></rss>"
    assert fetch.parse_feed(feed, "u")[0].source == "BBC News"
    assert fetch.parse_feed(feed, "u", "Guardian - Money")[0].source == "Guardian - Money"


def test_same_feed_can_have_different_names_per_section():
    cfg = sample_config()
    url = "https://example.com/world.xml"
    cfg["sections"] = [
        normalise({"sections": [{"title": "A", "max_items": 1, "feeds": [{"url": url, "name": "One"}]}]})["sections"][0],
        normalise({"sections": [{"title": "B", "max_items": 1, "feeds": [{"url": url, "name": "Two"}]}]})["sections"][0],
    ]
    a, b = fetch.gather_sections(cfg, dt.datetime.now(dt.timezone.utc))
    assert a.items[0].source == "One" and b.items[0].source == "Two"


def test_undated_items_age_from_first_sighting():
    first_seen = {}
    day1 = dt.datetime(2026, 12, 1, 6, 30, tzinfo=dt.timezone.utc)
    item = _item("Undated story", "u")
    fetch.stamp_undated([item], first_seen, day1)
    assert item.published == day1 and not item.dated
    # Three days later the same story is still "first seen" on day 1, so it's too old.
    again = _item("Undated story", "u")
    day4 = day1 + dt.timedelta(days=3)
    fetch.stamp_undated([again], first_seen, day4)
    assert again.published == day1
    assert fetch.select_items([again], {}, day4, 36) == []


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


def _chart(meta_price, meta_day, closes_by_day):
    ts = lambda d: int(dt.datetime(2026, 12, d, 16, 30, tzinfo=dt.timezone.utc).timestamp())
    return {"chart": {"result": [{
        "meta": {"regularMarketPrice": meta_price, "regularMarketTime": ts(meta_day), "currency": "GBP"},
        "timestamp": [ts(d) for d, _ in closes_by_day],
        "indicators": {"quote": [{"close": [c for _, c in closes_by_day]}]},
    }]}}


def test_parse_chart_prefers_the_newest_price():
    # UK fund: headline price stuck on the 3rd, history already has the 4th.
    q = stocks.parse_chart(_chart(388.7, 3, [(2, 387.2), (3, 388.7), (4, 385.5), (7, None)]), "F")
    assert q.price == 385.5 and q.as_of == dt.date(2026, 12, 4)
    assert q.change_pct == pytest.approx((385.5 / 388.7 - 1) * 100)
    # Headline price newer than the history: compare with the last close.
    q = stocks.parse_chart(_chart(110.0, 7, [(3, 90.0), (4, 100.0)]), "X")
    assert q.price == 110.0 and q.as_of == dt.date(2026, 12, 7)
    assert q.change_pct == pytest.approx(10.0) and q.closes[-1] == 110.0
    # Same day (market open): headline price, compared with the previous close.
    q = stocks.parse_chart(_chart(105.0, 4, [(3, 100.0), (4, 104.0)]), "Y")
    assert q.price == 105.0 and q.change_pct == pytest.approx(5.0)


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


def test_stock_label_replaces_symbol(tmp_path):
    cfg = sample_config(str(tmp_path))
    cfg["stocks"]["symbols"] = [{"symbol": "AAPL", "label": "MYAPL", "name": "Apple shares"}]
    (q,) = stocks.fetch_quotes(cfg)
    assert q.display == "MYAPL" and q.symbol == "AAPL"
    text = PdfReader(io.BytesIO(render_pdf(cfg, app.make_edition(cfg)))).pages[0].extract_text()
    assert "MYAPL" in text and "Apple shares" in text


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


def test_render_fills_spare_room(tmp_path):
    cfg = sample_config(str(tmp_path))
    for s in cfg["sections"]:
        s["max_items"] = 2
    edition = app.make_edition(cfg)
    for s in edition.sections:
        for it in s.items:
            it.summary = " ".join(["Lots more detail about this story."] * 40)
    cfg["newspaper"]["fill_page"] = False
    short = PdfReader(io.BytesIO(render_pdf(cfg, edition))).pages[0].extract_text()
    cfg["newspaper"]["fill_page"] = True
    pdf = render_pdf(cfg, edition)
    assert _pages(pdf) == 1
    assert len(PdfReader(io.BytesIO(pdf)).pages[0].extract_text()) > len(short) * 1.2


def test_run_once_writes_file(tmp_path):
    cfg = sample_config(str(tmp_path))
    path = app.run_once(cfg, do_print=True)  # backend "file": no printing
    assert path.exists() and path.parent == tmp_path
    assert (tmp_path / "state.json").exists()


def test_print_is_retried(tmp_path, monkeypatch):
    cfg = sample_config(str(tmp_path))
    cfg["printer"]["retry_delay_minutes"] = 0
    calls = []

    def flaky(pdf, path, cfg):
        calls.append(1)
        if len(calls) < 3:
            raise printers.PrintError("printer asleep")

    monkeypatch.setattr(app, "deliver", flaky)
    app.run_once(cfg, retry=True)
    assert len(calls) == 3
    calls.clear()
    with pytest.raises(printers.PrintError):  # `once` from the command line: no retries
        app.run_once(cfg)
    assert len(calls) == 1


# ---- sudoku solution ----------------------------------------------------------

def test_solution_is_for_previous_scheduled_day(tmp_path):
    cfg = sample_config(str(tmp_path))
    cfg["schedule"]["days"] = ["mon", "tue", "wed", "thu", "fri"]
    monday = dt.datetime(2026, 12, 7, 6, 30, tzinfo=ZoneInfo("UTC"))
    ed = app.make_edition(cfg, monday)
    assert ed.solution_day == dt.date(2026, 12, 4)  # Friday
    assert ed.yesterday_solution == sudoku.for_date(dt.date(2026, 12, 4), "medium")[1]
    text = PdfReader(io.BytesIO(render_pdf(cfg, ed))).pages[0].extract_text()
    assert "FRIDAY'S SOLUTION" in text


def test_solution_uses_the_difficulty_that_was_printed(tmp_path):
    from a4newsbot.state import State

    cfg = sample_config(str(tmp_path))
    state = State(tmp_path / "state.json")
    day1 = dt.datetime(2026, 12, 7, 6, 30, tzinfo=ZoneInfo("UTC"))
    app.make_edition(cfg, day1, state)  # printed at "medium"
    state.save()
    cfg["sudoku"]["difficulty"] = "hard"
    ed = app.make_edition(cfg, day1 + dt.timedelta(days=1), State(tmp_path / "state.json"))
    assert ed.difficulty == "hard"
    assert ed.yesterday_solution == sudoku.for_date(day1.date(), "medium")[1]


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
    assert printers.ipp_http_url("ipp://[fe80::1]/ipp/print") == "http://[fe80::1]:631/ipp/print"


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
