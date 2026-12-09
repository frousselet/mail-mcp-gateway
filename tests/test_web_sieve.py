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


async def _with_filters(client, imap_server, sieve_server) -> tuple[str, str]:
    connection_id = await _new_connector(client, "Filters page")
    form = {
        **_mailbox_form(imap_server),
        "sieve": "1",
        "sieve_host": sieve_server.host,
        "sieve_port": str(sieve_server.port),
    }
    response = await client.post(f"/connections/{connection_id}/mailboxes", data=form)
    assert response.status_code == 303, response.text
    return connection_id, server.STORE.get_connection(connection_id).accounts[0].account_id


async def test_the_filters_page_shows_every_script(client, imap_server):
    state = FakeSieveState(
        username=imap_server.state.username,
        password=imap_server.state.password,
        scripts={
            "old": 'if header :contains "subject" "<b>sale</b>" { fileinto "Promos"; }\n',
            "main": 'require ["fileinto"];\nfileinto "Newsletters";\n',
        },
        active="main",
    )
    with FakeSieveServer(state) as sieve_server:
        connection_id, account_id = await _with_filters(client, imap_server, sieve_server)
        query = f"connection_id={connection_id}&account_id={account_id}"
        page = await client.get(f"/mailboxes/filters?{query}")
    assert page.status_code == 200
    html = page.text
    assert "<h1>Filters</h1>" in html
    assert f"{sieve_server.host}:{sieve_server.port}" in html and "Fake Pigeonhole" in html
    # The active script first, each with its state, the text escaped.
    assert html.index(">main</h3>") < html.index(">old</h3>")
    assert "Active: it runs" in html and "Not active" in html
    assert "&lt;b&gt;sale&lt;/b&gt;" in html and "<b>sale</b>" not in html
    assert "fileinto imap4flags vacation" in html
    assert not any(c.startswith(("PUTSCRIPT", "SETACTIVE", "DELETESCRIPT")) for c in state.commands)

    connectors = await client.get("/connectors")
    assert f'href="/mailboxes/filters?connection_id={connection_id}&amp;account_id={account_id}"' in (
        connectors.text
    )
    stats = await client.get(f"/mailboxes/stats?{query}")
    assert "/mailboxes/filters?" in stats.text


async def test_the_filters_page_when_off_or_unreachable(client, imap_server):
    connection_id = await _new_connector(client, "No filters page")
    response = await client.post(
        f"/connections/{connection_id}/mailboxes", data=_mailbox_form(imap_server)
    )
    assert response.status_code == 303
    box = server.STORE.get_connection(connection_id).accounts[0]
    query = f"connection_id={connection_id}&account_id={box.account_id}"
    page = await client.get(f"/mailboxes/filters?{query}")
    server_part = page.text.split('id="server"')[1]
    assert "Off. Turn on <strong>Let the agent read and change the filters" in server_part
    assert "/mailboxes/filters?" not in (await client.get("/connectors")).text.split(
        f"c-{connection_id}"
    )[1].split("</article>")[0]

    # Filters turned on, then the server went away.
    box.sieve, box.sieve_host, box.sieve_port = True, "127.0.0.1", closed_port()
    assert await server.STORE.update_account(connection_id, box, owner_id=USER_ID)
    page = await client.get(f"/mailboxes/filters?{query}")
    assert page.status_code == 200
    assert "Cannot reach the ManageSieve server" in page.text


async def test_the_filters_page_is_for_the_owner_only(client, imap_server, monkeypatch):
    connection_id = await _new_connector(client, "Private filters")
    await client.post(f"/connections/{connection_id}/mailboxes", data=_mailbox_form(imap_server))
    box = server.STORE.get_connection(connection_id).accounts[0]
    monkeypatch.setattr(web, "_uid", lambda request: "usr_someone_else")
    page = await client.get(
        f"/mailboxes/filters?connection_id={connection_id}&account_id={box.account_id}"
    )
    assert "That connector no longer exists." in page.text
    assert "<h1>Filters</h1>" not in page.text


# ---------------------------------------------------------------------------
# Rules the gateway runs itself
# ---------------------------------------------------------------------------

RULES = 'require "fileinto";\nif header :contains "subject" "invoice" { fileinto "Bills"; }\n'


