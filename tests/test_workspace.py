"""The Connectors section: the tree of the connectors beside what is open,
the tabs of a mailbox, a calendar or an address book, and their calls."""

from __future__ import annotations

import time

import httpx
import pytest
from asgi_lifespan import LifespanManager
from conftest import FormClient

from mail_mcp import server, web
from mail_mcp.accounts import MailAccount
from mail_mcp.activity import ActivityEntry, ActivityLog

USER = "usr_workspace"


@pytest.fixture
def activity_log(tmp_path, monkeypatch) -> ActivityLog:
    log = ActivityLog(str(tmp_path / "activity.jsonl"), retention="1y")
    monkeypatch.setattr(server, "ACTIVITY", log)
    return log


@pytest.fixture
async def client(monkeypatch):
    monkeypatch.setattr(web, "_uid", lambda request: USER)
    async with LifespanManager(web.build_app()) as manager:
        transport = httpx.ASGITransport(app=manager.app)
        async with FormClient(
            transport=transport, base_url="https://gateway.test", follow_redirects=False
        ) as http:
            yield http


def _box(address: str) -> MailAccount:
    return MailAccount(
        address=address, imap_host="imap.example.test", imap_port=993, imap_security="ssl",
        smtp_host="smtp.example.test", smtp_port=465, smtp_security="ssl", secret="x",
    )


@pytest.fixture
async def connectors():
    """Two connectors of this user, one with two mailboxes, and one of someone else."""
    store = server.STORE
    work = await store.create_connection(owner_id=USER, label="Work")
    first = (await store.add_account(work.connection_id, _box("ada@work.test"),
                                     owner_id=USER)).account_id
    second = (await store.add_account(work.connection_id, _box("bob@work.test"),
                                      owner_id=USER)).account_id
    home = await store.create_connection(owner_id=USER, label="Home <b>")
    other = await store.create_connection(owner_id="usr_someone_else", label="Not yours")
    yield work.connection_id, first, second, home.connection_id, other.connection_id
    for connection_id in (work.connection_id, home.connection_id, other.connection_id):
        await store.delete_connection(connection_id)


async def test_the_tree_lists_the_connectors_and_what_they_hold(client, connectors):
    work, first, second, home, _other = connectors
    page = await client.get(f"/connectors/{work}")
    assert page.status_code == 200
    tree = page.text.split('<nav class="tree"', 1)[1]
    assert f'<a class="tree-node" href="/connectors/{work}" aria-current="page">' in tree
    assert f'<a class="tree-node" href="/connectors/{home}">' in tree
    assert "Home &lt;b&gt;" in tree and "Home <b>" not in page.text
    assert "Not yours" not in page.text
    for box in (first, second):
        assert f"/mailboxes/stats?connection_id={work}&amp;account_id={box}" in tree
    # The connector open: its name, what it holds, its menu.
    main = page.text.split('<div class="ws-main">', 1)[1].split('<nav class="tree"', 1)[0]
    assert "<h1>" in main and ">Work</h1>" in main
    assert main.count('<a class="row-title"') == 2
    assert f'href="/connections/{work}/credentials"' in main
    # The first connector of the list is open on the page of the connectors.
    index = await client.get("/connectors")
    assert '<div class="ws ws-index">' in index.text
    first_listed = server.STORE.list_connections(owner_id=USER)[0].connection_id
    assert (f'<a class="tree-node" href="/connectors/{first_listed}" aria-current="page">'
            in index.text)


async def test_a_connector_of_someone_else_does_not_open(client, connectors):
    *_, other = connectors
    page = await client.get(f"/connectors/{other}")
    assert "That connector no longer exists." in page.text
    assert "Not yours" not in page.text


async def test_a_mailbox_has_its_tabs_and_its_menu(client, connectors):
    work, first, second, *_ = connectors
    store = server.STORE
    assert store.get_connection(work).default_account_id == first
    query = f"connection_id={work}&amp;account_id={second}"
    page = await client.get("/mailboxes/edit", params={"connection_id": work, "account_id": second})
    assert page.status_code == 200
    assert f'<a href="/mailboxes/stats?{query}">Summary</a>' in page.text
    assert f'<a href="/mailboxes/edit?{query}" aria-current="page">Setup</a>' in page.text
    assert f'<a class="ws-up" href="/connectors/{work}">' in page.text
    # Not the default of its connector: it can become it; it can be removed.
    assert 'action="/mailboxes/default"' in page.text
    assert 'action="/mailboxes/remove"' in page.text
    assert (f'<a class="tree-node child" href="/mailboxes/stats?{query}" aria-current="page">'
            in page.text)
    default = await client.get(
        "/mailboxes/edit", params={"connection_id": work, "account_id": first}
    )
    assert 'action="/mailboxes/default"' not in default.text
    # Taken off the connector, the action lands back on the connector.
    response = await client.post(
        "/mailboxes/default", data={"connection_id": work, "account_id": second}
    )
    assert response.headers["location"] == f"/connectors/{work}?notice=default_changed"


async def test_the_calls_tab_lists_the_calls_on_that_mailbox_only(
    client, connectors, activity_log
):
    work, first, _second, home, _other = connectors
    now = time.time()
    for index, (address, connection_id) in enumerate(
        [("ada@work.test", work), ("bob@work.test", work), ("ada@work.test", home)]
    ):
        activity_log.append(ActivityEntry(
            ts=now - index, tool=f"tool_{index}", connection_id=connection_id,
            connection_label="Work", owner_id=USER, account=address, status="ok",
        ))
    page = await client.get("/mailboxes/calls", params={"connection_id": work, "account_id": first})
    assert page.status_code == 200
    assert "<code>tool_0</code>" in page.text
    assert "<code>tool_1</code>" not in page.text and "<code>tool_2</code>" not in page.text
    assert 'aria-current="page">Calls</a>' in page.text
    assert '<dialog id="call-panel"' in page.text
    empty = await client.get(
        "/mailboxes/calls", params={"connection_id": work, "account_id": "box_gone"}
    )
    assert "That mailbox is no longer there." in empty.text


async def test_the_setup_tab_lists_its_sections(client, connectors):
    work, first, *_ = connectors
    page = await client.get("/mailboxes/edit", params={"connection_id": work, "account_id": first})
    assert 'class="tiles-form section-form" data-sections>' in page.text
    nav = page.text.split('<nav class="section-nav"', 1)[1].split("</nav>", 1)[0]
    targets = [part.split('"', 1)[0] for part in nav.split('href="#')[1:]]
    assert targets[:2] == ["f-account", "f-servers"] and "advanced" in targets
    # Each section names a heading or a fold of the form, once.
    form = page.text.split('<div class="section-body">', 1)[1]
    for target in targets:
        assert form.count(f'id="{target}"') == 1
    # Adding a mailbox keeps the whole form on one page.
    adding = await client.get(f"/connections/{work}")
    assert 'class="tiles-form side-form">' in adding.text and "data-sections" not in adding.text
