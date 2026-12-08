"""Finding an event by UID on a server that refuses UID filters, as iCloud does.

The field bug (2026-12-08): every update_event and delete_event on iCloud
failed with "the event changed underneath it", while create_event worked.
iCloud answers any calendar-query carrying a UID filter with 412
(python-caldav issue 783), and the gateway read that 412 as a lost race.
"""

from __future__ import annotations

import httpx
import pytest

from mail_mcp import server
from mail_mcp.caldav_client import CalDavClient, CalDavError
from mail_mcp.calendars import CalendarAccount, CalendarSet
from mail_mcp.events import build_event, parse_when


@pytest.fixture
def caldav_server():
    from fake_caldav import FakeCalDAVState, build_app

    state = FakeCalDAVState()
    state.app = build_app(state)
    state.uid_filter_status = 412  # as iCloud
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
    monkeypatch.setattr(server, "_MULTITENANT", False)
    monkeypatch.setattr(server, "_ENV_CALENDARS", CalendarSet([calendar_account], "cal_test"))
    transport = httpx.ASGITransport(app=caldav_server.app)
    server._ENV_CALDAV.clear()
    server._ENV_CALDAV["cal_test"] = CalDavClient(calendar_account, transport=transport)
    yield server
    server._ENV_CALDAV.clear()


def _seed(caldav_server, summary, start, end, calendar="/calendars/ada/personal/", name=""):
    """Store an event under a name that is not its UID (as other apps may)."""
    uid, ics = build_event(
        summary=summary,
        start=parse_when(start, "Europe/Paris"),
        end=parse_when(end, "Europe/Paris"),
    )
    caldav_server.seed(calendar, ics, name or summary.lower().replace(" ", "-"))
    return uid


def _uid_queries(caldav_server) -> int:
    return sum(1 for method, _ in caldav_server.requests if method == "REPORT")


async def test_an_event_created_by_the_gateway_is_changed_and_deleted(tools, caldav_server):
    out = await tools.create_event(
        summary="Emballage des cartons", start="2026-12-17", end="2026-12-27", all_day=True
    )
    uid = out.rpartition("Uid: ")[2].strip()

    moved = await tools.update_event(uid=uid, start="2026-12-18", end="2026-12-28")
    assert moved.startswith("Updated"), moved
    listing = await tools.list_events(start="2026-12-18", end="2026-12-19")
    assert "2026-12-18 to 2026-12-28 (all day)" in listing

    gone = await tools.delete_event(uid=uid)
    assert gone.startswith("Deleted"), gone
    assert caldav_server.calendars["/calendars/ada/personal/"].entries == {}


async def test_an_event_stored_under_another_name_is_found_too(tools, caldav_server):
    uid = _seed(caldav_server, "Déménagement", "2026-12-28T09:00", "2026-12-28T18:00")

    out = await tools.get_event(uid=uid)
    assert "Déménagement" in out
    assert "Error" not in out

    moved = await tools.update_event(uid=uid, start="2026-12-29T09:00")
    assert moved.startswith("Updated"), moved


async def test_the_refused_filter_is_asked_only_once(tools, caldav_server):
    first = _seed(caldav_server, "Un", "2026-12-28T09:00", "2026-12-28T10:00")
    second = _seed(caldav_server, "Deux", "2026-12-29T09:00", "2026-12-29T10:00")

    await tools.get_event(uid=first)
    after_first = _uid_queries(caldav_server)
    assert after_first == 2  # the refused UID filter, then the UID listing
    await tools.get_event(uid=second)
    assert _uid_queries(caldav_server) == after_first + 1  # the listing alone


async def test_an_event_in_another_calendar_is_found(tools, caldav_server):
    uid = _seed(caldav_server, "Nettoyage", "2027-01-04T09:00", "2027-01-04T12:00",
                calendar="/calendars/ada/work/")
    out = await tools.delete_event(uid=uid)
    assert out.startswith("Deleted"), out
    assert "Work" in out


async def test_a_missing_event_is_reported_as_missing(tools):
    out = await tools.update_event(uid="nope@example.test", summary="x")
    assert out.startswith("Error:")
    assert "No event with UID nope@example.test" in out
    assert "changed underneath" not in out


async def test_a_server_that_honours_the_filter_still_gets_it(caldav_server, calendar_account):
    caldav_server.uid_filter_status = 0
    uid = _seed(caldav_server, "Filtré", "2026-12-28T09:00", "2026-12-28T10:00")
    client = CalDavClient(calendar_account, transport=httpx.ASGITransport(app=caldav_server.app))
    try:
        found, _ = await client.find_by_uid(uid, calendar="Personal")
    finally:
        await client.close()
    assert found is not None and found.summary == "Filtré"
    assert _uid_queries(caldav_server) == 1


async def test_a_412_on_a_query_is_not_called_a_conflict(caldav_server, calendar_account):
    client = CalDavClient(calendar_account, transport=httpx.ASGITransport(app=caldav_server.app))
    try:
        await client.list_calendars()
        with pytest.raises(CalDavError) as excinfo:
            await client._request(
                "REPORT",
                client.absolute("/calendars/ada/personal/"),
                body='<c:text-match collation="i;octet">x</c:text-match>',
                what="lookup by UID",
            )
    finally:
        await client.close()
    assert excinfo.value.status == 412
    assert "changed underneath" not in str(excinfo.value)
    assert "refused the lookup by UID" in str(excinfo.value)


async def test_a_refused_write_names_the_rule_not_the_password(tools, caldav_server):
    uid = _seed(caldav_server, "Partagé", "2026-12-28T09:00", "2026-12-28T10:00")
    caldav_server.refuse_writes = "allowed-attendee-scheduling-object-change"

    out = await tools.update_event(uid=uid, summary="Changé")
    assert out.startswith("Error: The CalDAV server refused the event update.")
    assert "allowed-attendee-scheduling-object-change" in out
    assert "login rejected" not in out
    assert "app-specific password" not in out
