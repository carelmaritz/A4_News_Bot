"""Fetching and selecting news items from RSS/Atom feeds."""

from __future__ import annotations

import calendar
import datetime as dt
import html
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Iterable

import feedparser
import requests

log = logging.getLogger(__name__)

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")

# Feed furniture that means nothing on paper: Hacker News link lists, WordPress
# "read more" tails, bare URLs.
_BOILERPLATE = [re.compile(p, re.IGNORECASE) for p in (
    r"\bArticle URL:\s*\S*",
    r"\bComments URL:\s*\S*",
    r"\bPoints:\s*\d+",
    r"#\s*Comments:\s*\d+",
    r"\bThe post\b.*\bappeared first on\b.*$",
    r"\[\s*(?:…|\.\.\.|&hellip;|read more|continue reading)\s*\]",
    r"\b(?:Continue reading|Read more)\b\W*$",
    r"https?://\S+",
)]

# Short words that say nothing about what a headline is about.
_STOPWORDS = frozenset("""
a an and are as at be been but by for from has have he her his how in into is it its
new of on or over says said she so than that the their them they this to up was were
what when who why will with after about amid more as just now than our your you
""".split())


@dataclass
class NewsItem:
    title: str
    link: str
    summary: str
    source: str
    published: dt.datetime | None
    feed_url: str
    score: int = 0
    dated: bool = True  # False: `published` is only when the bot first saw it


@dataclass
class Section:
    title: str
    items: list[NewsItem]
    max_items: int
    show_summaries: bool
    notes: list[str] = field(default_factory=list)  # e.g. weather alerts


def clean_text(text: str | None) -> str:
    if not text:
        return ""
    text = _TAG_RE.sub(" ", text)
    text = html.unescape(text)
    return _WS_RE.sub(" ", text).strip()


def clean_summary(text: str) -> str:
    for pat in _BOILERPLATE:
        text = pat.sub(" ", text)
    return _WS_RE.sub(" ", text).strip(" -–—|")


def _feed_spec(spec: Any) -> tuple[str, str | None]:
    if isinstance(spec, dict):
        return str(spec["url"]), spec.get("name")
    return str(spec), None


def _entry_time(entry: Any) -> dt.datetime | None:
    for key in ("published_parsed", "updated_parsed", "created_parsed"):
        t = entry.get(key)
        if t:
            return dt.datetime.fromtimestamp(calendar.timegm(t), tz=dt.timezone.utc)
    return None


def parse_feed(content: bytes | str, feed_url: str, name: str | None = None) -> list[NewsItem]:
    parsed = feedparser.parse(content)
    if name:
        source = str(name)
    else:
        # "BBC News - World" -> "BBC News"
        source = clean_text(parsed.feed.get("title")) or feed_url
        source = re.split(r"\s+[-|:–—]\s+", source)[0][:40]
    items = []
    for e in parsed.entries:
        title = clean_text(e.get("title"))
        if not title:
            continue
        summary = clean_summary(clean_text(e.get("summary") or e.get("description")))
        if summary.lower().startswith(title.lower()):
            summary = summary[len(title):].lstrip(" .:-–—")
        items.append(
            NewsItem(
                title=title,
                link=e.get("link", ""),
                summary=summary,
                source=source,
                published=_entry_time(e),
                feed_url=feed_url,
            )
        )
    return items


def fetch_feed(spec: Any, http_cfg: dict) -> list[NewsItem]:
    url, name = _feed_spec(spec)
    try:
        resp = requests.get(
            url,
            timeout=http_cfg.get("timeout", 15),
            headers={"User-Agent": http_cfg.get("user_agent", "A4NewsBot")},
        )
        resp.raise_for_status()
    except requests.RequestException as exc:
        log.warning("feed failed: %s (%s)", url, exc)
        return []
    items = parse_feed(resp.content, url, name)
    log.info("feed ok: %s (%d items)", url, len(items))
    return items


def keyword_pattern(keywords: Iterable[str]) -> re.Pattern | None:
    """Compile keywords into one case-insensitive pattern.

    ``word`` matches the whole word, ``word*`` also matches endings
    (``flood*`` = floods, flooding) and ``re:...`` is a regular expression.
    A keyword never matches after a hyphen, so ``grid`` skips "off-grid".
    """
    parts = []
    for kw in keywords:
        kw = kw.strip()
        if not kw:
            continue
        if kw.startswith("re:"):
            try:
                re.compile(kw[3:])
            except re.error as exc:
                raise ValueError(f"bad keyword regex {kw!r}: {exc}") from exc
            parts.append(f"(?:{kw[3:]})")
        elif kw.endswith("*"):
            parts.append(r"(?<![\w-])" + re.escape(kw[:-1]) + r"\w*")
        else:
            parts.append(r"(?<![\w-])" + re.escape(kw) + r"(?!\w)")
    if not parts:
        return None
    return re.compile("|".join(parts), re.IGNORECASE)


