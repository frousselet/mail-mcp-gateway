"""Exclusions of a share: patterns and the .nommg marker hide files from the
agent and from the index, whatever the tool."""

from __future__ import annotations

import os

import pytest

from mail_mcp import jobs, server
from mail_mcp.file_index import FileIndex, FileIndexer
from mail_mcp.shares import DEFAULT_EXCLUDE, MARKER, ShareAccount, ShareSet, exclude_lines
from mail_mcp.smb_client import ADDED, Excluded, LocalBackend, SmbClient, SmbError, missing


def _share(**overrides) -> ShareAccount:
    values = {
        "host": "nas.test", "share": "home", "username": "mmg", "secret": "pw",
        "account_id": "shr_1", "label": "Home", "index": True, "read_only": False,
    }
    values.update(overrides)
    return ShareAccount(**values)


@pytest.fixture
def tree(tmp_path):
    """A home folder: keys and histories beside documents."""
    root = tmp_path / "home"
    (root / ".ssh").mkdir(parents=True)
    (root / ".ssh" / "id_ed25519").write_text("PRIVATE KEY", encoding="utf-8")
    (root / ".zsh_history").write_text("export TOKEN=abc", encoding="utf-8")
    (root / "Documents" / "Impôts").mkdir(parents=True)
    (root / "Documents" / "Impôts" / "avis.txt").write_text("revenu fiscal", encoding="utf-8")
    (root / "Documents" / "lettre.txt").write_text("Bonjour Paris", encoding="utf-8")
    (root / "Documents" / "coffre.kdbx").write_bytes(b"vault")
    (root / "Cles").mkdir()
    (root / "Cles" / "id_rsa").write_text("PRIVATE KEY", encoding="utf-8")
    (root / "Cles" / "serveur.PEM").write_text("PRIVATE KEY", encoding="utf-8")
    (root / "Prive").mkdir()
    (root / "Prive" / MARKER).write_bytes(b"")
    (root / "Prive" / "journal.txt").write_text("cher journal", encoding="utf-8")
    (root / "Prive" / "Sous").mkdir()
    (root / "Prive" / "Sous" / "note.txt").write_text("sous le marqueur", encoding="utf-8")
    return root


def _client(tree, **overrides) -> SmbClient:
    account = _share(**overrides)
    return SmbClient(account, backend=LocalBackend(tree, account))


# --- the patterns ---------------------------------------------------------------------


def test_a_new_share_and_an_old_record_get_the_default_exclusions():
    assert _share().exclude == list(DEFAULT_EXCLUDE)
    record = _share().to_record()
    del record["exclude"]
    assert ShareAccount.from_record(record, secret="pw").exclude == list(DEFAULT_EXCLUDE)
    emptied = _share(exclude=[]).to_record()
    assert ShareAccount.from_record(emptied, secret="pw").exclude == []
    assert "_rules" not in record


def test_the_patterns_are_cleaned():
    text = "  .*\n\n# a note\n/Documents//Impôts/\nDocs\\Old\n.*\n"
    assert exclude_lines(text) == [".*", "Documents/Impôts", "Docs/Old"]


def test_a_name_is_excluded_anywhere_and_a_path_from_the_top():
    share = _share(exclude=["*.kdbx", "documents/impots", ".*"])
    assert share.excluded([".ssh"]) and share.excluded([".ssh", "id_ed25519"])
    assert share.excluded(["Documents", "a", "coffre.KDBX"])
    # Case and accents never count; a folder takes what is under it.
    assert share.excluded(["Documents", "Impôts"])
    assert share.excluded(["Documents", "Impôts", "avis.txt"])
    # A path with / starts at the top only.
    assert not share.excluded(["Archives", "Documents", "Impôts"])
    assert not share.excluded(["Documents", "lettre.txt"]) and not share.excluded([])


def test_the_marker_file_is_always_excluded():
    assert _share(exclude=[]).excluded(["Prive", ".NoMMG"])


# --- the client and the tools ---------------------------------------------------------------


async def test_a_listing_leaves_out_what_is_excluded(tree):
    client = _client(tree)
    top = {entry.name for entry in await client.list_dir("")}
    assert top == {"Documents", "Cles"}  # .ssh, .zsh_history and the marked folder
    assert {e.name for e in await client.list_dir("Cles")} == set()
    assert {e.name for e in await client.list_dir("Documents")} == {"Impôts", "lettre.txt"}
    assert [e.name for e in await client.list_dir("Documents", "*.KDBX")] == []


async def test_an_excluded_file_is_never_read_nor_changed(tree):
    client = _client(tree)
    for path in (".ssh/id_ed25519", ".zsh_history", "Cles/serveur.PEM", "Prive/journal.txt",
                 "Prive/Sous/note.txt", f"Prive/{MARKER}"):
        with pytest.raises(Excluded, match="is excluded from the share"):
            await client.read(path, 1000)
    with pytest.raises(Excluded):
        await client.list_dir("Prive")
    with pytest.raises(Excluded):
        await client.write_new("Prive/nouveau.txt", b"x")
    with pytest.raises(Excluded):
        await client.write_new(".ssh/authorized_keys", b"ssh-ed25519 AAAA")
    with pytest.raises(Excluded):
        await client.move("Documents/lettre.txt", "Prive")
    with pytest.raises(Excluded):
        await client.move("Documents/lettre.txt", ".ssh/lettre.txt")
    with pytest.raises(Excluded):
        await client.move("Prive/journal.txt", "Documents")
    with pytest.raises(Excluded):
        await client.remove(".zsh_history")
    with pytest.raises(Excluded):
        await client.remove(f"Prive/{MARKER}")
    assert (tree / ".zsh_history").exists() and (tree / "Prive" / MARKER).exists()
    assert not (tree / ".ssh" / "authorized_keys").exists()
    # To the index, an excluded path is as if not there; to the agent, it says so.
    assert missing(Excluded("x"))
    assert not missing(SmbError("The file server nas.test did not answer in time."))


