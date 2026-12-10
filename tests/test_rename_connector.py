"""Giving a connector a new name."""

from __future__ import annotations

import httpx
import pytest
from asgi_lifespan import LifespanManager
from conftest import FormClient
from test_web_onboarding import _new_connector

from mail_mcp import server, web

USER_ID = "usr_rename"


@pytest.fixture
async def client(monkeypatch):
    monkeypatch.setattr(web, "_uid", lambda request: USER_ID)
    async with LifespanManager(web.build_app()) as manager, FormClient(
        transport=httpx.ASGITransport(app=manager.app),
        base_url="https://gateway.test",
        follow_redirects=False,
    ) as http:
        yield http


async def test_each_connector_offers_to_rename_it(client):
    connection_id = await _new_connector(client, "Old name")
    page = await client.get("/connectors")
    assert f'href="/connections/{connection_id}/rename"' in page.text

    form = await client.get(f"/connections/{connection_id}/rename")
    assert form.status_code == 200
    assert "Rename a connector" in form.text
    assert 'value="Old name"' in form.text
    assert f'action="/connections/{connection_id}/rename"' in form.text


async def test_a_new_name_changes_the_name_and_nothing_else(client):
    connection_id = await _new_connector(client, "Old name")
    before = server.STORE.get_connection(connection_id)

    response = await client.post(
        f"/connections/{connection_id}/rename", data={"label": "  Claude on the lab  "}
    )

    assert response.status_code == 303, response.text
    assert response.headers["location"] == f"/connectors/{connection_id}?notice=connector_renamed"
    after = server.STORE.get_connection(connection_id)
    assert after.label == "Claude on the lab"
    assert (after.client_id, after.client_secret) == (before.client_id, before.client_secret)
    dashboard = await client.get(response.headers["location"])
    assert "Connector renamed" in dashboard.text
    assert "Claude on the lab" in dashboard.text


async def test_an_empty_name_is_refused(client):
    connection_id = await _new_connector(client, "Old name")
    response = await client.post(f"/connections/{connection_id}/rename", data={"label": "   "})
    assert response.status_code == 400
    assert "Give the connector a name" in response.text
    assert server.STORE.get_connection(connection_id).label == "Old name"


async def test_another_user_cannot_rename_it(client, monkeypatch):
    connection_id = await _new_connector(client, "Old name")
    monkeypatch.setattr(web, "_uid", lambda request: "usr_intruder")

    form = await client.get(f"/connections/{connection_id}/rename")
    assert "no longer exists" in form.text
    await client.post(f"/connections/{connection_id}/rename", data={"label": "Mine now"})
    assert server.STORE.get_connection(connection_id).label == "Old name"


async def test_the_name_is_escaped(client):
    connection_id = await _new_connector(client, "Old name")
    await client.post(
        f"/connections/{connection_id}/rename", data={"label": '<script>x</script>"'}
    )
    form = await client.get(f"/connections/{connection_id}/rename")
    assert "<script>x</script>" not in form.text
    assert "&lt;script&gt;" in form.text