def _norm_title(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", t.lower()).strip()


def _title_words(t: str) -> frozenset[str]:
    return frozenset(w for w in _norm_title(t).split() if w not in _STOPWORDS)


class Seen:
    """Stories already on the page: same link, same headline, or a headline
    that shares most of its words with one already picked (the same story
    from another outlet)."""

    MIN_SHARED = 4  # words two headlines must share to count as the same story
    MIN_OVERLAP = 0.6  # ...and the share of the shorter headline's words

    def __init__(self) -> None:
        self.keys: set[str] = set()
        self.words: list[frozenset[str]] = []

    def __contains__(self, it: NewsItem) -> bool:
        if _norm_title(it.title) in self.keys or (it.link and it.link in self.keys):
            return True
        words = _title_words(it.title)
        for other in self.words:
            shared = len(words & other)
            if shared >= self.MIN_SHARED and shared >= self.MIN_OVERLAP * min(len(words), len(other)):
                return True
        return False

    def add(self, it: NewsItem) -> None:
        self.keys.add(_norm_title(it.title))
        if it.link:
            self.keys.add(it.link)
        self.words.append(_title_words(it.title))


def select_items(
    items: list[NewsItem],
    section_cfg: dict,
    now: dt.datetime,
    max_age_hours: float,
    seen: Seen | None = None,
) -> list[NewsItem]:
    """Filter, de-duplicate and rank the items for one section."""
    include = keyword_pattern(section_cfg.get("include_keywords") or [])
    exclude = keyword_pattern(section_cfg.get("exclude_keywords") or [])
    cutoff = now - dt.timedelta(hours=max_age_hours) if max_age_hours else None

    seen = seen or Seen()
    chosen: list[NewsItem] = []
    local_seen = Seen()
    for it in items:
        if cutoff and it.published and it.published < cutoff:
            continue
        # Title and summary are searched apart so `re:` keywords can anchor
        # to the end of a headline (e.g. 're:\blive$').
        if exclude and (exclude.search(it.title) or exclude.search(it.summary)):
            continue
        if include:
            hits = include.findall(f"{it.title} {it.summary}")
            if not hits:
                continue
            # Headline matches count double: they are the strongest signal.
            it.score = len(hits) + len(include.findall(it.title))
        if it in seen or it in local_seen:
            continue
        local_seen.add(it)
        chosen.append(it)

    epoch = dt.datetime.min.replace(tzinfo=dt.timezone.utc)
    if include:
        chosen.sort(key=lambda i: (i.score, i.published or epoch), reverse=True)
    else:
        chosen = _interleave_by_feed(chosen, epoch)
    return chosen


def _interleave_by_feed(items: list[NewsItem], epoch: dt.datetime) -> list[NewsItem]:
    """Round-robin across feeds (newest first in each) so one feed can't dominate."""
    by_feed: dict[str, list[NewsItem]] = {}
    for it in items:
        by_feed.setdefault(it.feed_url, []).append(it)
    queues = [sorted(v, key=lambda i: i.published or epoch, reverse=True) for v in by_feed.values()]
    out = []
    while any(queues):
        for q in queues:
            if q:
                out.append(q.pop(0))
    return out


def stamp_undated(items: Iterable[NewsItem], first_seen: dict[str, str], now: dt.datetime) -> None:
    """Give stories without a date the time they first appeared in a feed.

    ``first_seen`` maps a story's link (or headline) to an ISO time and is kept
    between editions, so an undated story ages out like any other.
    """
    for it in items:
        if it.published:
            continue
        it.dated = False
        key = it.link or _norm_title(it.title)
        try:
            it.published = dt.datetime.fromisoformat(first_seen[key])
        except (KeyError, ValueError):
            first_seen[key] = now.isoformat()
            it.published = now


def gather_sections(cfg: dict, now: dt.datetime,
                    first_seen: dict[str, str] | None = None) -> list[Section]:
    paper = cfg["newspaper"]
    urls = list(dict.fromkeys(_feed_spec(f)[0] for s in cfg["sections"] for f in s["feeds"]))
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = dict(zip(urls, pool.map(lambda u: fetch_feed(u, cfg["http"]), urls)))
    if first_seen is not None:
        stamp_undated((it for items in results.values() for it in items), first_seen, now)

    seen = Seen()
    sections = []
    for s in cfg["sections"]:
        pool_items = []
        for f in s["feeds"]:
            url, name = _feed_spec(f)
            # Copy so that per-section scores and names don't leak between
            # sections that share a feed.
            pool_items += [NewsItem(**{**vars(it), "source": name or it.source})
                           for it in results.get(url, [])]
        max_age = s["max_age_hours"] if s["max_age_hours"] is not None else paper["max_age_hours"]
        picked = select_items(pool_items, s, now, max_age, seen)[: s["max_items"]]
        for it in picked:
            seen.add(it)
        show = s["show_summaries"] if s["show_summaries"] is not None else paper["show_summaries"]
        sections.append(Section(s["title"], picked, s["max_items"], bool(show)))
    return sections
