"""The Tasks page: what the gateway does in the background, and who sees what."""

from __future__ import annotations

import dataclasses
import os
import time
from types import SimpleNamespace

import httpx
import pytest
from asgi_lifespan import LifespanManager
from conftest import FormClient

from mail_mcp import admin, i18n, jobs, server, ui, web
from mail_mcp import blocklists as bl
from mail_mcp.activity import ActivityLog
from mail_mcp.fulltext import Indexer, MailIndex
from mail_mcp.store import ConnectionStore, MailboxRegistry

# --- the board ----------------------------------------------------------------


def test_a_recurring_task_runs_then_waits_for_its_next_run():
    board = jobs.Board()
    job = board.job(jobs.INDEX, "box_1", subject="ada@example.test")
    job.queue(now=10)
    assert job.state == jobs.QUEUED and job.since == 10
    job.start(now=20)
    job.advance(5, total=10, step="INBOX")
    assert (job.state, job.done, job.total, job.step) == (jobs.RUNNING, 5, 10, "INBOX")
    job.finish(next_at=100, now=30, read=10)
    assert (job.state, job.next_at, job.runs, job.last_seconds) == (jobs.SCHEDULED, 100, 1, 10)
    assert job.figures == {"read": 10} and job.step == "" and job.finished_at == 30
    assert board.job(jobs.INDEX, "box_1") is job  # one entry per mailbox
    job.plan(130, again=True)  # mail left: behind the others at once
    assert job.state == jobs.QUEUED and job.next_at == 130


def test_a_failed_run_says_why_and_when_it_tries_again():
    job = jobs.Board().job(jobs.CALENDAR_INDEX, "cal_1")
    job.start(now=10)
    job.fail("the server refused the login", next_at=70, now=12)
    assert (job.state, job.error, job.next_at, job.runs) == (
        jobs.FAILED, "the server refused the login", 70, 1)
    job.start(now=70)
    job.finish(next_at=130, now=71)
    assert job.state == jobs.SCHEDULED and job.error == ""


def test_a_task_that_runs_once_is_replaced_by_the_next():
    board = jobs.Board()
    first = board.fresh(jobs.SCAN, "box_1")
    first.start(now=1)
    first.finish(now=2, read=40, found=1)
    assert first.state == jobs.DONE
    second = board.fresh(jobs.SCAN, "box_1")
    assert second is not first and second.state == jobs.SCHEDULED and second.runs == 1
    assert board.get(jobs.SCAN, "box_1") is second
    second.start(now=3)
    second.stop(now=4)
    assert second.state == jobs.STOPPED


def test_the_board_forgets_what_no_longer_applies():
    board = jobs.Board()
    board.job(jobs.INDEX, "box_1")
    board.job(jobs.INDEX, "box_2")
    board.job(jobs.COUNT, "box_2")
    board.job(jobs.BLOCKLIST, name="openphish")
    board.job(jobs.BLOCKLIST, name="phishing-army")
    board.keep_only(jobs.INDEX, {"box_1"})
    board.keep_names(jobs.BLOCKLIST, {"openphish"})
    board.forget(jobs.COUNT, "box_2")
    assert sorted(job.key for job in board.snapshot()) == [
        (jobs.BLOCKLIST, "", "openphish"), (jobs.INDEX, "box_1", "")]


def test_a_snapshot_does_not_move_with_the_work():
    board = jobs.Board()
    job = board.job(jobs.COUNT, "box_1").start()
    copy = board.snapshot()[0]
    job.finish(messages=3)
    assert copy.state == jobs.RUNNING and copy.figures == {}


async def test_a_block_runs_a_task_and_ends_it_however_it_ends():
    board = jobs.Board()
    with jobs.running(board.job(jobs.HOUSEKEEPING)) as job:
        assert job.state == jobs.RUNNING
    assert job.state == jobs.SCHEDULED and job.runs == 1
    with pytest.raises(RuntimeError), jobs.running(job):
        raise RuntimeError("the store is locked")
    assert job.state == jobs.FAILED and job.error == "the store is locked"


# --- the work reports to it ----------------------------------------------------


async def test_the_index_of_a_mailbox_reports_each_run(account, tmp_path):
    index = MailIndex(tmp_path / "index.enc", [os.urandom(32)])
    box = dataclasses.replace(account, index=True)
    indexer = Indexer(index, lambda: [box], interval=3600)
    await indexer._due_round()
    job = jobs.BOARD.get(jobs.INDEX, box.account_id)
    assert job.state == jobs.SCHEDULED and job.subject == box.address
    assert job.figures == {"read": 3, "left": 0} and job.runs == 1
    assert job.next_at > time.time() + 3000

    broken = dataclasses.replace(box, imap_port=1)
    indexer = Indexer(index, lambda: [broken], interval=3600)
    await indexer._due_round()
    job = jobs.BOARD.get(jobs.INDEX, box.account_id)
    assert job.state == jobs.FAILED and job.error and job.next_at > time.time() + 3000

    indexer = Indexer(index, lambda: [], interval=3600)
    await indexer._due_round()  # the mailbox left the index: its task goes too
    assert jobs.BOARD.get(jobs.INDEX, box.account_id) is None


