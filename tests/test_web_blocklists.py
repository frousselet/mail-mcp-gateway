"""Choosing the blocklists of a mailbox on its Filters page."""

from __future__ import annotations

import httpx
import pytest
from asgi_lifespan import LifespanManager
from conftest import FormClient
from test_web_onboarding import _mailbox_form, _new_connector

from mail_mcp import blocklists, i18n, server, smtp_client, ui, web

USER_ID = "usr_blocklists_form"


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
def keeper(monkeypatch, tmp_path):
    """Lists of their own for each test, none downloaded yet."""
    fresh = blocklists.Blocklists(tmp_path / "lists")
    monkeypatch.setattr(server, "BLOCKLISTS", fresh)
    return fresh


@pytest.fixture(autouse=True)
def smtp_ok(monkeypatch):
    async def fake_check(account):
        return {"ok": True, "host": f"{account.smtp_host}:{account.smtp_port}"}

    monkeypatch.setattr(smtp_client, "check", fake_check)


async def _mailbox(client, imap_server, **extra) -> dict[str, str]:
    connection_id = await _new_connector(client, "Lists")
    form = {**_mailbox_form(imap_server), **extra}
    response = await client.post(f"/connections/{connection_id}/mailboxes", data=form)
    assert response.status_code == 303, response.text
    box = server.STORE.get_connection(connection_id).accounts[0]
    return {"connection_id": connection_id, "account_id": box.account_id}


def _box(ids):
    return server.STORE.get_connection(ids["connection_id"]).accounts[0]


async def test_the_filters_page_offers_the_lists_off(client, imap_server):
    ids = await _mailbox(client, imap_server)
    # Reached from the connector and from the mailbox, with no rules nor Sieve on.
    link = (f'href="/mailboxes/filters?connection_id={ids["connection_id"]}'
            f'&amp;account_id={ids["account_id"]}"')
    assert link in (await client.get("/connectors")).text
    stats = await client.get(
        f"/mailboxes/stats?connection_id={ids['connection_id']}&account_id={ids['account_id']}"
    )
    assert link in stats.text
    page = await client.get(
        f"/mailboxes/filters?connection_id={ids['connection_id']}&account_id={ids['account_id']}"
    )
    assert page.status_code == 200
    assert 'action="/mailboxes/blocklists"' in page.text
    for key in ("phishing-army", "hagezi-tif", "phishing-database", "openphish", "hagezi-fake",
                "hagezi-gambling", "disposable"):
        assert f'name="list" value="{key}">' in page.text  # none checked
    assert "Licence: MIT" in page.text and "Licence: CC0" in page.text
    assert "Free for non-commercial use" in page.text
    assert "Licence: GPL-3.0" in page.text and "Free, under the terms of its sources" in page.text
    assert "Nothing caught since the gateway started." in page.text
    # One grid of cards, in category order, each card naming what its list catches.
    text = page.text
    assert text.count('<div class="list-cards">') == 1
    assert text.count('<div class="list-card">') == 7
    phishing = text.index('<p class="facts-title">Phishing</p>')
    scams = text.index('<p class="facts-title">Scams</p>')
    gambling = text.index('<p class="facts-title">Gambling</p>')
    throwaway = text.index('<p class="facts-title">Throwaway addresses</p>')
    assert phishing < text.index('value="phishing-army"') < text.index('value="openphish"') \
        < scams < text.index('value="hagezi-fake"') < gambling \
        < text.index('value="hagezi-gambling"') < throwaway < text.index('value="disposable"')
    # Never downloaded yet: no size and no age to show.
    cards = text.split('class="list-cards"', 1)[1].split("</fieldset>", 1)[0]
    assert 'class="mini" title="' not in cards
    # The lists come first on the page.
    assert page.text.index('id="blocklists"') < page.text.index('id="gateway"')


async def test_lists_are_saved_with_their_action_and_exemptions(client, imap_server, keeper):
    ids = await _mailbox(client, imap_server)
    form = {
        **ids,
        "list": ["phishing-database", "disposable", "not-a-list"],
        "action": "rules",
        "allow": "@Example.com\n*.partner.example, https://docs.example.org/x\n\nexample.com",
    }
    saved = await client.post("/mailboxes/blocklists", data=form)
    assert saved.status_code == 303, saved.text
    box = _box(ids)
    assert box.blocklists == ["phishing-database", "disposable"]
    assert box.blocklist_action == "rules"
    assert box.blocklist_allow == ["example.com", "partner.example", "docs.example.org"]

    assert keeper._task is not None  # the download starts at once
    await keeper._task
    page = await client.get(saved.headers["location"])
    assert "Blocklists saved." in page.text
    assert 'name="list" value="phishing-database" checked>' in page.text
    assert 'name="list" value="openphish">' in page.text
    assert 'name="action" value="rules" checked>' in page.text
    # The rules are off: the page says how to let them see the list.
    assert "Turn on <strong>Apply rules in the gateway</strong>" in page.text
    # No download in the tests: the failure shows, and the page still works.
    assert "Download failed: no downloads in the tests." in page.text

    # Editing the mailbox keeps the lists.
    response = await client.post(
        "/mailboxes/update", data={**{k: v for k, v in _mailbox_form(imap_server).items()
                                      if k != "secret"}, **ids}
    )
    assert response.status_code == 303, response.text
    assert _box(ids).blocklists == ["phishing-database", "disposable"]
    assert _box(ids).blocklist_allow == ["example.com", "partner.example", "docs.example.org"]

    # Turning them all off.
    off = await client.post("/mailboxes/blocklists", data={**ids, "action": "junk"})
    assert off.status_code == 303
    assert _box(ids).blocklists == []


