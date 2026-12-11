"""Questions to the user: a confirmation before each message goes out, and a
link to enter a refused password again (MCP elicitation, protocol 2026-07-28)."""

from __future__ import annotations

from email.message import EmailMessage
from types import SimpleNamespace

import pytest
from mcp import Client
from mcp.types import (
    ClientCapabilities,
    ElicitationCapability,
    ElicitResult,
    FormElicitationCapability,
    InputRequiredResult,
    UrlElicitationCapability,
)

from mail_mcp import server, smtp_client
from mail_mcp.accounts import AccountSet
from mail_mcp.imap_client import ImapError


@pytest.fixture
def tools(monkeypatch, account):
    monkeypatch.setattr(server, "_MULTITENANT", False)
    monkeypatch.setattr(server, "_ENV_ACCOUNTS", AccountSet([account], account.account_id))
    server._ENV_CLIENTS.clear()
    yield server
    server._ENV_CLIENTS.clear()


@pytest.fixture
def sent(monkeypatch):
    captured: list[dict] = []

    async def fake_send(mail_account, message, recipients, sender=None):
        captured.append({"recipients": list(recipients), "raw": message})
        return {"accepted": list(recipients), "refused": {}}

    monkeypatch.setattr(smtp_client, "send", fake_send)
    return captured


def _call(*, form=True, url=False, version="2026-07-28", responses=None, state=None):
    """The context of a tool call, as the SDK hands it to the gateway."""
    elicitation = None
    if form or url:
        elicitation = ElicitationCapability(
            form=FormElicitationCapability() if form else None,
            url=UrlElicitationCapability() if url else None,
        )
    return SimpleNamespace(
        protocol_version=version,
        client_capabilities=ClientCapabilities(elicitation=elicitation),
        input_responses=responses,
        request_state=state,
    )


@pytest.fixture
def call():
    """Run the code under a given call context.

    An async test runs in its own copy of the context, so a token made there
    cannot be reset here: the fixture puts the variable back to None instead.
    """

    def enter(context):
        server._CALL.set(context)

    yield enter
    server._CALL.set(None)


ARGS = {"to": "bob@example.test", "subject": "Jeudi", "body": "Oui pour jeudi midi."}


# --- who is asked --------------------------------------------------------------------


async def test_a_client_that_shows_forms_is_asked_first(tools, sent, call):
    call(_call())
    asked = await tools.send_message(**ARGS)
    assert isinstance(asked, InputRequiredResult)
    assert sent == []
    request = asked.input_requests[server.CONFIRM_SEND]
    assert request.params.mode == "form"
    assert request.params.requested_schema == {"type": "object", "properties": {}}
    message = request.params.message
    assert message.startswith("Send from ada@example.test? To: bob@example.test.")
    assert "Subject: Jeudi." in message and "Text: Oui pour jeudi midi." in message
    assert asked.request_state


@pytest.mark.parametrize(
    "context",
    [
        None,  # a direct call
        _call(version="2025-11-25"),  # Claude shows no question before 2026-07-28
        _call(form=False),  # no elicitation declared
        _call(form=False, url=True),  # links only
    ],
)
async def test_other_clients_send_as_before(tools, sent, call, context):
    call(context)
    out = await tools.send_message(**ARGS)
    assert isinstance(out, str) and "Error" not in out
    assert [m["recipients"] for m in sent] == [["bob@example.test"]]


async def test_a_bare_elicitation_capability_means_forms(tools, sent, call):
    context = _call()
    context.client_capabilities = ClientCapabilities(elicitation=ElicitationCapability())
    call(context)
    assert isinstance(await tools.send_message(**ARGS), InputRequiredResult)


async def test_a_dry_run_asks_nothing(tools, sent, call):
    call(_call())
    out = await tools.send_message(**ARGS, dry_run=True)
    assert out.startswith("Dry run: nothing was sent.")


async def test_the_guardrails_come_before_the_question(tools, sent, call, account):
    account.drafts_only = True
    call(_call())
    out = await tools.send_message(**ARGS)
    assert isinstance(out, str) and "drafts only" in out
    assert sent == []


# --- the answer ---------------------------------------------------------------------


async def _asked_then(tools, call, action, **changes):
    call(_call())
    asked = await tools.send_message(**ARGS)
    call(_call(responses={server.CONFIRM_SEND: ElicitResult(action=action)},
               state=asked.request_state))
    return await tools.send_message(**{**ARGS, **changes})


