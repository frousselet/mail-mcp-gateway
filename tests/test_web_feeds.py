"""Attaching, changing and removing a FreshRSS account in the web UI."""

from __future__ import annotations

import httpx
import pytest
from asgi_lifespan import LifespanManager
from conftest import FormClient
from fake_freshrss import API_PASSWORD, USERNAME, build
from test_web_calendar import _new_connector

from mail_mcp import server, web
from mail_mcp.freshrss_client import FreshRssClient

USER_ID = "usr_feeds"


@pytest.fixture
def freshrss(monkeypatch):
    state = build()

    def factory(account):
        return FreshRssClient(account, transport=httpx.ASGITransport(app=state.app))

    monkeypatch.setattr(web, "FreshRssClient", factory)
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


def _form(**overrides) -> dict[str, str]:
    form = {"url": "https://rss.test/api/greader.php", "username": USERNAME,
            "secret": API_PASSWORD, "read_only": "1"}
    form.update(overrides)
    return {key: value for key, value in form.items() if value is not None}


async def _attached(client) -> tuple[str, str]:
    connection_id = await _new_connector(client, "News")
    response = await client.post(f"/connections/{connection_id}/feeds", data=_form())
    assert response.status_code == 303, response.text
    assert response.headers["location"] == f"/connectors/{connection_id}?notice=feed_added"
    feed = server.STORE.get_connection(connection_id).feeds[0]
    return connection_id, feed.account_id


async def test_the_form_is_reachable_and_the_connector_lists_the_account(client, freshrss):
    connection_id = await _new_connector(client, "News")
    page = await client.get(f"/connections/{connection_id}/feeds")
    assert page.status_code == 200
    assert "Add FreshRSS" in page.text
    assert "API password" in page.text
    assert 'name="read_only" value="1" checked>' in page.text
    connector = await client.get(f"/connectors/{connection_id}")
    assert f'href="/connections/{connection_id}/feeds"' in connector.text

    connection_id, feed_id = await _attached(client)
    page = await client.get(f"/connectors/{connection_id}")
    edit = f"/feeds/edit?connection_id={connection_id}&amp;feed_id={feed_id}"
    assert f'<a class="row-title" href="{edit}">ada@rss.test</a>' in page.text
    assert API_PASSWORD not in page.text
    feed = server.STORE.get_connection(connection_id).feeds[0]
    assert (feed.url, feed.read_only) == ("https://rss.test", True)


async def test_a_wrong_password_is_refused_and_nothing_saved(client, freshrss):
    connection_id = await _new_connector(client, "News")
    response = await client.post(
        f"/connections/{connection_id}/feeds", data=_form(secret="web password")
    )
    assert response.status_code == 400
    assert "refused the login" in response.text
    assert "API password" in response.text
    assert server.STORE.get_connection(connection_id).feeds == []


async def test_an_address_without_https_is_refused(client, freshrss):
    connection_id = await _new_connector(client, "News")
    response = await client.post(
        f"/connections/{connection_id}/feeds", data=_form(url="http://rss.test")
    )
    assert response.status_code == 400
    assert "starting with https://" in response.text
    assert freshrss.requests == []


async def test_edit_keeps_the_password_and_remove_asks_first(client, freshrss):
    connection_id, feed_id = await _attached(client)
    page = await client.get(f"/feeds/edit?connection_id={connection_id}&feed_id={feed_id}")
    assert page.status_code == 200
    assert 'value="https://rss.test"' in page.text
    assert "Leave empty to keep the current one." in page.text
    response = await client.post(
        "/feeds/update",
        data={**_form(secret="", read_only=None), "connection_id": connection_id,
              "feed_id": feed_id},
    )
    assert response.status_code == 303, response.text
    assert response.headers["location"] == f"/connectors/{connection_id}?notice=feed_updated"
    feed = server.STORE.get_connection(connection_id).feeds[0]
    assert (feed.secret, feed.read_only) == (API_PASSWORD, False)
    page = await client.get(f"/connectors/{connection_id}")
    assert "Can mark articles and add feeds" in page.text

    confirm = await client.get(f"/feeds/remove?connection_id={connection_id}&feed_id={feed_id}")
    assert "Remove FreshRSS" in confirm.text
    response = await client.post(
        "/feeds/delete",
        data={"connection_id": connection_id, "feed_id": feed_id, "confirm": "yes"},
    )
    assert response.headers["location"] == f"/connectors/{connection_id}?notice=feed_removed"
    assert server.STORE.get_connection(connection_id).feeds == []


async def test_the_test_button(client, freshrss):
    connection_id = await _new_connector(client, "News")
    payload = {**_form(), "connection_id": connection_id}
    result = (await client.post("/test-feed", json=payload)).json()
    assert result == {"ok": True, "message": "Connected. Feeds: 3."}
    result = (await client.post("/test-feed", json={**payload, "secret": "x"})).json()
    assert result["ok"] is False


async def test_another_user_cannot_edit_it(client, freshrss, monkeypatch):
    connection_id, feed_id = await _attached(client)
    monkeypatch.setattr(web, "_uid", lambda request: "usr_someone_else")
    page = await client.get(f"/feeds/edit?connection_id={connection_id}&feed_id={feed_id}")
    assert "That connector no longer exists." in page.text
    calls = await client.get(f"/feeds/calls?connection_id={connection_id}&feed_id={feed_id}")
    assert "That connector no longer exists." in calls.text


async def test_the_calls_tab(client, freshrss):
    connection_id, feed_id = await _attached(client)
    page = await client.get(f"/feeds/calls?connection_id={connection_id}&feed_id={feed_id}")
    assert page.status_code == 200
    assert "ada@rss.test" in page.text


async def test_the_home_page_lists_its_server(client, freshrss):
    connection_id, feed_id = await _attached(client)
    page = await client.get("/")
    assert page.status_code == 200, page.text[-500:]
    view = web._health_view(USER_ID)
    [row] = [row for row in view["services"]
             if row["kind"] == "freshrss" and connection_id in row["edit"]]
    assert row["edit"] == f"/feeds/edit?connection_id={connection_id}&feed_id={feed_id}"
    assert row["host"] == "rss.test"


async def test_full_articles_is_an_option_of_the_account(client, freshrss):
    connection_id = await _new_connector(client, "News")
    page = await client.get(f"/connections/{connection_id}/feeds")
    assert "Full articles" in page.text and 'name="full_text" value="1">' in page.text
    response = await client.post(f"/connections/{connection_id}/feeds",
                                 data=_form(full_text="1"))
    assert response.status_code == 303, response.text
    feed = server.STORE.get_connection(connection_id).feeds[0]
    assert feed.full_text
    page = await client.get(f"/feeds/edit?connection_id={connection_id}&feed_id={feed.account_id}")
    assert 'name="full_text" value="1" checked>' in page.text
    response = await client.post(
        "/feeds/update",
        data={**_form(secret=""), "connection_id": connection_id, "feed_id": feed.account_id},
    )
    assert response.status_code == 303, response.text
    assert not server.STORE.get_connection(connection_id).feeds[0].full_text
