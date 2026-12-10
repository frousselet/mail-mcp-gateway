"""Changing the settings of a calendar account already attached to a connector."""

from __future__ import annotations

import httpx
import pytest
from asgi_lifespan import LifespanManager
from conftest import FormClient
from test_web_calendar import _form, _new_connector

from mail_mcp import server, web
from mail_mcp.caldav_client import CalDavClient

USER_ID = "usr_edit_calendar"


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


async def _attached(client, caldav_server) -> tuple[str, str]:
    connection_id = await _new_connector(client, "Edit my calendar")
    response = await client.post(
        f"/connections/{connection_id}/calendars", data=_form(caldav_server)
    )
    assert response.status_code == 303, response.text
    calendar = server.STORE.get_connection(connection_id).calendars[0]
    return connection_id, calendar.account_id


def _edit_form(caldav_server, connection_id, calendar_id, **changes) -> dict[str, str]:
    form = {**_form(caldav_server), "connection_id": connection_id,
            "calendar_id": calendar_id, "secret": ""}
    form.update(changes)
    return form


async def test_the_connectors_page_offers_to_edit_each_calendar(client, caldav_server):
    connection_id, calendar_id = await _attached(client, caldav_server)
    page = await client.get("/connectors")
    query = f"connection_id={connection_id}&amp;calendar_id={calendar_id}"
    assert f'<a class="row-title" href="/calendars/stats?{query}">' in page.text
    summary = await client.get(
        "/calendars/stats", params={"connection_id": connection_id, "calendar_id": calendar_id}
    )
    assert f'<a href="/calendars/edit?{query}">Setup</a>' in summary.text


async def test_the_edit_form_starts_from_the_current_settings_without_the_password(
    client, caldav_server
):
    connection_id, calendar_id = await _attached(client, caldav_server)
    page = await client.get(
        f"/calendars/edit?connection_id={connection_id}&calendar_id={calendar_id}"
    )
    assert page.status_code == 200
    assert "Edit a calendar" in page.text and "Save changes" in page.text
    assert 'value="https://caldav.test"' in page.text
    assert 'value="Europe/Paris"' in page.text
    assert 'value="Personal"' in page.text
    assert caldav_server.password not in page.text
    assert "Leave empty to keep the current one" in page.text
    assert 'action="/calendars/update"' in page.text
    assert f'name="calendar_id" value="{calendar_id}"' in page.text


async def test_settings_change_and_an_empty_password_keeps_the_stored_one(
    client, caldav_server
):
    connection_id, calendar_id = await _attached(client, caldav_server)
    before = server.STORE.get_connection(connection_id)

    response = await client.post(
        "/calendars/update",
        data=_edit_form(
            caldav_server, connection_id, calendar_id,
            timezone="America/Chicago", default_calendar="Work", read_only="1",
        ),
    )

    assert response.status_code == 303, response.text
    assert response.headers["location"] == f"/connectors/{connection_id}?notice=calendar_updated"
    after = server.STORE.get_connection(connection_id)
    calendar = after.calendars[0]
    assert (calendar.account_id, calendar.timezone, calendar.default_calendar) == (
        calendar_id, "America/Chicago", "Work"
    )
    assert calendar.read_only is True
    assert calendar.secret == caldav_server.password
    assert calendar.created_at == before.calendars[0].created_at
    assert after.default_calendar_id == calendar_id
    assert after.revision > before.revision  # live connections are rebuilt

    dashboard = await client.get(response.headers["location"])
    assert "Calendar updated" in dashboard.text
    assert "America/Chicago" in dashboard.text


async def test_settings_that_do_not_connect_change_nothing(client, caldav_server):
    connection_id, calendar_id = await _attached(client, caldav_server)
    response = await client.post(
        "/calendars/update",
        data=_edit_form(
            caldav_server, connection_id, calendar_id, secret="wrong", timezone="Asia/Tokyo"
        ),
    )
    assert response.status_code == 400
    assert "Nothing was changed" in response.text
    assert "Edit a calendar" in response.text  # still the edit form, values kept
    assert 'value="Asia/Tokyo"' in response.text
    calendar = server.STORE.get_connection(connection_id).calendars[0]
    assert (calendar.secret, calendar.timezone) == (caldav_server.password, "Europe/Paris")


async def test_an_unknown_timezone_is_refused_before_connecting(client, caldav_server):
    connection_id, calendar_id = await _attached(client, caldav_server)
    caldav_server.requests.clear()
    response = await client.post(
        "/calendars/update",
        data=_edit_form(caldav_server, connection_id, calendar_id, timezone="Mars/Olympus"),
    )
    assert response.status_code == 400
    assert "not a known timezone" in response.text
    assert caldav_server.requests == []


async def test_a_new_password_replaces_the_old_one(client, caldav_server):
    connection_id, calendar_id = await _attached(client, caldav_server)
    caldav_server.password = "rotated"
    response = await client.post(
        "/calendars/update",
        data=_edit_form(caldav_server, connection_id, calendar_id, secret="rotated"),
    )
    assert response.status_code == 303, response.text
    assert server.STORE.get_connection(connection_id).calendars[0].secret == "rotated"


async def test_the_test_button_uses_the_stored_password_when_the_field_is_empty(
    client, caldav_server
):
    connection_id, calendar_id = await _attached(client, caldav_server)
    result = await client.post(
        "/test-calendar", json=_edit_form(caldav_server, connection_id, calendar_id)
    )
    assert result.json()["ok"] is True, result.json()


async def test_another_user_cannot_edit_it(client, caldav_server, monkeypatch):
    connection_id, calendar_id = await _attached(client, caldav_server)
    monkeypatch.setattr(web, "_uid", lambda request: "usr_intruder")

    page = await client.get(
        f"/calendars/edit?connection_id={connection_id}&calendar_id={calendar_id}"
    )
    assert "no longer exists" in page.text
    await client.post(
        "/calendars/update",
        data=_edit_form(caldav_server, connection_id, calendar_id, read_only="1"),
    )
    assert server.STORE.get_connection(connection_id).calendars[0].read_only is False
    # Nor borrow its stored password through the test button.
    result = await client.post(
        "/test-calendar", json=_edit_form(caldav_server, connection_id, calendar_id)
    )
    assert result.json()["ok"] is False


async def test_the_store_keeps_what_the_form_does_not_show(store_path):
    from mail_mcp.calendars import CalendarAccount
    from mail_mcp.store import ConnectionStore

    store = ConnectionStore(store_path)
    connection = await store.create_connection(owner_id="u", label="x")
    original = CalendarAccount(
        address="ada@icloud.test", url="https://caldav.icloud.test", secret="APP-PASSWORD",
    )
    await store.add_calendar(connection.connection_id, original)

    changed = CalendarAccount(
        address="ada@icloud.test", url="https://caldav.icloud.test",
        account_id=original.account_id, timezone="Europe/Paris", read_only=True,
    )
    await store.update_calendar(connection.connection_id, changed)

    reloaded = ConnectionStore(store_path).get_connection(connection.connection_id)
    calendar = reloaded.calendars[0]
    assert (calendar.secret, calendar.timezone, calendar.read_only) == (
        "APP-PASSWORD", "Europe/Paris", True
    )
    assert calendar.created_at == original.created_at
    # Someone else's connector refuses the change.
    assert await store.update_calendar(
        connection.connection_id, changed, owner_id="someone-else"
    ) is None
