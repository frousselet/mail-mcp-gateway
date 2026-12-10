"""The gateway's own rules on new mail: IDLE, the watch, and the two tools."""

from __future__ import annotations

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from mail_mcp import server
from mail_mcp.idle import IdleSession
from mail_mcp.imap_client import ImapClient
from mail_mcp.rules import compile_rules
from mail_mcp.store import ConnectionStore
from mail_mcp.watch import Watcher

NEWSLETTER = (
    b"From: Le Journal <news@journal.example>\r\n"
    b"To: ada@example.test\r\n"
    b"Subject: Today\r\n"
    b"List-Id: <daily.journal.example>\r\n"
    b"\r\n"
    b"Read all about it.\r\n"
)
PERSONAL = (
    b"From: Bob <bob@example.test>\r\n"
    b"To: ada@example.test\r\n"
    b"Subject: Lunch?\r\n"
    b"\r\n"
    b"Thursday?\r\n"
)
RULES = (
    'require ["fileinto", "imap4flags", "copy", "mailbox"];\n'
    'if header :contains "list-id" "journal.example" {\n'
    '    addflag "\\\\Seen";\n'
    '    fileinto "Newsletters";\n'
    "    stop;\n"
    "}\n"
    'if address :is "from" "bob@example.test" {\n'
    '    fileinto :copy :create "People/Bob";\n'
    '    addflag "\\\\Flagged";\n'
    "}\n"
)


@pytest.fixture
def executor():
    pool = ThreadPoolExecutor(4)
    yield pool
    pool.shutdown(wait=False, cancel_futures=True)


@pytest.fixture
async def box(store_path, account):
    """A store holding the fake mailbox, its rules on."""
    store = ConnectionStore(store_path)
    user = await store.create_user("ada@example.test")
    connection = await store.create_connection(owner_id=user, label="Work")
    account.rules_on = True
    account.rules = RULES
    await store.add_account(connection.connection_id, account, owner_id=user)
    return SimpleNamespace(store=store, connection_id=connection.connection_id, account=account)


def _folder(imap_server, name):
    return imap_server.state.folders.get(name)


# ---------------------------------------------------------------------------
# IDLE
# ---------------------------------------------------------------------------


async def test_idle_wakes_up_when_mail_arrives(imap_server, account, executor):
    session = IdleSession(account, executor)
    assert await session.open()
    try:
        waiting = asyncio.create_task(session.wait(30))
        await asyncio.sleep(0.3)
        assert imap_server.state.idling == 1
        imap_server.state.folders["INBOX"].add(PERSONAL)
        assert await asyncio.wait_for(waiting, 5) is True
        assert imap_server.state.idling == 0  # DONE was sent and answered
        # Nothing new: the wait ends at its deadline, and can start again.
        assert await session.wait(0.3) is False
        assert imap_server.state.idles == 2
    finally:
        await session.close()


async def test_idle_stops_when_cancelled(imap_server, account, executor):
    session = IdleSession(account, executor)
    assert await session.open()
    waiting = asyncio.create_task(session.wait(60))
    await asyncio.sleep(0.3)
    started = time.monotonic()
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    assert time.monotonic() - started < 3
    await session.close()


async def test_a_server_without_idle_says_so(imap_server, account, executor):
    imap_server.state.capabilities = "IMAP4rev1 UIDPLUS MOVE"
    session = IdleSession(account, executor)
    assert await session.open() is False
    await session.close()


# ---------------------------------------------------------------------------
# The rules on new mail
# ---------------------------------------------------------------------------


async def test_the_first_look_only_notes_where_the_inbox_stands(box, imap_server):
    watcher = Watcher(box.store)
    client = ImapClient(box.account)
    try:
        assert await watcher.check(box.account, client) == 0
        # The three messages already there are left alone.
        assert box.store.rules_mark(box.account.account_id) == (1, 3)
        assert len(_folder(imap_server, "INBOX").messages) == 3
    finally:
        await client.close()


async def test_new_mail_is_sorted(box, imap_server):
    watcher = Watcher(box.store)
    client = ImapClient(box.account)
    inbox = _folder(imap_server, "INBOX")
    imap_server.state.folders["Newsletters"] = type(inbox)("Newsletters")
    try:
        await watcher.check(box.account, client)
        news = inbox.add(NEWSLETTER)
        bob = inbox.add(PERSONAL)
        assert await watcher.check(box.account, client) == 2
    finally:
        await client.close()
    # The newsletter moved, marked read.
    assert news not in inbox.messages
    [(raw, flags)] = _folder(imap_server, "Newsletters").messages.values()
    assert raw == NEWSLETTER and flags == {"\\Seen"}
    # Bob's message stays, flagged, with a copy in a folder made for it, unflagged.
    assert inbox.messages[bob][1] == {"\\Flagged"}
    [(raw, flags)] = _folder(imap_server, "People/Bob").messages.values()
    assert raw == PERSONAL and flags == set()
    assert box.store.rules_mark(box.account.account_id) == (1, bob)
    recent = watcher.state(box.account.account_id).recent
    assert [action.did for action in recent] == [
        "copied to People/Bob; kept in the inbox (flagged)",
        "moved to Newsletters (marked read)",
    ]
    assert recent[1].sender == "news@journal.example" and recent[1].subject == "Today"

    # Looked at again, nothing is sorted twice.
    client = ImapClient(box.account)
    try:
        assert await watcher.check(box.account, client) == 0
    finally:
        await client.close()