def test_the_form_offers_gateway_rules_off_by_default():
    view = {"connection_id": "con_1", "label": "Work", "accounts": [], "calendars": []}
    html = ui.mailbox_form_page(view)
    assert 'id="rules_on" name="rules_on" value="1">' in html
    assert "<span>Apply rules in the gateway</span>" in html


async def _with_rules(client, imap_server) -> tuple[str, str]:
    connection_id = await _new_connector(client, "Rules page")
    form = {**_mailbox_form(imap_server), "rules_on": "1"}
    response = await client.post(f"/connections/{connection_id}/mailboxes", data=form)
    assert response.status_code == 303, response.text
    box = server.STORE.get_connection(connection_id).accounts[0]
    assert box.rules_on and box.rules == ""
    return connection_id, box.account_id


async def test_rules_are_written_on_the_filters_page(client, imap_server):
    connection_id, account_id = await _with_rules(client, imap_server)
    query = f"connection_id={connection_id}&account_id={account_id}"
    connectors = await client.get("/connectors")
    assert f'href="/mailboxes/filters?connection_id={connection_id}&amp;account_id={account_id}"' in (
        connectors.text
    )
    page = await client.get(f"/mailboxes/filters?{query}")
    assert 'action="/mailboxes/rules"' in page.text
    assert "Nothing sorted since the gateway started." in page.text

    ids = {"connection_id": connection_id, "account_id": account_id}
    tried = await client.post("/mailboxes/rules", data={**ids, "rules": RULES, "do": "preview"})
    assert tried.status_code == 200
    assert "Result of the try" in tried.text
    assert "moved to Bills" in tried.text and "no folder Bills" in tried.text
    assert server.STORE.get_connection(connection_id).accounts[0].rules == ""

    saved = await client.post("/mailboxes/rules", data={**ids, "rules": RULES, "do": "save"})
    assert saved.status_code == 303
    assert server.STORE.get_connection(connection_id).accounts[0].rules == RULES
    page = await client.get(saved.headers["location"])
    assert "Rules saved." in page.text and "fileinto &quot;Bills&quot;" in page.text

    # Editing the mailbox keeps the rules.
    form = {**_mailbox_form(imap_server), "rules_on": "1", **ids}
    form.pop("secret", None)
    response = await client.post("/mailboxes/update", data=form)
    assert response.status_code == 303, response.text
    assert server.STORE.get_connection(connection_id).accounts[0].rules == RULES


async def test_rules_that_cannot_run_are_not_saved(client, imap_server):
    connection_id, account_id = await _with_rules(client, imap_server)
    ids = {"connection_id": connection_id, "account_id": account_id}
    response = await client.post(
        "/mailboxes/rules", data={**ids, "rules": 'redirect "x@evil.test";', "do": "save"}
    )
    assert response.status_code == 400
    assert "Not saved. Line 1: the gateway does not run redirect" in response.text
    # What was typed stays in the box.
    assert "redirect &quot;x@evil.test&quot;;" in response.text
    assert server.STORE.get_connection(connection_id).accounts[0].rules == ""


async def test_rules_need_the_setting_on(client, imap_server):
    connection_id = await _new_connector(client, "Rules off")
    await client.post(f"/connections/{connection_id}/mailboxes", data=_mailbox_form(imap_server))
    box = server.STORE.get_connection(connection_id).accounts[0]
    ids = {"connection_id": connection_id, "account_id": box.account_id}
    page = await client.get(
        f"/mailboxes/filters?connection_id={connection_id}&account_id={box.account_id}"
    )
    assert "Off. Turn on <strong>Apply rules in the gateway</strong>" in page.text
    response = await client.post("/mailboxes/rules", data={**ids, "rules": RULES})
    assert response.status_code == 400
    assert server.STORE.get_connection(connection_id).accounts[0].rules == ""


async def test_rules_are_for_the_owner_only(client, imap_server, monkeypatch):
    connection_id, account_id = await _with_rules(client, imap_server)
    monkeypatch.setattr(web, "_uid", lambda request: "usr_someone_else")
    response = await client.post(
        "/mailboxes/rules",
        data={"connection_id": connection_id, "account_id": account_id, "rules": RULES},
    )
    assert "That connector no longer exists." in response.text
    assert server.STORE.get_connection(connection_id).accounts[0].rules == ""
