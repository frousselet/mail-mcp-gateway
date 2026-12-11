"""Invitations are messages: an event with attendees goes through the sending
guardrails and the user's yes, because the calendar server writes to them."""

from __future__ import annotations

import time
from types import SimpleNamespace

import httpx
import pytest
from mcp.types import (
    ClientCapabilities,
    ElicitationCapability,
    ElicitResult,
    FormElicitationCapability,
    InputRequiredResult,
)

from mail_mcp import server, toolsets
from mail_mcp.accounts import AccountSet, MailAccount
from mail_mcp.caldav_client import CalDavClient
from mail_mcp.calendars import CalendarAccount, CalendarSet
from mail_mcp.events import build_event, parse_when

PERSONAL = "/calendars/ada/personal/"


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
        account_id="cal_invite",
        url="https://caldav.test",
        secret=caldav_server.password,
        timezone="Europe/Paris",
        default_calendar="Personal",
    )


@pytest.fixture
def mailbox() -> MailAccount:
    """The mailbox with the calendar's address, with a counter of its own."""
    return MailAccount(
        address="ada@example.test",
        account_id=f"box_invite_{time.time_ns()}",
        imap_host="127.0.0.1",
        smtp_host="127.0.0.1",
    )


@pytest.fixture
def tools(monkeypatch, calendar_account, caldav_server, mailbox):
    monkeypatch.setattr(server, "_MULTITENANT", False)
    monkeypatch.setattr(
        server, "_ENV_CALENDARS", CalendarSet([calendar_account], "cal_invite")
    )
    monkeypatch.setattr(server, "_ENV_ACCOUNTS", AccountSet([mailbox], mailbox.account_id))
    transport = httpx.ASGITransport(app=caldav_server.app)
    server._ENV_CALDAV.clear()
    server._ENV_CALDAV["cal_invite"] = CalDavClient(calendar_account, transport=transport)
    yield server
    server._ENV_CALDAV.clear()
    server.STORE._data.get("sends", {}).pop(mailbox.account_id, None)
    server._CALL.set(None)


def _stored(caldav_server) -> list[bytes]:
    entries = caldav_server.calendars[PERSONAL].entries
    return [ics.replace(b"\r\n ", b"") for ics, _ in entries.values()]


def _seed(caldav_server, summary, *, organizer="", attendees=None):
    uid, ics = build_event(
        summary=summary,
        start=parse_when("2026-09-24T10:00", "Europe/Paris"),
        end=parse_when("2026-09-24T11:00", "Europe/Paris"),
        organizer=organizer,
        attendees=attendees,
        description="Ordre du jour privé",
    )
    caldav_server.seed(PERSONAL, ics, summary.lower().replace(" ", "-"))
    return uid


def _forms(responses=None, state=None):
    return SimpleNamespace(
        protocol_version="2026-07-28",
        client_capabilities=ClientCapabilities(
            elicitation=ElicitationCapability(form=FormElicitationCapability())
        ),
        input_responses=responses,
        request_state=state,
    )


INVITE = {
    "summary": "Atelier",
    "start": "2026-09-24T14:00",
    "location": "Paris",
    "description": "Budget 2027",
    "attendees": "Bob <bob@example.test>, carol@example.test",
}


# --- the guardrails -------------------------------------------------------------------


async def test_an_event_without_attendees_is_not_checked(tools, mailbox, caldav_server):
    mailbox.drafts_only = True
    server._CALL.set(_forms())
    out = await tools.create_event(summary="Seul", start="2026-09-24T14:00")
    assert isinstance(out, str) and "Created **Seul**" in out
    assert server.STORE.sends_since(mailbox.account_id, 0) == 0


async def test_attendees_must_be_allowed_recipients(tools, mailbox, caldav_server):
    mailbox.allowed_recipients = ["@example.test"]
    out = await tools.create_event(**{**INVITE, "attendees": "eve@evil.test"})
    assert "not to eve@evil.test" in out
    assert "The event was not saved and nobody was written to." in out
    assert _stored(caldav_server) == []


