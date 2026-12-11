"""The index of the files of the shares (mail_mcp.file_index), on disk and encrypted."""

from __future__ import annotations

import os
import time
from typing import ClassVar

import pytest
from test_attachments import make_pdf
from test_semantic import LocalEmbedder

from mail_mcp import cipherdb, jobs, server
from mail_mcp.file_index import FAILED, NAMES, READ, FileIndex, FileIndexer
from mail_mcp.fulltext import QueryError
from mail_mcp.shares import ShareAccount, ShareSet
from mail_mcp.smb_client import LocalBackend, SmbClient

SECRET = "Électricité du mois de mars"


def _share(**overrides) -> ShareAccount:
    values = {
        "host": "nas.test", "share": "docs", "username": "mmg", "secret": "pw",
        "account_id": "shr_1", "index": True,
    }
    values.update(overrides)
    return ShareAccount(**values)


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "share"
    (root / "Factures" / "2026").mkdir(parents=True)
    (root / "Factures" / "2026" / "facture-edf.txt").write_text(SECRET, encoding="utf-8")
    (root / "Factures" / "2026" / "releve.pdf").write_bytes(make_pdf("Solde crediteur 1200"))
    (root / "Notes").mkdir()
    (root / "Notes" / "courses.md").write_text("Acheter du pain et des tomates", "utf-8")
    (root / "Notes" / "gros.txt").write_text("x" * 5000, encoding="utf-8")
    (root / "Notes" / "archive.zip").write_bytes(b"PK\x03\x04 not read")
    (root / ".cache").mkdir()
    (root / ".cache" / "cache.txt").write_text("caché", encoding="utf-8")
    (root / "#recycle").mkdir()
    (root / "#recycle" / "jete.txt").write_text("corbeille", encoding="utf-8")
    (root / ".secret.txt").write_text("hidden", encoding="utf-8")
    return root


@pytest.fixture
def key() -> bytes:
    return os.urandom(32)


@pytest.fixture
def index(tmp_path, key):
    found = FileIndex(tmp_path / "data" / "file_index.db", [key])
    yield found
    found.close()


@pytest.fixture
def held():
    return {"shares": [_share()]}


@pytest.fixture
def indexer(index, tree, held):
    jobs.reset()
    return FileIndexer(
        index, lambda: held["shares"], max_bytes=4000,
        client_factory=lambda share: SmbClient(share, backend=LocalBackend(tree, share)),
        watch_factory=None,
    )


def _paths(hits) -> list[str]:
    return [hit.path for hit in hits]


async def test_every_file_is_indexed_by_its_name_folders_and_text(indexer, index):
    await indexer.run_once()
    hits, total = index.search("electricite", ["shr_1"])
    assert _paths(hits) == ["Factures/2026/facture-edf.txt"] and total == 1
    assert "**Électricité**" in hits[0].excerpt
    # The text of a PDF, read by the confined reader.
    assert _paths(index.search("crediteur", ["shr_1"])[0]) == ["Factures/2026/releve.pdf"]
    # Folders are words of the path.
    assert set(_paths(index.search("factures", ["shr_1"])[0])) == {
        "Factures/2026/facture-edf.txt", "Factures/2026/releve.pdf",
    }
    status = index.status("shr_1")
    assert status["files"] == 5 and status["pending"] == 0 and status["folders"] == 4
    assert status[READ] == 3 and status[NAMES] == 2 and status[FAILED] == 0


async def test_hidden_and_system_folders_are_left_out(indexer, index):
    await indexer.run_once()
    for word in ("cache", "corbeille", "hidden", "jete", "secret"):
        assert index.search(word, ["shr_1"])[0] == []


async def test_a_large_file_or_an_archive_is_found_by_its_name_only(indexer, index):
    await indexer.run_once()
    for name in ("gros", "archive"):
        hits, _ = index.search(name, ["shr_1"])
        assert len(hits) == 1 and hits[0].state == NAMES and hits[0].excerpt == ""
    assert index.search("xxxx", ["shr_1"])[0] == []


async def test_nothing_of_the_files_is_on_disk_in_clear(indexer, index):
    await indexer.run_once()
    disk = b"".join(f.read_bytes() for f in cipherdb.files(index.path) if f.exists())
    assert disk
    for word in ("Électricité", "facture-edf", "tomates", "Solde"):
        assert word.encode() not in disk
    index.close()
    disk = index.path.read_bytes()
    assert b"tomates" not in disk and not disk.startswith(b"SQLite format 3")