async def test_yes_sends(tools, sent, call):
    out = await _asked_then(tools, call, "accept")
    assert "Error" not in out
    assert len(sent) == 1


async def test_no_sends_nothing(tools, sent, call):
    out = await _asked_then(tools, call, "decline")
    assert out == "The user said no, so nothing was sent."
    assert sent == []


async def test_no_answer_sends_nothing(tools, sent, call):
    out = await _asked_then(tools, call, "cancel")
    assert out == "The user did not answer, so nothing was sent."
    assert sent == []


async def test_a_yes_covers_only_the_message_shown(tools, sent, call):
    out = await _asked_then(tools, call, "accept", to="eve@example.test")
    assert "not the one the user confirmed" in out
    out = await _asked_then(tools, call, "accept", body="Autre chose.")
    assert "not the one the user confirmed" in out
    assert sent == []


async def test_a_yes_without_its_state_sends_nothing(tools, sent, call):
    call(_call(responses={server.CONFIRM_SEND: ElicitResult(action="accept")}, state=None))
    out = await tools.send_message(**ARGS)
    assert "not the one the user confirmed" in out
    assert sent == []


async def test_a_long_text_is_cut_to_what_claude_shows(tools, sent, call):
    call(_call())
    asked = await tools.send_message(**{**ARGS, "body": "mot " * 3000})
    message = asked.input_requests[server.CONFIRM_SEND].params.message
    assert len(message) <= server.QUESTION_CHARS
    assert message.endswith("…")


async def test_hidden_copies_are_named(tools, sent, call):
    call(_call())
    asked = await tools.send_message(**ARGS, cc="carl@example.test", bcc="dora@example.test")
    message = asked.input_requests[server.CONFIRM_SEND].params.message
    assert "Cc: carl@example.test." in message
    assert "Bcc: dora@example.test." in message


# --- every way out ---------------------------------------------------------------------


def _draft(imap_server) -> int:
    message = EmailMessage()
    message["From"] = "ada@example.test"
    message["To"] = "bob@example.test"
    message["Subject"] = "Brouillon"
    message.set_content("Prêt à partir.")
    return imap_server.state.folders["Drafts"].add(message.as_bytes(), {"\\Draft"})


async def test_replies_forwards_and_drafts_are_asked_too(tools, sent, call, imap_server):
    call(_call())
    reply = await tools.reply_message(uid=2, body="Oui.")
    forward = await tools.forward_message(uid=1, to="carl@example.test", body="Pour info.")
    draft = await tools.send_draft(uid=_draft(imap_server), folder="Drafts")
    for asked in (reply, forward, draft):
        assert isinstance(asked, InputRequiredResult), asked
    assert "To: carl@example.test." in forward.input_requests[server.CONFIRM_SEND].params.message
    assert "Subject: Brouillon." in draft.input_requests[server.CONFIRM_SEND].params.message
    assert sent == []


async def test_a_confirmed_draft_goes_out(tools, sent, call, imap_server):
    uid = _draft(imap_server)
    call(_call())
    asked = await tools.send_draft(uid=uid, folder="Drafts")
    call(_call(responses={server.CONFIRM_SEND: ElicitResult(action="accept")},
               state=asked.request_state))
    out = await tools.send_draft(uid=uid, folder="Drafts")
    assert "Error" not in out
    assert [m["recipients"] for m in sent] == [["bob@example.test"]]


async def test_leaving_a_list_by_mail_is_asked_too(tools, sent, call, imap_server):
    newsletter = EmailMessage()
    newsletter["From"] = "Club <club@club.example>"
    newsletter["To"] = "ada@example.test"
    newsletter["Subject"] = "Issue 30"
    newsletter["List-Unsubscribe"] = "<mailto:off@club.example?subject=stop>"
    newsletter.set_content("Hello.")
    uid = imap_server.state.folders["INBOX"].add(newsletter.as_bytes())
    call(_call())
    asked = await tools.unsubscribe(uid=uid)
    assert isinstance(asked, InputRequiredResult), asked
    message = asked.input_requests[server.CONFIRM_SEND].params.message
    assert "To: off@club.example." in message and "Subject: stop." in message
    assert sent == []
    call(_call(responses={server.CONFIRM_SEND: ElicitResult(action="accept")},
               state=asked.request_state))
    out = await tools.unsubscribe(uid=uid)
    assert "by email to off@club.example" in out
    assert [m["recipients"] for m in sent] == [["off@club.example"]]


# --- through the SDK, as Claude does it ----------------------------------------------------