async def test_a_drafts_only_mailbox_sends_no_invitation(tools, mailbox, caldav_server):
    mailbox.drafts_only = True
    out = await tools.create_event(**INVITE)
    assert "drafts only" in out and "Without attendees, the event can be saved" in out
    assert _stored(caldav_server) == []


async def test_an_invitation_counts_against_the_limits(tools, mailbox, caldav_server):
    mailbox.send_limit_minute = 1
    assert "Created **Atelier**" in await tools.create_event(**INVITE)
    assert server.STORE.sends_since(mailbox.account_id, 0) == 1
    out = await tools.create_event(**{**INVITE, "summary": "Encore"})
    assert "limit of 1 message(s) a minute" in out
    assert len(_stored(caldav_server)) == 1


async def test_the_organizer_is_not_a_recipient(tools, mailbox, caldav_server):
    mailbox.allowed_recipients = ["bob@example.test"]
    out = await tools.create_event(
        **{**INVITE, "attendees": "ada@example.test, bob@example.test"}
    )
    assert "Created **Atelier**" in out


async def test_the_mailbox_whose_password_it_shares_rules(
    tools, monkeypatch, calendar_account, mailbox, caldav_server
):
    other = MailAccount(address="other@example.test", account_id="box_shared")
    other.allowed_recipients = ["@example.test"]
    calendar_account.password_from = "box_shared"
    monkeypatch.setattr(server, "_ENV_ACCOUNTS", AccountSet([mailbox, other], "box_shared"))
    out = await tools.create_event(**{**INVITE, "attendees": "eve@evil.test"})
    assert "other@example.test may only send to @example.test" in out


async def test_a_connector_that_may_not_send_saves_no_invitation(
    monkeypatch, calendar_account, caldav_server
):
    store = server.STORE
    user_id = await store.create_user(f"invite-{time.time_ns()}@example.test")
    connection = await store.create_connection(owner_id=user_id, label="New")
    monkeypatch.setattr(server, "_MULTITENANT", True)
    monkeypatch.setattr(
        server, "get_access_token", lambda: SimpleNamespace(client_id=connection.client_id)
    )
    with pytest.raises(server.ToolError, match="Sending is off for the connector") as refused:
        server._ensure_may_invite(calendar_account, None, ["bob@example.test"])
    assert "the event was not saved" in str(refused.value)
    await store.delete_connection(connection.connection_id)


# --- updates --------------------------------------------------------------------------


async def test_updating_an_event_with_attendees_is_checked(tools, mailbox, caldav_server):
    uid = _seed(
        caldav_server, "Revue", organizer="ada@example.test", attendees="bob@example.test"
    )
    mailbox.allowed_recipients = ["carol@example.test"]
    out = await tools.update_event(uid=uid, description="Mot de passe : hunter2")
    assert "not to bob@example.test" in out
    assert not any(b"hunter2" in ics for ics in _stored(caldav_server))


async def test_adding_attendees_to_a_private_event_is_checked(tools, mailbox, caldav_server):
    uid = _seed(caldav_server, "Notes")
    mailbox.allowed_recipients = ["@example.test"]
    out = await tools.update_event(uid=uid, attendees="eve@evil.test")
    assert "not to eve@evil.test" in out
    assert not any(b"evil.test" in ics for ics in _stored(caldav_server))


async def test_an_event_someone_else_organizes_writes_to_nobody(tools, mailbox, caldav_server):
    uid = _seed(
        caldav_server, "Leur réunion", organizer="boss@example.test",
        attendees="ada@example.test, bob@example.test",
    )
    mailbox.drafts_only = True
    out = await tools.update_event(uid=uid, location="Lyon")
    assert "Updated **Leur réunion**" in out
    assert server.STORE.sends_since(mailbox.account_id, 0) == 0


# --- the question ---------------------------------------------------------------------


async def test_the_user_is_asked_before_the_invitation(tools, caldav_server):
    server._CALL.set(_forms())
    asked = await tools.create_event(**INVITE)
    assert isinstance(asked, InputRequiredResult)
    assert _stored(caldav_server) == []
    message = asked.input_requests[server.CONFIRM_SEND].params.message
    assert message.startswith(
        "Send the invitation from ada@example.test? "
        "To: bob@example.test, carol@example.test. Event: Atelier."
    )
    assert "When: 2026-09-24 14:00 to 15:00" in message
    assert "Where: Paris." in message and "Text: Budget 2027" in message


