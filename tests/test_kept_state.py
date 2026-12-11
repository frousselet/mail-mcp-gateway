"""What the gateway keeps between restarts: sealed on disk, read back at start."""

from __future__ import annotations

import asyncio
import datetime
import email.utils
import os
import time
from collections import Counter
from dataclasses import replace

import httpx
import pytest
from fake_imap import _message
from test_calendar_index import _seed

from mail_mcp import admin, calendar_index, calstats, cipherdb, mailstats, sealed, server, web
from mail_mcp.caldav_client import CalDavClient
from mail_mcp.calendar_index import CalendarIndex, CalendarIndexer

PURPOSE = b"mail-mcp test v1"


@pytest.fixture
def key() -> bytes:
    return os.urandom(32)


# ---------------------------------------------------------------------------
# The sealed file
# ---------------------------------------------------------------------------


def test_a_sealed_file_holds_nothing_in_clear_and_opens_with_its_key_only(tmp_path, key):
    file = sealed.SealedFile(tmp_path / "state.enc", [key], PURPOSE)
    file.write_json({"people": ["carol@example.test"]})
    blob = file.path.read_bytes()
    assert b"carol" not in blob
    assert oct(file.path.stat().st_mode & 0o777) == "0o600"
    assert not list(tmp_path.glob("*.tmp"))
    assert file.read_json() == ({"people": ["carol@example.test"]}, False)

    # Another key, or another purpose under the same key: nothing.
    assert sealed.SealedFile(file.path, [os.urandom(32)], PURPOSE).read_json() == (None, False)
    assert sealed.SealedFile(file.path, [key], b"another").read_json() == (None, False)
    # An older key still opens it, and says so: the file is written again.
    rotated = sealed.SealedFile(file.path, [os.urandom(32), key], PURPOSE)
    assert rotated.read_json() == ({"people": ["carol@example.test"]}, True)


def test_a_damaged_file_is_set_aside(tmp_path, key):
    file = sealed.SealedFile(tmp_path / "state.enc", [key], PURPOSE)
    file.write_json({"a": 1})
    blob = bytearray(file.path.read_bytes())
    blob[-1] ^= 1
    file.path.write_bytes(bytes(blob))
    assert file.read_json() == (None, False)


def test_counts_turn_to_json_and_back():
    recent = mailstats.RecentMail(
        days=["2026-12-09", "2026-12-10"],
        received=[3, 4],
        senders=Counter({"carol@example.test": 2}),
        files_in=mailstats.Files(files=2, messages=1, bytes=300, largest=200,
                                 kinds={"PDF": [2, 300]}),
    )
    count = admin.MailCount(total=12, inbox=5, unseen=1, used_kb=None, counted_at=1.5,
                            recent=recent, days={739000: 4, 739001: 8})
    back = sealed.from_plain(admin.MailCount, sealed.to_plain(count))
    assert back == count
    assert isinstance(back.recent.senders, Counter)
    assert list(back.days) == [739000, 739001]  # whole-number keys stay numbers

    stats = calstats.CalendarStats(counted_at=2.0, people=Counter({"syndic@example.test": 3}),
                                   weeks=Counter({"2026-12-07": 2.5}),
                                   grid=[[1] * 24 for _ in range(7)], durations=[30, 60])
    assert sealed.from_plain(calstats.CalendarStats, sealed.to_plain(stats)) == stats


def test_a_field_added_or_removed_by_another_release_does_not_break_reading():
    plain = sealed.to_plain(admin.MailCount(total=3))
    plain.pop("junk")  # a field this release has, the earlier one did not
    plain["from_the_future"] = 1  # a field it no longer has
    assert sealed.from_plain(admin.MailCount, plain) == admin.MailCount(total=3)
    with pytest.raises(TypeError):
        sealed.from_plain(admin.MailCount, {**plain, "total": "many"})


# ---------------------------------------------------------------------------
# The mail counts
# ---------------------------------------------------------------------------


def _date_fetches(imap_server) -> list[str]:
    return [uids for _, uids, spec in imap_server.state.fetches if "(DATE)" in spec.upper()]


