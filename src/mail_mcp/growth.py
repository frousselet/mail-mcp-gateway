"""How many messages a mailbox held, day by day, from the date of each message.

Counting a mailbox now and then draws a curve only from the day the gateway
started counting it. The date each message carries draws the whole story at
once: the curve at a day is the number of messages, among those the mailbox
holds now, dated that day or earlier. Mail deleted since is not in it.

A day is a ``datetime.date.toordinal()``, in the gateway's time zone.
"""

from __future__ import annotations

import datetime
import email.utils
from collections.abc import Iterable

# Dates before this are a wrong clock or a forged header, not mail that old.
EARLIEST = datetime.datetime(1990, 1, 1, tzinfo=datetime.UTC).timestamp()
# A Date header this far after the server received the message is forged too.
SLACK = 86400.0

DAILY_UP_TO = 120  # days of history drawn one point a day
WEEKLY_UP_TO = 3 * 366  # then one point a week; beyond, one point a month


def message_day(date_header: str | None, received: float | None, now: float) -> int:
    """The day of one message: its Date header, or when the server got it.

    The header is what the message says of itself and survives a move to
    another server, where the reception date may be the day of the move. It
    is set aside when it is missing, unreadable, before 1990 or more than a
    day after the reception date. With neither, the message counts today.
    """
    if received is not None and not EARLIEST <= received <= now + SLACK:
        received = None
    stamp = None
    if date_header:
        try:
            parsed = email.utils.parsedate_to_datetime(date_header.strip())
        except (TypeError, ValueError, IndexError, OverflowError):
            parsed = None
        if parsed is not None:
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=datetime.UTC)
            try:
                candidate = parsed.timestamp()
            except (OverflowError, ValueError, OSError):
                candidate = None
            ceiling = (received if received is not None else now) + SLACK
            if candidate is not None and EARLIEST <= candidate <= ceiling:
                stamp = candidate
    if stamp is None:
        stamp = received if received is not None else now
    return datetime.date.fromtimestamp(min(stamp, now)).toordinal()


def histogram(folders: Iterable[dict[int, int]]) -> dict[int, int]:
    """Messages per day, from the day of each message (``{uid: day}`` per folder)."""
    out: dict[int, int] = {}
    for days in folders:
        for day in days.values():
            out[day] = out.get(day, 0) + 1
    return out


def combine(histograms: Iterable[dict[int, int] | None]) -> dict[int, int] | None:
    """Several mailboxes as one; None when none of them has been read."""
    out: dict[int, int] | None = None
    for item in histograms:
        if item is None:
            continue
        out = out if out is not None else {}
        for day, count in item.items():
            out[day] = out.get(day, 0) + count
    return out


def curve(days: dict[int, int], today: datetime.date) -> list[tuple[str, int]]:
    """``(YYYY-MM-DD, messages dated that day or earlier)`` at regular steps.

    From the oldest message to today: a point a day over the last
    ``DAILY_UP_TO`` days, a point a week up to three years, a point at the end
    of each month beyond. The last point is always today, and holds every
    message.
    """
    if not days:
        return []
    last = today.toordinal()
    first = min(min(days), last)
    span = last - first
    if span <= DAILY_UP_TO:
        ends = list(range(first, last + 1))
    elif span <= WEEKLY_UP_TO:
        ends = list(range(last - (span // 7) * 7, last + 1, 7))
    else:
        ends = []
        start = datetime.date.fromordinal(first)
        year, month = start.year, start.month
        while True:
            year, month = (year + 1, 1) if month == 12 else (year, month + 1)
            end = datetime.date(year, month, 1).toordinal() - 1  # last day of the month before
            if end >= last:
                break
            ends.append(end)
        ends.append(last)
    out: list[tuple[str, int]] = []
    ordered = sorted(days.items())
    position = running = 0
    for end in ends:
        while position < len(ordered) and ordered[position][0] <= end:
            running += ordered[position][1]
            position += 1
        out.append((datetime.date.fromordinal(end).isoformat(), running))
    # Anything dated after today (a clock ahead) still counts on the last point.
    if position < len(ordered) and out:
        day, value = out[-1]
        out[-1] = (day, value + sum(count for _, count in ordered[position:]))
    if len(out) == 1:  # every message from today: the curve starts from none
        out.insert(0, (datetime.date.fromordinal(last - 1).isoformat(), 0))
    return out
