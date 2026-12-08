"""The index of the events and tasks, kept current from the fake CalDAV server."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

import httpx
import pytest
from test_semantic import LocalEmbedder

from mail_mcp import server, web
from mail_mcp.caldav_client import CalDavClient
from mail_mcp.calendar_index import CalendarIndex, CalendarIndexer
from mail_mcp.calendars import CalendarAccount, CalendarSet
from mail_mcp.events import build_event, parse_when
from mail_mcp.tasks import build_task

PERSONAL = "/calendars/ada/personal/"
WORK = "/calendars/ada/work/"
REMINDERS = "/calendars/ada/reminders/"


@pytest.fixture
def caldav_server():
    from fake_caldav import FakeCalDAVState, build_app

    state = FakeCalDAVState()
    state.app = build_app(state)
    return state


@pytest.fixture
def account(caldav_server) -> CalendarAccount:
    return CalendarAccount(
        address=caldav_server.username,
        account_id="cal_test",
        url="https://caldav.test",
        secret=caldav_server.password,
        timezone="Europe/Paris",
        default_calendar="Personal",
        index=True,
    )


@pytest.fixture
def accounts(account) -> list[CalendarAccount]:
    return [account]


@pytest.fixture
def cal_index() -> CalendarIndex:
    return CalendarIndex()


@pytest.fixture
def embedder() -> LocalEmbedder:
    return LocalEmbedder()


@pytest.fixture
async def cal_indexer(cal_index, accounts, caldav_server, embedder):
    transport = httpx.ASGITransport(app=caldav_server.app)
    indexer = CalendarIndexer(
        cal_index,
        lambda: accounts,
        embedder=embedder,
        client_factory=lambda calendar: CalDavClient(calendar, transport=transport),
    )
    yield indexer
    await indexer.stop()


def _event(caldav_server, summary, start, end, calendar=PERSONAL, name="", **kwargs) -> str:
    uid, ics = build_event(
        summary=summary,
        start=parse_when(start, "Europe/Paris"),
        end=parse_when(end, "Europe/Paris"),
        **kwargs,
    )
    caldav_server.seed(calendar, ics, name or summary.lower().replace(" ", "-"))
    return uid


def _task(caldav_server, summary, name="", **kwargs) -> str:
    uid, ics = build_task(summary=summary, tz="Europe/Paris", **kwargs)
    caldav_server.seed(REMINDERS, ics, name or summary.lower().replace(" ", "-"))
    return uid


def _seed(caldav_server) -> dict[str, str]:
    return {
        "old": _event(caldav_server, "Dentiste", "2019-03-04T09:30", "2019-03-04T10:00",
                      description="Détartrage"),
        "far": _event(caldav_server, "Dentiste contrôle", "2031-06-02T14:00",
                      "2031-06-02T14:30", calendar=WORK),
        "meeting": _event(caldav_server, "Réunion de copropriété", "2026-12-14T18:00",
                          "2026-12-14T20:00", location="Salle des fêtes",
                          attendees=["syndic@example.test"]),
        "task": _task(caldav_server, "Payer la facture EDF", due=date(2026, 12, 20),
                      description="Montant : 84,20 €"),
    }


async def test_every_event_and_task_is_indexed_whatever_its_date(cal_indexer, caldav_server):
    uids = _seed(caldav_server)
    await cal_indexer.run_once()
    index = cal_indexer.index
    status = index.status("cal_test")
    assert (status["events"], status["tasks"], status["error"]) == (3, 1, "")
    hits, total = index.search("dentiste", ["cal_test"])
    assert total == 2
    assert {hit.uid for hit in hits} == {uids["old"], uids["far"]}
    assert {hit.calendar for hit in hits} == {"Personal", "Work"}
    # Accents and case folded, in the title, the place, the people and the notes.
    for query in ("reunion copropriete", "salle des fetes", "syndic", "detartrage"):
        found, _ = index.search(query, ["cal_test"])
        assert found, query
    hits, _ = index.search("facture", ["cal_test"])
    assert (hits[0].uid, hits[0].kind, hits[0].due_day) == (uids["task"], "task", "2026-12-20")
    hits, _ = index.search("dentiste", ["cal_test"], kind="task")
    assert hits == []
    since = parse_when("2026-01-01", "Europe/Paris").timestamp()
    hits, _ = index.search("dentiste", ["cal_test"], since=since)
    assert [hit.uid for hit in hits] == [uids["far"]]


async def test_only_new_and_changed_entries_are_read_again(cal_indexer, caldav_server):
    _seed(caldav_server)
    await cal_indexer.run_once()
    reads = caldav_server.multigets
    await cal_indexer.run_once()
    assert caldav_server.multigets == reads  # nothing changed, nothing read
    uid = _event(caldav_server, "Dentiste", "2019-03-04T11:00", "2019-03-04T11:30",
                 name="dentiste", description="Plombage")  # same href, new ETag
    del caldav_server.calendars[WORK].entries[f"{WORK}dentiste-contrôle.ics"]
    await cal_indexer.run_once()
    assert caldav_server.multigets == reads + 1
    hits, total = cal_indexer.index.search("dentiste", ["cal_test"])
    assert total == 1 and hits[0].uid == uid
    assert cal_indexer.index.search("plombage", ["cal_test"])[1] == 1
    assert cal_indexer.index.search("detartrage", ["cal_test"])[1] == 0


async def test_a_server_without_multiget_has_each_entry_read_alone(cal_indexer, caldav_server):
    caldav_server.refuse_multiget = True
    _seed(caldav_server)
    await cal_indexer.run_once()
    assert cal_indexer.index.status("cal_test")["events"] == 3
    assert caldav_server.multigets == 0


async def test_an_account_whose_index_is_turned_off_is_dropped(
    cal_indexer, caldav_server, accounts, account
):
    _seed(caldav_server)
    await cal_indexer.run_once()
    accounts[0] = replace(account, index=False)
    await cal_indexer.step()
    assert cal_indexer.index.status("cal_test") is None
    assert cal_indexer.index.search("dentiste", ["cal_test"]) == ([], 0)


async def test_a_round_that_fails_says_why(cal_indexer, caldav_server):
    caldav_server.password = "changed"
    await cal_indexer.run_once()
    status = cal_indexer.index.status("cal_test")
    assert status["error"].startswith("CalDAV login rejected")
    assert status["synced_at"] == 0


async def test_events_and_tasks_are_found_by_meaning(cal_indexer, caldav_server, accounts, account):
    accounts[0] = replace(account, index_semantic=True)
    flight = _event(caldav_server, "AF1234", "2026-12-18T07:00", "2026-12-18T09:00",
                    description="Your flight has been delayed by two hours")
    _seed(caldav_server)
    await cal_indexer.run_once()
    while await cal_indexer.compute_vectors():
        pass
    assert cal_indexer.index.vector_status("cal_test") == (5, 5)
    vector = await cal_indexer.embedder.query("retard d'avion")
    hits = cal_indexer.index.search_meaning("retard d'avion", vector, ["cal_test"], limit=2)
    assert hits[0].uid == flight
    # Turned off: the vectors go, the words stay.
    accounts[0] = replace(account, index_semantic=False)
    cal_indexer.wake()
    await cal_indexer.compute_vectors()
    assert cal_indexer.index.vector_status("cal_test") == (0, 5)


# --- the tool --------------------------------------------------------------------


@pytest.fixture
def tool(monkeypatch, cal_indexer, accounts, account, caldav_server):
    """search_calendars in single-account mode, against a test index."""
    other = replace(account, account_id="cal_plain", address="plain@example.test", index=False)
    monkeypatch.setattr(server, "_MULTITENANT", False)
    monkeypatch.setattr(server, "_ENV_CALENDARS", CalendarSet([account, other], "cal_test"))
    monkeypatch.setattr(server, "CAL_INDEX", cal_indexer.index)
    monkeypatch.setattr(server, "CAL_INDEXER", cal_indexer)
    monkeypatch.setattr(server, "SEMANTIC", None)
    transport = httpx.ASGITransport(app=caldav_server.app)
    server._ENV_CALDAV.clear()
    server._ENV_CALDAV["cal_test"] = CalDavClient(account, transport=transport)
    yield server.search_calendars
    server._ENV_CALDAV.clear()


async def test_the_tool_searches_every_date_and_says_what_it_covers(
    tool, cal_indexer, caldav_server
):
    uids = _seed(caldav_server)
    await cal_indexer.run_once()
    out = await tool(query="dentiste")
    assert out.startswith('2 of 2 event(s) and task(s) matching "dentiste", best first.')
    assert "- **Dentiste** (event)\n  2019-03-04 09:30 to 10:00 | Personal | UID: " in out
    assert uids["far"] in out
    assert "- ada@example.test: 3 event(s) and 1 task(s), read just now." in out
    assert "- plain@example.test: not indexed (use search_events)." in out
    out = await tool(query="facture", kind="tasks")
    assert "- **Payer la facture EDF** (task)\n  due 2026-12-20 | Reminders" in out
    out = await tool(query="dentiste", account="plain@example.test")
    assert "plain@example.test: not indexed" in out and "search_events" in out


async def test_a_write_through_the_gateway_reads_the_account_again(
    tool, cal_indexer, caldav_server
):
    await cal_indexer.run_once()
    assert cal_indexer._due["cal_test"] > 0
    out = await server.create_event(
        summary="Ostéopathe", start="2026-12-21T10:00", end="2026-12-21T11:00"
    )
    assert out.startswith("Created **Ostéopathe**")
    assert cal_indexer._due["cal_test"] == 0
    await cal_indexer.step()
    hits, _ = cal_indexer.index.search("osteopathe", ["cal_test"])
    assert [hit.summary for hit in hits] == ["Ostéopathe"]


# --- the web form ----------------------------------------------------------------


def test_the_calendar_form_offers_the_index():
    page = web.ui.calendar_form_page(
        {"connection_id": "c1", "label": "Home", "accounts": []},
        values={"index": True, "index_semantic": False},
    )
    assert 'id="index" name="index" value="1" checked' in page
    assert "Index events and tasks." in page
    assert 'id="index_semantic_label">' in page  # active: the index is on
    calendar = web._calendar_from_form(
        {"address": "ada@example.test", "index": "1", "index_semantic": "1"}
    )
    assert calendar.index and calendar.index_semantic
