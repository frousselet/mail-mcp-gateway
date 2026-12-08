"""When mail usually arrives in a mailbox, to set how often the gateway looks.

A mailbox that receives forty messages between nine and ten on weekdays and
none at night should be looked at every minute in the morning and every hour
at night. This module keeps, per mailbox, when mail arrived over the last
four weeks and turns it into a pace:

- the expected rate now is the mean of two estimates: the same half hour of
  the same weekday (four weeks, so four samples), and the same half hour of
  every day (twenty-eight samples, steadier);
- the next half hour counts too, so the pace quickens before the rush, not
  after its first messages;
- what arrived in the last half hour counts as well, so a burst at an odd
  hour is followed;
- the interval is then ``3600 / (4 * rate)`` seconds, from :data:`FASTEST`
  (one minute) to :data:`SLOWEST` (one hour): fifteen messages an hour or
  more means every minute, one an hour every fifteen minutes.

Until a mailbox has :data:`MIN_DAYS` days of history and :data:`MIN_ARRIVALS`
messages, the caller's fixed interval applies.

Half hours are counted in the gateway's own time zone (``TZ``), like the
other figures it shows. Only times are kept, in memory, never who wrote.
"""

from __future__ import annotations

import time
from bisect import bisect_left
from collections.abc import Iterable
from datetime import datetime

HISTORY_DAYS = 28
SLOT_SECONDS = 1800
SLOTS_A_DAY = 86400 // SLOT_SECONDS
FASTEST = 60.0
SLOWEST = 3600.0
MIN_DAYS = 3
MIN_ARRIVALS = 10
PER_LOOK = 4.0  # looks per expected message


def _slot(stamp: float) -> tuple[int, int]:
    """``(weekday, half hour of the day)`` of a moment, in local time."""
    moment = datetime.fromtimestamp(stamp)
    return moment.weekday(), (moment.hour * 3600 + moment.minute * 60) // SLOT_SECONDS


class Habits:
    """Arrival times per mailbox, and the pace they call for."""

    def __init__(self) -> None:
        self._stamps: dict[str, list[float]] = {}
        self._since: dict[str, float] = {}  # how far back the history goes

    def set(self, account_id: str, stamps: Iterable[float], *, since: float,
            now: float | None = None) -> None:
        """Replace a mailbox's history: what arrived from ``since`` to now."""
        now = time.time() if now is None else now
        floor = now - HISTORY_DAYS * 86400
        self._since[account_id] = max(since, floor)
        self._stamps[account_id] = sorted(s for s in stamps if floor <= s <= now + 3600)

    def add(self, account_id: str, stamps: Iterable[float], now: float | None = None) -> None:
        """Note mail that just arrived."""
        now = time.time() if now is None else now
        current = self._stamps.setdefault(account_id, [])
        self._since.setdefault(account_id, now)
        for stamp in stamps:
            if stamp <= now + 3600:
                current.insert(bisect_left(current, stamp), stamp)
        floor = now - HISTORY_DAYS * 86400
        if current and current[0] < floor:
            del current[: bisect_left(current, floor)]
            self._since[account_id] = max(self._since[account_id], floor)

    def has(self, account_id: str) -> bool:
        """Whether this mailbox's history was read at all."""
        return account_id in self._since

    def forget_except(self, keep: set[str]) -> None:
        for account_id in list(self._stamps):
            if account_id not in keep:
                self._stamps.pop(account_id, None)
                self._since.pop(account_id, None)

    def known(self, account_id: str, now: float | None = None) -> bool:
        """Enough history to go by."""
        now = time.time() if now is None else now
        since = self._since.get(account_id)
        if since is None:
            return False
        days = (now - since) / 86400
        return days >= MIN_DAYS and len(self._stamps.get(account_id, [])) >= MIN_ARRIVALS

    def rate(self, account_id: str, now: float | None = None) -> float:
        """Messages expected per hour around ``now``."""
        now = time.time() if now is None else now
        stamps = self._stamps.get(account_id, [])
        since = self._since.get(account_id, now)
        days = max(1.0, (now - since) / 86400)
        weeks = max(1.0, days / 7)
        by_day = [0] * SLOTS_A_DAY
        by_week = [[0] * SLOTS_A_DAY for _ in range(7)]
        for stamp in stamps:
            weekday, slot = _slot(stamp)
            by_day[slot] += 1
            by_week[weekday][slot] += 1
        hours = SLOT_SECONDS / 3600

        def expected(at: float) -> float:
            weekday, slot = _slot(at)
            return (by_week[weekday][slot] / weeks + by_day[slot] / days) / 2 / hours

        lately = len(stamps) - bisect_left(stamps, now - SLOT_SECONDS)
        return max(expected(now), expected(now + SLOT_SECONDS), lately / hours)

    def interval(self, account_id: str, fallback: float, now: float | None = None) -> float:
        """Seconds until the next look at this mailbox."""
        now = time.time() if now is None else now
        if not self.known(account_id, now):
            return fallback
        rate = self.rate(account_id, now)
        if rate <= 0:
            return SLOWEST
        return max(FASTEST, min(SLOWEST, 3600 / (PER_LOOK * rate)))