async def test_a_restart_reads_neither_the_counts_nor_the_dates_again(
    tmp_path, key, imap_server, account
):
    today = email.utils.format_datetime(datetime.datetime.now(datetime.UTC))
    imap_server.state.folders["INBOX"].add(
        _message(4, "Hello", "Carol <carol@example.test>", "ada@example.test", today, "hi")
    )
    path = tmp_path / "mail_stats.enc"
    counter = admin.MailCounter()
    counter.keep_sealed(sealed.SealedFile(path, [key], admin.STATE_PURPOSE))
    counter.refresh([account])
    await counter.wait()
    first = counter.result(account)
    assert first.error == "" and first.days and first.recent is not None
    assert first.recent.senders["carol@example.test"] == 1
    await counter.stop()  # the gateway stops: the file is written
    assert b"carol" not in path.read_bytes()
    asked = len(_date_fetches(imap_server))

    restarted = admin.MailCounter()
    restarted.keep_sealed(sealed.SealedFile(path, [key], admin.STATE_PURPOSE))
    assert await restarted.load() == 1
    kept = restarted.result(account)
    assert (kept.total, kept.days, kept.recent.senders) == (
        first.total, first.days, first.recent.senders
    )
    # Fresh enough: no count at all.
    assert restarted.refresh([account]) == 0
    # Counted again later: only the messages that arrived since are dated.
    again = await restarted.count(account)
    assert again.days == first.days
    assert len(_date_fetches(imap_server)) == asked


async def test_a_mailbox_that_changed_server_is_not_shown_its_old_counts(
    tmp_path, key, account
):
    path = tmp_path / "mail_stats.enc"
    counter = admin.MailCounter(recent=False, dates=False)
    counter.keep_sealed(sealed.SealedFile(path, [key], admin.STATE_PURPOSE))
    counter.refresh([account])
    await counter.wait()
    await counter.stop()

    restarted = admin.MailCounter()
    restarted.keep_sealed(sealed.SealedFile(path, [key], admin.STATE_PURPOSE))
    await restarted.load()
    assert restarted.result(account) is not None
    assert restarted.result(replace(account, imap_host="elsewhere.test")) is None


async def test_a_forgotten_mailbox_leaves_the_file(tmp_path, key, account):
    path = tmp_path / "mail_stats.enc"
    counter = admin.MailCounter(recent=False)
    counter.keep_sealed(sealed.SealedFile(path, [key], admin.STATE_PURPOSE))
    counter.refresh([account])
    await counter.wait()
    await counter.save()
    assert path.exists()
    assert counter.keep_only({"another_box"}) == 1
    await counter.stop()
    assert not path.exists()  # nothing left: no file at all


async def test_a_file_the_key_cannot_open_is_counted_again(tmp_path, key, account):
    path = tmp_path / "mail_stats.enc"
    counter = admin.MailCounter(recent=False, dates=False)
    counter.keep_sealed(sealed.SealedFile(path, [key], admin.STATE_PURPOSE))
    counter.refresh([account])
    await counter.wait()
    await counter.stop()

    stranger = admin.MailCounter()
    stranger.keep_sealed(sealed.SealedFile(path, [os.urandom(32)], admin.STATE_PURPOSE))
    assert await stranger.load() == 0
    assert stranger.result(account) is None


async def test_a_count_cut_short_by_a_stop_keeps_the_dates_it_read(
    tmp_path, key, imap_server, account, monkeypatch
):
    inbox = imap_server.state.folders["INBOX"]
    for number in range(6):
        inbox.add(_message(10 + number, f"M{number}", "a@b.test", "ada@example.test",
                           f"Mon, 0{number + 1} Mar 2010 10:00:00 +0000", "x"))
    monkeypatch.setattr(admin, "DATES_CHUNK", 2)
    real = admin.ImapClient.message_dates
    calls = 0

    async def slow(self, raw, uids):
        nonlocal calls
        calls += 1
        if calls > 1:
            await asyncio.sleep(3600)  # the gateway stops meanwhile
        return await real(self, raw, uids)

    monkeypatch.setattr(admin.ImapClient, "message_dates", slow)
    monkeypatch.setattr(admin, "STOP_WAIT", 0.5)
    path = tmp_path / "mail_stats.enc"
    counter = admin.MailCounter(recent=False)
    counter.keep_sealed(sealed.SealedFile(path, [key], admin.STATE_PURPOSE))
    counter.refresh([account])
    while calls < 2:
        await asyncio.sleep(0.01)
    await counter.stop()

    restarted = admin.MailCounter()
    restarted.keep_sealed(sealed.SealedFile(path, [key], admin.STATE_PURPOSE))
    await restarted.load()
    kept = restarted._dates[account.account_id][1]
    assert sum(len(entry["days"]) for entry in kept.values()) == 2  # the first chunk


