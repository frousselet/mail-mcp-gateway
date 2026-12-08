"""The calendar tools, driven against the fake CalDAV server."""

from __future__ import annotations

import httpx
import pytest

from mail_mcp import server
from mail_mcp.caldav_client import CalDavClient
from mail_mcp.calendars import CalendarAccount, CalendarSet
from mail_mcp.events import build_event, parse_when


@pytest.fixture
def caldav_server():
    from fake_caldav import FakeCalDAVState, build_app

    state = FakeCalDAVState()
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
        default_calendar="Personal",
    )


@pytest.fixture
def tools(monkeypatch, calendar_account, caldav_server):
    """Single-account mode, with the CalDAV client pointed at the fake server."""
    monkeypatch.setattr(server, "_MULTITENANT", False)
    monkeypatch.setattr(server, "_ENV_CALENDARS", CalendarSet([calendar_account], "cal_test"))
    transport = httpx.ASGITransport(app=caldav_server.app)
    server._ENV_CALDAV.clear()
    server._ENV_CALDAV["cal_test"] = CalDavClient(calendar_account, transport=transport)
    yield server
    server._ENV_CALDAV.clear()


def unfold(ics: bytes) -> bytes:
    """Undo RFC 5545 line folding, so a value can be searched for whole."""
    return ics.replace(b"\r\n ", b"").replace(b"\n ", b"")


def _seed(caldav_server, summary, start, end, calendar="/calendars/ada/personal/", **kwargs):
    uid, ics = build_event(
        summary=summary,
        start=parse_when(start, "Europe/Paris"),
        end=parse_when(end, "Europe/Paris"),
        **kwargs,
    )
    caldav_server.seed(calendar, ics, summary.lower().replace(" ", "-"))
    return uid


async def test_list_calendars(tools):
    out = await tools.list_calendars()
    assert "Personal" in out
    assert "Team (read-only)" in out
    assert "read-only" in out


async def test_list_events_in_a_window(tools, caldav_server):
    _seed(caldav_server, "Point budget", "2026-09-24T10:00", "2026-09-24T11:00")
    _seed(caldav_server, "Trop tard", "2026-12-01T10:00", "2026-12-01T11:00")

    out = await tools.list_events(start="2026-09-24", end="2026-09-25")
    assert "Point budget" in out
    assert "Trop tard" not in out
    assert "2026-09-24 10:00 to 11:00" in out


async def test_list_events_rejects_a_backwards_window(tools):
    out = await tools.list_events(start="2026-09-25", end="2026-09-24")
    assert "ends before it starts" in out


async def test_search_events(tools, caldav_server):
    _seed(caldav_server, "Déjeuner Bob", "2026-09-24T12:00", "2026-09-24T13:00",
          location="Chez Marcel")
    _seed(caldav_server, "Revue produit", "2026-09-24T15:00", "2026-09-24T16:00")

    assert "Déjeuner Bob" in await tools.search_events(query="déjeuner",
                                                        start="2026-09-01", end="2026-10-01")
    assert "Déjeuner Bob" in await tools.search_events(query="marcel",
                                                        start="2026-09-01", end="2026-10-01")
    missing = await tools.search_events(query="rien", start="2026-09-01", end="2026-10-01")
    assert "No event" in missing


async def test_get_event(tools, caldav_server):
    uid = _seed(
        caldav_server, "Conseil", "2026-09-24T09:00", "2026-09-24T10:30",
        location="Salle 2", description="Ordre du jour joint",
        attendees=["Bob <bob@example.test>"],
    )
    out = await tools.get_event(uid=uid)
    assert "Conseil" in out
    assert "Salle 2" in out
    assert "bob@example.test" in out
    assert "Ordre du jour joint" in out


# --- time zones ---------------------------------------------------------------------