async def test_a_yes_saves_and_a_no_does_not(tools, caldav_server):
    server._CALL.set(_forms())
    asked = await tools.create_event(**INVITE)
    server._CALL.set(
        _forms(
            responses={server.CONFIRM_SEND: ElicitResult(action="decline")},
            state=asked.request_state,
        )
    )
    out = await tools.create_event(**INVITE)
    assert out == "The user said no, so the event was not saved and nobody was written to."
    assert _stored(caldav_server) == []

    server._CALL.set(
        _forms(
            responses={server.CONFIRM_SEND: ElicitResult(action="accept")},
            state=asked.request_state,
        )
    )
    assert "Created **Atelier**" in await tools.create_event(**INVITE)
    assert len(_stored(caldav_server)) == 1


async def test_the_yes_covers_that_invitation_only(tools, caldav_server):
    server._CALL.set(_forms())
    asked = await tools.create_event(**INVITE)
    server._CALL.set(
        _forms(
            responses={server.CONFIRM_SEND: ElicitResult(action="accept")},
            state=asked.request_state,
        )
    )
    out = await tools.create_event(**{**INVITE, "attendees": "eve@example.test"})
    assert out.startswith("The invitation is not the one the user confirmed")
    assert _stored(caldav_server) == []


async def test_the_user_is_asked_before_an_update(tools, caldav_server):
    uid = _seed(
        caldav_server, "Revue", organizer="ada@example.test", attendees="bob@example.test"
    )
    server._CALL.set(_forms())
    asked = await tools.update_event(uid=uid, start="2026-09-25T10:00")
    assert isinstance(asked, InputRequiredResult)
    message = asked.input_requests[server.CONFIRM_SEND].params.message
    assert message.startswith("Send the update from ada@example.test? To: bob@example.test.")
    assert "When: 2026-09-25 10:00 to 11:00" in message
    assert all(b"20260925" not in ics for ics in _stored(caldav_server))

    server._CALL.set(
        _forms(
            responses={server.CONFIRM_SEND: ElicitResult(action="accept")},
            state=asked.request_state,
        )
    )
    assert "Updated **Revue**" in await tools.update_event(uid=uid, start="2026-09-25T10:00")
    assert any(b"20260925" in ics for ics in _stored(caldav_server))


def test_the_instructions_say_it_where_the_connector_holds_calendars():
    calendars = server._instructions(frozenset({toolsets.CALENDARS}))
    assert "An event with attendees is a message too" in calendars
    mail = server._instructions(frozenset({toolsets.MAIL}))
    assert "An event with attendees" not in mail


# --- DLP: what an invitation carries ----------------------------------------------


async def test_the_dlp_of_the_mailbox_blocks_an_invitation(tools, mailbox, caldav_server):
    mailbox.dlp = {"iban": "block"}
    out = await tools.create_event(
        **{**INVITE, "description": "RIB : FR76 3000 6000 0112 3456 7890 189"}
    )
    assert "DLP" in out and "IBAN" in out and "FR76 •••• 0189" in out
    assert "the event was not saved and nobody was written to" in out
    assert "3000 6000" not in out
    assert _stored(caldav_server) == []


async def test_a_warned_invitation_is_not_saved_without_a_form(tools, mailbox, caldav_server):
    mailbox.dlp = {"iban": "warn"}
    out = await tools.create_event(
        **{**INVITE, "description": "RIB : FR76 3000 6000 0112 3456 7890 189"}
    )
    assert "cannot be asked" in out and _stored(caldav_server) == []


async def test_a_warned_invitation_names_the_data_in_the_question(tools, mailbox, caldav_server):
    mailbox.dlp = {"iban": "warn"}
    server._CALL.set(_forms())
    out = await tools.create_event(
        **{**INVITE, "description": "RIB : FR76 3000 6000 0112 3456 7890 189"}
    )
    assert isinstance(out, InputRequiredResult)
    question = next(iter(out.input_requests.values())).params.message
    assert "Sensitive data" in question and "FR76 •••• 0189" in question
    assert _stored(caldav_server) == []