async def test_the_protocol_round_trip(tools, sent):
    shown = []

    async def answer(context, params):
        shown.append(params)
        return ElicitResult(action="accept")

    async with Client(server.mcp, mode="2026-07-28", elicitation_callback=answer) as client:
        result = await client.call_tool("send_message", ARGS)
    assert not result.is_error, result
    assert len(shown) == 1 and shown[0].message.startswith("Send from ada@example.test?")
    assert len(sent) == 1


async def test_the_protocol_round_trip_when_the_user_says_no(tools, sent):
    async def answer(context, params):
        return ElicitResult(action="decline")

    async with Client(server.mcp, mode="2026-07-28", elicitation_callback=answer) as client:
        result = await client.call_tool("send_message", ARGS)
    assert "The user said no" in result.content[0].text
    assert sent == []


async def test_an_older_client_is_not_asked(tools, sent):
    async with Client(server.mcp, mode="legacy") as client:
        result = await client.call_tool("send_message", ARGS)
    assert not result.is_error
    assert len(sent) == 1


# --- a refused password ---------------------------------------------------------------------


@pytest.fixture
def gateway(monkeypatch):
    """One connector with one mailbox and one calendar, in multi-user mode."""
    box = SimpleNamespace(account_id="box_1", address="ada@example.test")
    calendar = SimpleNamespace(account_id="cal_1", address="ada@icloud.test")
    connection = SimpleNamespace(
        connection_id="con_1", accounts=[box], calendars=[calendar]
    )
    store = SimpleNamespace(get_connection_by_client_id=lambda client_id: connection)
    monkeypatch.setattr(server, "_MULTITENANT", True)
    monkeypatch.setattr(server, "STORE", store)
    monkeypatch.setattr(server, "get_access_token", lambda: SimpleNamespace(client_id="c"))
    monkeypatch.setenv("MAIL_PUBLIC_URL", "https://mail.example.test")
    return connection


def _refused() -> ImapError:
    return ImapError("IMAP login rejected for ada@example.test.", answer="NO", account_id="box_1")


def test_a_refused_password_gets_a_link(gateway, call):
    call(_call(form=False, url=True))
    asked = server._handle(_refused())
    assert isinstance(asked, InputRequiredResult)
    params = asked.input_requests[server.PASSWORD_LINK].params
    assert params.mode == "url"
    assert params.url == (
        "https://mail.example.test/mailboxes/edit?connection_id=con_1&account_id=box_1"
    )
    assert params.message == (
        "The mail server refused the password of ada@example.test. "
        "Enter it again in the gateway, then continue."
    )


def test_a_calendar_password_gets_its_own_page(gateway, call):
    from mail_mcp.caldav_client import CalDavError

    call(_call(form=False, url=True))
    asked = server._handle(CalDavError("CalDAV login rejected.", status=401, account_id="cal_1"))
    params = asked.input_requests[server.PASSWORD_LINK].params
    assert params.url.endswith("/calendars/edit?connection_id=con_1&calendar_id=cal_1")
    assert "calendar server refused the password of ada@icloud.test" in params.message


def test_the_retry_gets_the_error_not_the_same_link(gateway, call):
    call(_call(form=False, url=True,
               responses={server.PASSWORD_LINK: ElicitResult(action="accept")}))
    out = server._handle(_refused())
    assert isinstance(out, str) and out.startswith("Error: IMAP login rejected")


@pytest.mark.parametrize(
    "context, error",
    [
        (_call(form=True, url=False), _refused()),  # forms only: no link
        (None, _refused()),
        (_call(form=False, url=True), ImapError("Cannot reach the server.")),  # not a password
        (_call(form=False, url=True),
         ImapError("IMAP login rejected.", answer="NO", account_id="box_of_someone_else")),
    ],
)
def test_no_link_otherwise(gateway, call, context, error):
    call(context)
    assert isinstance(server._handle(error), str)


def test_no_link_in_single_mailbox_mode(monkeypatch, call):
    monkeypatch.setattr(server, "_MULTITENANT", False)
    call(_call(form=False, url=True))
    assert isinstance(server._handle(_refused()), str)


async def test_a_refused_imap_login_names_its_mailbox(account):
    from mail_mcp.imap_client import ImapClient

    account.secret = "not the password"
    client = ImapClient(account)
    try:
        with pytest.raises(ImapError) as refused:
            await client.list_folders()
    finally:
        await client.close()
    assert refused.value.answer
    assert refused.value.account_id == account.account_id