async def test_a_time_with_an_offset_is_stored_on_the_accounts_clock(tools, caldav_server):
    out = await tools.create_event(
        summary="Call", start="2026-12-09T10:00-05:00", end="2026-12-09T10:30-05:00"
    )
    assert "When: 2026-12-09 16:00 to 16:30, Europe/Paris time" in out
    uid = out.rpartition("Uid: ")[2].strip()
    stored = next(
        unfold(ics) for ics, _ in caldav_server.calendars["/calendars/ada/personal/"]
        .entries.values() if b"Call" in ics
    )
    # A named zone with its definition, never a made-up "UTC-05:00" one.
    assert b"DTSTART;TZID=Europe/Paris:20261209T160000" in stored
    assert b"BEGIN:VTIMEZONE" in stored and b"UTC-05" not in stored
    got = await tools.get_event(uid=uid)
    assert "When: 2026-12-09 16:00 to 16:30, Europe/Paris time" in got
    assert "set as" not in got


def _raw(caldav_server, uid: str, start: str, end: str, extra: str = "") -> None:
    ics = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\n"
        f"{extra}BEGIN:VEVENT\r\nUID:{uid}\r\nDTSTAMP:20261201T000000Z\r\n"
        f"SUMMARY:{uid}\r\n{start}\r\n{end}\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    caldav_server.seed("/calendars/ada/personal/", ics.encode(), uid)


async def test_an_event_set_in_another_zone_says_both_times(tools, caldav_server):
    # As this gateway wrote a time with an offset before: a TZID with no definition.
    _raw(caldav_server, "offset", 'DTSTART;TZID="UTC-05:00":20261209T100000',
         'DTEND;TZID="UTC-05:00":20261209T103000')
    _raw(caldav_server, "newyork", "DTSTART;TZID=America/New_York:20261209T100000",
         "DTEND;TZID=America/New_York:20261209T103000")
    for uid, zone in (("offset", "UTC-05:00"), ("newyork", "America/New_York")):
        out = await tools.get_event(uid=uid)
        assert (
            "When: 2026-12-09 16:00 to 16:30, Europe/Paris time "
            f"(set as 2026-12-09 10:00 to 10:30 in {zone})"
        ) in out
    listed = await tools.list_events(start="2026-12-09", end="2026-12-10")
    assert "Times in Europe/Paris." in listed
    assert "2026-12-09 16:00 to 16:30 (set as 2026-12-09 10:00 to 10:30 in UTC-05:00)" in listed


async def test_a_floating_time_is_said_to_be_one(tools, caldav_server):
    _raw(caldav_server, "floating", "DTSTART:20261209T100000", "DTEND:20261209T103000")
    out = await tools.get_event(uid="floating")
    assert "When: 2026-12-09 10:00 to 10:30 (floating time, the same in every zone)" in out
    free = await tools.find_free_time(start="2026-12-09", end="2026-12-09",
                                      duration_minutes=30)
    assert "2026-12-09 09:00 to 10:00" in free
    assert "2026-12-09 10:30 to 18:00" in free


async def test_people_given_as_server_paths_show_their_name_and_address(tools, caldav_server):
    _raw(
        caldav_server, "shared", "DTSTART:20261209T100000Z",
        "DTEND:20261209T110000Z\r\n"
        "ORGANIZER;CN=Francois R;EMAIL=fr@example.test:/1234567/principal/\r\n"
        "ATTENDEE;CN=Elise;PARTSTAT=ACCEPTED:urn:uuid:0f4a\r\n"
        "ATTENDEE;CN=Bob:mailto:bob@example.test",
    )
    out = await tools.get_event(uid="shared")
    assert "Organizer: Francois R <fr@example.test>" in out
    assert "principal" not in out and "urn:uuid" not in out
    assert "- Elise (accepted)" in out
    assert "- Bob <bob@example.test>" in out
    _raw(caldav_server, "nobody", "DTSTART:20261209T100000Z",
         "DTEND:20261209T110000Z\r\nORGANIZER:/1234567/principal/")
    assert "Organizer" not in await tools.get_event(uid="nobody")


async def test_get_event_searches_other_calendars(tools, caldav_server):
    uid = _seed(caldav_server, "Ailleurs", "2026-09-24T09:00", "2026-09-24T10:00",
                calendar="/calendars/ada/work/")
    out = await tools.get_event(uid=uid)
    assert "Ailleurs" in out
    assert "Work" in out


