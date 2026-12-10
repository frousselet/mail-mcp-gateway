"""What stands between an agent and the send button.

In order: the connector may send at all, the mailbox is not drafts only, every
recipient is allowed, and the mailbox is under its limits. Each refusal sends
nothing and says what to change.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from mail_mcp import server, smtp_client, ui
from mail_mcp.accounts import AccountConfigError, AccountSet, MailAccount


@pytest.fixture
def sent(monkeypatch):
    captured: list[list[str]] = []

    async def fake_send(mail_account, message, recipients, sender=None):
        captured.append(list(recipients))
        return {"accepted": list(recipients), "refused": {}}

    monkeypatch.setattr(smtp_client, "send", fake_send)
    return captured


@pytest.fixture
def tools(monkeypatch, account):
    """Single-mailbox mode on the fake IMAP server, with a counter of its own."""
    account.account_id = f"box_guard_{time.time_ns()}"
    monkeypatch.setattr(server, "_MULTITENANT", False)
    monkeypatch.setattr(server, "_ENV_ACCOUNTS", AccountSet([account], account.account_id))
    server._ENV_CLIENTS.clear()
    yield account
    server._ENV_CLIENTS.clear()
    server.STORE._data.get("sends", {}).pop(account.account_id, None)


async def _send(to="bob@example.test", **kwargs):
    return await server.send_message(to=to, subject="Hi", body="Hello", **kwargs)


# --- the mailbox's rules -----------------------------------------------------------


def test_allowed_recipients_are_read_as_typed():
    box = MailAccount(
        address="ada@example.test",
        allowed_recipients="Bob@Example.org; example.net\n@rslt.fr",
    )
    assert box.allowed_recipients == ["bob@example.org", "@example.net", "@rslt.fr"]
    assert box.recipient_allowed("BOB@example.org")
    assert box.recipient_allowed("anyone@example.net")
    assert not box.recipient_allowed("eve@example.org")
    assert not box.recipient_allowed("x@sub.example.net")
    assert MailAccount(address="ada@example.test").recipient_allowed("any@where.test")


def test_a_rule_that_is_neither_address_nor_domain_is_refused():
    box = MailAccount(
        address="ada@example.test",
        imap_host="imap.example.test",
        smtp_host="smtp.example.test",
        secret="x",
        allowed_recipients="not a domain",
    )
    with pytest.raises(AccountConfigError, match="neither an address nor a domain"):
        box.validate()


def test_limits_are_whole_numbers_from_zero():
    box = MailAccount(address="a@b.test", send_limit_day="12", send_limit_minute=-3)
    assert (box.send_limit_day, box.send_limit_minute) == (12, 0)
    assert MailAccount.from_record(box.to_record()).send_limit_day == 12


async def test_drafts_only_sends_nothing_but_keeps_drafts(tools, sent):
    tools.drafts_only = True
    out = await _send()
    assert "drafts only" in out and sent == []
    assert "drafts only" in await _send(dry_run=True)
    draft = await server.save_draft(to="bob@example.test", subject="Hi", body="Hello")
    assert "Error" not in draft


async def test_every_recipient_must_be_allowed(tools, sent):
    tools.allowed_recipients = ["@example.test"]
    assert "Error" not in await _send(to="bob@example.test", save_to_sent=False)
    out = await _send(to="bob@example.test", bcc="eve@evil.test", save_to_sent=False)
    assert "not to eve@evil.test" in out
    assert sent == [["bob@example.test"]]


async def test_blind_copies_of_replies_and_forwards_must_be_allowed(tools, sent, monkeypatch):
    original = (
        b"From: Bob <bob@example.test>\r\nTo: ada@example.test\r\nSubject: Hi\r\n"
        b"Message-ID: <hi@example.test>\r\n\r\nHello\r\n"
    )

    class Client:
        async def fetch_raw(self, folder, uid):
            return original

    monkeypatch.setattr(server, "_resolve", lambda account: (tools, Client()))
    tools.allowed_recipients = ["@example.test"]
    for out in (
        await server.reply_message(uid=1, body="x", bcc="eve@evil.test", save_to_sent=False),
        await server.reply_message(uid=1, body="x", cc="eve@evil.test", save_to_sent=False),
        await server.forward_message(
            uid=1, to="bob@example.test", bcc="eve@evil.test", save_to_sent=False
        ),
    ):
        assert "not to eve@evil.test" in out
    assert sent == []


async def test_the_limit_a_minute_counts_messages_sent(tools, sent):
    tools.send_limit_minute = 1
    assert "Error" not in await _send(save_to_sent=False)
    out = await _send(save_to_sent=False)
    assert "limit of 1 message(s) a minute" in out
    assert len(sent) == 1
    # A dry run is not a message: it neither counts nor gets through.
    assert "limit of 1" in await _send(dry_run=True)


async def test_the_limit_a_day_looks_back_a_day(tools, sent):
    tools.send_limit_day = 2
    await server.STORE.record_send(tools.account_id, at=time.time() - 90000)  # yesterday
    await server.STORE.record_send(tools.account_id, at=time.time() - 3600)
    assert "Error" not in await _send(save_to_sent=False)
    assert "limit of 2 message(s) a day" in await _send(save_to_sent=False)
    assert server.STORE.sends_since(tools.account_id, 0) == 2  # yesterday was dropped


# --- the connector's right to send -----------------------------------------------


async def test_a_new_connector_may_not_send_until_allowed(monkeypatch):
    store = server.STORE
    user_id = await store.create_user(f"guard-{time.time_ns()}@example.test")
    connection = await store.create_connection(owner_id=user_id, label="New")
    assert connection.can_send is False

    box = MailAccount(address="ada@example.test", account_id="box_conn_guard")
    monkeypatch.setattr(server, "_MULTITENANT", True)
    monkeypatch.setattr(
        server,
        "get_access_token",
        lambda: SimpleNamespace(client_id=connection.client_id),
    )
    with pytest.raises(server.ToolError, match="Sending is off for the connector") as refused:
        server._ensure_may_send(box, ["bob@example.test"])
    assert "Allow sending" in str(refused.value)

    assert await store.set_can_send(connection.connection_id, True, owner_id=user_id)
    server._ensure_may_send(box, ["bob@example.test"])  # no error
    await store.delete_connection(connection.connection_id)


async def test_connectors_made_before_the_setting_keep_sending():
    store = server.STORE
    user_id = await store.create_user(f"legacy-{time.time_ns()}@example.test")
    connection = await store.create_connection(owner_id=user_id, label="Old")
    record = store._data["connections"][connection.connection_id]
    record.pop("can_send")  # as a store written before the setting existed
    assert store.get_connection(connection.connection_id).can_send is True
    await store.delete_connection(connection.connection_id)


def test_the_connector_card_says_whether_it_sends():
    view = {
        "connection_id": "con_1",
        "label": "Work",
        "accounts": [],
        "calendars": [],
        "activity": {},
        "can_send": False,
    }
    html = ui._connector_pane(view)
    assert 'action="/connections/con_1/sending"' in html
    assert 'name="allow" value="1"' in html
    # One click on the connector itself, not in the menu, beside what it holds.
    assert html.count("Allow sending") == 1
    side = html.split('class="ws-side"', 1)[1]
    assert "Sending is off for this connector." in side and "Allow sending" in side
    html = ui._connector_pane({**view, "can_send": True})
    assert "Stop sending" in html  # in the menu: nothing said for the normal state
    assert "Allow sending" not in html and "Sending is off" not in html


def test_the_mailbox_form_says_when_the_connector_does_not_send():
    view = {"connection_id": "con_1", "label": "Work", "accounts": [], "calendars": [],
            "can_send": False}
    html = ui.mailbox_form_page(view)
    assert 'id="connector_sending" class="connector-gate">' in html
    assert "Sending is off for this connector." in html
    assert 'name="allow_sending" value="1">' in html
    drafts = ui.mailbox_form_page(view, values={"access": "drafts"})
    assert 'id="connector_sending" class="connector-gate" hidden>' in drafts
    kept = ui.mailbox_form_page(view, values={"access": "full", "allow_sending": "1"})
    assert 'name="allow_sending" value="1" checked>' in kept
    sends = ui.mailbox_form_page({**view, "can_send": True})
    assert "connector_sending" not in sends


def test_the_mailbox_form_proposes_limits():
    view = {"connection_id": "con_1", "label": "Work", "accounts": [], "calendars": []}
    html = ui.mailbox_form_page(view)
    assert 'id="send_limit_day" name="send_limit_day" type="number"' in html
    assert 'value="50"' in html and 'value="5"' in html
    assert 'name="allowed_recipients"' in html
    assert 'name="access" value="drafts"' in html
