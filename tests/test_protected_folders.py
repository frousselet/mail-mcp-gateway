"""DLP, folders the agent never reads: refused by the tools, left out of the
listings and of the index searches, still read by the gateway itself."""

from __future__ import annotations

import os
from dataclasses import replace

import pytest
from fake_imap import Mailbox, _message
from mcp import Client

from mail_mcp import protected, server, ui
from mail_mcp.accounts import AccountSet, MailAccount
from mail_mcp.fulltext import Indexer, MailIndex
from mail_mcp.imap_client import ImapClient

# --- which folders ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "raw", "role", "delimiter", "hidden"),
    [
        ("Banque", "Banque", "", "/", True),
        ("banque", "banque", "", "/", True),  # case aside
        ("Banque/2026", "Banque/2026", "", "/", True),  # a subfolder
        ("Banque.2026", "Banque.2026", "", ".", True),  # with the server's delimiter
        ("Banque.2026", "Banque.2026", "", "/", False),  # a dot that is part of a name
        ("Banques", "Banques", "", "/", False),  # another folder
        ("Sent Messages", "Sent Messages", "sent", "/", True),  # by role
        ("INBOX", "INBOX", "", "/", False),
    ],
)
def test_a_name_covers_its_folder_and_subfolders(name, raw, role, delimiter, hidden):
    names = ["Banque", "sent"]
    assert protected.covers(names, name=name, raw=raw, role=role, delimiter=delimiter) is hidden


def test_the_setting_takes_one_folder_a_line():
    box = MailAccount(
        address="ada@example.test", imap_host="h", smtp_host="h", secret="x",
        protected_folders="Banque\n banque \n\nSanté/\n",
    )
    assert box.protected_folders == ["Banque", "Santé"]
    assert MailAccount.from_record(box.to_record(), "x").protected_folders == ["Banque", "Santé"]


# --- the tools -----------------------------------------------------------------


@pytest.fixture
def box(imap_server, account):
    imap_server.state.folders["Banque"] = Mailbox("Banque", "\\HasChildren")
    imap_server.state.folders["Banque/2026"] = Mailbox("Banque/2026")
    imap_server.state.folders["Perso"] = Mailbox("Perso")
    imap_server.state.folders["Banque/2026"].add(
        _message(1, "Relevé de compte", "Banque <banque@example.test>", "ada@example.test",
                 "Wed, 23 Sep 2026 08:00:00 +0000", "Solde créditeur, virement reçu."),
        set(),
    )
    return replace(account, protected_folders=["Banque"])


@pytest.fixture
def tools(monkeypatch, box):
    monkeypatch.setattr(server, "_MULTITENANT", False)
    monkeypatch.setattr(server, "_ENV_ACCOUNTS", AccountSet([box], box.account_id))
    server._ENV_CLIENTS.clear()
    yield server
    server._ENV_CLIENTS.clear()


async def test_the_folders_are_not_listed(tools):
    out = await tools.list_folders()
    assert "Perso" in out and "Banque" not in out


@pytest.mark.parametrize(
    "call",
    [
        lambda s: s.list_messages(folder="Banque"),
        lambda s: s.list_messages(folder="banque/2026"),
        lambda s: s.folder_status(folder="Banque/2026"),
        lambda s: s.search_messages(folder="Banque/2026", body="virement"),
        lambda s: s.get_message(uid=1, folder="Banque/2026"),
        lambda s: s.get_raw_message(uid=1, folder="Banque/2026"),
        lambda s: s.get_thread(uid=1, folder="Banque/2026"),
        lambda s: s.mark_messages(uids=[1], folder="Banque/2026", action="read"),
        lambda s: s.move_messages(uids=[1], folder="INBOX", destination="Banque"),
        lambda s: s.move_messages(uids=[1], folder="Banque/2026", destination="Perso"),
        lambda s: s.delete_messages(uids=[1], folder="Banque/2026"),
        lambda s: s.create_folder(name="Banque/Nouveau"),
        lambda s: s.delete_folder(name="Banque/2026"),
    ],
)
async def test_a_tool_that_names_one_is_refused(tools, imap_server, call):
    out = await call(tools)
    text = out if isinstance(out, str) else str(out)
    assert "is protected" in text, text
    assert "Relevé" not in text
    assert "Nouveau" not in str(list(imap_server.state.folders))
    assert 1 in imap_server.state.folders["Banque/2026"].messages


async def test_the_other_folders_work_as_before(tools):
    assert "Invoice #42" in await tools.list_messages(folder="INBOX")
    assert "Error" not in await tools.list_messages(folder="Perso")


async def test_a_conversation_leaves_a_protected_sent_out(tools, monkeypatch, box, imap_server):
    box.protected_folders = ["Sent"]
    imap_server.state.folders["Sent"].add(
        _message(9, "Re: Invoice #42", "Ada <ada@example.test>", "billing@acme.test",
                 "Wed, 23 Sep 2026 10:00:00 +0000", "Merci."),
        set(),
    )
    out = await tools.get_thread(uid=1)
    assert "Invoice #42" in out and "Folder: Sent" not in out


async def test_the_gateway_keeps_its_copy_in_a_protected_sent(imap_server, account):
    client = protected.guard(ImapClient(account), ["Sent"])
    folder, problem = await server._save_copy(client, "sent", b"Subject: x\r\n\r\nx", "\\Seen")
    assert problem == "" and folder == "Sent"
    assert imap_server.state.appended[-1][0] == "Sent"


async def test_the_resources_leave_them_out(tools, box):
    async with Client(server.mcp, mode="legacy") as client:
        listed = await client.list_resources()
        uris = [str(resource.uri) for resource in listed.resources]
        assert any("Perso" in uri for uri in uris)
        assert not any("Banque" in uri for uri in uris)
        with pytest.raises(Exception, match="protected"):
            await client.read_resource(f"mail://{box.address}/folders/Banque%2F2026")


# --- the index -----------------------------------------------------------------


@pytest.fixture
async def index(tmp_path, monkeypatch, box, tools):
    mail_index = MailIndex(tmp_path / "mail_index.enc", [os.urandom(32)])
    indexed = replace(box, index=True)
    await Indexer(mail_index, lambda: [indexed]).run_once()
    monkeypatch.setattr(server, "_ENV_ACCOUNTS", AccountSet([indexed], indexed.account_id))
    monkeypatch.setattr(server, "INDEX", mail_index)
    return mail_index, indexed


async def test_the_index_keeps_them_for_the_owner(index):
    mail_index, indexed = index
    hits, _ = mail_index.search("virement", [indexed.account_id])
    assert [hit.folder for hit in hits] == ["Banque/2026"]


async def test_the_searches_of_the_index_leave_them_out(index):
    out = await server.search_fulltext(query="virement")
    assert "Relevé" not in out and "Banque" not in out
    assert "Invoice #42" in await server.search_fulltext(query="invoice")
    out = await server.search_fulltext(query="virement", folder="Banque/2026")
    assert "is protected" in out


# --- the mailbox form -------------------------------------------------------------


def test_the_mailbox_form_has_the_field():
    html = ui.mailbox_form_page(
        {"connection_id": "con_1", "label": "Work", "accounts": [], "calendars": [],
         "can_send": True},
        values={"protected_folders": "Banque\nSanté"},
        editing=True,
    )
    assert 'name="protected_folders"' in html and "Banque\nSanté</textarea>" in html
    assert "Protected folders" in html
