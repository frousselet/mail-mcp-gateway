"""WebDAV shares: the same client and tools as SMB, over HTTP.

The server is :mod:`fake_webdav` on a folder of the disk; a real one is used
only when ``MAIL_TEST_WEBDAV`` names it (``https://user:password@host/path``).
"""

from __future__ import annotations

import os
from urllib.parse import unquote, urlsplit

import pytest
from fake_webdav import FakeWebDav

from mail_mcp import server, smtp_client
from mail_mcp.accounts import AccountSet
from mail_mcp.shares import ShareAccount, ShareConfigError, ShareSet
from mail_mcp.smb_client import SmbClient, SmbError
from mail_mcp.webdav_client import WebDavBackend

URL = "https://cloud.test/dav/docs"


@pytest.fixture
def dav(tmp_path) -> FakeWebDav:
    root = tmp_path / "dav"
    (root / "docs" / "Factures" / "2026").mkdir(parents=True)
    (root / "docs" / "Factures" / "2026" / "Facture EDF.pdf").write_bytes(b"%PDF-1.4 x")
    (root / "docs" / "hello.txt").write_text("Bonjour !", encoding="utf-8")
    (root / "docs" / ".cache").mkdir()
    (root / "other").mkdir()
    (root / "other" / "secret.txt").write_text("not for the agent")
    return FakeWebDav(root)


def _share(**overrides) -> ShareAccount:
    values = {
        "host": "", "share": "", "protocol": "webdav", "url": URL + "/", "username": "mmg",
        "secret": "S3cret-pass", "account_id": "shr_dav", "read_only": False,
        "exclude": [],  # the hidden entries of these tests are shown
    }
    values.update(overrides)
    return ShareAccount(**values)


def _client(dav, **overrides) -> SmbClient:
    account = _share(**overrides)
    return SmbClient(account, backend=WebDavBackend(account, transport=dav.transport()))


# --- settings ------------------------------------------------------------------------------


def test_a_webdav_share_is_its_address():
    share = _share(folder="/Factures/")
    assert (share.url, share.host, share.share) == (URL, "cloud.test", "")
    assert share.address == URL + "/Factures"
    assert share.label == share.address
    share.validate()
    again = ShareAccount.from_record(share.to_record(), secret="S3cret-pass")
    assert again == share


@pytest.mark.parametrize(
    "url", ["", "cloud.test/dav", "ftp://cloud.test/dav", "https://u:p@cloud.test/dav",
            "https://cloud.test/dav?x=1"],
)
def test_a_webdav_address_must_be_a_plain_web_address(url):
    with pytest.raises(ShareConfigError, match="starting with https://"):
        _share(url=url).validate()


def test_an_old_record_is_an_smb_share():
    record = {"host": "nas.test", "share": "docs", "username": "mmg", "account_id": "shr_1"}
    assert ShareAccount.from_record(record, secret="x").protocol == "smb"


# --- the client over WebDAV --------------------------------------------------------------------


async def test_a_webdav_folder_is_listed_and_read(dav):
    client = _client(dav)
    assert (await client.check())["items"] == 3
    entries = {entry.name: entry for entry in await client.list_dir("")}
    assert entries["Factures"].is_dir and entries[".cache"].hidden
    assert entries["hello.txt"].size == 9 and entries["hello.txt"].modified is not None
    info, data = await client.read("hello.txt", 3)
    assert (info.size, data) == (9, b"Bon")
    found = await client.list_dir("Factures/2026", "*.PDF")
    assert [entry.path for entry in found] == ["Factures/2026/Facture EDF.pdf"]
    # A folder looked up without its "/" is redirected: asked again with it.
    assert (await client.stat("Factures")).is_dir
    with pytest.raises(SmbError, match="a file, not a folder"):
        await client.list_dir("hello.txt")


async def test_the_agent_stays_in_the_webdav_folder(dav):
    client = _client(dav, folder="Factures")
    assert {entry.name for entry in await client.list_dir("")} == {"2026"}
    with pytest.raises(SmbError, match="goes up"):
        await client.read("../hello.txt", 10)
    with pytest.raises(SmbError, match="no such file"):
        await client.stat("hello.txt")


async def test_webdav_writes_keep_the_same_rules(dav):
    client = _client(dav)
    saved = await client.write_new("Factures/note é.txt", b"hello")
    assert saved.size == 5
    assert (dav.root / "docs" / "Factures" / "note é.txt").read_bytes() == b"hello"
    with pytest.raises(SmbError, match="already there"):
        await client.write_new("Factures/note é.txt", b"other")
    replaced = await client.write_over("Factures/note é.txt", b"replaced")
    assert replaced.size == 8
    assert sorted(p.name for p in (dav.root / "docs" / "Factures").iterdir()) == [
        "2026", "note é.txt"
    ]
    await client.make_dir("Archives")
    with pytest.raises(SmbError, match="already there"):
        await client.make_dir("Archives")
    _item, moved = await client.move("Factures/note é.txt", "Archives")
    assert moved.path == "Archives/note é.txt"
    with pytest.raises(SmbError, match="never replaces anything"):
        await client.move("hello.txt", "Archives/note é.txt")
    with pytest.raises(SmbError, match="no such file"):
        await client.write_new("Nulle part/x.txt", b"x")