async def test_find_files_never_enters_an_excluded_folder(tree):
    hits, report = await _client(tree).find("*.txt")
    assert {hit.path for hit in hits} == {"Documents/Impôts/avis.txt", "Documents/lettre.txt"}
    assert report["stopped"] == ""


async def test_an_empty_list_still_keeps_the_marker(tree):
    client = _client(tree, exclude=[])
    top = {entry.name for entry in await client.list_dir("")}
    assert {".ssh", ".zsh_history", "Documents", "Cles"} <= top and "Prive" not in top
    assert (await client.read(".zsh_history", 1000))[1] == b"export TOKEN=abc"


async def test_a_marker_added_on_the_server_counts_after_forget(tree):
    client = _client(tree)
    assert "lettre.txt" in {e.name for e in await client.list_dir("Documents")}
    (tree / "Documents" / MARKER).write_bytes(b"")
    with pytest.raises(Excluded):  # listing the folder sees the marker at once
        await client.list_dir("Documents")
    client.forget_markers()
    with pytest.raises(Excluded):
        await client.read("Documents/lettre.txt", 100)
    assert "Documents" not in {e.name for e in await client.list_dir("")}


@pytest.fixture
def tools(monkeypatch, tree):
    monkeypatch.setattr(server, "_MULTITENANT", False)
    monkeypatch.setattr(server, "_current_share_set", lambda: ShareSet([_share()]))
    monkeypatch.setattr(
        server, "SmbClient", lambda share: SmbClient(share, backend=LocalBackend(tree, share))
    )
    return server


async def test_the_mcp_tools_say_a_path_is_excluded(tools, tree):
    listed = await tools.list_files(path="")
    assert ".ssh" not in listed and "Prive" not in listed and "Documents/" in listed
    assert "excluded" in await tools.get_file(path=".ssh/id_ed25519")
    assert "excluded" in await tools.get_file(path="Prive/journal.txt")
    assert "Prive" not in await tools.find_files(name="journal")
    put = await tools.put_file(path=".ssh/authorized_keys", content="ssh-ed25519 AAAA")
    assert "excluded" in put
    dry = await tools.put_file(path="Prive/x.txt", content="x", dry_run=True)
    assert "excluded" in dry
    assert "excluded" in await tools.make_folder(path=".config/x")
    assert "excluded" in await tools.delete_file(path=".zsh_history")
    assert not (tree / ".ssh" / "authorized_keys").exists()
    assert (tree / ".zsh_history").exists()


# --- the index ------------------------------------------------------------------------------


@pytest.fixture
def index(tmp_path):
    found = FileIndex(tmp_path / "data" / "file_index.db", [os.urandom(32)])
    yield found
    found.close()


@pytest.fixture
def held():
    return {"shares": [_share(exclude=["*.kdbx", "Documents/Impôts"])]}


@pytest.fixture
def indexer(index, tree, held):
    jobs.reset()
    return FileIndexer(
        index, lambda: held["shares"], max_bytes=4000,
        client_factory=lambda share: SmbClient(share, backend=LocalBackend(tree, share)),
        watch_factory=None,
    )


def _indexed(index) -> set[str]:
    found: set[str] = set()
    for word in ("lettre", "avis", "serveur", "id_rsa", "coffre", "journal", "note",
                 "id_ed25519", "zsh_history"):
        found |= {hit.path for hit in index.search(word, ["shr_1"], limit=100)[0]}
    return found


async def test_the_index_leaves_out_what_is_excluded(indexer, index):
    await indexer.run_once()
    assert _indexed(index) == {"Documents/lettre.txt", "Cles/serveur.PEM", "Cles/id_rsa"}
    assert index.search("journal", ["shr_1"])[0] == []
    assert index.search("fiscal", ["shr_1"])[0] == []


async def test_changing_the_list_drops_files_from_the_index(indexer, index, held):
    await indexer.run_once()
    held["shares"] = [_share()]  # the default list: keys too
    await indexer.run_once()
    assert _indexed(index) == {"Documents/lettre.txt", "Documents/Impôts/avis.txt"}


async def test_a_marker_told_by_the_server_takes_its_folder_out(indexer, index, held, tree):
    await indexer.run_once()
    assert "Documents/lettre.txt" in _indexed(index)
    (tree / "Documents" / MARKER).write_bytes(b"")
    await indexer.apply_changes(held["shares"][0], {f"Documents/{MARKER}": ADDED})
    assert not any(path.startswith("Documents/") for path in _indexed(index))
    (tree / "Documents" / MARKER).unlink()
    await indexer.apply_changes(held["shares"][0], {f"Documents/{MARKER}": "removed"})
    while await indexer.read_some(held["shares"]):
        pass
    assert "Documents/lettre.txt" in _indexed(index)


async def test_a_marker_at_the_top_empties_the_index(indexer, index, tree):
    await indexer.run_once()
    (tree / MARKER).write_bytes(b"")
    await indexer.run_once()
    assert _indexed(index) == set()
    assert "excluded" in index.status("shr_1")["error"]