async def test_only_new_and_changed_files_are_read_again(indexer, index, tree):
    await indexer.run_once()
    reads = []
    original = indexer._read_file

    async def counted(client, share, path, size):
        reads.append(path)
        return await original(client, share, path, size)

    indexer._read_file = counted
    await indexer.run_once()
    assert reads == []
    time.sleep(0.01)
    (tree / "Notes" / "courses.md").write_text("Acheter des poireaux", encoding="utf-8")
    (tree / "Notes" / "neuf.txt").write_text("Rendez-vous chez le notaire", encoding="utf-8")
    (tree / "Factures" / "2026" / "facture-edf.txt").unlink()
    await indexer.run_once()
    assert sorted(reads) == ["Notes/courses.md", "Notes/neuf.txt"]
    assert _paths(index.search("poireaux", ["shr_1"])[0]) == ["Notes/courses.md"]
    assert index.search("tomates", ["shr_1"])[0] == []
    assert index.search("electricite", ["shr_1"])[0] == []
    assert _paths(index.search("notaire", ["shr_1"])[0]) == ["Notes/neuf.txt"]


async def test_a_folder_that_cannot_be_listed_keeps_what_it_held(indexer, index, monkeypatch):
    await indexer.run_once()
    original = LocalBackend.list_dir

    def failing(self, names, pattern):
        if names == ["Notes"]:
            raise PermissionError("no")
        return original(self, names, pattern)

    monkeypatch.setattr(LocalBackend, "list_dir", failing)
    await indexer.run_once()
    assert _paths(index.search("tomates", ["shr_1"])[0]) == ["Notes/courses.md"]


async def test_a_search_stays_under_a_folder(indexer, index):
    await indexer.run_once()
    assert index.search("txt", ["shr_1"], under="Notes")[1] == 1
    assert index.search("txt", ["shr_1"], under="Factures")[1] == 1
    assert index.search("txt", ["shr_1"])[1] == 2
    assert index.search("txt", ["shr_1"], under="Note")[1] == 0
    with pytest.raises(QueryError):
        index.search('"', ["shr_1"])


async def test_a_share_leaving_the_index_is_deleted_from_disk(indexer, index, held):
    await indexer.run_once()
    assert index.path.exists()
    held["shares"] = [_share(index=False)]
    await indexer.step()
    assert not any(f.exists() for f in cipherdb.files(index.path))
    assert index.status("shr_1") is None


async def test_turning_ocr_on_reads_the_share_again(indexer, index, held):
    await indexer.run_once()
    reads = []
    original = indexer._read_file

    async def counted(client, share, path, size):
        reads.append(path)
        return await original(client, share, path, size)

    indexer._read_file = counted
    held["shares"] = [_share(index_ocr=True)]
    await indexer.run_once()
    assert len(reads) == 5


async def test_the_task_board_shows_the_round(indexer, index):
    await indexer.step()  # the walk
    job = jobs.BOARD.get(jobs.FILE_INDEX, "shr_1")
    assert job is not None and job.state == jobs.RUNNING and job.total == 5
    while await indexer.step():
        if index.waiting("shr_1") == 0:
            break
    job = jobs.BOARD.get(jobs.FILE_INDEX, "shr_1")
    assert job.state == jobs.SCHEDULED
    assert job.figures == {"read": 5, "files": 5}
    assert job.subject == "smb://nas.test/docs"


async def test_an_older_key_still_opens_the_index(tmp_path, indexer, index, held, tree):
    await indexer.run_once()
    index.close()
    newer = FileIndex(index.path, [os.urandom(32), index._keys[0]])
    assert newer.status("shr_1")["files"] == 5
    newer.close()


async def test_a_key_that_opens_nothing_reads_the_shares_again(tmp_path, indexer, index):
    await indexer.run_once()
    index.close()
    other = FileIndex(index.path, [os.urandom(32)])
    assert other.status("shr_1") is None
    assert index.path.with_name("file_index.db.unreadable").exists()
    other.close()


