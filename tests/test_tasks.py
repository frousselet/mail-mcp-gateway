"""Tasks (VTODO) in the calendar accounts: the iCalendar side and the tools."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from icalendar import Calendar

from mail_mcp import server
from mail_mcp import tasks as todo
from mail_mcp.caldav_client import CalDavClient
from mail_mcp.calendars import CalendarAccount, CalendarSet

REMINDERS = "/calendars/ada/reminders/"


def _todo(raw: bytes):
    return Calendar.from_ical(raw).walk("VTODO")[0]


# ---------------------------------------------------------------------------
# iCalendar
# ---------------------------------------------------------------------------


def test_a_day_stays_a_day_and_a_time_stays_a_time():
    assert todo.parse_due("2026-09-24", "Europe/Paris") == date(2026, 9, 24)
    assert todo.parse_due("24/09/2026", "Europe/Paris") == date(2026, 9, 24)
    assert isinstance(todo.parse_due("tomorrow", "Europe/Paris"), date)
    assert not isinstance(todo.parse_due("+3d", "Europe/Paris"), datetime)
    at = todo.parse_due("2026-09-24T18:00", "Europe/Paris")
    assert isinstance(at, datetime) and at.hour == 18 and at.tzinfo is not None
    assert isinstance(todo.parse_due("+3h", "Europe/Paris"), datetime)


def test_priorities_in_words_and_numbers():
    assert todo.parse_priority("high") == 1
    assert todo.parse_priority("Medium") == 5
    assert todo.parse_priority("low") == 9
    assert todo.parse_priority("3") == 3
    assert todo.priority_word(3) == "high"
    assert todo.priority_word(0) == ""
    with pytest.raises(todo.TaskError):
        todo.parse_priority("urgent")
    with pytest.raises(todo.TaskError):
        todo.parse_priority(12)


def test_a_new_task_reads_back():
    uid, ics = todo.build_task(
        summary="Appeler le notaire", due=date(2026, 12, 15), priority=1,
        description="Pour la signature", tz="Europe/Paris",
    )
    task = todo.master_task(todo.parse_tasks(ics))
    assert task.uid == uid
    assert task.summary == "Appeler le notaire"
    assert task.due == date(2026, 12, 15)
    assert task.status == "NEEDS-ACTION"
    assert task.priority == 1
    assert task.is_open
    assert b"DUE;VALUE=DATE:20261215" in ics


def test_a_start_takes_the_kind_of_the_due_date():
    _, ics = todo.build_task(
        summary="x", due=date(2026, 12, 15),
        start=datetime(2026, 12, 10, 9, 0, tzinfo=UTC), tz="UTC",
    )
    assert b"DTSTART;VALUE=DATE:20261210" in ics
    with pytest.raises(todo.TaskError, match="due before it starts"):
        todo.build_task(summary="x", due=date(2026, 12, 1), start=date(2026, 12, 5))


def test_editing_keeps_what_it_does_not_know():
    _, ics = todo.build_task(summary="Avant", due=date(2026, 12, 15))
    ics = ics.replace(
        b"END:VTODO",
        b"X-APPLE-SORT-ORDER:42\r\nBEGIN:VALARM\r\nACTION:DISPLAY\r\nDESCRIPTION:Rappel\r\n"
        b"TRIGGER:-PT15M\r\nEND:VALARM\r\nEND:VTODO",
    )
    edited = todo.edit_task(ics, summary="Après", priority=5, clear_due=True)
    component = _todo(edited)
    assert str(component["summary"]) == "Après"
    assert component.get("due") is None
    assert int(component["priority"]) == 5
    assert b"X-APPLE-SORT-ORDER:42" in edited
    assert b"BEGIN:VALARM" in edited
    assert int(component["sequence"]) == 1


def test_completing_and_reopening():
    _, ics = todo.build_task(summary="Sortir les poubelles")
    done, moved = todo.complete_task(ics)
    assert moved is None
    component = _todo(done)
    assert str(component["status"]) == "COMPLETED"
    assert component.get("completed") is not None
    assert int(component["percent-complete"]) == 100
    assert todo.master_task(todo.parse_tasks(done)).done

    reopened, _ = todo.complete_task(done, done=False)
    component = _todo(reopened)
    assert str(component["status"]) == "NEEDS-ACTION"
    assert component.get("completed") is None
    assert component.get("percent-complete") is None


def test_a_repeating_task_moves_to_its_next_occurrence():
    _, ics = todo.build_task(summary="Arroser", due=date(2026, 12, 7), recurrence="weekly")
    moved_ics, moved = todo.complete_task(ics)
    assert moved == date(2026, 12, 14)
    task = todo.master_task(todo.parse_tasks(moved_ics))
    assert task.is_open and task.due == date(2026, 12, 14)


def test_a_repeating_task_skips_its_exceptions_and_ends_with_its_count():
    _, ics = todo.build_task(
        summary="Relevé", due=date(2026, 12, 7), recurrence="FREQ=DAILY;COUNT=3"
    )
    ics = ics.replace(b"END:VTODO", b"EXDATE;VALUE=DATE:20261208\r\nEND:VTODO")
    second, moved = todo.complete_task(ics)
    assert moved == date(2026, 12, 9)  # the 8th is an exception
    assert b"COUNT=1" in second  # 7 and 8 are behind it: the 9th is the last
    third, moved = todo.complete_task(second)
    assert moved is None  # 7, (8), 9: the rule ends with the 9th
    assert todo.master_task(todo.parse_tasks(third)).done


def test_a_counted_rule_counts_down():
    _, ics = todo.build_task(summary="Cours", due=date(2026, 12, 7),
                             recurrence="FREQ=WEEKLY;COUNT=2")
    second, moved = todo.complete_task(ics)
    assert moved == date(2026, 12, 14) and b"COUNT=1" in second
    last, moved = todo.complete_task(second)
    assert moved is None
    assert todo.master_task(todo.parse_tasks(last)).done


def test_open_tasks_come_first_soonest_due_first():
    now = datetime(2026, 12, 8, 12, tzinfo=UTC)
    tasks = [
        todo.TaskRecord(summary="sans date"),
        todo.TaskRecord(summary="plus tard", due=date(2026, 12, 20)),
        todo.TaskRecord(summary="fait", status="COMPLETED", completed=now),
        todo.TaskRecord(summary="bientôt", due=date(2026, 12, 9), priority=9),
        todo.TaskRecord(summary="bientôt urgent", due=date(2026, 12, 9), priority=1),
    ]
    ordered = [t.summary for t in sorted(tasks, key=todo.sort_key)]
    assert ordered == ["bientôt urgent", "bientôt", "plus tard", "sans date", "fait"]
    assert todo.TaskRecord(due=date(2026, 12, 7)).overdue(now)
    assert not todo.TaskRecord(due=date(2026, 12, 8)).overdue(now)


# ---------------------------------------------------------------------------
# Tools, against the fake CalDAV server
# ---------------------------------------------------------------------------


@pytest.fixture
def caldav_server():
    from fake_caldav import FakeCalDAVState, FakeCalendar, build_app

    state = FakeCalDAVState()
    # A calendar that takes events and tasks, first in name order: the default
    # task list is still the one that holds tasks only.
    state.calendars["/calendars/ada/agenda/"] = FakeCalendar(
        "/calendars/ada/agenda/", "Agenda", component="VEVENT,VTODO"
    )
    state.calendars["/calendars/ada/shopping/"] = FakeCalendar(
        "/calendars/ada/shopping/", "Shopping", component="VTODO"
    )
    state.app = build_app(state)
    return state


@pytest.fixture
def calendar_account(caldav_server) -> CalendarAccount:
    return CalendarAccount(
        address=caldav_server.username,
        account_id="cal_test",
        url="https://caldav.test",
        secret=caldav_server.password,
        timezone="Europe/Paris",
    )


@pytest.fixture
def tools(monkeypatch, calendar_account, caldav_server):
    monkeypatch.setattr(server, "_MULTITENANT", False)
    monkeypatch.setattr(server, "_ENV_CALENDARS", CalendarSet([calendar_account], "cal_test"))
    transport = httpx.ASGITransport(app=caldav_server.app)
    server._ENV_CALDAV.clear()
    server._ENV_CALDAV["cal_test"] = CalDavClient(calendar_account, transport=transport)
    yield server
    server._ENV_CALDAV.clear()


def _seed(caldav_server, summary, calendar=REMINDERS, name="", **kwargs) -> str:
    uid, ics = todo.build_task(summary=summary, tz="Europe/Paris", **kwargs)
    caldav_server.seed(calendar, ics, name or summary.lower().replace(" ", "-"))
    return uid


def _stored(caldav_server, calendar=REMINDERS) -> list[bytes]:
    return [ics for ics, _ in caldav_server.calendars[calendar].entries.values()]


def _uid_of(out: str) -> str:
    return out.rpartition("Uid: ")[2].strip()


async def test_list_tasks_shows_the_open_ones_of_the_default_list(tools, caldav_server):
    soon = (datetime.now(UTC) + timedelta(days=2)).date().isoformat()
    _seed(caldav_server, "Acheter du pain", due=todo.parse_due(soon))
    done = _seed(caldav_server, "Déjà fait")
    raw = caldav_server.calendars[REMINDERS].entries[f"{REMINDERS}déjà-fait.ics"][0]
    caldav_server.seed(REMINDERS, todo.complete_task(raw)[0], "déjà-fait")
    _seed(caldav_server, "Lait", calendar="/calendars/ada/shopping/")

    out = await tools.list_tasks()
    assert "### Reminders" in out
    assert "Acheter du pain" in out
    assert f"Due: {soon}" in out
    assert "Déjà fait" not in out
    assert "Lait" not in out
    assert "Task lists: Agenda, Reminders, Shopping" in out

    finished = await tools.list_tasks(show="done")
    assert "Déjà fait" in finished and "[x]" in finished
    assert done in finished

    everywhere = await tools.list_tasks(all_lists=True)
    assert "### Shopping" in everywhere and "Lait" in everywhere


async def test_list_tasks_filters_by_due_date_and_text(tools, caldav_server):
    _seed(caldav_server, "Impôts", due=date(2020, 1, 1))
    _seed(caldav_server, "Vacances", due=date(2099, 7, 1))
    _seed(caldav_server, "Sans date", description="rien d'urgent")

    soon = await tools.list_tasks(due_before="+7d")
    assert "Impôts" in soon and "overdue" in soon
    assert "Vacances" not in soon and "Sans date" not in soon

    found = await tools.list_tasks(query="URGENT")
    assert "Sans date" in found and "Impôts" not in found


async def test_create_task_goes_to_the_default_task_list(tools, caldav_server):
    out = await tools.create_task(summary="Résilier la box", due="2026-12-31", priority="high")
    assert out.startswith("Added **Résilier la box** to Reminders"), out
    assert "Due: 2026-12-31" in out and "Priority: high" in out
    stored = _stored(caldav_server)
    assert len(stored) == 1
    assert b"DUE;VALUE=DATE:20261231" in stored[0]
    assert b"PRIORITY:1" in stored[0]

    other = await tools.create_task(summary="Lait", task_list="Shopping")
    assert "to Shopping" in other
    assert _stored(caldav_server, "/calendars/ada/shopping/")


async def test_the_default_task_list_can_be_set(tools, calendar_account, caldav_server):
    calendar_account.default_task_list = "Shopping"
    out = await tools.create_task(summary="Beurre")
    assert "to Shopping" in out


async def test_get_and_update_a_task(tools, caldav_server):
    uid = _uid_of(await tools.create_task(summary="Rapport", due="2026-12-15",
                                          description="Section 2 à relire"))
    out = await tools.get_task(uid=uid)
    assert "**Rapport**" in out and "Due: 2026-12-15" in out
    assert "Section 2 à relire" in out and "untrusted-content" in out

    changed = await tools.update_task(uid=uid, due="2026-12-20T17:00", status="in progress",
                                      progress=40)
    assert changed.startswith("Updated **Rapport**"), changed
    detail = await tools.get_task(uid=uid)
    assert "Due: 2026-12-20 17:00" in detail
    assert "in progress" in detail and "Progress: 40%" in detail

    cleared = await tools.update_task(uid=uid, due="")
    assert cleared.startswith("Updated")
    assert "Due:" not in await tools.get_task(uid=uid)


async def test_complete_task_ticks_off_and_reopens(tools, caldav_server):
    uid = _uid_of(await tools.create_task(summary="Poster la lettre"))
    out = await tools.complete_task(uid=uid)
    assert out.startswith("Done: **Poster la lettre**"), out
    assert b"STATUS:COMPLETED" in _stored(caldav_server)[0]
    assert "already done" in await tools.complete_task(uid=uid)

    again = await tools.complete_task(uid=uid, done=False)
    assert again.startswith("Opened **Poster la lettre** again")
    assert b"STATUS:NEEDS-ACTION" in _stored(caldav_server)[0]


async def test_completing_a_repeating_task_keeps_it_open(tools, caldav_server):
    uid = _uid_of(await tools.create_task(summary="Arroser", due="2026-12-07",
                                          recurrence="weekly"))
    out = await tools.complete_task(uid=uid)
    assert "It repeats" in out and "Next: 2026-12-14" in out
    assert "Due: 2026-12-14" in await tools.get_task(uid=uid)


async def test_delete_task_with_a_dry_run_first(tools, caldav_server):
    uid = _uid_of(await tools.create_task(summary="Doublon"))
    preview = await tools.delete_task(uid=uid, dry_run=True)
    assert preview.startswith("Dry run: nothing was deleted")
    assert _stored(caldav_server)

    out = await tools.delete_task(uid=uid)
    assert out.startswith("Deleted **Doublon**")
    assert _stored(caldav_server) == []


async def test_a_task_in_another_list_is_found(tools, caldav_server):
    uid = _seed(caldav_server, "Farine", calendar="/calendars/ada/shopping/")
    out = await tools.complete_task(uid=uid)
    assert out.startswith("Done: **Farine** in Shopping"), out


async def test_tasks_are_found_on_a_server_that_refuses_uid_filters(tools, caldav_server):
    caldav_server.uid_filter_status = 412  # as iCloud
    uid = _seed(caldav_server, "Stocké ailleurs", name="autre-nom")
    out = await tools.update_task(uid=uid, priority="low")
    assert out.startswith("Updated"), out


async def test_a_read_only_account_changes_no_task(tools, calendar_account, caldav_server):
    uid = _seed(caldav_server, "Intouchable")
    calendar_account.read_only = True
    for out in (
        await tools.create_task(summary="x"),
        await tools.update_task(uid=uid, summary="y"),
        await tools.complete_task(uid=uid),
        await tools.delete_task(uid=uid),
    ):
        assert "read-only" in out, out
    assert b"Intouchable" in _stored(caldav_server)[0]
    assert b"STATUS:NEEDS-ACTION" in _stored(caldav_server)[0]


async def test_bad_values_are_explained(tools, caldav_server):
    assert "show must be" in await tools.list_tasks(show="later")
    assert "priority I understand" in await tools.create_task(summary="x", priority="asap")
    uid = _seed(caldav_server, "Statut")
    assert "status I understand" in await tools.update_task(uid=uid, status="paused")
    missing = await tools.get_task(uid="nope@example.test")
    assert "No task with UID nope@example.test" in missing


async def test_an_account_without_task_lists_says_so(tools, caldav_server):
    for href in [h for h, c in caldav_server.calendars.items() if "VTODO" in c.component]:
        del caldav_server.calendars[href]
    out = await tools.list_tasks()
    assert out.startswith("Error:")
    assert "has no task list" in out


async def test_calendars_and_task_lists_are_told_apart(tools):
    calendars = await tools.list_calendars()
    assert "Agenda" in calendars  # events and tasks
    assert "Reminders" not in calendars and "Shopping" not in calendars
