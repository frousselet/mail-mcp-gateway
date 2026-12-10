"""Attaching, changing and removing an address book account in the web UI."""

from __future__ import annotations

import httpx
import pytest
from asgi_lifespan import LifespanManager
from conftest import FormClient
from fake_carddav import FakeCardDAVState, build_app, vcard
from test_web_calendar import _new_connector

from mail_mcp import server, web
from mail_mcp.accounts import MailAccount
from mail_mcp.carddav_client import CardDavClient
from mail_mcp.contacts import ContactsAccount
from mail_mcp.store import ConnectionStore

USER_ID = "usr_contacts"


@pytest.fixture
def carddav_server(monkeypatch):
    state = FakeCardDAVState()
    state.book.put("paul", vcard("PAUL-1", "Paul Martin", "EMAIL:paul@example.test"))
    app = build_app(state)

    def factory(account):
        return CardDavClient(account, transport=httpx.ASGITransport(app=app))

    monkeypatch.setattr(web, "CardDavClient", factory)
    return state


@pytest.fixture
async def client(monkeypatch):
    monkeypatch.setattr(web, "_uid", lambda request: USER_ID)
    async with LifespanManager(web.build_app()) as manager, FormClient(
        transport=httpx.ASGITransport(app=manager.app),
        base_url="https://gateway.test",
        follow_redirects=False,
    ) as http:
        yield http


def _form(carddav_server, **overrides) -> dict[str, str]:
    form = {
        "address": carddav_server.username,
        "secret": carddav_server.password,
        "url": "https://carddav.test",
    }
    form.update(overrides)
    return form


async def _attached(client, carddav_server) -> tuple[str, str]:
    connection_id = await _new_connector(client, "Contacts")
    response = await client.post(
        f"/connections/{connection_id}/contacts", data=_form(carddav_server)
    )
    assert response.status_code == 303, response.text
    assert response.headers["location"] == f"/connectors/{connection_id}?notice=contacts_added"
    book = server.STORE.get_connection(connection_id).address_books[0]
    return connection_id, book.account_id


async def test_the_form_is_reachable_and_the_card_lists_the_book(client, carddav_server):
    connection_id = await _new_connector(client, "Contacts")
    page = await client.get(f"/connections/{connection_id}/contacts")
    assert page.status_code == 200
    assert "Add an address book" in page.text
    assert "sync.infomaniak.com" in page.text
    connection_id, book_id = await _attached(client, carddav_server)
    page = await client.get(f"/connectors/{connection_id}")
    assert "Add an address book" in page.text
    edit = f"/contacts/edit?connection_id={connection_id}&amp;contacts_id={book_id}"
    assert f'<a class="row-title" href="{edit}">{carddav_server.username}</a>' in page.text
    assert carddav_server.password not in page.text


async def test_a_wrong_password_is_refused_and_nothing_saved(client, carddav_server):
    connection_id = await _new_connector(client, "Contacts")
    response = await client.post(
        f"/connections/{connection_id}/contacts", data=_form(carddav_server, secret="nope")
    )
    assert response.status_code == 400
    assert "login rejected" in response.text
    assert "The address book was not saved." in response.text
    assert server.STORE.get_connection(connection_id).address_books == []


async def test_the_mailboxs_password_can_be_used(client, carddav_server):
    connection_id = await _new_connector(client, "iCloud")
    box = await server.STORE.add_account(
        connection_id,
        MailAccount(address=carddav_server.username, imap_host="imap.test",
                    smtp_host="smtp.test", secret=carddav_server.password),
    )
    page = await client.get(f"/connections/{connection_id}/contacts")
    assert f"Same password as {carddav_server.username}" in page.text
    response = await client.post(
        f"/connections/{connection_id}/contacts",
        data=_form(carddav_server, secret="", password_from=box.account_id),
    )
    assert response.status_code == 303, response.text
    record = server.STORE._data["connections"][connection_id]
    [stored] = record["contacts"].values()
    assert (stored["password_from"], stored["secret_enc"]) == (box.account_id, "")
    book = server.STORE.get_connection(connection_id).address_books[0]
    assert book.secret == carddav_server.password


async def test_edit_keeps_the_password_and_remove_asks_first(client, carddav_server):
    connection_id, book_id = await _attached(client, carddav_server)
    page = await client.get(f"/contacts/edit?connection_id={connection_id}&contacts_id={book_id}")
    assert "Edit an address book" in page.text
    assert 'value="https://carddav.test"' in page.text
    response = await client.post(
        "/contacts/update",
        data={**_form(carddav_server, secret="", username="ada"),
              "connection_id": connection_id, "contacts_id": book_id},
    )
    # The fake server knows the login as the address, so the new username fails.
    assert response.status_code == 400
    assert "Nothing was changed." in response.text
    response = await client.post(
        "/contacts/update",
        data={**_form(carddav_server, secret=""), "connection_id": connection_id,
              "contacts_id": book_id},
    )
    assert response.status_code == 303
    assert server.STORE.get_connection(connection_id).address_books[0].secret == (
        carddav_server.password
    )

    confirm = await client.get(
        f"/contacts/remove?connection_id={connection_id}&contacts_id={book_id}"
    )
    assert "Remove address book" in confirm.text
    response = await client.post(
        "/contacts/delete",
        data={"connection_id": connection_id, "contacts_id": book_id, "confirm": "yes"},
    )
    assert response.headers["location"] == f"/connectors/{connection_id}?notice=contacts_removed"
    assert server.STORE.get_connection(connection_id).address_books == []


async def test_the_test_button(client, carddav_server):
    connection_id = await _new_connector(client, "Contacts")
    payload = {**_form(carddav_server), "connection_id": connection_id}
    result = (await client.post("/test-contacts", json=payload)).json()
    assert result == {"ok": True, "message": "Connected. Address books found: Contacts."}
    result = (await client.post("/test-contacts", json={**payload, "secret": "x"})).json()
    assert result["ok"] is False


async def test_another_user_cannot_edit_it(client, carddav_server, monkeypatch):
    connection_id, book_id = await _attached(client, carddav_server)
    monkeypatch.setattr(web, "_uid", lambda request: "usr_someone_else")
    page = await client.get(f"/contacts/edit?connection_id={connection_id}&contacts_id={book_id}")
    assert "That connector no longer exists." in page.text


async def test_the_store_keeps_its_password_when_the_mailbox_goes(store_path):
    store = ConnectionStore(store_path)
    connection = await store.create_connection(owner_id="u", label="x")
    box = await store.add_account(
        connection.connection_id,
        MailAccount(address="a@icloud.test", imap_host="i", smtp_host="s", secret="APP"),
    )
    await store.add_contacts(
        connection.connection_id,
        ContactsAccount(address="a@icloud.test", url="https://dav.test",
                        password_from=box.account_id),
    )
    await store.remove_account(connection.connection_id, box.account_id)
    reloaded = ConnectionStore(store_path).get_connection(connection.connection_id)
    assert (reloaded.address_books[0].secret, reloaded.address_books[0].password_from) == (
        "APP", ""
    )
    assert await store.remove_contacts(connection.connection_id, "abk_nope") is False