async def test_files_are_found_by_meaning(index, tree, held):
    jobs.reset()
    held["shares"] = [_share(index_semantic=True)]
    embedder = LocalEmbedder()
    indexer = FileIndexer(
        index, lambda: held["shares"], max_bytes=4000, embedder=embedder,
        client_factory=lambda share: SmbClient(share, backend=LocalBackend(tree, share)),
    )
    await indexer.run_once()
    while await indexer.compute_vectors():
        pass
    assert index.vector_status("shr_1") == (5, 5)
    vector = await embedder.query("facture d'électricité")
    hits = index.search_meaning("facture d'électricité", vector, ["shr_1"], limit=3)
    assert hits and len(hits) <= 3
    assert "Factures/2026/facture-edf.txt" in _paths(hits)
    # Turning the meaning off drops the vectors.
    held["shares"] = [_share()]
    await indexer.compute_vectors()
    assert index.vector_status("shr_1") == (0, 5)


# --- the tool ------------------------------------------------------------------------------


@pytest.fixture
def tools(monkeypatch, indexer, index, held, tree):
    monkeypatch.setattr(server, "_MULTITENANT", False)
    monkeypatch.setattr(server, "FILE_INDEX", index)
    monkeypatch.setattr(server, "FILE_INDEXER", indexer)
    monkeypatch.setattr(server, "SEMANTIC", None)
    monkeypatch.setattr(server, "_current_share_set", lambda: ShareSet(held["shares"]))
    monkeypatch.setattr(
        server, "SmbClient", lambda share: SmbClient(share, backend=LocalBackend(tree, share))
    )
    return server


async def test_search_files_answers_from_the_index(tools, indexer):
    await indexer.run_once()
    out = await tools.search_files(query="electricite")
    assert out.startswith('1 of 1 file(s) matching "electricite"')
    assert "Factures/2026/facture-edf.txt" in out
    assert "<<<untrusted-content>>>" in out
    assert "smb://nas.test/docs: 5 file(s) in 4 folder(s)" in out or "5 file(s) in 4" in out
    nothing = await tools.search_files(query="introuvable")
    assert nothing.startswith('Nothing found for "introuvable"')


async def test_search_files_says_when_no_share_is_indexed(tools, held):
    held["shares"] = [_share(index=False)]
    out = await tools.search_files(query="facture")
    assert "not indexed" in out and "find_files" in out


async def test_a_file_the_agent_saves_is_listed_again(tools, indexer, held):
    held["shares"] = [_share(read_only=False)]
    await indexer.run_once()
    assert indexer._due["shr_1"] > time.time()
    out = await tools.put_file(path="Notes/neuf.txt", content="Rendez-vous")
    assert out.startswith("Saved")
    assert indexer._due["shr_1"] == 0.0


async def test_list_accounts_says_a_share_is_indexed(tools, monkeypatch):
    from mail_mcp import formatting

    out = formatting.format_share_accounts([_share(index_semantic=True), _share(index=False)])
    assert "indexed (search_files, by meaning too)" in out
    assert out.count("indexed") == 1


# --- moves and deletions ----------------------------------------------------------------------


def _reads(indexer) -> list[str]:
    reads: list[str] = []
    original = indexer._read_file

    async def counted(client, share, path, size):
        reads.append(path)
        return await original(client, share, path, size)

    indexer._read_file = counted
    return reads


async def test_a_file_moved_outside_the_gateway_is_not_read_again(indexer, index, tree):
    await indexer.run_once()
    reads = _reads(indexer)
    (tree / "Archives").mkdir()
    (tree / "Factures" / "2026" / "facture-edf.txt").rename(tree / "Archives" / "facture-edf.txt")
    await indexer.run_once()
    assert reads == []
    hits, total = index.search("electricite", ["shr_1"])
    assert (_paths(hits), total) == (["Archives/facture-edf.txt"], 1)
    assert hits[0].state == READ
    # Its new folder is searched as one of its words.
    assert _paths(index.search("archives", ["shr_1"])[0]) == ["Archives/facture-edf.txt"]
    assert index.status("shr_1")["files"] == 5


async def test_a_copied_file_takes_the_text_and_vector_of_its_twin(index, tree, held):
    import shutil

    jobs.reset()
    held["shares"] = [_share(index_semantic=True)]
    indexer = FileIndexer(
        index, lambda: held["shares"], max_bytes=4000, embedder=LocalEmbedder(),
        client_factory=lambda share: SmbClient(share, backend=LocalBackend(tree, share)),
    )
    await indexer.run_once()
    while await indexer.compute_vectors():
        pass
    reads = _reads(indexer)
    (tree / "Copie").mkdir()
    shutil.copy2(tree / "Notes" / "courses.md", tree / "Copie" / "courses.md")
    await indexer.run_once()
    assert reads == []
    assert sorted(_paths(index.search("tomates", ["shr_1"])[0])) == [
        "Copie/courses.md", "Notes/courses.md",
    ]
    assert index.vector_status("shr_1") == (6, 6)


