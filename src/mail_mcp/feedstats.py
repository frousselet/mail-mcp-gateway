"""What the FreshRSS accounts of a person hold: feeds, articles, unread, starred.

FreshRSS's API gives the feeds (``subscription/list``), the unread articles of
each (``unread-count``) and the ids of the articles of a stream
(``stream/items/ids``). An id is the moment FreshRSS added the article, in
microseconds, so the ids of each feed tell how many articles it holds and
when they came, without reading a single article: by week (the trend of each
feed), read or not in the last 30 days (its read rate), and how long the
unread ones have waited.

Where the account is indexed (:mod:`mail_mcp.feed_index`), the index adds
what only the articles tell (:func:`index_figures`): when they were
published, by whom, the words of their titles, and which feeds give an
excerpt (:func:`mail_mcp.article_page.judge`). Like the mail, calendar
and file counts, the figures are worked out in the background and kept for
an hour before the next visit reads FreshRSS again; on disk they are only
ever sealed (:mod:`mail_mcp.sealed`), and only their owner sees them.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import hashlib
import logging
import time
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from mail_mcp import jobs
from mail_mcp.admin import COUNT_CONCURRENCY, COUNT_MAX_AGE, MailCounter
from mail_mcp.feeds import READING_LIST, STARRED

logger = logging.getLogger("mail-mcp.feedstats")

STATE_PURPOSE = b"mail-mcp feed counts v1"
RECENT_DAYS = 30  # "received" counts the articles of these last days
WEEKS = 13  # the trend of each feed: its articles of these last weeks
# How long the unread articles have waited: (bucket, days at most; None: more).
UNREAD_AGES = (("day", 1), ("week", 7), ("month", 30), ("older", None))
INDEX_DAYS = 90  # authors, title words and excerpts: the articles of these last days
INDEX_ROWS = 5000  # ...the newest of them at most
HOURS_DAYS = 365  # publication times: the articles of the last year
EXCERPT_MIN = 5  # articles a feed needs before its share of excerpts is shown


@dataclass
class FeedRow:
    """One feed: its articles, unread ones, those of the last 30 days, the latest."""

    title: str
    category: str = ""
    account: str = ""  # the FreshRSS account's label
    articles: int = 0
    unread: int = 0
    recent: int = 0
    latest: float = 0.0  # when FreshRSS added its newest article; 0: none
    feed_id: str = ""
    recent_read: int = 0  # articles of the last 30 days already read
    weeks: list[int] = field(default_factory=list)  # articles by week, oldest first
    checked: int = 0  # articles of the index judged for excerpts
    cut: int = 0  # ...those whose feed gave an excerpt

    @property
    def read_rate(self) -> float | None:
        return self.recent_read / self.recent if self.recent else None

    @property
    def change(self) -> float | None:
        """The last 4 weeks against the 4 before: +0.5 is half as many again."""
        if len(self.weeks) < 8:
            return None
        before, after = sum(self.weeks[-8:-4]), sum(self.weeks[-4:])
        return (after - before) / before if before else None


@dataclass
class IndexFigures:
    """What the index of the articles tells (:func:`index_figures`)."""

    articles: int = 0  # articles read for the authors, words and excerpts
    hours: list[list[int]] = field(default_factory=lambda: [[0] * 24 for _ in range(7)])
    authors: Counter = field(default_factory=Counter)
    words: Counter = field(default_factory=Counter)  # folded word of the titles -> articles
    spelled: dict[str, str] = field(default_factory=dict)  # folded -> as written


@dataclass
class FeedStats:
    """What one FreshRSS account holds, or several added up (:func:`combine`)."""

    counted_at: float = 0.0
    error: str = ""
    accounts: int = 1
    label: str = ""
    articles: int = 0
    unread: int = 0
    starred: int = 0
    days: Counter = field(default_factory=Counter)  # date.toordinal() it was added -> articles
    months: Counter = field(default_factory=Counter)  # "YYYY-MM" it was added -> articles
    feeds: list[FeedRow] = field(default_factory=list)
    unread_ages: Counter = field(default_factory=Counter)  # UNREAD_AGES bucket -> articles
    index: IndexFigures | None = None  # None: no account of these is indexed

    @property
    def feed_count(self) -> int:
        return len(self.feeds)

    @property
    def categories(self) -> Counter:
        """Articles by category."""
        out: Counter = Counter()
        for feed in self.feeds:
            out[feed.category] += feed.articles
        return out

    def added_since(self, moment: float) -> int:
        """Articles added on or after the day of ``moment``."""
        first = datetime.date.fromtimestamp(moment).toordinal()
        return sum(count for day, count in self.days.items() if day >= first)

    def quiet(self, now: float, days: int = RECENT_DAYS) -> list[FeedRow]:
        """The feeds that brought nothing in ``days`` days, the longest silent first."""
        limit = now - days * 86400
        return sorted(
            (feed for feed in self.feeds if feed.latest < limit),
            key=lambda feed: (feed.latest, feed.title.casefold()),
        )


def _identity(account: Any) -> str:
    """What the figures depend on: the server, the user, and whether the
    index adds its figures (a count of before them is counted again)."""
    print_ = f"v2|{account.url}|{account.username}|{bool(getattr(account, 'index', False))}"
    return hashlib.sha256(print_.lower().encode()).hexdigest()


def _age_bucket(seconds: float) -> str:
    for name, days in UNREAD_AGES:
        if days is None or seconds < days * 86400:
            return name
    return UNREAD_AGES[-1][0]


def _added(item: str) -> float:
    """When FreshRSS added an article, from its id (16 hexadecimal digits of
    microseconds)."""
    try:
        return int(item, 16) / 1_000_000
    except ValueError:
        return 0.0


async def collect(client: Any, account: Any, *, now: float | None = None) -> FeedStats:
    """Count the feeds and articles of one FreshRSS account."""
    moment = now if now is not None else time.time()
    label = account.label or account.address
    stats = FeedStats(label=label)
    feeds = await client.feeds(fresh=True)
    recent_from = datetime.date.fromtimestamp(moment - (RECENT_DAYS - 1) * 86400).toordinal()
    unread = set(await client.item_ids(READING_LIST, state="unread"))
    for item in unread:
        stamp = _added(item)
        if stamp > 0:
            stats.unread_ages[_age_bucket(max(0.0, moment - stamp))] += 1
    for feed in feeds:
        row = FeedRow(
            title=feed.title or feed.id, category=feed.categories[0] if feed.categories else "",
            account=label, unread=feed.unread, feed_id=feed.id, weeks=[0] * WEEKS,
        )
        for item in await client.item_ids(feed.id):
            stamp = _added(item)
            if stamp <= 0:
                continue
            row.articles += 1
            row.latest = max(row.latest, stamp)
            day = datetime.date.fromtimestamp(stamp)
            stats.days[day.toordinal()] += 1
            stats.months[f"{day.year:04d}-{day.month:02d}"] += 1
            if day.toordinal() >= recent_from:
                row.recent += 1
                if item not in unread:
                    row.recent_read += 1
            week = int(max(0.0, moment - stamp) // (7 * 86400))
            if week < WEEKS:
                row.weeks[WEEKS - 1 - week] += 1
        stats.articles += row.articles
        stats.unread += row.unread
        stats.feeds.append(row)
        await asyncio.sleep(0)
    stats.starred = len(await client.item_ids(STARRED))
    stats.counted_at = time.time()
    return stats


def combine(parts: Iterable[FeedStats | None]) -> FeedStats | None:
    """Several FreshRSS accounts as one."""
    present = [part for part in parts if part is not None and not part.error]
    if not present:
        return None
    out = FeedStats(
        accounts=0, counted_at=min(part.counted_at for part in present),
        label=present[0].label if len(present) == 1 else "",
    )
    for part in present:
        out.accounts += part.accounts
        out.articles += part.articles
        out.unread += part.unread
        out.starred += part.starred
        out.days.update(part.days)
        out.months.update(part.months)
        out.feeds.extend(part.feeds)
        out.unread_ages.update(part.unread_ages)
        if part.index is not None:
            if out.index is None:
                out.index = IndexFigures()
            index = out.index
            index.articles += part.index.articles
            for day, row in enumerate(part.index.hours[:7]):
                for hour, count in enumerate(row[:24]):
                    index.hours[day][hour] += count
            index.authors.update(part.index.authors)
            index.words.update(part.index.words)
            for key, written in part.index.spelled.items():
                index.spelled.setdefault(key, written)
    return out


def index_figures(db: Any, account_id: str, now: float) -> tuple[IndexFigures, dict] | None:
    """What the index holds of one account: publication times over a year;
    authors, title words and excerpts over :data:`INDEX_DAYS` days. Reads
    only (``db`` may be the second connection of
    :meth:`mail_mcp.feed_index.ArticleIndex.reading`).

    Returns the figures and ``{feed id: (articles judged, excerpts)}``; None
    before the first round of the index has ended.
    """
    from mail_mcp import themes
    from mail_mcp.article_page import CUT, judge

    synced = db.execute(
        "SELECT synced_at FROM accounts WHERE account_id = ?", (account_id,)
    ).fetchone()
    if not synced or not synced[0]:
        return None
    figures = IndexFigures()
    for (published,) in db.execute(
        "SELECT published FROM articles WHERE account_id = ? AND published >= ?",
        (account_id, now - HOURS_DAYS * 86400),
    ):
        moment = datetime.datetime.fromtimestamp(float(published))
        figures.hours[moment.weekday()][moment.hour] += 1
    excerpts: dict[str, list[int]] = {}
    written: dict[str, Counter] = {}
    rows = db.execute(
        "SELECT a.feed_id, a.url, a.labels, fts.title, fts.people, fts.text "
        "FROM articles a JOIN fts ON fts.rowid = a.id "
        "WHERE a.account_id = ? AND a.published >= ? ORDER BY a.published DESC LIMIT ?",
        (account_id, now - INDEX_DAYS * 86400, INDEX_ROWS),
    )
    for feed_id, url, labels, title, people, text in rows:
        figures.articles += 1
        tags = {label for label in (labels or "").split("\n") if label}
        names = [part for part in (people or "").split("\n") if part]
        if names and names[0] not in tags:
            figures.authors[names[0].strip()] += 1
        for key, word in themes._words(title or ""):
            figures.words[key] += 1
            written.setdefault(key, Counter())[word] += 1
        judged = excerpts.setdefault(feed_id or "", [0, 0])
        judged[0] += 1
        if judge("", text or "", url or "") == CUT:
            judged[1] += 1
    figures.spelled = {key: forms.most_common(1)[0][0] for key, forms in written.items()}
    return figures, {key: (value[0], value[1]) for key, value in excerpts.items()}


class FeedCounter(MailCounter):
    """Counts each FreshRSS account in the background and keeps the result."""

    kind = jobs.FEED_COUNT
    result_type = FeedStats

    def __init__(
        self,
        client_factory: Callable[[Any], Any] | None = None,
        *,
        index: Callable[[], Any] | None = None,
        max_age: float = COUNT_MAX_AGE,
        concurrency: int = COUNT_CONCURRENCY,
    ):
        self._index = index  # the index of the articles, when there is one
        # No time limit for the whole count: one request a feed, each with the
        # account's own timeout, and the Tasks page shows the count while it runs.
        super().__init__(
            client_factory, max_age=max_age, timeout=0.0, concurrency=concurrency,
            recent=False, dates=False,
        )

    @staticmethod
    def identity(account: Any) -> str:
        return _identity(account)

    @staticmethod
    def figures(result: Any) -> dict[str, int]:
        return {"articles": result.articles}

    async def count(self, account: Any) -> FeedStats:  # type: ignore[override]
        """Ask FreshRSS; never raises (a failure is kept as the result's error)."""
        if self._factory is None:
            from mail_mcp.freshrss_client import FreshRssClient

            factory: Callable[[Any], Any] = FreshRssClient
        else:
            factory = self._factory
        try:
            client = factory(account)
        except Exception as e:
            return FeedStats(counted_at=time.time(), error=str(e) or type(e).__name__)
        try:
            stats = await collect(client, account)
            await self._add_index(stats, account)
            return stats
        except asyncio.CancelledError:
            raise
        except Exception as e:  # a count must never take the page down
            reason = getattr(e, "message", "") or str(e) or type(e).__name__
            logger.info("Reading FreshRSS %s failed: %s", account.address, e)
        finally:
            with contextlib.suppress(Exception):
                await client.close()
        return FeedStats(counted_at=time.time(), error=reason)

    async def _add_index(self, stats: FeedStats, account: Any) -> None:
        """The figures of the index, where the account is indexed and read once."""
        index = self._index() if self._index is not None else None
        if index is None or not getattr(account, "index", False):
            return
        try:
            found = await index.reading(index_figures, account.account_id, time.time())
        except Exception as e:  # the figures of FreshRSS stay without them
            logger.info("Reading the article index for %s failed: %s", account.address, e)
            return
        if found is None:
            return  # the first round has not ended
        figures, excerpts = found
        stats.index = figures
        for row in stats.feeds:
            row.checked, row.cut = excerpts.get(row.feed_id, (0, 0))