async def test_calendar_counts_are_kept_too(tmp_path, key):
    path = tmp_path / "calendar_stats.enc"
    counter = calstats.CalendarCounter()
    counter.keep_sealed(sealed.SealedFile(path, [key], calstats.STATE_PURPOSE))
    stats = calstats.CalendarStats(counted_at=time.time(), people=Counter({"syndic@x.test": 2}))
    counter._results["cal_1"] = ("identity", stats)
    counter._changed()
    await counter.stop()
    assert b"syndic" not in path.read_bytes()

    restarted = calstats.CalendarCounter()
    restarted.keep_sealed(sealed.SealedFile(path, [key], calstats.STATE_PURPOSE))
    assert await restarted.load() == 1
    assert restarted._results["cal_1"] == ("identity", stats)


# ---------------------------------------------------------------------------
# The calendar index
# ---------------------------------------------------------------------------


@pytest.fixture
def calendar_path(tmp_path):
    return tmp_path / "calendar_index.enc"


def _indexer(index, account, caldav_server, embedder=None) -> CalendarIndexer:
    transport = httpx.ASGITransport(app=caldav_server.app)
    return CalendarIndexer(
        index,
        lambda: [account],
        embedder=embedder,
        client_factory=lambda calendar: CalDavClient(calendar, transport=transport),
    )


async def test_the_calendar_index_comes_back_after_a_restart(
    calendar_path, key, caldav_server, calendar_account, embedder
):
    uids = _seed(caldav_server)
    calendar_account = replace(calendar_account, index_semantic=True)
    index = CalendarIndex(calendar_path, [key])
    indexer = _indexer(index, calendar_account, caldav_server, embedder)
    await indexer.run_once()
    while await indexer.compute_vectors():
        pass
    assert index.status("cal_test")["events"] == 3
    await indexer.stop()  # the log is folded into the file when the gateway stops
    assert index.path == calendar_path.with_suffix(".db")
    assert b"Dentiste" not in _calendar_files(index)

    reopened = CalendarIndex(calendar_path, [key])
    assert await reopened.load() == "loaded"
    assert reopened.dirty is False
    hits, total = reopened.search("dentiste", ["cal_test"])
    assert total == 2 and {hit.uid for hit in hits} == {uids["old"], uids["far"]}
    vectors = reopened.db.execute("SELECT count(*) FROM vectors").fetchone()[0]
    assert vectors == 4  # the vectors are not computed again

    # The next round reads only what changed: nothing.
    again = _indexer(reopened, calendar_account, caldav_server, embedder)
    await again.run_once()
    assert reopened.status("cal_test")["events"] == 3
    assert reopened.db.execute("SELECT count(*) FROM vectors").fetchone()[0] == 4
    await again.stop()


def _calendar_files(index) -> bytes:
    return b"".join(f.read_bytes() for f in cipherdb.files(index.path) if f.exists())


async def test_each_calendar_change_is_in_the_file_at_once(
    calendar_path, key, caldav_server, calendar_account
):
    _seed(caldav_server)
    index = CalendarIndex(calendar_path, [key])
    await index.load()
    indexer = _indexer(index, calendar_account, caldav_server)
    await indexer.run_once()  # no save
    other = CalendarIndex(calendar_path, [key])
    assert await other.load() == "loaded"
    assert other.status("cal_test")["events"] == 3
    assert index.dirty
    assert await index.save() is True
    assert index.dirty is False
    assert await index.save() is False  # nothing new
    await indexer.stop()


async def test_the_sealed_copy_of_an_older_release_moves_into_the_file(
    tmp_path, key, caldav_server, calendar_account
):
    import sqlite3

    _seed(caldav_server)
    index = CalendarIndex(tmp_path / "now" / "calendar_index.db", [key])
    await _indexer(index, calendar_account, caldav_server).run_once()
    plain = sqlite3.connect(":memory:")
    plain.executescript(
        "CREATE TABLE info (key TEXT PRIMARY KEY, value TEXT NOT NULL);" + calendar_index._SCHEMA
    )
    cipherdb.copy_tables(index.db, plain)
    plain.commit()
    legacy = tmp_path / "older" / "calendar_index.enc"
    legacy.parent.mkdir()
    sealed.SealedFile(legacy, [key], calendar_index.KEY_PURPOSE).write(plain.serialize())

    moved = CalendarIndex(legacy, [key])
    assert await moved.load() == "loaded"
    assert moved.status("cal_test")["events"] == 3
    assert moved.search("dentiste", ["cal_test"])[1] == 2
    assert not legacy.exists()
    assert b"Dentiste" not in _calendar_files(moved)
    again = CalendarIndex(legacy, [key])
    assert await again.load() == "loaded"
    assert again.status("cal_test")["events"] == 3