async def test_two_twins_or_another_date_mean_the_file_is_read(indexer, index, tree):
    import shutil

    await indexer.run_once()
    shutil.copy2(tree / "Notes" / "courses.md", tree / "courses.md")
    await indexer.run_once()
    reads = _reads(indexer)
    (tree / "Autre").mkdir()
    # Two files already read with this name, size and date: which one is it?
    shutil.copy2(tree / "Notes" / "courses.md", tree / "Autre" / "courses.md")
    # The same name and size, another date: not the same file.
    (tree / "Autre" / "facture-edf.txt").write_text(SECRET, encoding="utf-8")
    os.utime(tree / "Autre" / "facture-edf.txt", (1_000_000, 1_000_000))
    await indexer.run_once()
    assert sorted(reads) == ["Autre/courses.md", "Autre/facture-edf.txt"]


async def test_the_index_follows_a_move_through_the_gateway_at_once(tools, indexer, index, held):
    held["shares"] = [_share(read_only=False)]
    await indexer.run_once()
    due = indexer._due["shr_1"]
    out = await tools.move_file(path="Factures", to="Archives")
    assert out.startswith("Moved the folder Factures")
    assert indexer._due["shr_1"] == due  # no round: the index followed the move
    assert _paths(index.search("electricite", ["shr_1"])[0]) == [
        "Archives/2026/facture-edf.txt"
    ]
    assert _paths(index.search("crediteur", ["shr_1"])[0]) == ["Archives/2026/releve.pdf"]
    assert index.search("factures", ["shr_1"])[0] == []
    reads = _reads(indexer)
    await indexer.run_once()
    assert reads == []
    assert index.status("shr_1")["files"] == 5
    out = await tools.move_file(path="Notes/courses.md", to="Notes/liste.md")
    assert out.startswith("Moved the file")
    assert _paths(index.search("liste", ["shr_1"])[0]) == ["Notes/liste.md"]


async def test_the_index_follows_a_deletion_through_the_gateway_at_once(
    tools, indexer, index, held
):
    held["shares"] = [_share(read_only=False)]
    await indexer.run_once()
    due = indexer._due["shr_1"]
    out = await tools.delete_file(path="Notes/courses.md")
    assert out.startswith("Deleted the file")
    assert indexer._due["shr_1"] == due
    assert index.search("tomates", ["shr_1"])[0] == []
    assert index.status("shr_1")["files"] == 4


async def test_a_dry_run_leaves_the_index_alone(tools, indexer, index, held):
    held["shares"] = [_share(read_only=False)]
    await indexer.run_once()
    await tools.move_file(path="Notes/courses.md", to="Notes/liste.md", dry_run=True)
    await tools.delete_file(path="Notes/courses.md", dry_run=True)
    assert _paths(index.search("tomates", ["shr_1"])[0]) == ["Notes/courses.md"]


async def test_search_files_leaves_out_and_forgets_a_file_gone_from_the_share(
    tools, indexer, index, tree
):
    await indexer.run_once()
    (tree / "Factures" / "2026" / "facture-edf.txt").unlink()
    out = await tools.search_files(query="electricite")
    assert out.startswith('Nothing found for "electricite"')
    assert index.status("shr_1")["files"] == 4
    # The others are still found.
    assert "Notes/courses.md" in await tools.search_files(query="tomates")


async def test_search_files_keeps_its_hits_when_the_share_cannot_be_reached(
    tools, indexer, index, monkeypatch
):
    from mail_mcp.smb_client import SmbError

    await indexer.run_once()

    def down(self, names):
        raise SmbError("The file server nas.test cannot be reached.")

    monkeypatch.setattr(LocalBackend, "stat", down)
    out = await tools.search_files(query="electricite")
    assert "Factures/2026/facture-edf.txt" in out
    assert index.status("shr_1")["files"] == 5


# --- what an SMB server tells ---------------------------------------------------------------


