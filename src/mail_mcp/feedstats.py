"""What the FreshRSS accounts of a person hold: feeds, articles, unread, starred.

FreshRSS's API gives the feeds (``subscription/list``), the unread articles of
each (``unread-count``) and the ids of the articles of a stream
(``stream/items/ids``). An id is the moment FreshRSS added the article, in
microseconds, so the ids of each feed tell how many articles it holds and
when they came, without reading a single article. Like the mail, calendar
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
from mail_mcp.feeds import STARRED

logger = logging.getLogger("mail-mcp.feedstats")

STATE_PURPOSE = b"mail-mcp feed counts v1"
RECENT_DAYS = 30  # "received" counts the articles of these last days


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
    """What the figures depend on: the server and the user."""
    return hashlib.sha256(f"{account.url}|{account.username}".lower().encode()).hexdigest()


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
    for feed in feeds:
        row = FeedRow(
            title=feed.title or feed.id, category=feed.categories[0] if feed.categories else "",
            account=label, unread=feed.unread,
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
    return out


class FeedCounter(MailCounter):
    """Counts each FreshRSS account in the background and keeps the result."""

    kind = jobs.FEED_COUNT
    result_type = FeedStats

    def __init__(
        self,
        client_factory: Callable[[Any], Any] | None = None,
        *,
        max_age: float = COUNT_MAX_AGE,
        concurrency: int = COUNT_CONCURRENCY,
    ):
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
            return await collect(client, account)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # a count must never take the page down
            reason = getattr(e, "message", "") or str(e) or type(e).__name__
            logger.info("Reading FreshRSS %s failed: %s", account.address, e)
        finally:
            with contextlib.suppress(Exception):
                await client.close()
        return FeedStats(counted_at=time.time(), error=reason)
