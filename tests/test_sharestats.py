"""The figures of the file shares: what the walk counts, and the dashboard's Files view."""

from __future__ import annotations

import datetime
import os
import time

import pytest
from test_web_shares import _attached, client, file_server  # noqa: F401 (fixtures)

from mail_mcp import activity, sealed, sharestats, ui, web
from mail_mcp.shares import ShareAccount
from mail_mcp.smb_client import LocalBackend, SmbClient


def _touch(path, *, days_ago: float, size: int = 0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    stamp = time.time() - days_ago * 86400
    os.utime(path, (stamp, stamp))


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "share"
    _touch(root / "Invoices" / "2026" / "march.pdf", days_ago=2, size=3000)
    _touch(root / "Invoices" / "april.pdf", days_ago=40, size=1000)
    _touch(root / "Photos" / "beach.jpg", days_ago=400, size=9000)
    _touch(root / "notes.txt", days_ago=0, size=10)
    (root / "Empty").mkdir()
    (root / "link").symlink_to(root / "Photos")
    return root


def _account(**overrides) -> ShareAccount:
    fields = {"host": "nas.test", "share": "docs", "username": "mmg", "secret": "pw",
              "account_id": "shr_1", "label": "Docs"}
    fields.update(overrides)
    return ShareAccount(**fields)


async def test_the_walk_counts_every_file_and_never_enters_a_link(tree):
    account = _account()
    stats = await sharestats.collect(SmbClient(account, backend=LocalBackend(tree)), account)
    assert stats.files == 4
    assert stats.folders == 4  # Invoices, Invoices/2026, Photos, Empty: not the link
    assert stats.bytes == 13010
    assert stats.kinds["PDF"] == [2, 4000]
    assert stats.kinds["Images"] == [1, 9000]
    assert stats.folder_bytes == {"Invoices": 4000, "Photos": 9000}
    assert stats.folder_files["Invoices"] == 2
    assert [item.path for item in stats.largest] == [
        "Photos/beach.jpg", "Invoices/2026/march.pdf", "Invoices/april.pdf", "notes.txt",
    ]
    assert [item.path for item in stats.latest][:2] == ["notes.txt", "Invoices/2026/march.pdf"]
    assert stats.changed_since(time.time() - 29 * 86400) == 2
    assert sum(stats.months.values()) == 4
    assert stats.total_space and stats.free_space is not None  # the disk of the test folder


async def test_a_folder_that_cannot_be_read_is_counted_apart(tree):
    class Refusing(LocalBackend):
        def list_dir(self, names, pattern="*"):
            if names == ["Photos"]:
                raise OSError("denied")
            return super().list_dir(names, pattern)

    account = _account()
    stats = await sharestats.collect(SmbClient(account, backend=Refusing(tree)), account)
    assert stats.unreadable == 1 and stats.files == 3


def test_several_shares_add_up_and_their_folders_keep_their_share():
    one = sharestats.ShareStats(label="Docs", files=2, bytes=10, folders=1,
                                space={"smb://nas/docs": [100, 40]},
                                folder_bytes={"A": 10}, folder_files={"A": 2})
    two = sharestats.ShareStats(label="Photos", files=1, bytes=5,
                                space={"smb://nas/docs": [100, 40], "smb://nas/photos": [50, 10]},
                                folder_bytes={"A": 5}, folder_files={"A": 1})
    failed = sharestats.ShareStats(error="refused")
    both = sharestats.combine([one, two, failed, None])
    assert both.shares == 2 and both.files == 3 and both.bytes == 15
    # The same disk under two shares counts once.
    assert both.total_space == 150 and both.free_space == 50
    assert both.folder_bytes == {"Docs/A": 10, "Photos/A": 5}
    assert sharestats.combine([failed]) is None


async def test_the_figures_survive_a_restart_sealed(tree):
    account = _account()
    stats = await sharestats.collect(SmbClient(account, backend=LocalBackend(tree)), account)
    again = sealed.from_plain(sharestats.ShareStats, sealed.to_plain(stats))
    assert again == stats


def test_file_changes_count_as_changes():
    assert activity.CHANGES["put_file"] == "files"
    assert activity.CHANGES["save_attachment"] == "files"
    entry = activity.ActivityEntry(
        ts=time.time(), tool="move_file", status="ok",
        arguments={"path": "a.pdf", "to": "Archive"},
    )
    assert activity.changed_something(entry)
    assert ui._change_sentence(entry) == "Moved a.pdf to Archive"
    dry = activity.ActivityEntry(ts=time.time(), tool="delete_file", status="ok",
                                 arguments={"path": "a.pdf", "dry_run": True})
    assert not activity.changed_something(dry)


async def test_the_dashboard_shows_the_files_of_your_shares(client, file_server):  # noqa: F811
    docs = file_server / "docs"
    _touch(docs / "Invoices" / "march.pdf", days_ago=1, size=2048)
    _touch(docs / "big.zip", days_ago=100, size=8192)
    await _attached(client)

    overview = await client.get("/")
    assert 'href="/?view=files"' in overview.text

    first = await client.get("/?view=files")
    assert first.status_code == 200
    await web.SHARE_COUNTER.wait()
    page = await client.get("/?view=files")
    assert "data-poll" not in page.text
    assert "<dt>Files</dt>" in page.text and "<dt>Size</dt>" in page.text
    assert ">Free<" in page.text  # the disk under the test folder
    assert "big.zip" in page.text and "march.pdf" in page.text
    assert ">Largest files<" in page.text and ">Age<" in page.text and ">Types<" in page.text
    assert ">Invoices<" in page.text  # a folder, by its size
    today = datetime.date.today()
    assert f"{today.year}" in page.text

    assert (await client.get("/stats/pending")).json() == {"pending": 0}
