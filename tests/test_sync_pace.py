"""How often the gateway looks: arrival habits, the index's pace, IDLE for the index."""

from __future__ import annotations

import asyncio
import os
import time
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fake_imap import _message

from mail_mcp.fulltext import Indexer, MailIndex
from mail_mcp.habits import FASTEST, SLOWEST, Habits
from mail_mcp.store import ConnectionStore
from mail_mcp.watch import Watcher

NOW = time.mktime(datetime(2026, 12, 7, 12, 0).timetuple())  # a Monday, local noon


def _at(day: datetime, hour: int, minute: int = 0) -> float:
    return time.mktime(day.replace(hour=hour, minute=minute, second=0).timetuple())


def _busy_mornings(days: int = 28, per_hour: int = 20) -> list[float]:
    """``per_hour`` messages between 9 and 10 every day, nothing else."""
    stamps = []
    start = datetime.fromtimestamp(NOW) - timedelta(days=days)
    for offset in range(days):
        day = start + timedelta(days=offset)
        for n in range(per_hour):
            stamps.append(_at(day, 9, n * 60 // per_hour))
    return stamps


def _moment(hour: int, minute: int = 0) -> float:
    return _at(datetime.fromtimestamp(NOW), hour, minute)


# ---------------------------------------------------------------------------
# Habits
# ---------------------------------------------------------------------------


def test_too_little_history_keeps_the_fixed_interval():
    habits = Habits()
    assert habits.interval("box", 900, NOW) == 900
    habits.set("box", _busy_mornings(2), since=NOW - 2 * 86400, now=NOW)
    assert not habits.known("box", NOW)
    assert habits.interval("box", 900, NOW) == 900


def test_every_minute_in_the_rush_every_hour_at_night():
    habits = Habits()
    habits.set("box", _busy_mornings(), since=NOW - 28 * 86400, now=NOW)
    assert habits.known("box", NOW)
    assert habits.interval("box", 900, _moment(9, 15)) == FASTEST
    assert habits.interval("box", 900, _moment(3)) == SLOWEST


def test_the_pace_quickens_before_the_rush():
    habits = Habits()
    habits.set("box", _busy_mornings(), since=NOW - 28 * 86400, now=NOW)
    assert habits.interval("box", 900, _moment(8, 45)) == FASTEST
    assert habits.interval("box", 900, _moment(8, 0)) == SLOWEST


def test_a_burst_at_an_odd_hour_is_followed():
    habits = Habits()
    habits.set("box", _busy_mornings(), since=NOW - 28 * 86400, now=NOW)
    night = _moment(3)
    habits.add("box", [night - 600 + i for i in range(5)], now=night)
    # Five in the last half hour: ten an hour, so every ninety seconds.
    assert habits.interval("box", 900, night) == pytest.approx(90)


def test_a_light_mailbox_is_looked_at_less_often():
    habits = Habits()
    habits.set("box", _busy_mornings(per_hour=2), since=NOW - 28 * 86400, now=NOW)
    # About two an hour: every seven and a half minutes or so.
    assert 400 <= habits.interval("box", 900, _moment(9, 15)) <= 600


def test_old_arrivals_fall_out_and_mailboxes_are_forgotten():
    habits = Habits()
    habits.set("box", [NOW - 40 * 86400, NOW - 3600], since=NOW - 40 * 86400, now=NOW)
    assert habits._stamps["box"] == [NOW - 3600]
    habits.forget_except({"other"})
    assert not habits.has("box")


# ---------------------------------------------------------------------------
# The index's pace
# ---------------------------------------------------------------------------


@pytest.fixture
def index(tmp_path):
    return MailIndex(tmp_path / "mail_index.enc", [os.urandom(32)])


@pytest.fixture
def box(account):
    return replace(account, index=True)


def _examined(imap_server) -> list[str]:
    return [c for c in imap_server.state.commands if c in ("SELECT", "EXAMINE")]


async def test_folders_whose_status_did_not_change_are_not_listed_again(
    index, box, imap_server
):
    await index.load()
    indexer = Indexer(index, lambda: [box])
    await indexer.run_once()
    assert index.status(box.account_id)["messages"] == 3
    imap_server.state.commands.clear()
    await indexer.run_once()
    assert _examined(imap_server) == []  # STATUS alone
    assert "STATUS" in imap_server.state.commands

    imap_server.state.folders["INBOX"].add(
        _message(9, "Fresh", "Carol <carol@example.test>", "ada@example.test",
                 "Wed, 23 Sep 2026 08:00:00 +0000", "hello")
    )
    imap_server.state.commands.clear()
    await indexer.run_once()
    assert index.status(box.account_id)["messages"] == 4
    # Only the inbox was opened: listed, then fetched.
    assert len(_examined(imap_server)) >= 1
    assert all(f[0] == "INBOX" for f in imap_server.state.fetches[-1:])

    # A message gone is noticed too: the count changed.
    imap_server.state.folders["INBOX"].messages.pop(1)
    await indexer.run_once()
    assert index.status(box.account_id)["messages"] == 3


async def test_the_index_keeps_each_mailbox_at_its_own_pace(index, box):
    habits = Habits()
    indexer = Indexer(index, lambda: [box], interval=900, habits=habits)
    assert indexer.cadence(box, NOW) == 900
    habits.set(box.account_id, _busy_mornings(), since=NOW - 28 * 86400, now=NOW)
    assert indexer.cadence(box, _moment(9, 15)) == FASTEST
    assert indexer.cadence(box, _moment(2)) == SLOWEST


async def test_new_mail_reaches_the_habits_and_a_poke_syncs_at_once(index, box, imap_server):
    await index.load()
    habits = Habits()
    indexer = Indexer(index, lambda: [box], interval=3600, habits=habits)
    await indexer.start()
    try:
        for _ in range(100):
            await asyncio.sleep(0.05)
            if index.status(box.account_id) and indexer.due_at(box.account_id):
                break
        assert indexer.due_at(box.account_id) > time.time() + 3000  # an hour away
        assert habits.has(box.account_id)
        imap_server.state.folders["INBOX"].add(
            _message(9, "Poked", "Carol <carol@example.test>", "ada@example.test",
                     datetime.now().strftime("%a, %d %b %Y %H:%M:%S +0000"), "hello")
        )
        indexer.poke(box.account_id)
        for _ in range(100):
            await asyncio.sleep(0.05)
            if index.status(box.account_id)["messages"] == 4:
                break
        assert index.status(box.account_id)["messages"] == 4
        assert habits._stamps[box.account_id]  # the new message counts as an arrival
    finally:
        await indexer.stop()


# ---------------------------------------------------------------------------
# IDLE for an indexed mailbox
# ---------------------------------------------------------------------------


async def test_an_indexed_inbox_is_watched_and_the_index_told(store_path, account, imap_server):
    store = ConnectionStore(store_path)
    user = await store.create_user("ada@example.test")
    connection = await store.create_connection(owner_id=user, label="Work")
    account.index = True  # no rules
    await store.add_account(connection.connection_id, account, owner_id=user)
    told: list[str] = []
    watcher = Watcher(store, idle_seconds=30, on_mail=told.append, habits=Habits())
    await watcher.start()
    try:
        for _ in range(100):
            await asyncio.sleep(0.05)
            if imap_server.state.idling:
                break
        assert watcher.state(account.account_id).mode == "idle"
        imap_server.state.folders["INBOX"].add(b"Subject: hi\r\n\r\nhello\r\n")
        for _ in range(100):
            await asyncio.sleep(0.05)
            if told:
                break
        assert told == [account.account_id]
        # Nothing was moved or marked: no rules.
        assert len(imap_server.state.folders["INBOX"].messages) == 4
    finally:
        await watcher.stop()


async def test_without_idle_an_indexed_inbox_is_left_to_the_index(
    store_path, account, imap_server
):
    imap_server.state.capabilities = "IMAP4rev1 UIDPLUS MOVE"
    store = ConnectionStore(store_path)
    user = await store.create_user("ada@example.test")
    connection = await store.create_connection(owner_id=user, label="Work")
    account.index = True
    await store.add_account(connection.connection_id, account, owner_id=user)
    watcher = Watcher(store, on_mail=lambda _id: None)
    await watcher.start()
    try:
        await asyncio.sleep(0.5)
        assert watcher.state(account.account_id).mode == "index"
    finally:
        await watcher.stop()


async def test_a_mailbox_with_rules_and_no_idle_is_polled_at_its_pace(
    store_path, account, imap_server
):
    imap_server.state.capabilities = "IMAP4rev1 UIDPLUS MOVE"
    store = ConnectionStore(store_path)
    user = await store.create_user("ada@example.test")
    connection = await store.create_connection(owner_id=user, label="Work")
    account.rules_on = True
    await store.add_account(connection.connection_id, account, owner_id=user)
    habits = Habits()
    watcher = Watcher(store, poll_seconds=0.2, habits=habits)
    await watcher.start()
    try:
        await asyncio.sleep(0.6)
        state = watcher.state(account.account_id)
        assert state.mode == "poll" and state.pace == 0.2  # habits not known yet
        assert habits.has(account.account_id)  # read from the inbox's dates
    finally:
        await watcher.stop()


def test_the_pace_shows_on_the_connectors_page(monkeypatch, account):
    from mail_mcp import server, web

    account.index = True
    monkeypatch.setattr(server, "INDEXER", SimpleNamespace(cadence=lambda _a: 240))
    monkeypatch.setattr(
        server, "WATCHER", SimpleNamespace(state=lambda _id: SimpleNamespace(mode="idle"))
    )
    assert web._pace_view(account) == ", inbox at once, other folders every 4 min"
    monkeypatch.setattr(server, "WATCHER", SimpleNamespace(state=lambda _id: None))
    assert web._pace_view(account) == ", checked every 4 min"