async def test_counts_wait_their_turn_then_say_what_they_found(account):
    counter = admin.MailCounter(concurrency=1)
    other = dataclasses.replace(account, account_id="box_other", imap_port=1)
    counter.next_round_at = time.time() + 600
    assert counter.refresh([account, other]) == 2
    assert {jobs.BOARD.get(jobs.COUNT, a).state for a in ("box_test", "box_other")} == {
        jobs.QUEUED}
    await counter.wait()
    found = jobs.BOARD.get(jobs.COUNT, "box_test")
    assert found.state == jobs.SCHEDULED and found.figures == {"messages": 3}
    assert found.next_at == counter.next_round_at
    failed = jobs.BOARD.get(jobs.COUNT, "box_other")
    assert failed.state == jobs.FAILED and failed.error
    counter.forget(["box_other"])
    assert jobs.BOARD.get(jobs.COUNT, "box_other") is None


async def test_a_list_download_says_how_many_entries_or_why_it_failed(tmp_path):
    clock = [1_000_000.0]
    source = bl.BY_KEY["phishing-database"]
    answers: dict[str, object] = {source.url: (b"evil.example\nworse.example\n", '"v1"')}

    async def fetch(url, etag):
        answer = answers[url]
        if isinstance(answer, Exception):
            raise answer
        return answer

    keeper = bl.Blocklists(tmp_path, fetch=fetch, now=lambda: clock[0])
    await keeper.refresh(["phishing-database"])
    job = jobs.BOARD.get(jobs.BLOCKLIST, name="phishing-database")
    assert job.state == jobs.SCHEDULED and job.subject == source.name
    assert job.figures == {"entries": 2, "changed": 1}
    assert job.next_at == clock[0] + bl.REFRESH_SECONDS

    clock[0] += bl.REFRESH_SECONDS
    answers[source.url] = RuntimeError("the server answered 503")
    await keeper.refresh(["phishing-database"])
    assert job.state == jobs.FAILED and job.error == "the server answered 503"
    assert job.next_at == clock[0] + bl.RETRY_SECONDS


# --- the page -----------------------------------------------------------------


@pytest.fixture
async def gateway(store_path, tmp_path, monkeypatch):
    """Two users: the owner of the gateway, an administrator, and Bob."""
    store = ConnectionStore(store_path)
    owner = await store.create_user("owner@example.test")
    bob = await store.create_user("bob@example.test")
    index = MailIndex(None, [b"k" * 32])
    monkeypatch.setattr(server, "STORE", store)
    monkeypatch.setattr(server, "REGISTRY", MailboxRegistry(store))
    monkeypatch.setattr(server, "ACTIVITY", ActivityLog(str(tmp_path / "log.jsonl"), "1y"))
    monkeypatch.setattr(server, "INDEX", index)
    monkeypatch.setattr(server, "INDEXER", Indexer(index, lambda: [], interval=3600))
    monkeypatch.setattr(web, "COUNTER", admin.MailCounter())
    signed_in = {"uid": owner}
    monkeypatch.setattr(web, "_uid", lambda request: signed_in["uid"])
    return SimpleNamespace(store=store, owner=owner, bob=bob, signed_in=signed_in)


@pytest.fixture
async def client(gateway):
    async with LifespanManager(web.build_app()) as manager, FormClient(
        transport=httpx.ASGITransport(app=manager.app),
        base_url="https://gateway.test",
        follow_redirects=False,
    ) as http:
        yield http


async def _mailbox(store, owner, account, address):
    connection = await store.create_connection(owner_id=owner, label="Claude")
    box = dataclasses.replace(account, account_id="", address=address)
    await store.add_account(connection.connection_id, box)
    return connection.connection_id, box.account_id


async def test_an_administrator_sees_every_task_and_a_user_only_theirs(client, gateway, account):
    _, mine = await _mailbox(gateway.store, gateway.owner, account, "owner-box@example.test")
    _, bobs = await _mailbox(gateway.store, gateway.bob, account, "bob-box@example.test")
    jobs.BOARD.job(jobs.COUNT, mine, subject="owner-box@example.test").start().finish(messages=3)
    jobs.BOARD.job(jobs.COUNT, bobs, subject="bob-box@example.test").start().fail(
        "the server took more than 120 seconds to answer")
    jobs.BOARD.job(jobs.BLOCKLIST, name="openphish", subject="OpenPhish").start()
    jobs.BOARD.job(jobs.THEMES, name=gateway.bob, owner_id=gateway.bob).queue()
    jobs.BOARD.job(jobs.INDEX, "box_gone", subject="gone@example.test").queue()

    page = await client.get("/jobs")
    assert page.status_code == 200
    assert 'href="/jobs" aria-current="page">' in page.text  # in the side bar, and its tab
    for text in ("owner-box@example.test", "bob-box@example.test", "OpenPhish",
                 "the server took more than 120 seconds to answer", "Housekeeping"):
        assert text in page.text
    assert "bob@example.test" in page.text  # whose task it is
    assert "System" in page.text  # the gateway's own work
    assert "gone@example.test" not in page.text  # its mailbox is gone
    assert 'data-refresh="/jobs/list" data-every="5000"' in page.text

    gateway.signed_in["uid"] = gateway.bob
    page = await client.get("/jobs")
    assert "bob-box@example.test" in page.text and "Themes" in page.text
    for text in ("owner-box@example.test", "OpenPhish", "Housekeeping", "System"):
        assert text not in page.text
    failed = await client.get("/jobs/list?state=failed")
    assert failed.status_code == 200 and failed.text.startswith('<div id="jobs"')
    assert "the server took more than 120 seconds to answer" in failed.text
    assert "Themes" not in failed.text  # queued, not failed
    assert 'data-refresh="/jobs/list?state=failed"' in failed.text


