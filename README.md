# A4 News Bot

A small bot that makes a one-page A4 newspaper every morning and sends it to
your printer. You choose the news: headlines, AI and IT, and things that could
affect your household (power, water, weather, prices, recalls, scams). There's
a sudoku in the bottom-left corner, with yesterday's solution next to it.

It's written in Python, runs in a Docker container and is set up with one YAML
file. It needs no API keys.

<p align="center"><img src="docs/sample.png" width="520" alt="Example page"></p>

<sub>The example page above uses made-up stories.</sub>

## What you get

- **Sections you configure**, each built from any RSS or Atom feeds, with
  optional keyword filters (`include_keywords`, `exclude_keywords`).
- **Always exactly one page.** When there's too much news, summaries get
  shorter first, then the least important stories are dropped. When there's
  room to spare, summaries get longer.
- **No repeats.** The same story from two outlets is printed once.
- **Local weather and resilience alerts** from [Open-Meteo](https://open-meteo.com)
  (free, no key): frost, heat, strong wind, heavy rain, storms and high UV.
- **A markets box** with up to six shares, indices, currencies or crypto:
  price, daily change and a 30-day trend line (from Yahoo Finance, no key).
- **A daily sudoku** (easy, medium or hard) with exactly one solution, plus
  the solution to the previous edition's puzzle (Friday's on a Monday if you
  skip weekends).
- **Printing** over IPP (most network printers, no drivers needed), through a
  CUPS server, or by email-to-print. You can also just save the PDF.
- Runs on a schedule (several times a day if you like), keeps two weeks of
  PDFs, and works on x86 and Raspberry Pi (arm64).

## Quick start (Docker)

```bash
mkdir a4newsbot && cd a4newsbot
curl -LO https://raw.githubusercontent.com/carelmaritz/A4_News_Bot/main/docker-compose.yml
curl -L -o config.yaml https://raw.githubusercontent.com/carelmaritz/A4_News_Bot/main/config.example.yaml
mkdir output
```

Edit `config.yaml`. At least set your `timezone`, your weather location, and
leave `printer.backend: file` for now. Then make a test page:

```bash
docker compose run --rm a4newsbot once
```

The PDF appears in `./output`. Once it looks right, set up your printer (see
below), check that it prints:

```bash
docker compose run --rm a4newsbot once
```

and start the daily schedule:

```bash
docker compose up -d
```

> The container runs as user id 1000. If it can't write to `./output`, run
> `sudo chown 1000 output`.

### Without Docker

```bash
pip install -r requirements.lock
cp config.example.yaml config.yaml
python -m a4newsbot once --no-print
```

PDFs go to `./output` (set `output.dir` to change it).

## Commands

| Command | What it does |
| --- | --- |
| `run` (default) | Waits and makes an edition at each scheduled time. |
| `once` | Makes one edition now and prints it. `--no-print` only saves it; `-o file.pdf` picks the file name. |
| `check` | Validates the config and tests every feed (showing how many fresh stories each has), the weather, the markets and the printer, without printing anything. |

Add `-c path/to/config.yaml` to use a different config file, or set `A4NB_CONFIG`.

Mistakes in the config are caught at start-up: an impossible time like
`25:00` or a misspelled day stops the bot with a clear message, and a
misspelled setting (say `max_item:`) is logged as a warning.

## Choosing your news

Everything is in `config.yaml`; [`config.example.yaml`](config.example.yaml)
explains every option. A section looks like this:

```yaml
sections:
  - title: "Gardening"
    max_items: 4
    feeds:
      - https://example.com/gardening/rss
      - {url: "https://example.org/feed.xml", name: "Example Org"}
    include_keywords: [tomato*, frost, compost]
    exclude_keywords: [sponsored]
```

- Sections are printed in order and flow through the three columns.
- `include_keywords` keeps only stories that mention at least one keyword,
  ranked by how many they mention. `flood*` also matches *floods* and
  *flooding*. Phrases work too (`rail strike*`). A keyword doesn't match after
  a hyphen, so `grid` skips *off-grid*.
- For anything fancier, write a regular expression as `'re:...'`. For example
  `exclude_keywords: ['re:\blive$']` skips live blogs, whose headlines end
  in "live". Use single quotes in YAML so the backslash is kept.
- A story only appears once, in the first section that picks it. Headlines
  from different outlets that share most of their words count as the same
  story.
- Summaries are cleaned of feed clutter such as Hacker News link lists,
  "[…]", "Continue reading" and "The post … appeared first on …".
- Sections without keywords take turns between their feeds, so one busy feed
  can't fill the whole section.
- `max_age_hours` (paper-wide or per section) drops old stories. Stories
  without a date count from when the bot first saw them.

Most news sites still publish RSS. Search for "*site name* RSS", or look for an
RSS icon. For sites without one, [hnrss.org](https://hnrss.org) (Hacker
News) and Google News search feeds
(`https://news.google.com/rss/search?q=your+topic`) are useful.

