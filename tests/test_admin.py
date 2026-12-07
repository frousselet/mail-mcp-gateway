"""The admin pages: open to the gateway's owner only, and what they show and do."""

from __future__ import annotations

import asyncio
import dataclasses
import time
from types import SimpleNamespace

import httpx
import pytest
from asgi_lifespan import LifespanManager
from conftest import FormClient
from fake_imap import Mailbox, _message

from mail_mcp import admin, server, ui, web
from mail_mcp.activity import ActivityEntry, ActivityLog
from mail_mcp.fulltext import Indexer, MailIndex
from mail_mcp.store import ConnectionStore, MailboxRegistry

REAL_UID = web._uid  # captured at import, before a fixture stands in for it


@pytest.fixture
async def gateway(store_path, tmp_path, monkeypatch):
    """A gateway of its own: two users, the first one owning it."""
    store = ConnectionStore(store_path)
    owner = await store.create_user("owner@example.test")
    bob = await store.create_user("bob@example.test")
    await store.add_credential(owner, "cred-owner", "pk", 0)
    await store.add_credential(bob, "cred-bob", "pk", 0)
    index = MailIndex(None, [b"k" * 32])

    def accounts():
        return [a for c in store.list_connections() for a in c.accounts]

    monkeypatch.setattr(server, "STORE", store)
    monkeypatch.setattr(server, "REGISTRY", MailboxRegistry(store))
    monkeypatch.setattr(server, "ACTIVITY", ActivityLog(str(tmp_path / "log.jsonl"), 1000))
    monkeypatch.setattr(server, "INDEX", index)
    monkeypatch.setattr(server, "INDEXER", Indexer(index, accounts, interval=3600))
    monkeypatch.setattr(web, "COUNTER", admin.MailCounter())
    signed_in = {"uid": owner}
    monkeypatch.setattr(web, "_uid", lambda request: signed_in["uid"])
    return SimpleNamespace(store=store, owner=owner, bob=bob, signed_in=signed_in)


@pytest.fixture
async def client(gateway):
    async with LifespanManager(web.build_app()) as manager, FormClient(
        transport=httpx.ASGITransport(app=manager.app),
        base_url="https://gateway.test",
        follow_redirects=False,
    ) as http:
        yield http


async def _mailbox(store, owner, account, *, index=False, label="Claude"):
    connection = await store.create_connection(owner_id=owner, label=label)
    box = dataclasses.replace(account, account_id="", index=index)
    await store.add_account(connection.connection_id, box)
    return connection.connection_id, box.account_id


# --- who may see it -----------------------------------------------------------


async def test_the_owner_sees_every_user(client, gateway):
    page = await client.get("/admin")
    assert page.status_code == 200
    assert "<h1>Administration</h1>" in page.text
    assert "owner@example.test" in page.text and "bob@example.test" in page.text
    assert f'href="/admin/users/{gateway.bob}"' in page.text
    assert 'href="/admin" aria-current="page">Admin</a>' in page.text
    assert "Sign-up" in page.text and "Closed" in page.text


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/admin"),
        ("GET", "/admin/counts"),
        ("POST", "/admin/count"),
        ("POST", "/admin/index/round"),
        ("GET", "/admin/users/{owner}"),
        ("GET", "/admin/users/{owner}/signout"),
        ("POST", "/admin/users/{owner}/signout"),
        ("GET", "/admin/users/{owner}/delete"),
        ("POST", "/admin/users/{owner}/delete"),
    ],
)
async def test_other_users_get_not_found(client, gateway, method, path):
    gateway.signed_in["uid"] = gateway.bob
    url = path.format(owner=gateway.owner)
    if method == "GET":
        response = await client.get(url)
    else:
        response = await client.post(url, data={"confirm": "yes"})
    assert response.status_code == 404
    assert gateway.store.get_user(gateway.owner) is not None
    assert gateway.store.get_user(gateway.owner).get("session_epoch", 0) == 0


async def test_signed_out_visitors_are_sent_to_sign_in(client, gateway):
    gateway.signed_in["uid"] = None
    response = await client.get("/admin")
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


