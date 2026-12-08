"""Reading and writing iCalendar tasks (VTODO).

CalDAV keeps to-dos the way it keeps events: one ``VTODO`` per resource, in a
calendar collection that says it can hold them (``supported-calendar-component-
set``). Nextcloud Tasks, Thunderbird, Radicale or DAVx5 with an Android
tasks app all work this way, so one implementation covers them.

As for events, a change re-uses the resource read from the server and touches
only the properties asked for: alarms, categories, sub-task links and custom
X- properties stay as they were.

Completing a repeating task completes **this occurrence**: its dates move to
the next one and it stays open, which is what task apps do (a single VTODO,
not a growing list of done copies). When the rule has no next occurrence, the
task is completed for good.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from icalendar import Calendar, Todo

from mail_mcp.events import PRODID, EventError, _parse_rrule, _serialise, parse_when, zone

NEEDS_ACTION = "NEEDS-ACTION"
IN_PROCESS = "IN-PROCESS"
COMPLETED = "COMPLETED"
CANCELLED = "CANCELLED"

_STATUS_WORDS = {
    "needs-action": NEEDS_ACTION,
    "todo": NEEDS_ACTION,
    "to do": NEEDS_ACTION,
    "open": NEEDS_ACTION,
    "in-process": IN_PROCESS,
    "in-progress": IN_PROCESS,
    "in progress": IN_PROCESS,
    "started": IN_PROCESS,
    "completed": COMPLETED,
    "done": COMPLETED,
    "cancelled": CANCELLED,
    "canceled": CANCELLED,
}

# RFC 5545 3.8.1.9: 1 to 4 is high, 5 medium, 6 to 9 low, 0 undefined.
_PRIORITY_WORDS = {"high": 1, "medium": 5, "normal": 5, "low": 9, "none": 0}

_DAY_ONLY_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}|\d{2}/\d{2}/\d{4})$")
_DAY_OFFSET_RE = re.compile(r"^[+-]?\d+\s*[dwm]$", re.IGNORECASE)


class TaskError(EventError):
    """Raised when task arguments cannot be turned into a VTODO."""


# ---------------------------------------------------------------------------
# Values from the agent
# ---------------------------------------------------------------------------


def parse_due(value: str | date | datetime, tz: str = "UTC") -> date | datetime:
    """Read a due date, keeping a plain day a day.

    "2026-09-24", "today", "tomorrow" or "+3d" name a day, and a task due on
    a day has no time (a DATE value, as task apps write it). Anything with a
    time of day stays a time.
    """
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=zone(tz))
    if isinstance(value, date):
        return value
    text = str(value).strip()
    lowered = text.lower()
    if (
        lowered in ("today", "tomorrow", "yesterday")
        or _DAY_ONLY_RE.match(text)
        or _DAY_OFFSET_RE.match(text)
    ):
        return parse_when(text, tz).date()
    return parse_when(text, tz)


def parse_status(value: str) -> str:
    status = _STATUS_WORDS.get(value.strip().lower())
    if status is None:
        raise TaskError(
            f"{value!r} is not a task status I understand. Use needs-action, "
            "in-process, completed or cancelled."
        )
    return status


def parse_priority(value: str | int) -> int:
    """1 (highest) to 9 (lowest), 0 for none; or high, medium, low."""
    if isinstance(value, int) and not isinstance(value, bool):
        number = value
    else:
        text = str(value).strip().lower()
        if text in _PRIORITY_WORDS:
            return _PRIORITY_WORDS[text]
        try:
            number = int(text)
        except ValueError as e:
            raise TaskError(
                f"{value!r} is not a priority I understand. Use high, medium, low, "
                "none, or a number from 1 (highest) to 9 (lowest)."
            ) from e
    if not 0 <= number <= 9:
        raise TaskError("A priority goes from 1 (highest) to 9 (lowest), or 0 for none.")
    return number


def priority_word(priority: int) -> str:
    if 1 <= priority <= 4:
        return "high"
    if priority == 5:
        return "medium"
    if 6 <= priority <= 9:
        return "low"
    return ""


# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------


@dataclass
class TaskRecord:
    """One VTODO, flattened into what the tools return."""

    uid: str = ""
    summary: str = ""
    description: str = ""
    status: str = ""
    due: datetime | date | None = None
    start: datetime | date | None = None
    completed: datetime | None = None
    priority: int = 0
    percent: int | None = None
    categories: list[str] = field(default_factory=list)
    recurrence: str = ""
    recurrence_id: str = ""
    parent: str = ""  # UID of the task this one is a step of (RELATED-TO)
    href: str = ""
    etag: str = ""
    task_list: str = ""
    raw: bytes = b""

    @property
    def done(self) -> bool:
        if self.status:
            return self.status.upper() == COMPLETED
        return self.completed is not None

    @property
    def cancelled(self) -> bool:
        return self.status.upper() == CANCELLED

    @property
    def is_open(self) -> bool:
        return not self.done and not self.cancelled

    def due_moment(self, tz: str = "UTC") -> datetime | None:
        """When the task is due, on one clock: a day is due at its end."""
        if self.due is None:
            return None
        if isinstance(self.due, datetime):
            return self.due if self.due.tzinfo else self.due.replace(tzinfo=zone(tz))
        return datetime.combine(self.due, datetime.max.time(), tzinfo=zone(tz))

    def overdue(self, now: datetime, tz: str = "UTC") -> bool:
        moment = self.due_moment(tz)
        return self.is_open and moment is not None and moment < now


def _text(component, name: str) -> str:
    value = component.get(name)
    if value is None:
        return ""
    return str(value).strip()


def _decoded(component, name: str):
    if component.get(name) is None:
        return None
    try:
        return component.decoded(name)
    except Exception:
        return None


def _categories(component) -> list[str]:
    raw = component.get("categories")
    if raw is None:
        return []
    values = raw if isinstance(raw, list) else [raw]
    out: list[str] = []
    for value in values:
        cats = getattr(value, "cats", None)
        if cats is None:
            out += [part.strip() for part in str(value).split(",") if part.strip()]
        else:
            out += [str(cat).strip() for cat in cats if str(cat).strip()]
    return out


def _parent(component) -> str:
    raw = component.get("related-to")
    if raw is None:
        return ""
    for value in raw if isinstance(raw, list) else [raw]:
        params = getattr(value, "params", {}) or {}
        if str(params.get("RELTYPE", "PARENT")).upper() == "PARENT":
            return str(value).strip()
    return ""


def _number(component, name: str) -> int | None:
    value = component.get(name)
    if value is None:
        return None
    try:
        return int(str(value).strip())
    except ValueError:
        return None


def parse_tasks(
    raw: bytes | str, *, href: str = "", etag: str = "", task_list: str = ""
) -> list[TaskRecord]:
    """Parse one calendar resource into its tasks (usually a single one)."""
    if not raw:
        return []
    try:
        parsed = Calendar.from_ical(raw)
    except Exception as e:
        raise TaskError(f"This task could not be read: {e}") from e
    data = raw if isinstance(raw, bytes) else str(raw).encode()
    records = []
    for component in parsed.walk("VTODO"):
        start = _decoded(component, "dtstart")
        due = _decoded(component, "due")
        if due is None and start is not None and component.get("duration") is not None:
            duration = _decoded(component, "duration")
            due = start + duration if duration is not None else None
        completed = _decoded(component, "completed")
        rule = component.get("rrule")
        recurrence_id = component.get("recurrence-id")
        records.append(
            TaskRecord(
                uid=_text(component, "uid"),
                summary=_text(component, "summary"),
                description=_text(component, "description"),
                status=_text(component, "status").upper(),
                due=due,
                start=start,
                completed=completed if isinstance(completed, datetime) else None,
                priority=_number(component, "priority") or 0,
                percent=_number(component, "percent-complete"),
                categories=_categories(component),
                recurrence=rule.to_ical().decode() if rule is not None else "",
                recurrence_id=str(recurrence_id.to_ical().decode())
                if recurrence_id is not None
                else "",
                parent=_parent(component),
                href=href,
                etag=etag,
                task_list=task_list,
                raw=data,
            )
        )
    return records


def master_task(records: list[TaskRecord]) -> TaskRecord | None:
    """The task itself, not one of its modified occurrences."""
    for record in records:
        if not record.recurrence_id:
            return record
    return records[0] if records else None


def sort_key(task: TaskRecord, tz: str = "UTC") -> tuple:
    """Open tasks first, the soonest due first, then by priority and title.

    Done and cancelled ones follow, the most recently completed first.
    """
    if task.is_open:
        moment = task.due_moment(tz)
        return (
            0,
            moment is None,
            moment.timestamp() if moment is not None else 0.0,
            task.priority or 10,
            task.summary.lower(),
        )
    done_at = task.completed.timestamp() if task.completed is not None else 0.0
    return (1, False, -done_at, task.priority or 10, task.summary.lower())


# ---------------------------------------------------------------------------
# Building and editing
# ---------------------------------------------------------------------------


def _same_kind(value: date | datetime, like: date | datetime, tz: str) -> date | datetime:
    """``value`` as the same kind (day or time) as ``like``: RFC 5545 wants
    DTSTART and DUE of one value type."""
    if isinstance(like, datetime):
        if isinstance(value, datetime):
            return value
        return datetime.combine(value, datetime.min.time(), tzinfo=zone(tz))
    return value.date() if isinstance(value, datetime) else value


def _check_order(start: date | datetime | None, due: date | datetime | None) -> None:
    if start is not None and due is not None and due < start:
        raise TaskError("The task would be due before it starts.")


def build_task(
    *,
    summary: str,
    due: date | datetime | None = None,
    start: date | datetime | None = None,
    description: str = "",
    priority: int = 0,
    recurrence: str = "",
    tz: str = "UTC",
    uid: str = "",
) -> tuple[str, bytes]:
    """Build a new task; returns ``(uid, ics bytes)``."""
    if not summary.strip():
        raise TaskError("A task needs a title (summary).")
    if start is not None and due is not None:
        start = _same_kind(start, due, tz)
    _check_order(start, due)
    if recurrence and start is None and due is None:
        raise TaskError("A repeating task needs a due date or a start date to repeat from.")

    component = Todo()
    task_uid = uid or f"{uuid.uuid4()}@mail-mcp-gateway"
    now = datetime.now(UTC)
    component.add("uid", task_uid)
    component.add("dtstamp", now)
    component.add("created", now)
    component.add("last-modified", now)
    component.add("summary", summary.strip())
    component.add("status", NEEDS_ACTION)
    if start is not None:
        component.add("dtstart", start)
    if due is not None:
        component.add("due", due)
    if description:
        component.add("description", description)
    if priority:
        component.add("priority", priority)
    if recurrence:
        component.add("rrule", _parse_rrule(recurrence))

    calendar = Calendar()
    calendar.add("prodid", PRODID)
    calendar.add("version", "2.0")
    calendar.add_component(component)
    return task_uid, _serialise(calendar)


def _read(raw: bytes) -> tuple[Calendar, Any]:
    try:
        calendar = Calendar.from_ical(raw)
    except Exception as e:
        raise TaskError(f"This task could not be read: {e}") from e
    components = list(calendar.walk("VTODO"))
    if not components:
        raise TaskError("That calendar entry holds no task.")
    master = next((c for c in components if c.get("recurrence-id") is None), components[0])
    return calendar, master


def _replace(component, name: str, value: Any) -> None:
    component.pop(name, None)
    if value is not None:
        component.add(name, value)


def _touch(component) -> None:
    now = datetime.now(UTC)
    _replace(component, "dtstamp", now)
    _replace(component, "last-modified", now)
    sequence = int(component.get("sequence", 0) or 0)
    _replace(component, "sequence", sequence + 1)


def _set_status(component, status: str) -> None:
    """Set STATUS, with COMPLETED and PERCENT-COMPLETE kept consistent."""
    _replace(component, "status", status)
    if status == COMPLETED:
        _replace(component, "completed", datetime.now(UTC))
        _replace(component, "percent-complete", 100)
        return
    component.pop("completed", None)
    if status == NEEDS_ACTION and _number(component, "percent-complete") == 100:
        component.pop("percent-complete", None)


def edit_task(
    raw: bytes,
    *,
    summary: str | None = None,
    description: str | None = None,
    due: date | datetime | None = None,
    clear_due: bool = False,
    start: date | datetime | None = None,
    clear_start: bool = False,
    priority: int | None = None,
    status: str | None = None,
    percent: int | None = None,
    recurrence: str | None = None,
    tz: str = "UTC",
) -> bytes:
    """Apply changes to an existing task, keeping everything else intact."""
    calendar, component = _read(raw)

    if summary is not None:
        if not summary.strip():
            raise TaskError("A task needs a title (summary).")
        _replace(component, "summary", summary.strip())
    if description is not None:
        _replace(component, "description", description or None)
    if priority is not None:
        _replace(component, "priority", priority or None)

    current_due = _decoded(component, "due")
    current_start = _decoded(component, "dtstart")
    new_due = None if clear_due else (due if due is not None else current_due)
    new_start = None if clear_start else (start if start is not None else current_start)
    if new_due is not None and new_start is not None:
        # The date just given sets the kind (a day, or a time of day).
        if due is not None:
            new_start = _same_kind(new_start, new_due, tz)
        elif start is not None:
            new_due = _same_kind(new_due, new_start, tz)
    if due is not None or start is not None or clear_due or clear_start:
        _check_order(new_start, new_due)
        component.pop("duration", None)
        _replace(component, "due", new_due)
        _replace(component, "dtstart", new_start)

    if recurrence is not None:
        component.pop("rrule", None)
        if recurrence:
            if component.get("dtstart") is None and component.get("due") is None:
                raise TaskError(
                    "A repeating task needs a due date or a start date to repeat from."
                )
            component.add("rrule", _parse_rrule(recurrence))
    if percent is not None:
        if not 0 <= percent <= 100:
            raise TaskError("Progress is a percentage, from 0 to 100.")
        _replace(component, "percent-complete", percent)
    if status is not None:
        _set_status(component, status)

    _touch(component)
    return _serialise(calendar)


def _as_datetime(value: date | datetime) -> datetime:
    if isinstance(value, datetime):
        return value
    return datetime.combine(value, datetime.min.time())


def _next_occurrence(component) -> tuple[timedelta, int] | None:
    """How far the next occurrence is from this one, and how many occurrences
    of the rule that step passes (an EXDATE still counts toward COUNT, RFC
    5545 3.8.5.3), or None if there is no next one.

    RRULE counts from DTSTART, or from DUE when the task has no start (as task
    apps write a repeating task with only a due date).
    """
    from dateutil.rrule import rrulestr  # a dependency of icalendar

    anchor = _decoded(component, "dtstart")
    if anchor is None:
        anchor = _decoded(component, "due")
    rule = component.get("rrule")
    if anchor is None or rule is None:
        return None
    first = _as_datetime(anchor)
    text = rule.to_ical().decode()
    if first.tzinfo is None:
        # A floating or all-day anchor: an UNTIL in UTC is read as a plain time.
        text = re.sub(r"(UNTIL=\d{8}T\d{6})Z", r"\1", text)
    try:
        rules = rrulestr(f"RRULE:{text}", dtstart=first, forceset=True)
    except (ValueError, TypeError) as e:
        raise TaskError(
            f"This task repeats by a rule I cannot follow ({text}), so I did not touch "
            "it. Change its status with update_task instead."
        ) from e
    for item in _exdates(component):
        moment = _as_datetime(item)
        if (moment.tzinfo is None) == (first.tzinfo is None):
            rules.exdate(moment)
    try:
        upcoming = rules.after(first, inc=False)
    except TypeError:
        return None
    if upcoming is None:
        return None
    plain = rrulestr(f"RRULE:{text}", dtstart=first)
    passed = sum(1 for moment in plain.between(first, upcoming, inc=True) if moment < upcoming)
    return upcoming - first, max(1, passed)


def _exdates(component) -> list[date | datetime]:
    raw = component.get("exdate")
    if raw is None:
        return []
    out: list[date | datetime] = []
    for entry in raw if isinstance(raw, list) else [raw]:
        for item in getattr(entry, "dts", []):
            out.append(item.dt)
    return out


def complete_task(raw: bytes, *, done: bool = True) -> tuple[bytes, date | datetime | None]:
    """Mark a task done (or open again).

    Returns the new bytes and, for a repeating task that moved on to its next
    occurrence, the new due date (or start, when it has no due date).
    """
    calendar, component = _read(raw)
    if not done:
        _set_status(component, NEEDS_ACTION)
        _touch(component)
        return _serialise(calendar), None

    step = _next_occurrence(component)
    if step is None:
        _set_status(component, COMPLETED)
        _touch(component)
        return _serialise(calendar), None

    delta, passed = step
    for name in ("dtstart", "due"):
        value = _decoded(component, name)
        if value is not None:
            _replace(component, name, value + delta)
    rule = component.get("rrule")
    count = rule.get("COUNT") if rule is not None else None
    if count:
        # The rule now counts from the next occurrence: the ones behind it
        # (done, or excluded) are no longer part of it.
        rule["COUNT"] = [max(1, int(count[0]) - passed)]
    _set_status(component, NEEDS_ACTION)
    component.pop("percent-complete", None)
    _touch(component)
    moved = _decoded(component, "due")
    if moved is None:
        moved = _decoded(component, "dtstart")
    return _serialise(calendar), moved
