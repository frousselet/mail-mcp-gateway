"""The long reads of the pages run off the event loop, on a second connection
that only reads, and the dashboard keeps what it read until the index changes."""

from __future__ import annotations

import asyncio
import os
import threading

import pytest

from mail_mcp import web
from mail_mcp.fulltext import Document, MailIndex
from mail_mcp.imap_client import FolderInfo


def _docs(first: int, count: int) -> list[Document]:
    return [
        Document(uid=uid, date=1_765_000_000.0 + uid, subject=f"Note {uid}",
                 sender=f"Carol <carol{uid % 3}@example.test>", recipients="ada@example.test",
                 body="lundi", attachments="", message_id=f"<{uid}@example.test>", size=uid)
        for uid in range(first, first + count)
    ]


@pytest.fixture
def index(tmp_path) -> MailIndex:
    index = MailIndex(tmp_path / "mail_index.db", [os.urandom(32)])
    index.set_folder("box", FolderInfo(name="INBOX", raw_name="INBOX"), 1)
    index.begin_account("box", "print")
    index.add("box", "INBOX", _docs(1, 10))
    index.finish_account("box")
    yield index
    index.close()


async def test_a_read_runs_in_a_worker_thread_on_another_connection(index):
    seen = {}

    def read():
        seen["thread"] = threading.current_thread()
        seen["db"] = index.db
        return index.status("box")["messages"]

    assert await index.reading(read) == 10
    assert seen["thread"] is not threading.main_thread()
    assert seen["db"] is not index.db
    # Back on the event loop, the methods use the connection that writes.
    assert index.status("box")["messages"] == 10


async def test_the_reader_sees_what_was_written_since(index):
    assert await index.reading(index.senders, ["box"]) == index.senders(["box"])
    index.add("box", "INBOX", _docs(11, 5))
    figures = await index.reading(index.mailbox_figures, "box")
    assert sum(count for _, count in figures["roles"]) == 15


async def test_the_reader_cannot_write(index):
    def write():
        index.db.execute("DELETE FROM docs")

    with pytest.raises(Exception, match=r"readonly|read-only|query_only"):
        await index.reading(write)
    assert index.status("box")["messages"] == 10


async def test_an_emptied_index_gets_a_new_reader(index):
    first = await index.reading(lambda: index.db)
    index.drop_account("box")
    assert await index.save() is True  # nothing left: a new file
    assert await index.reading(lambda: index.db) is not first
    assert await index.reading(lambda: index.account_ids()) == set()


async def test_without_a_file_the_read_runs_on_the_event_loop():
    index = MailIndex(None, [])
    assert await index.reading(threading.current_thread) is threading.current_thread()


async def test_the_dashboard_keeps_its_figures_until_the_index_changes(index, monkeypatch):
    figures = web.IndexFigures()
    reads = []
    real = web._read_index_figures

    def counted(*args):
        reads.append(1)
        return real(*args)

    monkeypatch.setattr(web, "_read_index_figures", counted)
    # A first read: the page does not wait for it, it says it is reading.
    assert await figures.get(index, ["box"], [], "") is None
    assert figures.busy()
    first = await figures.get(index, ["box"], [], "", wait=5)
    assert first["index"] is not None and len(reads) == 1
    assert not figures.busy()
    assert await figures.get(index, ["box"], [], "") is first
    assert len(reads) == 1

    # The index changed: the page shows the figures it has, new ones are read
    # in the background once they are older than FRESH.
    index.add("box", "INBOX", _docs(11, 5))
    assert await figures.get(index, ["box"], [], "") is first
    assert len(reads) == 1
    monkeypatch.setattr(figures, "FRESH", 0.0)
    assert await figures.get(index, ["box"], [], "") is first
    for _ in range(100):
        if not figures._tasks:
            break
        await asyncio.sleep(0.01)
    assert len(reads) == 2
    again = await figures.get(index, ["box"], [], "")
    assert again is not first
    assert sum(count for _, count in again["index"]["roles"]) == 15

    # Another period is another read.
    assert await figures.get(index, ["box"], [], "1y", wait=5) is not None
    assert len(reads) == 3