async def test_only_the_owner_gets_the_admin_link(gateway):
    for uid, expected in ((gateway.owner, True), (gateway.bob, False)):
        ui.IS_ADMIN.set(not expected)
        request = SimpleNamespace(session={"uid": uid, "epoch": 0})
        # The real check, not the stand-in the client fixture installs.
        assert REAL_UID(request) == uid
        assert ui.IS_ADMIN.get() is expected
        html = ui.page("<h1>x</h1>", title="x", email="someone@example.test")
        assert ('href="/admin"' in html) is expected


async def test_the_owner_is_the_first_account_created(store_path):
    store = ConnectionStore(store_path)
    assert store.owner_id() is None
    first = await store.create_user("first@example.test")
    await store.create_user("second@example.test")
    assert store.owner_id() == first
    assert ConnectionStore(store_path).owner_id() == first
    assert [u["email"] for u in store.list_users()] == [
        "first@example.test", "second@example.test"
    ]


# --- message counts -----------------------------------------------------------


async def test_messages_are_counted_on_the_server(client, gateway, account, imap_server):
    await _mailbox(gateway.store, gateway.bob, account)
    # Gmail-style virtual folders repeat mail held elsewhere: not counted twice.
    for name, flags in (("All Mail", "\\HasNoChildren \\All"), ("Starred", "\\Flagged")):
        folder = Mailbox(name, flags)
        folder.add(_message(9, "Copy", "a@example.test", "b@example.test",
                            "Mon, 21 Sep 2026 09:15:00 +0000", "copy"))
        imap_server.state.folders[name] = folder
    imap_server.state.folders["Sent"].add(
        _message(7, "Sent one", "ada@example.test", "bob@example.test",
                 "Mon, 21 Sep 2026 10:00:00 +0000", "hello")
    )

    first = await client.get("/admin")
    assert "Counting" in first.text
    assert 'data-poll="/admin/counts"' in first.text
    await web.COUNTER.wait()
    assert (await client.get("/admin/counts")).json() == {"pending": 0}

    page = await client.get(f"/admin/users/{gateway.bob}")
    # INBOX 3 + Sent 1; All Mail and Starred left out.
    assert '<dt>Messages</dt><dd class="figure-value">4</dd>' in page.text
    assert "2 unread" in page.text
    assert "5 folders" in page.text
    overview = await client.get("/admin")
    assert "Counting" not in overview.text
    assert "in 1 of 1 mailbox" in overview.text


async def test_a_mailbox_that_cannot_be_reached_says_why(client, gateway, account):
    broken = dataclasses.replace(account, secret="wrong")
    await _mailbox(gateway.store, gateway.bob, broken)
    await client.get("/admin")
    await web.COUNTER.wait()
    page = await client.get(f"/admin/users/{gateway.bob}")
    assert page.status_code == 200
    assert "Failed" in page.text


async def test_counting_again_is_forced(client, gateway, account, imap_server):
    await _mailbox(gateway.store, gateway.owner, account)
    await client.get("/admin")
    await web.COUNTER.wait()
    before = await client.get(f"/admin/users/{gateway.owner}")
    assert '<dt>Messages</dt><dd class="figure-value">3</dd>' in before.text
    imap_server.state.folders["INBOX"].add(
        _message(4, "New", "a@example.test", "ada@example.test",
                 "Mon, 21 Sep 2026 12:00:00 +0000", "new")
    )
    # Within the hour the kept count is shown: no new request to the server.
    await client.get("/admin")
    assert web.COUNTER.pending_count() == 0
    response = await client.post("/admin/count", data={})
    assert response.headers["location"] == "/admin?notice=counting"
    await web.COUNTER.wait()
    page = await client.get(f"/admin/users/{gateway.owner}")
    assert '<dt>Messages</dt><dd class="figure-value">4</dd>' in page.text


async def test_the_counter_keeps_a_count_for_an_hour_and_drops_it_when_the_server_changes(
    account,
):
    counter = admin.MailCounter()
    assert counter.refresh([account]) == 1
    await counter.wait()
    count = counter.result(account)
    assert count is not None and count.total == 3 and not count.error
    assert counter.refresh([account]) == 0  # still fresh
    assert counter.refresh([account], now=time.time() + 3601) == 1
    await counter.wait()
    moved = dataclasses.replace(account, imap_host="imap.elsewhere.test")
    assert counter.result(moved) is None


