"""Turning the full-text index on and off from the web UI."""

from __future__ import annotations

import asyncio

import httpx
import pytest
from asgi_lifespan import LifespanManager
from conftest import FormClient
from test_web_onboarding import _mailbox_form, _new_connector

from mail_mcp import server, smtp_client, web

USER_ID = "usr_web_index"


@pytest.fixture
async def client(monkeypatch):
    monkeypatch.setattr(web, "_uid", lambda request: USER_ID)
    async with LifespanManager(web.build_app()) as manager, FormClient(
        transport=httpx.ASGITransport(app=manager.app),
        base_url="https://gateway.test",
        follow_redirects=False,
    ) as http:
        yield http


@pytest.fixture(autouse=True)
def smtp_ok(monkeypatch):
    async def fake_check(account):
        return {"ok": True, "host": f"{account.smtp_host}:{account.smtp_port}"}

    monkeypatch.setattr(smtp_client, "check", fake_check)


async def _indexed(account_id: str, messages: int) -> dict:
    """Wait for the background round to reach ``messages`` for a mailbox."""
    for _ in range(100):
        status = server.INDEX.status(account_id)
        if status and status["messages"] == messages:
            return status
        await asyncio.sleep(0.05)
    raise AssertionError(f"index of {account_id}: {server.INDEX.status(account_id)}")


async def test_the_mailbox_form_offers_the_index_off_by_default(client):
    connection_id = await _new_connector(client, "Index form")
    page = await client.get(f"/connections/{connection_id}")
    assert 'name="index"' in page.text
    assert 'id="index" name="index" value="1">' in page.text  # not checked


async def test_an_indexed_mailbox_is_read_in_the_background_and_shown(client, imap_server):
    connection_id = await _new_connector(client, "Indexed")
    response = await client.post(
        f"/connections/{connection_id}/mailboxes",
        data={**_mailbox_form(imap_server), "index": "1"},
    )
    assert response.status_code == 303, response.text
    box = server.STORE.get_connection(connection_id).accounts[0]
    assert box.index is True

    await _indexed(box.account_id, 3)
    page = await client.get(f"/connectors/{connection_id}")
    assert "Full-text index: 3 messages" in page.text
    hits, _ = server.INDEX.search("jeudi", [box.account_id])
    assert [hit.uid for hit in hits] == [2]

    edit = await client.get(
        f"/mailboxes/edit?connection_id={connection_id}&account_id={box.account_id}"
    )
    assert 'id="index" name="index" value="1" checked' in edit.text

    # Removing the mailbox drops its mail from the index right away.
    removed = await client.post(
        "/mailboxes/delete",
        data={"connection_id": connection_id, "account_id": box.account_id, "confirm": "yes"},
    )
    assert removed.status_code == 303
    for _ in range(100):
        if server.INDEX.status(box.account_id) is None:
            break
        await asyncio.sleep(0.05)
    assert server.INDEX.status(box.account_id) is None


async def test_the_mailbox_line_says_what_its_files_and_ocr_gave(client, imap_server):
    connection_id = await _new_connector(client, "Indexed with files")
    response = await client.post(
        f"/connections/{connection_id}/mailboxes",
        data={**_mailbox_form(imap_server), "index": "1", "index_attachments": "1",
              "index_ocr": "1"},
    )
    assert response.status_code == 303, response.text
    box = server.STORE.get_connection(connection_id).accounts[0]
    await _indexed(box.account_id, 3)
    page = await client.get(f"/connectors/{connection_id}")
    assert ("Attached files: 0 read, 0 failed; OCR: 0 pictures and scans with text, "
            "0 without, 0 failed.") in page.text
    await server.STORE.delete_connection(connection_id)


async def test_unticking_the_box_deletes_the_index(client, imap_server):
    connection_id = await _new_connector(client, "Unindexed")
    await client.post(
        f"/connections/{connection_id}/mailboxes",
        data={**_mailbox_form(imap_server), "index": "1"},
    )
    box = server.STORE.get_connection(connection_id).accounts[0]
    await _indexed(box.account_id, 3)

    form = {**_mailbox_form(imap_server), "connection_id": connection_id,
            "account_id": box.account_id, "secret": ""}
    response = await client.post("/mailboxes/update", data=form)  # no "index"
    assert response.status_code == 303, response.text
    assert server.STORE.get_connection(connection_id).accounts[0].index is False
    for _ in range(100):
        if server.INDEX.status(box.account_id) is None:
            break
        await asyncio.sleep(0.05)
    assert server.INDEX.status(box.account_id) is None
    page = await client.get(f"/connectors/{connection_id}")
    assert "Full-text index" not in page.text
    await server.STORE.delete_connection(connection_id)


async def test_search_by_meaning_is_ticked_computed_and_shown(monkeypatch, client, imap_server):
    from test_semantic import LocalEmbedder

    monkeypatch.setattr(server.SEMANTIC, "embedder", LocalEmbedder())
    connection_id = await _new_connector(client, "By meaning")
    page = await client.get(f"/connections/{connection_id}")
    assert 'id="index_semantic" name="index_semantic" value="1">' in page.text  # not ticked
    response = await client.post(
        f"/connections/{connection_id}/mailboxes",
        data={**_mailbox_form(imap_server), "index": "1", "index_semantic": "1"},
    )
    assert response.status_code == 303, response.text
    box = server.STORE.get_connection(connection_id).accounts[0]
    assert box.index_semantic is True
    await _indexed(box.account_id, 3)
    for _ in range(100):
        if server.INDEX.vector_status(box.account_id) == (3, 3):
            break
        await asyncio.sleep(0.05)
    assert server.INDEX.vector_status(box.account_id) == (3, 3)
    page = await client.get(f"/connectors/{connection_id}")
    assert "Search by meaning: all 3 messages." in page.text

    # The Overview groups the mail by theme in the background, then says why
    # there is none: three messages are not enough.
    home = await client.get("/")
    assert "Themes of your mail" in home.text
    assert "Grouping your mail by theme." in home.text
    assert 'data-poll="/stats/pending"' in home.text
    for _ in range(100):
        if not web.THEMES.pending([box.account_id]):
            break
        await asyncio.sleep(0.05)
    assert not web.THEMES.pending([box.account_id])
    home = await client.get("/")
    assert "Too few messages: 3, 40 needed." in home.text

    edit = await client.get(
        f"/mailboxes/edit?connection_id={connection_id}&account_id={box.account_id}"
    )
    assert 'id="index_semantic" name="index_semantic" value="1" checked' in edit.text

    # Unticked: the vectors go, the mail stays.
    form = {**_mailbox_form(imap_server), "connection_id": connection_id,
            "account_id": box.account_id, "secret": "", "index": "1"}
    response = await client.post("/mailboxes/update", data=form)
    assert response.status_code == 303, response.text
    for _ in range(100):
        if server.INDEX.vector_status(box.account_id) == (0, 3):
            break
        await asyncio.sleep(0.05)
    assert server.INDEX.vector_status(box.account_id) == (0, 3)
    await server.STORE.delete_connection(connection_id)