### Markets box

```yaml
stocks:
  enabled: true
  symbols:
    - {symbol: "^GSPC", name: "S&P 500"}
    - AAPL
    - NPN.JO
```

Use the symbols [Yahoo Finance](https://finance.yahoo.com) uses: add the
exchange suffix for non-US shares (`.L` London, `.JO` Johannesburg, `.DE`
Frankfurt, `.AX` Sydney…), `^` for indices, `BTC-USD` for crypto and
`EURUSD=X` for exchange rates. The name is optional; it's looked up if you
leave it out. UK funds have codes like `0P0000TKZM.L` (search Yahoo Finance
for the fund's name); add `label: "VGLS80A"` to print a friendlier code in
bold instead. Yahoo's price service is free but unofficial, so if it ever
fails the box says "unavailable" and the rest of the paper still prints.

### Household resilience

The example "Household resilience" section filters general news for keywords
about power cuts, water supply, severe weather, energy and fuel prices,
shortages, recalls, outbreaks, strikes and scams. Weather alerts for your
location appear at the top of it. For the best results, add **local** feeds:
your weather service's warnings, your power and water utilities, and your city
or council's news. A few examples are in the config file.

If nothing matches, the section says "Nothing to report today". That's useful
to know too.

## Printing

### IPP: most network printers (recommended)

Almost every network printer made in the last ten years speaks IPP (AirPrint,
IPP Everywhere, Mopria). Find its IP address in its menu or your router, then:

```yaml
printer:
  backend: ipp
  ipp:
    uri: "ipp://192.168.1.50/ipp/print"
```

Common paths are `/ipp/print` (most brands) and `/ipp` (some HP models).
`color: false` prints in black and white. If the job is rejected with status
`0x040a`, your printer doesn't accept PDF directly: use CUPS instead.
`a4newsbot check` asks the printer whether it accepts PDF before you print
anything.

The container needs to reach the printer. Normal Docker networking works for
an IP address. Use `network_mode: host` if you want to use a `.local` name.

### CUPS

If you already have a CUPS print server (on a Raspberry Pi, a NAS, or a Linux
desktop), it can convert the PDF for any printer it has a driver for:

```yaml
printer:
  backend: cups
  cups:
    server: "192.168.1.10:631"
    printer: "Brother_HL_L2350DW"
```

### Email-to-print

Many printers have their own email address (HP ePrint, Epson Connect, Canon,
Brother). This works even when the bot runs away from home, for example on a
cloud server:

```yaml
printer:
  backend: email
  email:
    to: "yourprinter@hpeprint.com"
    from: "${SMTP_FROM}"
    smtp_host: "smtp.gmail.com"
    username: "${SMTP_USERNAME}"
    password: "${SMTP_PASSWORD}"
```

Put the secrets in `docker-compose.yml`'s `environment:` section (or a `.env`
file), not in `config.yaml`. Most printers only accept mail from addresses you
allow in their web settings.

### If the printer is asleep or offline

On the schedule, a failed print is tried again `printer.retries` times
(default 3), `printer.retry_delay_minutes` apart (default 5). The PDF is
always saved first, so nothing is lost if every try fails. `once` from the
command line doesn't retry, so you see an error straight away.

## Files the bot keeps

Next to the PDFs, the output folder has a small `state.json`. It remembers
when undated stories were first seen and which sudoku difficulty was printed
each day, so the next solution always matches the puzzle people actually got.
Deleting it is harmless.

## Development

```bash
pip install -r requirements-dev.txt
python -m pytest
```

The tests use made-up feeds (in `tests/sample_data.py`) and a fake IPP printer,
so they need no network. The code is small:

| File | Job |
| --- | --- |
| `a4newsbot/config.py` | Loads and validates `config.yaml` |
| `a4newsbot/fetch.py` | Fetches feeds; filters, ranks and de-duplicates stories |
| `a4newsbot/weather.py` | Open-Meteo forecast and alerts |
| `a4newsbot/stocks.py` | Share prices and trends for the markets box |
| `a4newsbot/sudoku.py` | Puzzle generator (seeded by date) |
| `a4newsbot/render.py` | A4 page layout with ReportLab |
| `a4newsbot/printers.py` | IPP, CUPS and email delivery |
| `a4newsbot/app.py` | Builds an edition and runs the schedule |
| `a4newsbot/state.py` | The small `state.json` memory between editions |

Dependencies are listed once, in `pyproject.toml`. `requirements.lock` holds
the exact versions the Docker image is built with. After changing the
dependencies, regenerate it with
`uv pip compile pyproject.toml --python-version 3.10 -o requirements.lock`.
Dependabot proposes updates weekly.

Ideas and pull requests are welcome. Some natural next steps: an optional
LLM pass to summarise or rank stories, more puzzle types, QR codes linking to
the full articles, and a duplex (two-page) mode.

## Licence

GPL-3.0. See [LICENSE](LICENSE).