class FakeWatch:
    """Stands for SmbWatch: hands out the changes put in ``heard``."""

    made: ClassVar[list[FakeWatch]] = []
    heard: ClassVar[list] = []
    refuse = 0  # how many opens fail

    def __init__(self, share):
        self.share = share
        self.closed = False
        FakeWatch.made.append(self)

    def open(self):
        if FakeWatch.refuse:
            FakeWatch.refuse -= 1
            from mail_mcp.smb_client import SmbError

            raise SmbError("The file server nas.test cannot be reached.")

    def wait(self, timeout):
        if FakeWatch.heard:
            return FakeWatch.heard.pop(0)
        time.sleep(0.02)
        return False

    def close(self):
        self.closed = True


@pytest.fixture
def watched(index, tree, held, monkeypatch):
    from mail_mcp import file_index

    jobs.reset()
    FakeWatch.made, FakeWatch.heard, FakeWatch.refuse = [], [], 0
    monkeypatch.setattr(file_index, "SETTLE", 0.05)
    monkeypatch.setattr(file_index, "WATCH_RETRY", (0.05, 0.1))
    return FileIndexer(
        index, lambda: held["shares"], max_bytes=4000,
        client_factory=lambda share: SmbClient(share, backend=LocalBackend(tree, share)),
        watch_factory=FakeWatch,
    )


async def _until(condition, seconds: float = 5.0) -> None:
    import asyncio

    end = time.time() + seconds
    while not condition():
        assert time.time() < end, "timed out"
        await asyncio.sleep(0.02)


async def test_the_changes_told_by_the_server_are_applied_without_a_round(
    watched, index, tree
):
    from mail_mcp.smb_client import ADDED, MODIFIED, REMOVED

    await watched.run_once()
    reads = _reads(watched)
    due = watched._due["shr_1"]
    (tree / "Notes" / "neuf.txt").write_text("Rendez-vous chez le notaire", encoding="utf-8")
    (tree / "Factures").rename(tree / "Archives")  # a folder moved: told as added + removed
    (tree / "Notes" / "courses.md").unlink()
    await watched.apply_changes(_share(), {
        "Notes/neuf.txt": ADDED, "Archives": ADDED, "Factures": REMOVED,
        "Notes/courses.md": REMOVED, "Notes": MODIFIED, ".cache/x.txt": ADDED,
    })
    assert watched._due["shr_1"] == due  # no round
    while await watched.read_some([_share()]):
        pass
    assert reads == ["Notes/neuf.txt"]  # the moved files took their twins' text
    assert _paths(index.search("notaire", ["shr_1"])[0]) == ["Notes/neuf.txt"]
    assert _paths(index.search("electricite", ["shr_1"])[0]) == [
        "Archives/2026/facture-edf.txt"
    ]
    assert index.search("tomates", ["shr_1"])[0] == []
    assert index.status("shr_1")["files"] == 5


async def test_too_many_changes_list_the_share_again(watched, index):
    await watched.run_once()
    await watched.apply_changes(_share(), None)
    assert watched._due["shr_1"] == 0.0


async def test_an_smb_share_is_watched_and_its_changes_applied(watched, index, tree, held):
    from mail_mcp.smb_client import ADDED

    held["shares"] = [_share(), _share(account_id="shr_2", protocol="webdav",
                                       url="https://dav.test/docs")]
    await watched.run_once()
    await watched.start()
    try:
        await _until(lambda: FakeWatch.made)
        assert [watch.share.account_id for watch in FakeWatch.made] == ["shr_1"]  # not WebDAV
        (tree / "Notes" / "neuf.txt").write_text("Rendez-vous chez le notaire", "utf-8")
        FakeWatch.heard.append([(ADDED, "Notes/neuf.txt")])
        await _until(lambda: index.search("notaire", ["shr_1"])[0])
    finally:
        await watched.stop()
    assert all(watch.closed for watch in FakeWatch.made)


async def test_a_watch_lost_lists_the_share_again(watched, index, held):
    await watched.run_once()
    FakeWatch.refuse = 1
    await watched._watch_shares(watched.wanted())
    try:
        await _until(lambda: len(FakeWatch.made) == 2)
        await _until(lambda: watched._due["shr_1"] == 0.0)
    finally:
        await watched.stop()


async def test_a_share_no_longer_indexed_is_not_watched(watched, held):
    await watched._watch_shares(watched.wanted())
    await _until(lambda: FakeWatch.made)
    held["shares"] = [_share(index=False)]
    await watched._watch_shares(watched.wanted())
    assert watched._watches == {}
    assert FakeWatch.made[0].closed
