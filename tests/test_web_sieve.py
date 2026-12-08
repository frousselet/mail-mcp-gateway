"""Turning server-side filters on for a mailbox, in the web UI."""

from __future__ import annotations

import httpx
import pytest
from asgi_lifespan import LifespanManager
from conftest import FormClient
from fake_sieve import FakeSieveServer, FakeSieveState, closed_port
from test_web_onboarding import _mailbox_form, _new_connector

from mail_mcp import server, smtp_client, ui, web

USER_ID = "usr_sieve_form"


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


def test_the_form_offers_filters_off_by_default():
    view = {"connection_id": "con_1", "label": "Work", "accounts": [], "calendars": []}
    html = ui.mailbox_form_page(view)
    assert 'id="sieve" name="sieve" value="1">' in html
    assert 'name="sieve_port" type="number"' in html and 'value="4190"' in html
    assert '<option value="starttls" selected>STARTTLS</option>' in html
    assert "None (plain)" not in html.split('id="sieve_security"')[1].split("</select>")[0]


async def test_a_mailbox_with_filters_is_checked_then_saved(client, imap_server):
    state = FakeSieveState(
        username=imap_server.state.username,
        password=imap_server.state.password,
        scripts={"main": "keep;\n"},
        active="main",
    )
    with FakeSieveServer(state) as sieve_server:
        connection_id = await _new_connector(client, "Filters")
        form = {
            **_mailbox_form(imap_server),
            "sieve": "1",
            "sieve_host": sieve_server.host,
            "sieve_port": str(sieve_server.port),
            "sieve_security": "starttls",
        }
        response = await client.post(f"/connections/{connection_id}/mailboxes", data=form)
        assert response.status_code == 303, response.text
    box = server.STORE.get_connection(connection_id).accounts[0]
    assert box.sieve and box.sieve_port == sieve_server.port
    assert "LISTSCRIPTS" in state.commands

    page = await client.get(
        f"/mailboxes/edit?connection_id={connection_id}&account_id={box.account_id}"
    )
    assert 'id="sieve" name="sieve" value="1" checked>' in page.text
    connectors = await client.get("/connectors")
    assert f"{sieve_server.host}:{sieve_server.port} (starttls)" in connectors.text


async def test_filters_without_a_server_stop_the_save(client, imap_server):
    connection_id = await _new_connector(client, "No filters")
    form = {
        **_mailbox_form(imap_server),
        "sieve": "1",
        "sieve_host": "127.0.0.1",
        "sieve_port": str(closed_port()),
    }
    response = await client.post(f"/connections/{connection_id}/mailboxes", data=form)
    assert response.status_code == 400
    assert "Filters (ManageSieve): Cannot reach the ManageSieve server" in response.text
    assert "Turn server-side filters off to save the mailbox without them." in response.text
    assert server.STORE.get_connection(connection_id).accounts == []