# --- the index ----------------------------------------------------------------


async def test_the_index_section_shows_each_indexed_mailbox(client, gateway, account):
    _, account_id = await _mailbox(gateway.store, gateway.owner, account, index=True)
    server.INDEXER.wake()
    for _ in range(100):
        status = server.INDEX.status(account_id)
        if status and status["messages"] == 3:
            break
        await asyncio.sleep(0.05)
    page = await client.get("/admin")
    assert "Full-text index" in page.text
    assert "Up to date" in page.text
    assert account.address in page.text
    assert "Messages indexed" in page.text
    assert "Not written yet" in page.text  # no file for an in-memory index

    response = await client.post("/admin/index/round", data={})
    assert response.headers["location"] == "/admin?notice=index_round"


# --- managing users -----------------------------------------------------------


async def test_sign_out_everywhere(client, gateway):
    confirm = await client.get(f"/admin/users/{gateway.bob}/signout")
    assert "Close every session of bob@example.test?" in confirm.text

    response = await client.post(f"/admin/users/{gateway.bob}/signout", data={"confirm": "yes"})
    assert response.status_code == 303
    assert response.headers["location"] == f"/admin/users/{gateway.bob}?notice=signed_out"
    assert gateway.store.get_user(gateway.bob)["session_epoch"] == 1
    assert gateway.store.get_user(gateway.owner).get("session_epoch", 0) == 0


async def test_delete_a_user_and_everything_they_set_up(client, gateway, account):
    connection_id, _ = await _mailbox(gateway.store, gateway.bob, account)
    client_id = gateway.store.get_connection(connection_id).client_id
    log = server.ACTIVITY
    log.append(ActivityEntry(ts=time.time(), tool="search", owner_id=gateway.bob))
    log.append(ActivityEntry(ts=time.time(), tool="search", owner_id=gateway.owner))

    confirm = await client.get(f"/admin/users/{gateway.bob}/delete")
    assert "Delete bob@example.test and everything they set up here?" in confirm.text
    assert "1 connector(s) with 1 mailbox(es)" in confirm.text

    # Not confirmed: nothing happens.
    await client.post(f"/admin/users/{gateway.bob}/delete", data={})
    assert gateway.store.get_user(gateway.bob) is not None

    response = await client.post(f"/admin/users/{gateway.bob}/delete", data={"confirm": "yes"})
    assert response.headers["location"] == "/admin?notice=user_deleted"
    store = gateway.store
    assert store.get_user(gateway.bob) is None
    assert store.list_credentials(gateway.bob) == []
    assert store.get_connection(connection_id) is None
    assert store.get_connection_by_client_id(client_id) is None
    assert [e.owner_id for e in log.read(limit=10)] == [gateway.owner]
    page = await client.get("/admin")
    assert "bob@example.test" not in page.text


async def test_the_owner_cannot_be_deleted(client, gateway):
    page = await client.get(f"/admin/users/{gateway.owner}")
    assert "cannot be deleted" in page.text
    assert f"/admin/users/{gateway.owner}/delete" not in page.text
    response = await client.post(
        f"/admin/users/{gateway.owner}/delete", data={"confirm": "yes"}
    )
    assert response.status_code == 303
    assert gateway.store.get_user(gateway.owner) is not None


async def test_actions_need_the_form_token(client, gateway):
    response = await client.post(
        f"/admin/users/{gateway.bob}/delete", data={"confirm": "yes", "csrf": "forged"}
    )
    assert response.status_code == 403
    assert gateway.store.get_user(gateway.bob) is not None


async def test_an_unknown_user_leads_back_to_the_list(client):
    response = await client.get("/admin/users/usr_nobody")
    assert response.status_code == 303
    assert response.headers["location"] == "/admin"


async def test_names_are_escaped(client, gateway):
    await gateway.store.create_user('<img src=x onerror=alert(1)>@example.test')
    page = await client.get("/admin")
    assert "<img src=x" not in page.text
    assert "&lt;img src=x" in page.text


def test_signup_state():
    assert admin.signup_state(False, False, True) == "closed"
    assert admin.signup_state(True, True, True) == "invite"
    assert admin.signup_state(True, False, True) == "open"
