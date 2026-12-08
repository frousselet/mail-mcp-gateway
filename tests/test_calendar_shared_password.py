"""A calendar account can use the password of a mailbox of the same connector."""

from __future__ import annotations

from dataclasses import replace

import httpx
import pytest
from asgi_lifespan import LifespanManager
from conftest import FormClient
from test_web_calendar import _form, _new_connector

from mail_mcp import server, web
from mail_mcp.accounts import MailAccount
from mail_mcp.caldav_client import CalDavClient
from mail_mcp.calendars import CalendarAccount
from mail_mcp.store import ConnectionStore

USER_ID = "usr_shared_password"


@pytest.fixture
def caldav_server(monkeypatch):
    from fake_caldav import FakeCalDAVState, build_app

    state = FakeCalDAVState()
    app = build_app(state)

    def factory(account):
        return CalDavClient(account, transport=httpx.ASGITransport(app=app))

    monkeypatch.setattr(web, "CalDavClient", factory)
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


def _mailbox(address: str, secret: str, **changes) -> MailAccount:
    return MailAccount(
        address=address, imap_host="imap.icloud.test", smtp_host="smtp.icloud.test",
        secret=secret, **changes,
    )


async def _connector_with_mailbox(client, caldav_server) -> tuple[str, str]:
    connection_id = await _new_connector(client, "iCloud")
    box = await server.STORE.add_account(
        connection_id, _mailbox(caldav_server.username, caldav_server.password)
    )
    return connection_id, box.account_id


def _record(connection_id: str) -> dict:
    record = server.STORE._data["connections"][connection_id]
    [calendar] = record["calendars"].values()
    return calendar


async def test_the_form_offers_the_default_mailboxs_password(client, caldav_server):
    connection_id = await _new_connector(client, "Nothing yet")
    page = await client.get(f"/connections/{connection_id}/calendar")
    assert "Same password as" not in page.text
    connection_id, box_id = await _connector_with_mailbox(client, caldav_server)
    page = await client.get(f"/connections/{connection_id}/calendar")
    assert f"Same password as {caldav_server.username}</span>" in page.text
    assert "the connector&#x27;s default mailbox" in page.text
    assert f'name="password_from" value="{box_id}"' in page.text
    assert caldav_server.password not in page.text


async def test_no_offer_for_a_mailbox_without_a_password(client):
    connection_id = await _new_connector(client, "Gmail")
    await server.STORE.add_account(
        connection_id,
        _mailbox("ada@gmail.test", "refresh-token", auth="xoauth2", oauth_provider="google",
                 oauth_client_id="id"),
    )
    page = await client.get(f"/connections/{connection_id}/calendar")
    assert "Same password as" not in page.text


async def test_a_calendar_uses_and_follows_the_mailboxs_password(client, caldav_server):
    connection_id, box_id = await _connector_with_mailbox(client, caldav_server)
    response = await client.post(
        f"/connections/{connection_id}/calendars",
        data=_form(caldav_server, secret="", password_from=box_id),
    )
    assert response.status_code == 303, response.text
    stored = _record(connection_id)
    assert stored["password_from"] == box_id
    assert stored["secret_enc"] == ""  # no second copy of the password
    calendar = server.STORE.get_connection(connection_id).calendars[0]
    assert calendar.secret == caldav_server.password

    box = server.STORE.get_connection(connection_id).accounts[0]
    await server.STORE.update_account(connection_id, replace(box, secret="new-password"))
    calendar = server.STORE.get_connection(connection_id).calendars[0]
    assert calendar.secret == "new-password"


async def test_a_wrong_mailbox_password_is_refused_before_saving(client, caldav_server):
    connection_id = await _new_connector(client, "Wrong")
    await server.STORE.add_account(connection_id, _mailbox("ada@icloud.test", "not-it"))
    box_id = server.STORE.get_connection(connection_id).accounts[0].account_id
    response = await client.post(
        f"/connections/{connection_id}/calendars",
        data=_form(caldav_server, secret="", password_from=box_id),
    )
    assert response.status_code == 400
    assert server.STORE.get_connection(connection_id).calendars == []


