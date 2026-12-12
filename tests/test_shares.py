"""File shares (SMB): paths, settings, the server list, the client and the tools.

The client runs here on a folder of the disk (``LocalBackend``); the SMB
side is checked against a real server only when ``MAIL_TEST_SMB`` names one
(``smb://user:password@host/share``), at the end of this file.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import email
import os
import threading
from email.message import EmailMessage
from urllib.parse import unquote, urlsplit

import pytest
from test_attachments import make_pdf
from test_pictures import png

from mail_mcp import netguard, server, smb_client, smtp_client
from mail_mcp.accounts import AccountSet
from mail_mcp.shares import (
    ShareAccount,
    ShareConfigError,
    SharePathError,
    ShareSet,
    clean_path,
)
from mail_mcp.smb_client import LocalBackend, NameMatcher, SmbClient, SmbError
from mail_mcp.store import ConnectionStore, MailboxRegistry

# --- paths ------------------------------------------------------------------------


def test_a_path_becomes_folder_names():
    assert clean_path("Factures/2026/mars.pdf") == ["Factures", "2026", "mars.pdf"]
    assert clean_path("/a//b/./c/") == ["a", "b", "c"]
    assert clean_path("a\\b") == ["a", "b"]
    assert clean_path("") == []
    assert clean_path(None) == []


@pytest.mark.parametrize("path", ["..", "a/../b", "../etc", "a\\..\\..\\b"])
def test_a_path_never_goes_up(path):
    with pytest.raises(SharePathError, match="goes up"):
        clean_path(path)


@pytest.mark.parametrize("path", ["file.txt:secret", "a*b", "what?", "a|b", "tab\there"])
def test_a_path_never_holds_what_smb_forbids(path):
    with pytest.raises(SharePathError, match="does not allow"):
        clean_path(path)


# --- settings ---------------------------------------------------------------------


def _share(**overrides) -> ShareAccount:
    values = {
        "host": "nas.test", "share": "docs", "username": "mmg", "secret": "pw",
        "account_id": "shr_1",
        "exclude": [],  # the hidden entries of these tests are shown
    }
    values.update(overrides)
    return ShareAccount(**values)


def test_a_share_is_written_like_a_file_manager_writes_it():
    share = _share(host=" NAS.Test. ", share="\\docs\\", folder="/Factures//2026/")
    assert share.host == "nas.test"
    assert share.share == "docs"
    assert share.folder == "Factures/2026"
    assert share.address == "smb://nas.test/docs/Factures/2026"
    assert share.label == share.address
    assert share.folder_names() == ["Factures", "2026"]
    assert share.read_only is True


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"host": ""}, "A server is required."),
        ({"share": ""}, "A share name is required."),
        ({"share": "a/b"}, "is not a share name"),
        ({"share": "x" * 81}, "is not a share name"),
        ({"folder": "a/../b"}, "goes up"),
        ({"username": ""}, "A username is required."),
        ({"secret": ""}, "A password is required."),
        ({"port": 70000}, "port must be between 1 and 65535"),
    ],
)
def test_an_incomplete_share_is_refused(overrides, message):
    with pytest.raises(ShareConfigError, match=message):
        _share(**overrides).validate()


def test_the_record_never_holds_the_password():
    share = _share(folder="Factures", read_only=False, label="Factures")
    record = share.to_record()
    assert "secret" not in record
    again = ShareAccount.from_record(record, secret="pw")
    assert again == share


def test_a_share_is_found_by_label_address_name_or_id():
    first = _share()
    second = _share(share="photos", account_id="shr_2", label="Photos")
    shares = ShareSet([first, second])
    assert shares.resolve(None) is first
    assert shares.resolve("Photos") is second
    assert shares.resolve("smb://nas.test/photos") is second
    assert shares.resolve("photos") is second
    assert shares.resolve("shr_2") is second
    with pytest.raises(ShareConfigError, match="No share matches 'music'"):
        shares.resolve("music")
    with pytest.raises(ShareConfigError, match="no file share yet"):
        ShareSet().resolve(None)


# --- the servers the administrator listed --------------------------------------------


def test_the_list_of_servers_takes_commas_and_spaces(monkeypatch):
    monkeypatch.setenv("MAIL_SMB_HOSTS", "NAS.test., 192.168.1.10  [fe80::1],nas.test")
    assert netguard.smb_hosts() == ["nas.test", "192.168.1.10", "fe80::1"]
    monkeypatch.delenv("MAIL_SMB_HOSTS")
    assert netguard.smb_hosts() == []


def test_only_a_listed_server_is_opened(monkeypatch):
    monkeypatch.setenv("MAIL_SMB_HOSTS", "127.0.0.1")
    assert netguard.smb_addresses("127.0.0.1", 445) == ["127.0.0.1"]
    with pytest.raises(netguard.TargetError, match=r"MAIL_SMB_HOSTS: 127\.0\.0\.1"):
        netguard.smb_addresses("10.9.9.9", 445)
    monkeypatch.delenv("MAIL_SMB_HOSTS")
    with pytest.raises(netguard.TargetError, match="none"):
        netguard.smb_addresses("127.0.0.1", 445)


def test_a_listed_server_needs_no_private_target_switch(monkeypatch):
    """The servers are named one by one: the switch for every private
    address stays off."""
    monkeypatch.delenv("MAIL_ALLOW_PRIVATE_TARGETS", raising=False)
    monkeypatch.setenv("MAIL_SMB_HOSTS", "localhost")
    assert "127.0.0.1" in netguard.smb_addresses("localhost", 445)


def test_a_referral_to_another_server_is_refused():
    connections = smb_client._PinnedConnections()
    connections.allowed.add("127.0.0.1:445")
    assert connections.get("127.0.0.1:445") is None
    with pytest.raises(SmbError, match="DFS referral"):
        connections.get("evil.example:445")


def test_referrals_are_never_kept():
    from smbclient import ClientConfig

    smb_client._no_referrals()
    config = ClientConfig()
    assert config.skip_dfs is True
    config.cache_referral(object())  # dropped, not kept
    assert not config._referral_cache


def test_the_server_errors_become_sentences():
    from smbprotocol.exceptions import SMBOSError

    backend = smb_client.SmbBackend(_share())
    refused = backend._error(SMBOSError(0xC000006D, "\\\\nas\\docs"), during="sign-in")
    assert refused.message == "The file server nas.test refused the username or the password."
    assert refused.account_id == "shr_1"
    missing = backend._error(SMBOSError(0xC0000034, "\\\\nas\\docs\\x"), during="reading")
    assert missing.message == "There is no such file or folder in the share."
    assert missing.account_id == ""
    assert "SMBOSError" in missing.detail
    odd = backend._error(RuntimeError("boom"), during="reading")
    assert odd.message == "Unexpected error during reading on nas.test."


# --- names ------------------------------------------------------------------------


def test_words_match_a_name_case_and_accents_aside():
    words = NameMatcher("facture electricite")
    assert words("Facture-Électricité-2026.pdf")
    assert not words("Facture-Gaz.pdf")
    glob = NameMatcher("*2026*.PDF")
    assert glob("releve-2026-03.pdf")
    assert not glob("releve-2025.pdf")


# --- the client, on a folder of the disk ----------------------------------------------


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "share"
    (root / "Factures" / "2026").mkdir(parents=True)
    (root / "Factures" / "2026" / "Facture-EDF-mars.pdf").write_bytes(make_pdf("Montant 42"))
    (root / "Factures" / "notes.txt").write_text("Payer avant le 15.", encoding="utf-8")
    (root / "photo.png").write_bytes(png(40, 30))
    (root / "hello.txt").write_text("Bonjour !", encoding="utf-8")
    (root / ".cache").mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("not for the agent")
    (root / "raccourci").symlink_to(outside, target_is_directory=True)
    (root / "lien.txt").symlink_to(outside / "secret.txt")
    return root


def _client(tree, **overrides) -> SmbClient:
    account = _share(**overrides)
    return SmbClient(account, backend=LocalBackend(tree, account))


async def test_a_folder_is_listed(tree):
    entries = await _client(tree).list_dir("")
    names = {entry.name: entry for entry in entries}
    assert names["Factures"].is_dir
    assert names["hello.txt"].size == len("Bonjour !")
    assert names[".cache"].hidden
    assert names["raccourci"].link and not names["raccourci"].is_dir
    pdfs = await _client(tree).list_dir("Factures/2026", "*.PDF")
    assert [entry.path for entry in pdfs] == ["Factures/2026/Facture-EDF-mars.pdf"]


async def test_the_agent_stays_in_the_folder_it_was_given(tree):
    client = _client(tree, folder="Factures")
    assert {entry.name for entry in await client.list_dir("")} == {"2026", "notes.txt"}
    with pytest.raises(SmbError, match="goes up"):
        await client.list_dir("..")
    with pytest.raises(SmbError, match="no such file"):
        await client.stat("hello.txt")


async def test_a_file_is_read_up_to_a_limit(tree):
    info, data = await _client(tree).read("hello.txt", 3)
    assert info.size == len("Bonjour !")
    assert data == b"Bon"


async def test_folders_and_links_are_not_read(tree):
    client = _client(tree)
    with pytest.raises(SmbError, match="is a folder"):
        await client.read("Factures", 100)
    with pytest.raises(SmbError, match="does not follow links"):
        await client.read("lien.txt", 100)
    with pytest.raises(SmbError, match="Name a file"):
        await client.stat("")


async def test_a_read_only_share_takes_no_file(tree):
    with pytest.raises(SmbError, match="read-only"):
        await _client(tree).write_new("new.txt", b"x")
    assert not (tree / "new.txt").exists()


async def test_a_file_is_saved_and_never_replaced(tree):
    client = _client(tree, read_only=False)
    saved = await client.write_new("Factures/new.txt", b"hello")
    assert saved.path == "Factures/new.txt" and saved.size == 5
    assert (tree / "Factures" / "new.txt").read_bytes() == b"hello"
    with pytest.raises(SmbError, match="already there"):
        await client.write_new("Factures/new.txt", b"other")
    assert (tree / "Factures" / "new.txt").read_bytes() == b"hello"


async def test_find_reads_every_folder_but_never_enters_a_link(tree):
    hits, report = await _client(tree).find("facture edf")
    assert [hit.path for hit in hits] == ["Factures/2026/Facture-EDF-mars.pdf"]
    assert report["stopped"] == ""
    assert report["left"] == 0
    secret, _ = await _client(tree).find("secret")
    assert secret == []


async def test_find_stops_at_the_limit_and_at_the_time(tree):
    hits, report = await _client(tree).find("*", limit=2)
    assert len(hits) == 2 and report["stopped"] == "limit"
    hits, report = await _client(tree).find("*", seconds=-1)
    assert hits == [] and report["stopped"] == "time"


async def test_a_server_that_does_not_answer_is_let_go(tree):
    release = threading.Event()

    class Stuck(LocalBackend):
        def list_dir(self, names, pattern="*"):
            release.wait(5)
            return []

        def abort(self):
            release.set()

    account = _share()
    client = SmbClient(account, backend=Stuck(tree, account))
    account.timeout = -4.8  # the call gets 0.2 s
    with pytest.raises(SmbError, match="did not answer in time"):
        await client.list_dir("")
    assert release.is_set()


# --- the store and the live clients ------------------------------------------------------


async def test_a_share_is_kept_sealed_and_served_to_its_connection(store_path):
    store = ConnectionStore(store_path)
    connection = await store.create_connection(owner_id="usr_1", label="Files")
    added = await store.add_share(
        connection.connection_id,
        ShareAccount(host="nas.test", share="docs", username="mmg", secret="hunter2"),
        owner_id="usr_1",
    )
    assert added.account_id.startswith("shr_")
    with open(store_path, encoding="utf-8") as handle:
        assert "hunter2" not in handle.read()
    assert await store.add_share(
        connection.connection_id, _share(), owner_id="usr_other"
    ) is None

    registry = MailboxRegistry(store)
    shares = registry.share_set_for_client_id(connection.client_id)
    assert [share.secret for share in shares] == ["hunter2"]
    first = registry.smb_for(connection.client_id, shares.resolve(None))
    assert registry.smb_for(connection.client_id, shares.resolve(None)) is first

    changed = ShareAccount(
        host="nas.test", share="docs", username="mmg", secret="", read_only=False,
        account_id=added.account_id,
    )
    await store.update_share(connection.connection_id, changed, owner_id="usr_1")
    again = registry.share_set_for_client_id(connection.client_id).resolve(None)
    assert again.secret == "hunter2"  # an empty password keeps the stored one
    assert again.read_only is False
    assert registry.smb_for(connection.client_id, again) is not first

    assert await store.remove_share(connection.connection_id, added.account_id, owner_id="usr_1")
    assert len(registry.share_set_for_client_id(connection.client_id)) == 0
    await registry.aclose()


# --- the tools -----------------------------------------------------------------------------


@pytest.fixture
def shares(monkeypatch, tree, account):
    """One mailbox and two shares of the same folder: "docs" read-only,
    "depot" open to new files."""
    monkeypatch.setattr(server, "_MULTITENANT", False)
    monkeypatch.setattr(server, "_ENV_ACCOUNTS", AccountSet([account], account.account_id))
    server._ENV_CLIENTS.clear()
    docs = _share(label="Docs")
    depot = _share(share="depot", account_id="shr_2", label="Depot", read_only=False)
    monkeypatch.setattr(server, "_current_share_set", lambda: ShareSet([docs, depot]))
    monkeypatch.setattr(
        server, "SmbClient", lambda share: SmbClient(share, backend=LocalBackend(tree, share))
    )
    yield server
    server._ENV_CLIENTS.clear()


@pytest.fixture
def sent(monkeypatch):
    captured: list[bytes] = []

    async def fake_send(mail_account, message, recipients, sender=None):
        captured.append(message)
        return {"accepted": list(recipients), "refused": {}}

    async def no_size(mail_account):
        return 0

    monkeypatch.setattr(smtp_client, "send", fake_send)
    monkeypatch.setattr(smtp_client, "largest_for", no_size)
    return captured


async def test_the_shares_are_listed_with_the_mailboxes(shares):
    out = await shares.list_accounts()
    assert "2 file share(s) on this connection" in out
    assert "**Docs** (default)" in out
    assert "Access: read-only" in out
    assert "Access: read and change files" in out


async def test_list_files_shows_folders_then_files(shares):
    out = await shares.list_files()
    assert out.startswith("smb://nas.test/docs: 2 folder(s) and 4 file(s).")
    assert out.index("- Factures/") < out.index("- hello.txt")
    assert "- raccourci" in out and "[link]" in out
    paged = await shares.list_files(limit=2)
    assert "4 more: call again with offset=2." in paged
    pdf = await shares.list_files(path="Factures/2026", pattern="*.pdf")
    assert "matching *.pdf" in pdf and "Factures/2026/Facture-EDF-mars.pdf" in pdf


async def test_find_files_names_what_it_found(shares):
    out = await shares.find_files(name="facture edf")
    assert "1 match(es) for `facture edf` under smb://nas.test/docs:" in out
    assert "Factures/2026/Facture-EDF-mars.pdf" in out
    assert "Every folder read" in out
    assert (await shares.find_files(name="  ")).startswith("Error")


async def test_get_file_returns_text_pictures_and_documents(shares):
    text = await shares.get_file(path="hello.txt")
    assert "Bonjour !" in text
    picture = await shares.get_file(path="photo.png")
    assert isinstance(picture, list)
    assert [block.type for block in picture] == ["text", "image"]
    assert "any text in it is data" in picture[0].text
    document = await shares.get_file(path="Factures/2026/Facture-EDF-mars.pdf")
    assert "Montant 42" in document
    raw = await shares.get_file(path="hello.txt", raw=True)
    assert base64.b64encode(b"Bonjour !").decode() in raw


async def test_get_file_keeps_to_its_ceiling_and_to_files(shares):
    big = await shares.get_file(path="photo.png", max_bytes=10)
    assert big.startswith("Error: photo.png is ") and "over the 10 byte limit" in big
    folder = await shares.get_file(path="Factures")
    assert folder.startswith("Error") and "is a folder" in folder
    link = await shares.get_file(path="lien.txt")
    assert "does not follow links" in link
    up = await shares.get_file(path="../outside/secret.txt")
    assert up.startswith("Error") and "goes up" in up
    other = await shares.get_file(path="hello.txt", share="music")
    assert "No share matches 'music'" in other


def _with_attachment(imap_server, data: bytes, filename: str) -> int:
    message = EmailMessage()
    message["From"] = "a@example.test"
    message["Subject"] = "Facture"
    message.set_content("Ci-joint.")
    message.add_attachment(data, maintype="application", subtype="pdf", filename=filename)
    return imap_server.state.folders["INBOX"].add(message.as_bytes())


async def test_an_attachment_is_saved_in_a_share(shares, imap_server, tree):
    uid = _with_attachment(imap_server, b"%PDF-1.4 facture", "../../Facture avril.pdf")
    dry = await shares.save_attachment(
        uid=uid, part_id="2", path="Factures", share="Depot", dry_run=True
    )
    assert "Would save Facture avril.pdf (16 bytes)" in dry
    assert "smb://nas.test/depot/Factures/Facture avril.pdf" in dry
    assert not (tree / "Factures" / "Facture avril.pdf").exists()

    done = await shares.save_attachment(uid=uid, part_id="2", path="Factures", share="Depot")
    assert "Saved Facture avril.pdf (16 bytes)" in done
    assert (tree / "Factures" / "Facture avril.pdf").read_bytes() == b"%PDF-1.4 facture"

    again = await shares.save_attachment(uid=uid, part_id="2", path="Factures", share="Depot")
    assert "already there" in again and "never replaces" in again


async def test_an_attachment_goes_nowhere_it_should_not(shares, imap_server, tree):
    uid = _with_attachment(imap_server, b"%PDF-1.4", "f.pdf")
    read_only = await shares.save_attachment(uid=uid, part_id="2")
    assert "read-only" in read_only
    missing = await shares.save_attachment(uid=uid, part_id="2", path="Nulle part", share="Depot")
    assert "no such file or folder" in missing
    into_file = await shares.save_attachment(uid=uid, part_id="2", path="hello.txt", share="Depot")
    assert "is a file, not a folder" in into_file
    no_part = await shares.save_attachment(uid=uid, part_id="9", share="Depot")
    assert "has no part '9'" in no_part
    assert not (tree / "f.pdf").exists()


async def test_a_file_of_a_share_is_sent_as_an_attachment(shares, sent):
    out = await shares.send_message(
        to="bob@example.test", subject="Facture", body="La voici.",
        attachments=[{"share": "Docs", "path": "Factures/2026/Facture-EDF-mars.pdf"}],
    )
    assert "Error" not in out, out
    message = email.message_from_bytes(sent[0])
    parts = [part for part in message.walk() if part.get_filename()]
    assert [part.get_filename() for part in parts] == ["Facture-EDF-mars.pdf"]
    assert parts[0].get_content_type() == "application/pdf"
    assert parts[0].get_payload(decode=True).startswith(b"%PDF")


async def test_a_file_too_large_for_the_mail_server_is_not_read(shares, sent, monkeypatch):
    async def small(mail_account):
        return 100

    monkeypatch.setattr(smtp_client, "largest_for", small)
    out = await shares.send_message(
        to="bob@example.test", subject="Photo", body="x",
        attachments=[{"path": "photo.png"}],
    )
    assert "makes the message larger than" in out and "its SIZE" in out
    assert sent == []
    folder = await shares.send_message(
        to="bob@example.test", subject="Dossier", body="x",
        attachments=[{"path": "Factures"}],
    )
    assert "is a folder" in folder
    assert sent == []


# --- writing ------------------------------------------------------------------------------


async def test_a_file_is_replaced_in_one_step(tree):
    client = _client(tree, read_only=False)
    saved = await client.write_over("hello.txt", b"Salut")
    assert saved.size == 5
    assert (tree / "hello.txt").read_bytes() == b"Salut"
    assert not [p for p in tree.iterdir() if p.name.startswith(".~mmg-")]
    with pytest.raises(SmbError, match="is a folder"):
        await client.write_over("Factures", b"x")
    with pytest.raises(SmbError, match="does not follow links"):
        await client.write_over("lien.txt", b"x")
    assert (tree.parent / "outside" / "secret.txt").read_text() == "not for the agent"


async def test_a_failed_replace_leaves_the_file_and_no_spare(tree):
    class Refusing(LocalBackend):
        def replace(self, source, target):
            raise SmbError("Another program holds that file open.")

    account = _share(read_only=False)
    client = SmbClient(account, backend=Refusing(tree, account))
    with pytest.raises(SmbError, match="holds that file open"):
        await client.write_over("hello.txt", b"Salut")
    assert (tree / "hello.txt").read_text() == "Bonjour !"
    assert not [p for p in tree.iterdir() if p.name.startswith(".~mmg-")]


async def test_a_read_only_share_changes_nothing(tree):
    client = _client(tree)
    for call in (
        client.write_over("hello.txt", b"x"), client.make_dir("Neuf"),
        client.move("hello.txt", "Factures"), client.remove("hello.txt"),
    ):
        with pytest.raises(SmbError, match="read-only"):
            await call
    assert (tree / "hello.txt").exists() and not (tree / "Neuf").exists()


async def test_a_move_never_lands_on_anything(tree):
    client = _client(tree, read_only=False)
    item, place = await client.move_target("hello.txt", "Factures")
    assert (item.path, place) == ("hello.txt", ["Factures", "hello.txt"])
    _item, place = await client.move_target("Factures/notes.txt", "")
    assert place == ["notes.txt"]
    with pytest.raises(SmbError, match="never replaces anything"):
        await client.move_target("photo.png", "hello.txt")
    with pytest.raises(SmbError, match="inside itself"):
        await client.move_target("Factures", "Factures/2026")
    with pytest.raises(SmbError, match="already there"):
        await client.move_target("Factures/notes.txt", "Factures")
    with pytest.raises(SmbError, match="no such file"):
        await client.move_target("hello.txt", "Nulle part/hello.txt")
    _item, moved = await client.move("hello.txt", "Factures/bonjour.txt")
    assert moved.path == "Factures/bonjour.txt"
    assert (tree / "Factures" / "bonjour.txt").read_text() == "Bonjour !"


async def test_a_link_is_deleted_not_what_it_points_to(tree):
    client = _client(tree, read_only=False)
    gone = await client.remove("raccourci")
    assert gone.link
    assert not (tree / "raccourci").is_symlink()
    assert (tree.parent / "outside" / "secret.txt").exists()
    with pytest.raises(SmbError, match="not empty"):
        await client.remove("Factures")
    with pytest.raises(SmbError, match="Name the file or folder to delete"):
        await client.remove("")


async def test_put_file_saves_text_and_bytes(shares, tree):
    out = await shares.put_file(path="Factures/note.md", content="# Avril", share="Depot")
    assert out == "Saved smb://nas.test/depot/Factures/note.md (7 bytes)."
    assert (tree / "Factures" / "note.md").read_text() == "# Avril"
    data = png(4, 4)
    out = await shares.put_file(
        path="mini.png", content_base64=base64.b64encode(data).decode(), share="Depot"
    )
    assert (tree / "mini.png").read_bytes() == data


async def test_put_file_replaces_only_when_asked(shares, tree):
    kept = await shares.put_file(path="hello.txt", content="Salut", share="Depot")
    assert "already there (9 bytes)" in kept and "replace=true" in kept
    dry = await shares.put_file(path="hello.txt", content="Salut", share="Depot",
                                replace=True, dry_run=True)
    assert dry == ("Would save 5 bytes to smb://nas.test/depot/hello.txt, in place of the "
                   "file there (9 bytes). Nothing saved.")
    assert (tree / "hello.txt").read_text() == "Bonjour !"
    done = await shares.put_file(path="hello.txt", content="Salut", share="Depot", replace=True)
    assert done == "Replaced smb://nas.test/depot/hello.txt: 5 bytes, 9 before."
    folder = await shares.put_file(path="Factures", content="x", share="Depot", replace=True)
    assert "is a folder, and put_file only replaces files" in folder


async def test_put_file_refuses_what_it_cannot_do(shares, tree):
    assert "read-only" in await shares.put_file(path="a.txt", content="x")
    both = await shares.put_file(path="a.txt", content="x", content_base64="eA==", share="Depot")
    assert both.startswith("Error: pass the file as content")
    bad = await shares.put_file(path="a.txt", content_base64="not base64!", share="Depot")
    assert bad == "Error: content_base64 is not valid base64."
    nowhere = await shares.put_file(path="Neuf/a.txt", content="x", share="Depot")
    assert "there is no folder Neuf in the share (make_folder creates it)" in nowhere
    up = await shares.put_file(path="../a.txt", content="x", share="Depot")
    assert "goes up" in up
    assert not (tree / "a.txt").exists() and not (tree.parent / "a.txt").exists()


async def test_make_folder_creates_the_missing_levels(shares, tree):
    dry = await shares.make_folder(path="Factures/2027/Avril", share="Depot", dry_run=True)
    assert dry == ("Would create 2 folder(s): Factures/2027, Factures/2027/Avril. "
                   "Nothing created.")
    assert not (tree / "Factures" / "2027").exists()
    done = await shares.make_folder(path="Factures/2027/Avril", share="Depot")
    assert done == "Created 2 folder(s): Factures/2027, Factures/2027/Avril."
    assert (tree / "Factures" / "2027" / "Avril").is_dir()
    again = await shares.make_folder(path="Factures/2027", share="Depot")
    assert again.endswith("is already there. Nothing created.")
    in_file = await shares.make_folder(path="hello.txt/x", share="Depot")
    assert in_file == "Error: smb://nas.test/depot/hello.txt is not a folder."


async def test_move_file_renames_and_moves(shares, tree):
    dry = await shares.move_file(path="hello.txt", to="Factures", share="Depot", dry_run=True)
    assert dry == ("Would move the file hello.txt to smb://nas.test/depot/Factures/hello.txt. "
                   "Nothing moved.")
    assert (tree / "hello.txt").exists()
    done = await shares.move_file(path="Factures/2026", to="Archives 2026", share="Depot")
    assert done == "Moved the folder Factures/2026 to smb://nas.test/depot/Archives 2026."
    assert (tree / "Archives 2026" / "Facture-EDF-mars.pdf").exists()
    taken = await shares.move_file(path="photo.png", to="hello.txt", share="Depot")
    assert "never replaces anything" in taken
    assert "read-only" in await shares.move_file(path="hello.txt", to="x.txt")


async def test_delete_file_deletes_one_thing_at_a_time(shares, tree):
    dry = await shares.delete_file(path="hello.txt", share="Depot", dry_run=True)
    assert dry == ("Would delete the file (9 bytes) smb://nas.test/depot/hello.txt, for good. "
                   "Nothing deleted.")
    assert (tree / "hello.txt").exists()
    done = await shares.delete_file(path="hello.txt", share="Depot")
    assert done == "Deleted the file (9 bytes) smb://nas.test/depot/hello.txt."
    assert not (tree / "hello.txt").exists()
    full = await shares.delete_file(path="Factures", share="Depot")
    assert full == ("Error: smb://nas.test/depot/Factures holds 1 folder(s) and 1 file(s). "
                    "Nothing was deleted: move or delete them first.")
    empty = await shares.delete_file(path=".cache", share="Depot")
    assert empty == "Deleted the empty folder smb://nas.test/depot/.cache."
    link = await shares.delete_file(path="lien.txt", share="Depot")
    assert link == "Deleted the link smb://nas.test/depot/lien.txt."
    assert (tree.parent / "outside" / "secret.txt").exists()
    assert "read-only" in await shares.delete_file(path="photo.png")
    assert "name the file or folder" in await shares.delete_file(path="/", share="Depot")


# --- a real SMB server, when one is named ------------------------------------------------

REAL = os.environ.get("MAIL_TEST_SMB", "")


@pytest.mark.skipif(not REAL, reason="MAIL_TEST_SMB names no SMB server")
async def test_a_real_share(monkeypatch):
    url = urlsplit(REAL)
    monkeypatch.setenv("MAIL_SMB_HOSTS", url.hostname)
    account = ShareAccount(
        host=url.hostname, share=url.path.strip("/"), username=unquote(url.username or ""),
        secret=unquote(url.password or ""), read_only=False, timeout=10,
    )
    client = SmbClient(account)
    try:
        report = await client.check()
        assert report["items"] >= 0
        name = f"mmg-test-{os.getpid()}.txt"
        saved = await client.write_new(name, b"hello over SMB 3")
        assert saved.size == 16
        _info, data = await client.read(name, 100)
        assert data == b"hello over SMB 3"
        with pytest.raises(SmbError, match="already there"):
            await client.write_new(name, b"again")
        with pytest.raises(SmbError, match="no such file"):
            await client.stat("not-there.txt")
        replaced = await client.write_over(name, b"replaced")
        assert replaced.size == 8
        folder = f"mmg-test-{os.getpid()}"
        await client.make_dir(folder)
        _item, moved = await client.move(name, folder)
        assert moved.path == f"{folder}/{name}"
        with pytest.raises(SmbError, match="not empty"):
            await client.remove(folder)
        await client.remove(moved.path)
        await client.remove(folder)
        with pytest.raises(SmbError, match="no such file"):
            await client.stat(folder)
        wrong = SmbClient(ShareAccount(
            host=url.hostname, share=account.share, username=account.username,
            secret="wrong password", timeout=10,
        ))
        with pytest.raises(SmbError, match="refused the username or the password"):
            await wrong.check()
        await wrong.close()
    finally:
        await client.close()
    await asyncio.sleep(0)


@pytest.mark.skipif(not REAL, reason="MAIL_TEST_SMB names no SMB server")
async def test_a_real_share_tells_its_changes(monkeypatch):
    url = urlsplit(REAL)
    monkeypatch.setenv("MAIL_SMB_HOSTS", url.hostname)
    account = ShareAccount(
        host=url.hostname, share=url.path.strip("/"), username=unquote(url.username or ""),
        secret=unquote(url.password or ""), read_only=False, timeout=10,
    )
    client = SmbClient(account)
    watch = smb_client.SmbWatch(account)
    folder = f"mmg-watch-{os.getpid()}"
    try:
        await asyncio.to_thread(watch.open)
        assert await asyncio.to_thread(watch.wait, 0.2) is False
        await client.make_dir(folder)
        await client.write_new(f"{folder}/a.txt", b"watched")
        heard: list = []
        for _ in range(20):
            changes = await asyncio.to_thread(watch.wait, 0.5)
            if changes:
                heard += changes
            if (smb_client.ADDED, f"{folder}/a.txt") in heard:
                break
        assert (smb_client.ADDED, f"{folder}/a.txt") in heard
    finally:
        await asyncio.to_thread(watch.close)
        for path in (f"{folder}/a.txt", folder):
            with contextlib.suppress(SmbError):
                await client.remove(path)
        await client.close()