async def test_a_wrong_exemption_is_not_saved(client, imap_server):
    ids = await _mailbox(client, imap_server)
    response = await client.post(
        "/mailboxes/blocklists",
        data={**ids, "list": "openphish", "action": "junk", "allow": "not a domain"},
    )
    assert response.status_code == 400
    assert "Not a domain: not a domain." in response.text
    # What was chosen stays on the page.
    assert 'name="list" value="openphish" checked>' in response.text
    assert _box(ids).blocklists == []


async def test_a_read_only_mailbox_cannot_use_the_lists(client, imap_server):
    ids = await _mailbox(client, imap_server, access="read")
    assert _box(ids).read_only
    page = await client.get(
        f"/mailboxes/filters?connection_id={ids['connection_id']}&account_id={ids['account_id']}"
    )
    assert "Read only: the lists cannot move or mark the mail of this mailbox." in page.text
    assert 'action="/mailboxes/blocklists"' not in page.text
    response = await client.post(
        "/mailboxes/blocklists", data={**ids, "list": "openphish", "action": "junk"}
    )
    assert response.status_code == 400
    assert "The lists cannot act on a read-only mailbox" in response.text
    assert _box(ids).blocklists == []


async def test_the_lists_are_for_the_owner_only(client, imap_server, monkeypatch):
    ids = await _mailbox(client, imap_server)
    monkeypatch.setattr(web, "_uid", lambda request: "usr_someone_else")
    response = await client.post(
        "/mailboxes/blocklists", data={**ids, "list": "openphish", "action": "junk"}
    )
    assert "That connector no longer exists." in response.text
    assert _box(ids).blocklists == []


def test_what_a_list_did_reads_in_the_language_of_the_page():
    token = i18n.LANGUAGE.set("fr")
    try:
        said = ui._rule_result(
            "on Phishing.Database (evil.example); moved to Junk (tagged $Junk, tagged $Phishing)"
        )
    finally:
        i18n.LANGUAGE.reset(token)
    assert said == (
        "présent sur Phishing.Database (evil.example)\u202f; "
        "déplacé dans Junk (étiqueté $Junk, étiqueté $Phishing)"
    )


EVIL = (
    b"From: Bank <alerts@evil.example>\r\nTo: ada@example.test\r\nSubject: Verify now\r\n"
    b"Date: Tue, 08 Dec 2026 10:00:00 +0000\r\n\r\nClick https://login-bank.example/x\r\n"
)


async def test_the_inbox_is_scanned_then_the_ticked_mail_moved(client, imap_server, keeper,
                                                                monkeypatch):
    async def fetch(url, etag):
        return b"evil.example\n", "v1"

    monkeypatch.setattr(keeper, "_fetch", fetch)
    ids = await _mailbox(client, imap_server)
    await client.post("/mailboxes/blocklists",
                      data={**ids, "list": "phishing-database", "action": "junk"})
    monkeypatch.setattr(server.WATCHER, "blocklists", keeper)
    inbox = imap_server.state.folders["INBOX"]
    evil = inbox.add(EVIL)
    query = f"connection_id={ids['connection_id']}&account_id={ids['account_id']}"

    page = await client.get(f"/mailboxes/filters?{query}")
    assert "Mail already in the inbox" in page.text and "Scan the inbox</button>" in page.text
    started = await client.post("/mailboxes/blocklists/scan", data={**ids, "do": "scan"})
    assert started.status_code == 303 and started.headers["location"].endswith("#scan")
    await server.WATCHER._scan_tasks[ids["account_id"]]

    part = await client.get(f"/mailboxes/blocklists/scan?{query}")
    assert part.status_code == 200 and "data-refresh" not in part.text  # done
    assert f'name="uid" value="{evil}" checked' in part.text
    assert "Verify now" in part.text and "on Phishing.Database (evil.example)" in part.text
    assert "1 message caught." in part.text
    assert evil in inbox.messages  # nothing moves before the person chooses

    moved = await client.post("/mailboxes/blocklists/scan",
                              data={**ids, "do": "move", "uid": [str(evil)]})
    assert moved.status_code == 303
    assert evil not in inbox.messages
    assert len(imap_server.state.folders["Junk"].messages) == 1
    page = await client.get(moved.headers["location"])
    assert page.text.count("1 message moved to Junk.") == 2  # the notice, and the scan's part
    assert "Nothing caught." not in page.text


async def test_a_running_scan_refreshes_its_part_of_the_page():
    view = {"connection_id": "con_1", "account_id": "box_1", "now": 100.0,
            "blocklists": ["openphish"],
            "scan": {"running": True, "started_at": 90.0, "finished_at": 0.0, "total": 400,
                     "done": 150, "error": "", "problem": "", "moved": 0,
                     "found": []}}
    html = ui.scan_panel(view)
    assert 'data-refresh="/mailboxes/blocklists/scan?connection_id=con_1&amp;account_id=box_1"' in html
    assert "Scanning the inbox: 150 of 400 messages read." in html
    assert '<progress max="400" value="150">' in html
    view["blocklists"] = []
    view["scan"] = None
    assert "Turn a list on and save to scan the inbox." in ui.scan_panel(view)