async def test_missing_event_is_explained(tools):
    out = await tools.get_event(uid="nope@example.test")
    assert out.startswith("Error:")
    assert "No event with UID" in out


async def test_create_event(tools, caldav_server):
    out = await tools.create_event(
        summary="Atelier",
        start="2026-09-24T14:00",
        duration_minutes=90,
        location="Paris",
        attendees="bob@example.test, carol@example.test",
    )
    assert "Created **Atelier**" in out
    stored = caldav_server.calendars["/calendars/ada/personal/"].entries
    assert any(b"Atelier" in ics for ics, _ in stored.values())
    assert any(b"bob@example.test" in unfold(ics) for ics, _ in stored.values())
    # The end was derived from the duration.
    assert "When: 2026-09-24 14:00 to 15:30, Europe/Paris time" in out


async def test_create_all_day_event(tools, caldav_server):
    out = await tools.create_event(summary="Congés", start="2026-10-01", end="2026-10-03",
                                   all_day=True)
    assert "Created **Congés**" in out
    stored = caldav_server.calendars["/calendars/ada/personal/"].entries
    assert any(b"DTSTART;VALUE=DATE:20261001" in ics for ics, _ in stored.values())


async def test_create_recurring_event(tools, caldav_server):
    out = await tools.create_event(summary="Standup", start="2026-09-24T09:30",
                                   duration_minutes=15, recurrence="FREQ=WEEKLY;COUNT=8")
    assert "Repeats: FREQ=WEEKLY;COUNT=8" in out
    stored = caldav_server.calendars["/calendars/ada/personal/"].entries
    assert any(b"RRULE:FREQ=WEEKLY;COUNT=8" in ics for ics, _ in stored.values())


async def test_bad_recurrence_is_explained(tools):
    out = await tools.create_event(summary="x", start="2026-09-24T09:00",
                                   recurrence="every other tuesday")
    assert out.startswith("Error:")
    assert "not a recurrence I understand" in out


async def test_bad_time_is_explained(tools):
    out = await tools.create_event(summary="x", start="la semaine prochaine")
    assert out.startswith("Error:")
    assert "not a date or time I understand" in out


async def test_update_event(tools, caldav_server):
    uid = _seed(caldav_server, "Avant", "2026-09-24T10:00", "2026-09-24T11:00")
    out = await tools.update_event(uid=uid, summary="Après", location="Lyon")
    assert "Updated **Après**" in out
    assert "title, location" in out
    stored = caldav_server.calendars["/calendars/ada/personal/"].entries
    assert any(b"Lyon" in ics for ics, _ in stored.values())


async def test_move_an_event_in_time(tools, caldav_server):
    uid = _seed(caldav_server, "Décalé", "2026-09-24T10:00", "2026-09-24T11:00")
    out = await tools.update_event(uid=uid, start="2026-09-25T15:00", end="2026-09-25T16:00")
    assert "Updated" in out
    listing = await tools.list_events(start="2026-09-25", end="2026-09-26")
    assert "2026-09-25 15:00 to 16:00" in listing


async def test_delete_event(tools, caldav_server):
    uid = _seed(caldav_server, "A supprimer", "2026-09-24T10:00", "2026-09-24T11:00")
    out = await tools.delete_event(uid=uid)
    assert "Deleted" in out
    assert caldav_server.calendars["/calendars/ada/personal/"].entries == {}


async def test_respond_to_an_invitation(tools, caldav_server):
    uid = _seed(
        caldav_server, "Invitation", "2026-09-24T10:00", "2026-09-24T11:00",
        organizer="boss@example.test",
        attendees=["ada@example.test", "bob@example.test"],
    )
    out = await tools.respond_to_event(uid=uid, response="accept")
    assert "as accept" in out
    stored = caldav_server.calendars["/calendars/ada/personal/"].entries
    ics = next(iter(stored.values()))[0].decode()
    assert "PARTSTAT=ACCEPTED" in ics
    assert ics.count("PARTSTAT=ACCEPTED") == 1  # only mine