async def test_a_full_webdav_folder_is_never_deleted(dav):
    """DELETE takes a folder and everything in it: the gateway looks first."""
    client = _client(dav)
    with pytest.raises(SmbError, match="not empty"):
        await client.remove("Factures")
    assert ("DELETE", "/dav/docs/Factures/") not in dav.requests
    assert (dav.root / "docs" / "Factures" / "2026" / "Facture EDF.pdf").exists()
    await client.remove(".cache")
    await client.remove("hello.txt")
    assert not (dav.root / "docs" / "hello.txt").exists()


async def test_a_read_only_webdav_share_changes_nothing(dav):
    client = _client(dav, read_only=True)
    with pytest.raises(SmbError, match="read-only"):
        await client.write_new("x.txt", b"x")
    assert [m for m, _ in dav.requests if m not in ("PROPFIND", "GET")] == []


async def test_webdav_sign_in_and_missing_folder(dav):
    wrong = _client(dav, secret="wrong")
    with pytest.raises(SmbError, match="refused the username or the password") as refused:
        await wrong.check()
    assert refused.value.account_id == "shr_dav"
    missing = _client(dav, url="https://cloud.test/dav/nothing")
    with pytest.raises(SmbError, match=r"There is no folder at https://cloud\.test/dav/nothing"):
        await missing.check()


async def test_a_private_webdav_server_is_refused_in_multi_user_mode(monkeypatch):
    monkeypatch.setenv("MAIL_MULTITENANT", "1")
    monkeypatch.delenv("MAIL_ALLOW_PRIVATE_TARGETS", raising=False)
    client = SmbClient(_share(url="http://127.0.0.1:9/dav"))
    with pytest.raises(SmbError, match="local or private address"):
        await client.check()
    await client.close()


# --- the tools on a WebDAV share ----------------------------------------------------------------


@pytest.fixture
def tools(monkeypatch, dav, account):
    monkeypatch.setattr(server, "_MULTITENANT", False)
    monkeypatch.setattr(server, "_ENV_ACCOUNTS", AccountSet([account], account.account_id))
    server._ENV_CLIENTS.clear()
    share = _share(label="Cloud")
    monkeypatch.setattr(server, "_current_share_set", lambda: ShareSet([share]))
    monkeypatch.setattr(server, "SmbClient", lambda s: SmbClient(
        s, backend=WebDavBackend(s, transport=dav.transport())))

    async def no_size(mail_account):
        return 0

    monkeypatch.setattr(smtp_client, "largest_for", no_size)
    yield server
    server._ENV_CLIENTS.clear()


async def test_the_tools_work_the_same_on_webdav(tools, dav):
    listing = await tools.list_files()
    assert listing.startswith(f"{URL}: 2 folder(s) and 1 file(s).")
    found = await tools.find_files(name="facture edf")
    assert "Factures/2026/Facture EDF.pdf" in found
    assert "Bonjour !" in await tools.get_file(path="hello.txt")
    saved = await tools.put_file(path="Factures/a.md", content="# A")
    assert saved == f"Saved {URL}/Factures/a.md (3 bytes)."
    made = await tools.make_folder(path="Archives/2026")
    assert made == "Created 2 folder(s): Archives, Archives/2026."
    moved = await tools.move_file(path="Factures/a.md", to="Archives/2026")
    assert moved == f"Moved the file Factures/a.md to {URL}/Archives/2026/a.md."
    refused = await tools.delete_file(path="Archives")
    assert "holds 1 folder(s) and 0 file(s)" in refused
    deleted = await tools.delete_file(path="Archives/2026/a.md")
    assert deleted == f"Deleted the file (3 bytes) {URL}/Archives/2026/a.md."
    accounts = await tools.list_accounts()
    assert f"Address: {URL}" in accounts


# --- a real WebDAV server, when one is named -------------------------------------------------

REAL = os.environ.get("MAIL_TEST_WEBDAV", "")


@pytest.mark.skipif(not REAL, reason="MAIL_TEST_WEBDAV names no WebDAV server")
async def test_a_real_webdav_share():
    url = urlsplit(REAL)
    address = f"{url.scheme}://{url.hostname}{f':{url.port}' if url.port else ''}{url.path}"
    account = ShareAccount(
        host="", share="", protocol="webdav", url=address,
        username=unquote(url.username or ""), secret=unquote(url.password or ""),
        read_only=False, timeout=10,
    )
    client = SmbClient(account)
    name = f"mmg-test-{os.getpid()}.txt"
    folder = f"mmg-test-{os.getpid()}"
    try:
        assert (await client.check())["items"] >= 0
        assert (await client.write_new(name, b"hello over WebDAV")).size == 17
        assert (await client.read(name, 100))[1] == b"hello over WebDAV"
        with pytest.raises(SmbError, match="already there"):
            await client.write_new(name, b"again")
        assert (await client.write_over(name, b"replaced")).size == 8
        await client.make_dir(folder)
        _item, moved = await client.move(name, folder)
        assert moved.path == f"{folder}/{name}"
        with pytest.raises(SmbError, match="not empty"):
            await client.remove(folder)
        await client.remove(moved.path)
        await client.remove(folder)
        with pytest.raises(SmbError, match="no such file"):
            await client.stat(folder)
    finally:
        await client.close()
