"""What a calendar account holds: every past event and the next 90 days.

One time-range query per calendar, recurring events expanded the way the
agent's tools expand them, then counted in the account's time zone. Like the
mail counts, the figures are worked out in the background and kept for an
hour before the next visit reads them again. They name the people one meets:
on disk they are only ever sealed (:mod:`mail_mcp.sealed`), so that a restart
does not read every calendar again.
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
from mail_mcp.events import zone

logger = logging.getLogger("mail-mcp.calstats")

# The past is read whole, from 1970. The future needs an end: an event that
# repeats with neither COUNT nor UNTIL has no last occurrence (RFC 5545,
# 3.3.10), and the page looks three months ahead.
EARLIEST = datetime.date(1970, 1, 1)
AHEAD_DAYS = 90
COUNT_TIMEOUT = 180.0  # per calendar account
LONGEST_COUNTED = 24 * 60  # minutes: a week-long event is not 168 hours of meetings
STATE_PURPOSE = b"mail-mcp calendar counts v1"
COMING_KEPT = 8  # next occurrences kept for the dashboard's agenda
TODO_KEPT = 50  # open tasks kept, the soonest due first


@dataclass
class Coming:
    """One occurrence still to come, for the dashboard's agenda."""

    start: float = 0.0
    end: float | None = None
    all_day: bool = False
    summary: str = ""
    calendar: str = ""
    invitation: bool = False  # the user has not answered it yet


@dataclass
class Todo:
    """One open task, for the dashboard: what is due, and what is late."""

    summary: str = ""
    due: float | None = None  # the moment it is due; a whole day is its midnight
    due_day: str = ""  # YYYY-MM-DD when it is due on a day, not at a time
    task_list: str = ""