async def test_a_missing_folder_leaves_the_message_in_the_inbox(box, imap_server):
    watcher = Watcher(box.store)
    client = ImapClient(box.account)
    inbox = _folder(imap_server, "INBOX")
    try:
        await watcher.check(box.account, client)
        news = inbox.add(NEWSLETTER)  # no Newsletters folder, and no :create
        assert await watcher.check(box.account, client) == 1
    finally:
        await client.close()
    assert news in inbox.messages
    action = watcher.state(box.account.account_id).recent[0]
    assert action.problem == "the folder Newsletters does not exist"
    assert action.did == "left in the inbox"


async def test_mail_that_came_while_stopped_is_sorted_at_the_next_start(box, imap_server):
    inbox = _folder(imap_server, "INBOX")
    imap_server.state.folders["Newsletters"] = type(inbox)("Newsletters")
    client = ImapClient(box.account)
    try:
        await Watcher(box.store).check(box.account, client)
    finally:
        await client.close()
    news = inbox.add(NEWSLETTER)  # the gateway is "stopped"
    reopened = ConnectionStore(box.store.path)
    watcher = Watcher(reopened)
    client = ImapClient(box.account)
    try:
        assert await watcher.check(box.account, client) == 1
    finally:
        await client.close()
    assert news not in inbox.messages


async def test_rules_turned_off_start_again_from_new_mail(box, imap_server):
    client = ImapClient(box.account)
    try:
        await Watcher(box.store).check(box.account, client)
    finally:
        await client.close()
    assert box.store.rules_mark(box.account.account_id) is not None
    box.account.rules_on = False
    await box.store.update_account(box.connection_id, box.account)
    assert box.store.rules_mark(box.account.account_id) is None


async def test_a_renumbered_inbox_starts_from_now(box, imap_server):
    watcher = Watcher(box.store)
    client = ImapClient(box.account)
    inbox = _folder(imap_server, "INBOX")
    try:
        await watcher.check(box.account, client)
        inbox.uidvalidity = 7
        inbox.add(NEWSLETTER)
        assert await watcher.check(box.account, client) == 0
        assert box.store.rules_mark(box.account.account_id) == (7, 4)
    finally:
        await client.close()


async def test_the_watch_sorts_mail_as_it_arrives(box, imap_server):
    inbox = _folder(imap_server, "INBOX")
    imap_server.state.folders["Newsletters"] = type(inbox)("Newsletters")
    watcher = Watcher(box.store, idle_seconds=30)
    await watcher.start()
    try:
        for _ in range(100):
            await asyncio.sleep(0.05)
            if imap_server.state.idling:
                break
        state = watcher.state(box.account.account_id)
        assert state.mode == "idle"
        news = inbox.add(NEWSLETTER)
        for _ in range(100):
            await asyncio.sleep(0.05)
            if news not in inbox.messages:
                break
        assert news not in inbox.messages
        assert state.sorted_count == 1
    finally:
        await watcher.stop()
    assert imap_server.state.idling == 0


async def test_without_idle_the_watch_polls(box, imap_server):
    imap_server.state.capabilities = "IMAP4rev1 UIDPLUS MOVE"
    inbox = _folder(imap_server, "INBOX")
    imap_server.state.folders["Newsletters"] = type(inbox)("Newsletters")
    watcher = Watcher(box.store, poll_seconds=0.2)
    await watcher.start()
    try:
        await asyncio.sleep(0.5)
        assert watcher.state(box.account.account_id).mode == "poll"
        news = inbox.add(NEWSLETTER)
        for _ in range(100):
            await asyncio.sleep(0.05)
            if news not in inbox.messages:
                break
        assert news not in inbox.messages
    finally:
        await watcher.stop()


async def test_a_watch_stops_when_the_rules_are_turned_off(box, imap_server):
    watcher = Watcher(box.store, idle_seconds=30)
    await watcher.start()
    try:
        await asyncio.sleep(0.3)
        assert box.account.account_id in watcher._tasks
        box.account.rules_on = False
        await box.store.update_account(box.connection_id, box.account)
        watcher.reconcile()
        assert watcher._tasks == {}
        assert watcher.state(box.account.account_id) is None
    finally:
        await watcher.stop()