async def test_an_account_that_leaves_the_calendar_index_leaves_the_disk(
    calendar_path, key, caldav_server, calendar_account
):
    _seed(caldav_server)
    wanted = [calendar_account]
    index = CalendarIndex(calendar_path, [key])
    transport = httpx.ASGITransport(app=caldav_server.app)
    indexer = CalendarIndexer(
        index, lambda: wanted,
        client_factory=lambda calendar: CalDavClient(calendar, transport=transport),
    )
    await indexer.run_once()
    await index.save(force=True)
    assert CalendarIndex(calendar_path, [key]).status("cal_test")["events"] == 3
    wanted.clear()
    await indexer.step()
    # The file is made again: nothing of the entries in it.
    again = CalendarIndex(calendar_path, [key])
    assert await again.load() == "none"
    assert again.status("cal_test") is None
    assert b"Dentiste" not in _calendar_files(index)
    assert await index.save() is False  # once is enough
    await indexer.stop()


async def test_a_calendar_file_of_another_format_is_set_aside(calendar_path, key, monkeypatch):
    index = CalendarIndex(calendar_path, [key])
    index.begin_account("cal_test", "print")
    await index.save(force=True)
    monkeypatch.setattr(calendar_index, "SCHEMA_VERSION", "2")
    later = CalendarIndex(calendar_path, [key])
    assert later.found == cipherdb.SET_ASIDE
    assert await later.load() == "unreadable"
    assert later.path.with_name(later.path.name + ".unreadable").exists()
    stranger = CalendarIndex(calendar_path, [os.urandom(32)])
    assert await stranger.load() == "unreadable"


@pytest.fixture
def embedder():
    from test_semantic import LocalEmbedder

    return LocalEmbedder()


@pytest.fixture
def caldav_server():
    from fake_caldav import FakeCalDAVState, build_app

    state = FakeCalDAVState()
    state.app = build_app(state)
    return state


@pytest.fixture
def calendar_account(caldav_server):
    from mail_mcp.calendars import CalendarAccount

    return CalendarAccount(
        address=caldav_server.username,
        account_id="cal_test",
        url="https://caldav.test",
        secret=caldav_server.password,
        timezone="Europe/Paris",
        default_calendar="Personal",
        index=True,
    )


# ---------------------------------------------------------------------------
# Stopping in time
# ---------------------------------------------------------------------------


async def test_a_stop_does_not_wait_for_the_live_activity_page(monkeypatch, tmp_path):
    """The page of the activity log keeps a request open for 25 seconds;
    Docker kills a container 10 seconds after asking it to stop."""
    import uvicorn

    from mail_mcp.activity import ActivityLog

    log = ActivityLog(str(tmp_path / "activity.jsonl"), retention="1y")
    monkeypatch.setattr(server, "ACTIVITY", log)
    monkeypatch.setattr(web, "_uid", lambda request: "usr_live")
    # sse-starlette notes the stop in a process-wide flag that ends every
    # stream after it: put back as it was for the tests that follow.
    import threading

    from sse_starlette import sse

    monkeypatch.setattr(sse.AppStatus, "should_exit", False)
    monkeypatch.setattr(sse, "_thread_state", threading.local())
    app = web.build_app()
    config = uvicorn.Config(
        app, host="127.0.0.1", port=0, log_level="warning",
        timeout_graceful_shutdown=web.GRACEFUL_SECONDS,
    )
    gateway = web.server_class()(config)
    stopped_at: list[float] = []
    real_stop = web.COUNTER.stop

    async def stop() -> None:  # the end of the stop: what is kept gets written
        stopped_at.append(time.monotonic())
        await real_stop()

    monkeypatch.setattr(web.COUNTER, "stop", stop)
    serving = asyncio.create_task(gateway.serve())
    while not gateway.started:
        await asyncio.sleep(0.05)
    port = gateway.servers[0].sockets[0].getsockname()[1]
    async with httpx.AsyncClient(
        base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=60
    ) as http:
        live = asyncio.create_task(
            http.get(
                "/logs/feed",
                params={"cursor": log.cursor(), "wait": "1"},
                headers={"host": "gateway.test", "x-forwarded-proto": "https"},
            )
        )
        await asyncio.sleep(1.0)  # the request is waiting for new calls
        assert not live.done()
        asked = time.monotonic()
        gateway.handle_exit(15, None)  # SIGTERM, as from docker stop
        # uvicorn raises the signals it caught again once stopped: not in a test.
        gateway._captured_signals.clear()
        await asyncio.wait_for(serving, timeout=15)
        assert (await live).status_code == 204  # answered at once, nothing new
    assert stopped_at, "the application never got to stop"
    assert stopped_at[0] - asked < 2
    assert web.STOPPING.is_set()