async def test_responding_when_not_invited_is_explained(tools, caldav_server):
    uid = _seed(caldav_server, "Pas pour moi", "2026-09-24T10:00", "2026-09-24T11:00",
                attendees=["bob@example.test"])
    out = await tools.respond_to_event(uid=uid, response="accept")
    assert out.startswith("Error:")
    assert "not an attendee" in out


async def test_unknown_response_is_explained(tools, caldav_server):
    uid = _seed(caldav_server, "Invitation", "2026-09-24T10:00", "2026-09-24T11:00",
                attendees=["ada@example.test"])
    out = await tools.respond_to_event(uid=uid, response="peut-être")
    assert "not an answer I understand" in out


async def test_find_free_time(tools, caldav_server):
    _seed(caldav_server, "Matin", "2026-09-24T09:00", "2026-09-24T11:00")
    _seed(caldav_server, "Après-midi", "2026-09-24T14:00", "2026-09-24T15:00")

    out = await tools.find_free_time(
        start="2026-09-24", end="2026-09-24", duration_minutes=60
    )
    assert "2026-09-24 11:00 to 14:00" in out
    assert "2026-09-24 15:00 to 18:00" in out
    assert "2026-09-24 09:00" not in out


async def test_find_free_time_respects_the_requested_length(tools, caldav_server):
    _seed(caldav_server, "Bloc", "2026-09-24T09:00", "2026-09-24T17:30")
    out = await tools.find_free_time(
        start="2026-09-24", end="2026-09-24", duration_minutes=60
    )
    assert "No free slot" in out


async def test_read_only_account_refuses_every_write(tools, calendar_account, caldav_server):
    calendar_account.read_only = True
    uid = _seed(caldav_server, "Intouchable", "2026-09-24T10:00", "2026-09-24T11:00")
    for out in (
        await tools.create_event(summary="x", start="2026-09-24T10:00"),
        await tools.update_event(uid=uid, summary="y"),
        await tools.delete_event(uid=uid),
        await tools.respond_to_event(uid=uid, response="accept"),
    ):
        assert "read-only" in out
    assert caldav_server.calendars["/calendars/ada/personal/"].entries


async def test_list_accounts_shows_calendars(tools, monkeypatch):
    from mail_mcp.accounts import AccountSet

    monkeypatch.setattr(server, "_ENV_ACCOUNTS", AccountSet())
    out = await tools.list_accounts()
    assert "ada@example.test" in out
    assert "calendar account" in out
    assert "No mailbox is attached" in out


async def test_updating_works_against_a_server_with_stale_report_etags(tools, caldav_server):
    """The field bug: iCloud's query ETags are not the resource's validator."""
    caldav_server.stale_report_etags = True
    uid = _seed(caldav_server, "Point", "2026-09-22T20:30", "2026-09-22T21:00")

    out = await tools.update_event(
        uid=uid, start="2026-09-22T20:30", end="2026-09-22T21:30"
    )
    assert out.startswith("Updated"), out
    assert "changed" not in out

    listing = await tools.list_events(start="2026-09-22", end="2026-09-23")
    assert "2026-09-22 20:30 to 21:30" in listing


async def test_answering_and_deleting_also_survive_stale_etags(tools, caldav_server):
    caldav_server.stale_report_etags = True
    invite = _seed(caldav_server, "Invitation", "2026-09-24T10:00", "2026-09-24T11:00",
                   attendees=["ada@example.test"])
    assert "as accept" in await tools.respond_to_event(uid=invite, response="accept")

    doomed = _seed(caldav_server, "A supprimer", "2026-09-25T10:00", "2026-09-25T11:00")
    assert "Deleted" in await tools.delete_event(uid=doomed)


async def test_a_concurrent_edit_is_retried_then_reported(tools, caldav_server):
    uid = _seed(caldav_server, "Disputé", "2026-09-24T10:00", "2026-09-24T11:00")

    caldav_server.conflict_puts = 1  # one lost race is replayed transparently
    assert "Updated" in await tools.update_event(uid=uid, summary="Gagné")

    caldav_server.conflict_puts = 99  # a real fight is reported, not hidden
    out = await tools.update_event(uid=uid, summary="Perdu")
    assert out.startswith("Error:")
    assert "something else is editing it" in out