async def test_signed_out_visitors_are_sent_to_sign_in(client, gateway):
    gateway.signed_in["uid"] = None
    assert (await client.get("/jobs")).headers["location"] == "/login"
    assert (await client.get("/jobs/list")).status_code == 401


async def test_a_scan_and_the_watch_of_an_inbox_show_as_tasks(client, gateway, account,
                                                                monkeypatch):
    connection_id, box = await _mailbox(gateway.store, gateway.bob, account,
                                        "bob-box@example.test")
    now = time.time()
    scan = SimpleNamespace(running=True, started_at=now - 60, finished_at=0.0, done=150,
                           total=400, error="", found=[], moved=0)
    trial = SimpleNamespace(running=False, started_at=now - 120, finished_at=now - 100,
                            done=40, total=40, error="", found=[{"uid": 1}])
    watch = SimpleNamespace(mode="idle", problem="", problem_at=0.0, checked_at=now - 5,
                            pace=0.0, started_at=now - 3600, sorted_count=7)
    stalled = SimpleNamespace(mode="poll", problem="the server closed the connection",
                              problem_at=now - 30, checked_at=now - 600, pace=120.0,
                              started_at=now - 3600, sorted_count=0)
    states = {box: watch}
    watcher = server.WATCHER
    monkeypatch.setattr(watcher, "wanted", lambda: {box: (connection_id, None)})
    monkeypatch.setattr(watcher, "state", lambda account_id: states.get(account_id))
    monkeypatch.setattr(watcher, "sorts", lambda account: True)
    monkeypatch.setattr(watcher, "scan", lambda account_id: scan if account_id == box else None)
    monkeypatch.setattr(watcher, "trial",
                        lambda account_id: trial if account_id == box else None)
    gateway.signed_in["uid"] = gateway.bob
    page = await client.get("/jobs")
    assert "Inbox scan with the lists" in page.text and "150 of 400" in page.text
    assert 'aria-valuenow="150"' in page.text
    filters = f"/mailboxes/filters?connection_id={connection_id}&amp;account_id={box}"
    assert f'href="{filters}#scan"' in page.text  # where its result is
    assert "Rules tried on the inbox" in page.text and "40 messages read" in page.text
    assert f'href="{filters}#preview"' in page.text
    assert "Inbox watch" in page.text and "Listening for new mail" in page.text
    assert "7 messages sorted since the gateway started" in page.text

    states[box] = stalled
    failed = await client.get("/jobs/list?state=failed")
    assert "Inbox watch" in failed.text and "the server closed the connection" in failed.text

    gateway.signed_in["uid"] = gateway.owner  # an administrator: no link to Bob's page
    page = await client.get("/jobs")
    assert "Inbox scan with the lists" in page.text and f'href="{filters}#scan"' not in page.text


def test_the_tasks_read_in_the_language_of_the_page():
    now = 1_000_000.0
    row = {
        "kind": jobs.INDEX, "name": "", "subject": "ada@example.test", "state": jobs.SCHEDULED,
        "owner": "", "mine": True, "gateway": False, "since": now - 30,
        "started_at": now - 42, "finished_at": now - 30, "last_seconds": 12.0,
        "next_at": now + 600, "runs": 3, "done": 0, "total": 0, "step": "", "phase": "",
        "error": "", "figures": {"read": 2, "left": 0}, "link": "",
    }
    view = {"rows": [row], "counts": {"running": 0, "queued": 0, "failed": 0, "scheduled": 1,
                                      "finished": 0},
            "chosen": "", "everyone": False, "now": now, "since": now - 3600,
            "sections": list(web.JOB_SECTIONS), "section_states": web.JOB_SECTIONS}
    token = i18n.LANGUAGE.set("fr")
    try:
        html = ui.jobs_list(view)
    finally:
        i18n.LANGUAGE.reset(token)
    assert "Index du courrier" in html and "Planifiées" in html
    assert "2 nouveaux messages indexés" in html
    assert "Prochaine exécution à" in html and 'data-ts-part="time"' in html
    assert "Dernière exécution <time" in html and ">à l&#x27;instant</time>" in html  # 30 s ago