@dataclass
class CalendarStats:
    """Occurrences of events, recurring ones expanded, in ``zone``."""

    counted_at: float = 0.0
    error: str = ""
    zone: str = "UTC"
    calendars: int = 0
    unreadable: list[str] = field(default_factory=list)  # calendars that failed
    months: Counter = field(default_factory=Counter)  # YYYY-MM: events starting then
    weeks: Counter = field(default_factory=Counter)  # Monday's date: hours booked
    days: Counter = field(default_factory=Counter)  # YYYY-MM-DD: events, in the past
    grid: list[list[int]] = field(default_factory=lambda: [[0] * 24 for _ in range(7)])
    by_calendar: Counter = field(default_factory=Counter)
    people: Counter = field(default_factory=Counter)  # attendees met, in the past
    durations: list[int] = field(default_factory=list)  # minutes, timed events
    past_30: int = 0
    next_7: int = 0
    next_30: int = 0
    hours_past_30: float = 0.0
    hours_next_7: float = 0.0
    timed: int = 0
    all_day: int = 0
    recurring: int = 0
    cancelled: int = 0
    invitations: int = 0  # coming events still waiting for an answer
    accounts: int = 1
    coming: list[Coming] = field(default_factory=list)  # the next occurrences, soonest first
    todo: list[Todo] = field(default_factory=list)  # open tasks, soonest due first

    @property
    def events(self) -> int:
        return self.timed + self.all_day

    @property
    def median_minutes(self) -> int:
        ordered = sorted(self.durations)
        return ordered[len(ordered) // 2] if ordered else 0

    @property
    def busiest_day(self) -> tuple[str, int] | None:
        if not self.days:
            return None
        return min(self.days.items(), key=lambda item: (-item[1], item[0]))


def _identity(account: Any) -> str:
    parts = [account.address, account.entry_point(), account.username]
    return hashlib.sha256("|".join(parts).lower().encode()).hexdigest()


def _local(value: Any, tz: Any) -> datetime.datetime | None:
    if isinstance(value, datetime.datetime):
        moment = value if value.tzinfo else value.replace(tzinfo=tz)
        return moment.astimezone(tz)
    if isinstance(value, datetime.date):
        return datetime.datetime.combine(value, datetime.time(0, 0), tzinfo=tz)
    return None


def add_records(
    stats: CalendarStats, records: Iterable[Any], *, own: set[str], now: datetime.datetime
) -> None:
    """Count the occurrences of one calendar into ``stats``."""
    tz = now.tzinfo
    for record in records:
        start = _local(record.start, tz)
        if start is None:
            continue
        if (record.status or "").upper() == "CANCELLED":
            stats.cancelled += 1
            continue
        end = _local(record.end, tz)
        stats.months[start.strftime("%Y-%m")] += 1
        stats.by_calendar[record.calendar or "Calendar"] += 1
        # Expansion gives every occurrence a RECURRENCE-ID, single events too:
        # only the rule says an event repeats.
        if record.recurrence:
            stats.recurring += 1
        past = start < now
        if past:
            stats.days[start.date().isoformat()] += 1
        ahead = (start.date() - now.date()).days  # 0 is today, whatever the hour
        if record.all_day or not isinstance(record.start, datetime.datetime):
            stats.all_day += 1
            minutes = 0
        else:
            stats.timed += 1
            minutes = (
                max(0, min(LONGEST_COUNTED, int((end - start).total_seconds() // 60)))
                if end is not None
                else 0
            )
            stats.durations.append(minutes)
            monday = start.date() - datetime.timedelta(days=start.weekday())
            stats.weeks[monday.isoformat()] += minutes / 60
            if past:
                stats.grid[start.weekday()][start.hour] += 1
        if -30 <= ahead < 0:
            stats.past_30 += 1
            stats.hours_past_30 += minutes / 60
        elif 0 <= ahead < 7:
            stats.next_7 += 1
            stats.hours_next_7 += minutes / 60
        if 0 <= ahead < 30:
            stats.next_30 += 1
        attendees = {
            attendee.email.strip().lower()
            for attendee in record.attendees
            if attendee.email and attendee.email.strip().lower() not in own
        }
        if past:
            for address in attendees:
                stats.people[address] += 1
        else:
            mine = next(
                (a for a in record.attendees if a.email.strip().lower() in own), None
            )
            invited = mine is not None and (mine.status or "").upper() == "NEEDS-ACTION"
            if invited:
                stats.invitations += 1
            stats.coming.append(Coming(
                start=start.timestamp(), end=end.timestamp() if end is not None else None,
                all_day=bool(record.all_day or not isinstance(record.start, datetime.datetime)),
                summary=record.summary or "", calendar=record.calendar or "",
                invitation=invited,
            ))
    keep_soonest(stats)


def keep_soonest(stats: CalendarStats) -> None:
    """The next occurrences and the open tasks, trimmed to what the dashboard shows."""
    stats.coming.sort(key=lambda item: (item.start, item.summary))
    del stats.coming[COMING_KEPT:]
    stats.todo.sort(key=lambda item: (item.due is None, item.due or 0.0, item.summary))
    del stats.todo[TODO_KEPT:]


def add_tasks(stats: CalendarStats, tasks: Iterable[Any], *, tz: Any) -> None:
    """The open tasks of one task list."""
    for task in tasks:
        if task.done or (task.status or "").upper() == "CANCELLED":
            continue
        due = _local(task.due, tz)
        whole_day = task.due is not None and not isinstance(task.due, datetime.datetime)
        stats.todo.append(Todo(
            summary=task.summary or "",
            due=due.timestamp() if due is not None else None,
            due_day=task.due.isoformat() if whole_day else "",
            task_list=task.task_list or "",
        ))
    keep_soonest(stats)


async def collect(client: Any, account: Any, *, now: float | None = None) -> CalendarStats:
    """Read every calendar of one account."""
    tz = zone(account.timezone)
    moment = datetime.datetime.fromtimestamp(now if now is not None else time.time(), tz)
    today = datetime.datetime.combine(moment.date(), datetime.time(0, 0), tzinfo=tz)
    start = datetime.datetime.combine(EARLIEST, datetime.time(0, 0), tzinfo=tz)
    end = today + datetime.timedelta(days=AHEAD_DAYS + 1)
    stats = CalendarStats(zone=account.timezone or "UTC")
    own = {value.strip().lower() for value in (account.address, account.username) if value}
    calendars = await client.list_calendars(refresh=True)
    stats.calendars = len(calendars)
    for calendar in calendars:
        try:
            records, _ = await client.events_between(start, end, calendar=calendar.href)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # one broken calendar does not hide the others
            logger.info("Reading calendar %s of %s failed: %s", calendar.name, account.address, e)
            stats.unreadable.append(calendar.name)
            continue
        add_records(stats, records, own=own, now=moment)
    try:
        task_lists = await client.list_task_lists()
    except asyncio.CancelledError:
        raise
    except Exception as e:  # a server without task lists still has its events
        logger.info("Listing the task lists of %s failed: %s", account.address, e)
        task_lists = []
    for task_list in task_lists:
        try:
            tasks, _ = await client.tasks_in(task_list.href)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.info("Reading task list %s of %s failed: %s", task_list.name, account.address, e)
            continue
        add_tasks(stats, tasks, tz=tz)
    stats.counted_at = time.time()
    return stats


def combine(parts: Iterable[CalendarStats | None]) -> CalendarStats | None:
    """Several accounts as one."""
    present = [part for part in parts if part is not None and not part.error]
    if not present:
        return None
    zones = {part.zone for part in present}
    out = CalendarStats(
        zone=zones.pop() if len(zones) == 1 else "each calendar's own time zone",
        accounts=0,
        counted_at=min(part.counted_at for part in present),
    )
    for part in present:
        for name in ("months", "weeks", "days", "by_calendar", "people"):
            getattr(out, name).update(getattr(part, name))
        for day in range(7):
            for hour in range(24):
                out.grid[day][hour] += part.grid[day][hour]
        out.durations += part.durations
        out.unreadable += part.unreadable
        for name in ("calendars", "past_30", "next_7", "next_30", "hours_past_30",
                     "hours_next_7", "timed", "all_day", "recurring", "cancelled",
                     "invitations", "accounts"):
            setattr(out, name, getattr(out, name) + getattr(part, name))
        out.coming += part.coming
        out.todo += part.todo
    keep_soonest(out)
    return out


class CalendarCounter(MailCounter):
    """Reads each calendar account in the background and keeps the result."""

    kind = jobs.CALENDAR_COUNT
    result_type = CalendarStats

    def __init__(
        self,
        client_factory: Callable[[Any], Any] | None = None,
        *,
        max_age: float = COUNT_MAX_AGE,
        timeout: float = COUNT_TIMEOUT,
        concurrency: int = COUNT_CONCURRENCY,
    ):
        super().__init__(
            client_factory, max_age=max_age, timeout=timeout, concurrency=concurrency,
            recent=False,
        )

    @staticmethod
    def identity(account: Any) -> str:
        return _identity(account)

    @staticmethod
    def figures(result: Any) -> dict[str, int]:
        return {"calendars": result.calendars}

    async def count(self, account: Any) -> CalendarStats:  # type: ignore[override]
        """Ask the server; never raises (a failure is kept as the result's error)."""
        if self._factory is None:
            from mail_mcp.caldav_client import CalDavClient

            factory: Callable[[Any], Any] = CalDavClient
        else:
            factory = self._factory
        try:
            client = factory(account)
        except Exception as e:
            return CalendarStats(counted_at=time.time(), error=str(e) or type(e).__name__)
        try:
            return await asyncio.wait_for(collect(client, account), timeout=self.timeout)
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            reason = f"the server took more than {self.timeout:.0f} seconds to answer"
        except Exception as e:  # a count must never take the page down
            reason = getattr(e, "message", "") or str(e) or type(e).__name__
            logger.info("Reading the calendars of %s failed: %s", account.address, e)
        finally:
            with contextlib.suppress(Exception):
                await client.close()
        return CalendarStats(counted_at=time.time(), error=reason)