async def test_preview_changes_nothing(box, imap_server):
    inbox = _folder(imap_server, "INBOX")
    inbox.add(NEWSLETTER)
    inbox.add(PERSONAL)
    client = ImapClient(box.account)
    try:
        trial = await Watcher(box.store).try_rules(compile_rules(RULES), client)
    finally:
        await client.close()
    assert trial.total == trial.done == 5 and not trial.running and not trial.error
    found = trial.found  # only the messages the rules act on, newest first
    assert [entry["did"] for entry in found] == [
        "copied to People/Bob; kept in the inbox (flagged)",
        "moved to Newsletters (marked read)",
        "copied to People/Bob; kept in the inbox (flagged)",  # Bob's earlier message
    ]
    assert found[1]["missing"] == ["Newsletters"]
    assert found[0]["missing"] == []  # :create makes it
    assert len(inbox.messages) == 5 and "People/Bob" not in imap_server.state.folders
    assert all(not flags for _, flags in list(inbox.messages.values())[1:])


async def test_a_try_reads_the_whole_inbox(box, imap_server):
    inbox = _folder(imap_server, "INBOX")
    for _ in range(120):  # more than the old 20, and more than one batch
        inbox.add(NEWSLETTER)
    client = ImapClient(box.account)
    try:
        trial = await Watcher(box.store).try_rules(compile_rules(RULES), client)
    finally:
        await client.close()
    assert trial.total == trial.done == 123
    moved = [entry for entry in trial.found if entry["did"].startswith("moved to Newsletters")]
    assert len(moved) == 120
    uids = [entry["uid"] for entry in trial.found]
    assert uids == sorted(uids, reverse=True)  # newest first
    assert len(inbox.messages) == 123  # nothing moved


async def test_a_trial_runs_in_the_background_and_a_new_one_replaces_it(box, imap_server):
    _folder(imap_server, "INBOX").add(NEWSLETTER)
    watcher = Watcher(box.store)
    try:
        first = watcher.start_trial(box.account, compile_rules(RULES))
        second = watcher.start_trial(box.account, compile_rules(RULES))
        await asyncio.gather(*watcher._trial_tasks.values(), return_exceptions=True)
        assert first.error == "stopped" and not first.running
        assert watcher.trial(box.account.account_id) is second
        assert not second.running and not second.error and second.done == 4
        assert any(entry["did"].startswith("moved to Newsletters") for entry in second.found)
    finally:
        await watcher.stop()


# ---------------------------------------------------------------------------
# The tools
# ---------------------------------------------------------------------------


@pytest.fixture
async def tools(monkeypatch, imap_server, account):
    store = server.STORE
    user = await store.create_user(f"rules-{time.time_ns()}@example.test")
    connection = await store.create_connection(owner_id=user, label="Rules")
    account.account_id = f"box_rules_{time.time_ns()}"
    account.rules_on = True
    await store.add_account(connection.connection_id, account, owner_id=user)
    monkeypatch.setattr(server, "_MULTITENANT", True)
    monkeypatch.setattr(
        server, "get_access_token", lambda: SimpleNamespace(client_id=connection.client_id)
    )
    yield SimpleNamespace(connection=connection, account=account)
    await store.delete_connection(connection.connection_id)


async def test_set_rules_tries_then_saves(tools, imap_server):
    _folder(imap_server, "INBOX").add(NEWSLETTER)
    out = await server.set_rules(RULES, dry_run=True)
    assert out.startswith("Dry run: nothing was saved. The rules are valid.")
    assert "On the 4 messages of the inbox, these rules would act on 2, newest first" in out
    assert "'Today' -> moved to Newsletters (marked read)" in out
    assert "no folder Newsletters" in out
    assert server.STORE.get_connection(tools.connection.connection_id).accounts[0].rules == ""

    out = await server.set_rules(RULES)
    assert "saved the rules" in out and "+    fileinto \"Newsletters\";" in out
    saved = server.STORE.get_connection(tools.connection.connection_id).accounts[0]
    assert saved.rules == RULES

    out = await server.get_rules()
    assert 'fileinto "Newsletters";' in out


async def test_set_rules_refuses_what_it_cannot_run(tools):
    out = await server.set_rules('redirect "someone@evil.test";')
    assert out.startswith("Error: Nothing was saved: Line 1: the gateway does not run redirect")
    out = await server.set_rules("if true { keep; ")
    assert "Nothing was saved" in out


async def test_rules_tools_need_the_rules_on(tools):
    tools.account.rules_on = False
    await server.STORE.update_account(tools.connection.connection_id, tools.account)
    out = await server.get_rules()
    assert "Rules in the gateway are off" in out
    assert "Apply rules in the gateway" in out


def test_a_read_only_mailbox_cannot_have_rules(account):
    from mail_mcp.accounts import AccountConfigError

    account.rules_on = True
    account.read_only = True
    with pytest.raises(AccountConfigError, match="read-only mailbox"):
        account.validate()