async def test_a_mailbox_of_another_connector_is_refused(client, caldav_server):
    _, other_box = await _connector_with_mailbox(client, caldav_server)
    connection_id = await _new_connector(client, "Mine")
    response = await client.post(
        f"/connections/{connection_id}/calendars",
        data=_form(caldav_server, secret="", password_from=other_box),
    )
    assert response.status_code == 400
    assert "not in this connector" in response.text
    assert server.STORE.get_connection(connection_id).calendars == []


async def test_the_edit_form_keeps_the_choice_and_unticking_keeps_the_password(
    client, caldav_server
):
    connection_id, box_id = await _connector_with_mailbox(client, caldav_server)
    await client.post(
        f"/connections/{connection_id}/calendars",
        data=_form(caldav_server, secret="", password_from=box_id),
    )
    calendar_id = server.STORE.get_connection(connection_id).calendars[0].account_id
    page = await client.get(
        f"/calendars/edit?connection_id={connection_id}&calendar_id={calendar_id}"
    )
    assert f'value="{box_id}" checked' in page.text
    assert 'id="secret_label" data-inactive' in page.text

    # Untick, type nothing: the calendar keeps the same password, as its own.
    form = {**_form(caldav_server, secret=""), "connection_id": connection_id,
            "calendar_id": calendar_id}
    response = await client.post("/calendars/update", data=form)
    assert response.status_code == 303, response.text
    stored = _record(connection_id)
    assert stored["password_from"] == "" and stored["secret_enc"]
    box = server.STORE.get_connection(connection_id).accounts[0]
    await server.STORE.update_account(connection_id, replace(box, secret="new-password"))
    calendar = server.STORE.get_connection(connection_id).calendars[0]
    assert calendar.secret == caldav_server.password


async def test_the_test_button_uses_the_mailboxs_password(client, caldav_server):
    connection_id, box_id = await _connector_with_mailbox(client, caldav_server)
    payload = {**_form(caldav_server, secret=""), "connection_id": connection_id,
               "calendar_id": "", "password_from": box_id}
    result = (await client.post("/test-calendar", json=payload)).json()
    assert result["ok"] is True, result


async def test_removing_the_mailbox_leaves_the_calendar_its_password(store_path):
    store = ConnectionStore(store_path)
    connection = await store.create_connection(owner_id="u", label="x")
    box = await store.add_account(connection.connection_id, _mailbox("a@icloud.test", "APP"))
    calendar = await store.add_calendar(
        connection.connection_id,
        CalendarAccount(address="a@icloud.test", url="https://caldav.test",
                        password_from=box.account_id),
    )
    assert calendar is not None
    assert await store.remove_account(connection.connection_id, box.account_id)
    reloaded = ConnectionStore(store_path).get_connection(connection.connection_id)
    assert (reloaded.calendars[0].secret, reloaded.calendars[0].password_from) == ("APP", "")


async def test_a_mailbox_that_drops_its_password_leaves_a_copy(store_path):
    store = ConnectionStore(store_path)
    connection = await store.create_connection(owner_id="u", label="x")
    box = await store.add_account(connection.connection_id, _mailbox("a@gmail.test", "APP"))
    await store.add_calendar(
        connection.connection_id,
        CalendarAccount(address="a@gmail.test", url="https://caldav.test",
                        password_from=box.account_id),
    )
    oauth = replace(box, auth="xoauth2", oauth_provider="google", oauth_client_id="id",
                    secret="refresh-token")
    await store.update_account(connection.connection_id, oauth)
    calendar = store.get_connection(connection.connection_id).calendars[0]
    assert (calendar.secret, calendar.password_from) == ("APP", "")


async def test_the_store_refuses_a_mailbox_that_cannot_lend(store_path):
    store = ConnectionStore(store_path)
    connection = await store.create_connection(owner_id="u", label="x")
    oauth = await store.add_account(
        connection.connection_id,
        _mailbox("a@gmail.test", "token", auth="xoauth2", oauth_provider="google",
                 oauth_client_id="id"),
    )
    for lender in (oauth.account_id, "box_unknown"):
        refused = await store.add_calendar(
            connection.connection_id,
            CalendarAccount(address="a@gmail.test", url="https://caldav.test",
                            password_from=lender),
        )
        assert refused is None
