"""The admin pages: open to the gateway's owner only, and what they show and do."""

from __future__ import annotations

import asyncio
import dataclasses
import re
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
    monkeypatch.setattr(server, "ACTIVITY", ActivityLog(str(tmp_path / "log.jsonl"), "1y"))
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
    assert 'href="/admin" aria-current="page">' in page.text
    # One section at a time: the users first, the others in the menu beside.
    assert '<a href="/admin" aria-current="page">Users</a>' in page.text
    assert '<a href="/admin?section=signup">Sign-up</a>' in page.text and "Closed" not in page.text
    signup = await client.get("/admin", params={"section": "signup"})
    assert '<a href="/admin?section=signup" aria-current="page">Sign-up</a>' in signup.text
    assert "Closed" in signup.text and "bob@example.test" not in signup.text
    unknown = await client.get("/admin", params={"section": "nothing"})
    assert '<a href="/admin" aria-current="page">Users</a>' in unknown.text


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
        ("POST", "/admin/users/new"),
        ("GET", "/admin/users/{owner}/edit"),
        ("POST", "/admin/users/{owner}/edit"),
        ("POST", "/admin/users/{owner}/invite"),
        ("POST", "/admin/activity"),
        ("GET", "/admin/mailboxes/box_anything"),
        ("GET", "/admin/indexes"),
    ],
)
async def test_other_users_get_not_found(client, gateway, method, path):
    gateway.signed_in["uid"] = gateway.bob
    url = path.format(owner=gateway.owner)
    if method == "GET":
        response = await client.get(url)
    else:
        response = await client.post(
            url,
            data={"confirm": "1", "email": "mallory@example.test", "admin": "1",
                  "retention": "off"},
        )
    assert response.status_code == 404
    assert server.ACTIVITY.retention == "1y"
    owner = gateway.store.get_user(gateway.owner)
    assert owner is not None and owner["email"] == "owner@example.test"
    assert owner.get("session_epoch", 0) == 0
    assert gateway.store.find_user_by_email("mallory@example.test") is None
    assert not gateway.store.is_admin(gateway.bob)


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
    assert 'Messages</div><div class="stat-value">4</div>' in page.text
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
    assert "Not read" in page.text  # the reason is in its tooltip


async def test_counting_again_is_forced(client, gateway, account, imap_server):
    await _mailbox(gateway.store, gateway.owner, account)
    await client.get("/admin")
    await web.COUNTER.wait()
    before = await client.get(f"/admin/users/{gateway.owner}")
    assert 'Messages</div><div class="stat-value">3</div>' in before.text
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
    assert 'Messages</div><div class="stat-value">4</div>' in page.text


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
    page = await client.get("/admin", params={"section": "index"})
    assert "Mail indexing" in page.text
    assert '<strong>3 / 3</strong><span>Text</span>' in page.text
    table = page.text.split('class="index-table')[1].split("</table>")[0]
    assert "badge" not in table  # up to date: the normal state needs no badge
    assert account.address in page.text
    assert "Text: all 3" in page.text  # the text read in full
    assert "Not written yet" in page.text  # no file for an in-memory index
    assert "data-refresh" not in page.text  # nothing left to read: no updates

    # The sections alone, as the page fetches them while reading, with the
    # form token in their form.
    part = await client.get("/admin/indexes")
    assert part.status_code == 200
    assert part.text.startswith('<div id="indexes" class="bento">')
    assert '<strong>3 / 3</strong><span>Text</span>' in part.text
    assert re.search(r'action="/admin/index/round"><input type="hidden" name="csrf"', part.text)

    response = await client.post("/admin/index/round", data={})
    assert response.headers["location"] == "/admin?section=index&notice=index_round"
    # Asked for one of the two index sections, the fragment holds that one alone.
    only = await client.get("/admin/indexes", params={"only": "calendars"})
    assert '<span>Text</span>' not in only.text


def _heading(html: str, tag: str, text: str, *, ident: str = "") -> bool:
    """A heading that reads ``text``, whatever icon or avatar comes before it."""
    opening = f'<{tag} id="{ident}">' if ident else f"<{tag}>"
    pattern = re.escape(opening) + r"(?:(?!</" + tag + r">).)*?" + re.escape(text) + f"</{tag}>"
    return re.search(pattern, html, re.S) is not None


def _bare(html: str) -> str:
    """The page without its icons."""
    html = re.sub(r'<span class="ico[^"]*">\s*<svg.*?</svg>\s*</span>', "", html, flags=re.S)
    return re.sub(r"<svg.*?</svg>", "", html, flags=re.S)


def _box(**changes):
    box = {
        "account_id": "box_1", "address": "me@example.test", "owner": "owner@example.test",
        "attachments": True, "ocr": True, "semantic": True, "vectors": (900, 3000),
        "status": {"messages": 1200, "backlog": 2800, "synced_at": 0, "error": ""},
        "detail": {"folders": 7, "messages": 1200, "bytes": 0, "oldest": None, "newest": None},
    }
    return {**box, **changes}


def _view(boxes, calendars=None, **changes):
    statuses = [box["status"] for box in boxes if box["status"]]
    view = {
        "enabled": True, "available": True, "problem": "", "memory_bytes": 0,
        "snapshot_bytes": None, "saved_at": 0, "interval": 900, "running": False,
        "round_finished_at": 0, "round_seconds": 0, "mailboxes": boxes,
        "messages": sum(status["messages"] for status in statuses),
        "backlog": sum(status["backlog"] for status in statuses),
        "failing": sum(1 for status in statuses if status["error"]),
        "waiting": sum(1 for box in boxes if box["status"] is None),
        "meaning": {"enabled": True, "available": True, "problem": "", "mailboxes": 1,
                    "done": 900, "total": 3000, "model": "e5-small", "threads": 2},
        "meaning_left": sum(t - d for box in boxes if box["vectors"] for d, t in [box["vectors"]]),
        "calendars": calendars or {"enabled": False},
    }
    return {**view, **changes}


def test_the_index_section_shows_how_far_each_step_has_read():
    view = _view([
        _box(),
        _box(account_id="box_2", address="old@example.test", ocr=False, semantic=False,
             vectors=None, status={"messages": 500, "backlog": 0, "synced_at": 0, "error": ""}),
        _box(account_id="box_3", address="new@example.test", status=None, detail=None,
             vectors=None),
    ])
    assert admin.index_busy(view)
    html = ui.index_sections(view, time.time(), busy=True)
    # How far each mailbox has read, and the one not started yet.
    # Read out of the whole, beside the share.
    assert '<strong>1,700 / ' in html and '</strong><span>Text</span>' in html
    assert "Waiting for its first round." in html
    assert ui._badge("Reading", "attn") in html
    # Each mailbox, each step: the text, then the meaning.
    assert 'title="Text: 1,200 of 4,000, 30%"' in html and 'aria-label="Text: 30%"' in html
    assert 'title="Natural language: 900 of 3,000, 30%"' in html
    assert 'title="Text: all 500"' in html
    assert "Attachments and OCR, 7 folders" in html
    # The dates of the oldest and newest messages, whole, not their years.
    dated = _view([_box(detail={"folders": 7, "messages": 1200, "bytes": 0,
                                "oldest": 1583020800.0, "newest": 1765411200.0})])
    assert "1 Mar 2020 to 11 Dec 2025" in ui.index_sections(dated, time.time(), busy=False)
    assert "Attachments, 7 folders" in html
    assert 'aria-label="Natural language: Off"' in html
    assert "Waiting for its first round." in html
    # While reading, the sections come again every 10 seconds.
    assert '<div id="indexes" class="bento" data-refresh="/admin/indexes">' in html
    assert "Updates by itself every 10 seconds while reading." in html

    done = _view([_box(vectors=(3000, 3000),
                       status={"messages": 4000, "backlog": 0, "synced_at": 0, "error": ""})])
    assert not admin.index_busy(done)
    html = ui.index_sections(done, time.time(), busy=False)
    assert '<strong>4,000 / 4,000</strong><span>Text</span>' in html
    assert ui._badge("Up to date", "good") in html
    assert "Text: all 4,000" in html and "Natural language: all 3,000" in html
    assert "data-refresh" not in html and "Updates by itself" not in html

    stopped = _view([_box()], meaning={"enabled": True, "available": False, "problem": "x"})
    html = ui.index_sections(stopped, time.time(), busy=True)
    assert '<div class="fact" title="x">' in html  # why, on hover
    assert "<strong>Stopped</strong><span>Natural language</span>" in html
    # Never 100% before the end.
    assert "Text: 9,999 of 10,000, 99%" in ui._reading_gauge("Text", (9999, 10000))


def test_the_calendar_index_has_its_own_section():
    calendars = {
        "enabled": True, "available": True, "problem": "", "entries": 15, "waiting": 1,
        "failing": 0, "meaning_left": 5,
        "calendars": [
            {"account_id": "cal_1", "address": "me@icloud.test", "owner": "owner@example.test",
             "semantic": True, "vectors": (10, 15),
             "status": {"events": 12, "tasks": 3, "synced_at": 0, "error": ""}},
            {"account_id": "cal_2", "address": "work@caldav.test", "owner": "bob@example.test",
             "semantic": False, "vectors": None, "status": None},
        ],
    }
    view = _view([], calendars=calendars)
    assert admin.index_busy(view)  # a calendar still reading
    html = ui.index_sections(view, time.time(), busy=True)
    assert '<h2 id="calendar-index">Calendar indexing</h2>' in html
    assert "12 events" in html and "3 tasks" in html and "66%" in html
    assert "work@caldav.test" in html and "Waiting for its first round." in html
    assert ui.index_sections(_view([]), time.time(), busy=False).count("<section") == 1


def test_the_index_view_reads_each_step_and_each_calendar():
    from mail_mcp.calendars import CalendarAccount

    class Index:
        available, problem, path, dirty = True, "", None, False

        def status(self, account_id):
            return {"messages": 10, "backlog": 5, "synced_at": 1.0, "error": ""}

        def detail(self, account_id):
            return {"folders": 2, "messages": 10, "bytes": 0, "oldest": None, "newest": None}

        def vector_status(self, account_id):
            return (4, 10)

        def file_figures(self, account_id):
            return {"counted": 9, "readable": 10, "files": 12, "failed": 1, "ocr": 7,
                    "ocr_blank": 2, "ocr_failed": 1}

        def snapshot_info(self):
            return None

        def memory_bytes(self):
            return 0

    class CalIndex:
        available, problem = True, ""

        def status(self, account_id):
            return None if account_id == "cal_2" else {
                "events": 3, "tasks": 1, "synced_at": 1.0, "error": ""}

        def vector_status(self, account_id):
            return (1, 4)

    embedder = SimpleNamespace(info=None, available=True, problem="", running=False,
                               threads=1, computed=0, busy_seconds=0)
    semantic = SimpleNamespace(embedder=embedder)
    account = SimpleNamespace(account_id="box_1", address="a@x.test", index=True,
                              index_attachments=True, index_ocr=True, index_semantic=True)
    calendar = dataclasses.replace(
        CalendarAccount(account_id="cal_1", address="c@x.test", url="https://dav.x.test/"),
        index=True, index_semantic=True,
    )
    other = dataclasses.replace(calendar, account_id="cal_2", index_semantic=False)
    view = admin.index_view(Index(), None, [(account, "o@x.test")], semantic,
                            calendars=[(calendar, "o@x.test"), (other, "o@x.test")],
                            calendar_index=CalIndex())
    box = view["mailboxes"][0]
    assert box["ocr"] and box["semantic"] and box["vectors"] == (4, 10)
    assert view["backlog"] == 5 and view["meaning_left"] == 6
    cal = view["calendars"]
    assert [row["vectors"] for row in cal["calendars"]] == [(1, 4), None]
    assert cal["entries"] == 4 and cal["waiting"] == 1 and cal["meaning_left"] == 3
    assert admin.index_busy(view)
    assert box["files"]["ocr"] == 7
    assert view["files"] == {"mailboxes": 1, "files": 12, "failed": 1, "ocr_mailboxes": 1,
                             "ocr": 7, "ocr_blank": 2, "ocr_failed": 1}
    page = ui._index_section(view, time.time())
    assert "files read, 1 failed" in page and "scans with text" in page
    # The details are in the tooltip of the mailbox's files.
    assert "12 read, 1 failed. OCR: 7 with text, 2 without, 1 failed, 5 messages left." in page
    # The files of 9 messages of 10 are read: the gauge says how far, the
    # number of files is beside the mailbox.
    assert 'aria-label="Files: 90%"' in page and "9 / 10" in page and "12 files</span>" in page

    plain = SimpleNamespace(**{**vars(account), "index_attachments": False, "index_ocr": False})
    view = admin.index_view(Index(), None, [(plain, "o@x.test")], semantic)
    assert view["mailboxes"][0]["files"] is None and view["files"]["mailboxes"] == 0
    page = ui._index_section(view, time.time())
    assert "Messages only" in page and "files read" not in page and "scans with text" not in page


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
    assert "1 connector with 1 mailbox" in confirm.text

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
    assert "Sign out everywhere" in page.text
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


# --- creating and changing users ----------------------------------------------


def _fake_passkey(monkeypatch):
    """Accept any attestation: the WebAuthn library has its own tests."""
    monkeypatch.setattr(
        web,
        "verify_registration_response",
        lambda **kwargs: SimpleNamespace(
            credential_id=b"new-passkey-id", credential_public_key=b"pk", sign_count=0
        ),
    )


async def _create(client, email="carol@example.test", admin_rights=False):
    data = {"email": email}
    if admin_rights:
        data["admin"] = "1"
    response = await client.post("/admin/users/new", data=data)
    assert response.status_code == 303, response.text
    user_id = response.headers["location"].split("/admin/users/")[1].split("?")[0]
    page = await client.get(response.headers["location"])
    match = re.search(r'id="invite-link">https://gateway.test/invite/([^<]+)</code>', page.text)
    assert match, page.text
    return user_id, match.group(1), page


async def test_create_a_user_who_then_creates_their_passkey(client, gateway, monkeypatch):
    user_id, token, page = await _create(client, admin_rights=True)
    store = gateway.store
    assert "User created" in page.text and "carol@example.test" in page.text
    assert store.get_user(user_id)["email"] == "carol@example.test"
    assert store.is_admin(user_id)
    assert store.list_credentials(user_id) == []
    # The link is shown once: it is in no URL and the store keeps its hash only.
    again = await client.get(f"/admin/users/{user_id}")
    assert token not in again.text
    assert "Invited" in again.text and "New link</button>" in again.text
    assert f'action="/admin/users/{user_id}/invite"' in again.text
    assert token not in str(store.get_user(user_id))

    # Sign-up is closed and needs a code, yet the link is enough.
    monkeypatch.setenv("MAIL_ONBOARD_CODE", "correct-horse")
    monkeypatch.delenv("MAIL_OPEN_REGISTRATION", raising=False)
    gateway.signed_in["uid"] = None
    landing = await client.get(f"/invite/{token}")
    assert landing.status_code == 200
    assert 'value="carol@example.test"' in landing.text and "readonly" in landing.text
    assert f'id="invite" value="{token}"' in landing.text
    assert 'id="code"' not in landing.text

    begin = await client.post(
        "/webauthn/register/begin", json={"email": "someone-else@example.test", "invite": token}
    )
    assert begin.status_code == 200, begin.text
    assert begin.json()["user"]["name"] == "carol@example.test"

    _fake_passkey(monkeypatch)
    done = await client.post("/webauthn/register/complete", json={"credential": {}})
    assert done.status_code == 200, done.text
    assert len(store.list_credentials(user_id)) == 1
    assert store.find_user_by_email("someone-else@example.test") is None
    # Used once: the link is dead.
    assert store.user_for_invite(token) is None
    assert (await client.get(f"/invite/{token}")).status_code == 404


async def test_a_replaced_or_expired_link_no_longer_works(client, gateway):
    user_id, first, _ = await _create(client)
    response = await client.post(f"/admin/users/{user_id}/invite", data={})
    assert response.headers["location"] == f"/admin/users/{user_id}?notice=invite_renewed"
    page = await client.get(response.headers["location"])
    second = re.search(r"/invite/([^<]+)</code>", page.text).group(1)
    assert second != first
    store = gateway.store
    assert store.user_for_invite(first) is None
    assert store.user_for_invite(second) == user_id

    store.get_user(user_id)["invite_expires_at"] = int(time.time()) - 1
    assert store.user_for_invite(second) is None
    gateway.signed_in["uid"] = None
    refused = await client.post(
        "/webauthn/register/begin", json={"email": "x@example.test", "invite": second}
    )
    assert refused.status_code == 403
    assert "no longer works" in refused.json()["error"]
    gateway.signed_in["uid"] = gateway.owner
    assert "Invitation expired" in (await client.get("/admin")).text


async def test_a_user_needs_a_free_valid_address(client, gateway):
    bad = await client.post("/admin/users/new", data={"email": "not an address", "admin": "1"})
    assert bad.status_code == 400
    assert "Enter the person&#x27;s email address" in bad.text
    assert 'value="not an address"' in bad.text and 'id="new_admin" name="admin" value="1" checked' in bad.text

    taken = await client.post("/admin/users/new", data={"email": "BOB@example.test"})
    assert taken.status_code == 400
    assert "There is already an account for BOB@example.test" in taken.text
    assert len(gateway.store.list_users()) == 2


async def test_change_a_users_address_and_rights(client, gateway):
    form = await client.get(f"/admin/users/{gateway.bob}/edit")
    assert form.status_code == 200
    assert 'value="bob@example.test"' in form.text
    assert "disabled" not in form.text

    response = await client.post(
        f"/admin/users/{gateway.bob}/edit", data={"email": "robert@example.test", "admin": "1"}
    )
    assert response.headers["location"] == f"/admin/users/{gateway.bob}?notice=user_updated"
    store = gateway.store
    assert store.get_user(gateway.bob)["email"] == "robert@example.test"
    assert store.is_admin(gateway.bob)

    # Their session shows the new address from their next page on.
    session = {"uid": gateway.bob, "epoch": 0, "email": "bob@example.test"}
    assert REAL_UID(SimpleNamespace(session=session)) == gateway.bob
    assert session["email"] == "robert@example.test"

    # An administrator now: the admin pages open to them.
    gateway.signed_in["uid"] = gateway.bob
    assert (await client.get("/admin")).status_code == 200

    gateway.signed_in["uid"] = gateway.owner
    await client.post(f"/admin/users/{gateway.bob}/edit", data={"email": "robert@example.test"})
    assert not store.is_admin(gateway.bob)

    taken = await client.post(
        f"/admin/users/{gateway.bob}/edit", data={"email": "Owner@example.test"}
    )
    assert taken.status_code == 400
    assert "There is already an account" in taken.text
    assert store.get_user(gateway.bob)["email"] == "robert@example.test"


async def test_the_owner_always_stays_an_administrator(client, gateway):
    form = await client.get(f"/admin/users/{gateway.owner}/edit")
    assert "always an administrator" in form.text and "disabled" in form.text
    await client.post(f"/admin/users/{gateway.owner}/edit", data={"email": "owner@example.test"})
    assert gateway.store.is_admin(gateway.owner)


async def test_an_administrator_cannot_demote_or_delete_themselves(client, gateway):
    store = gateway.store
    await store.update_user(gateway.bob, admin=True)
    carol, _, _ = await _create(client)
    gateway.signed_in["uid"] = gateway.bob

    await client.post(f"/admin/users/{gateway.bob}/edit", data={"email": "bob@example.test"})
    assert store.is_admin(gateway.bob)
    page = await client.get(f"/admin/users/{gateway.bob}")
    assert "Sign out everywhere" in page.text
    assert f"/admin/users/{gateway.bob}/delete" not in page.text
    await client.post(f"/admin/users/{gateway.bob}/delete", data={"confirm": "yes"})
    assert store.get_user(gateway.bob) is not None
    # Nor the owner; another user, yes.
    await client.post(f"/admin/users/{gateway.owner}/delete", data={"confirm": "yes"})
    assert store.get_user(gateway.owner) is not None
    await client.post(f"/admin/users/{carol}/delete", data={"confirm": "yes"})
    assert store.get_user(carol) is None


# --- names -------------------------------------------------------------------


async def test_an_administrator_names_a_user_and_the_pages_show_it(client, gateway):
    store = gateway.store
    response = await client.post(
        "/admin/users/new", data={"email": "carol@example.test", "name": "  Carol\tMartin "}
    )
    assert response.status_code == 303, response.text
    carol = response.headers["location"].split("/admin/users/")[1].split("?")[0]
    assert store.get_user(carol)["name"] == "Carol Martin"
    page = await client.get(f"/admin/users/{carol}")
    assert "<h1>Carol Martin</h1>" in page.text and ">CM</span>" in page.text
    listing = await client.get("/admin")
    assert ">Carol Martin</a>" in listing.text and ">carol@example.test</a>" not in listing.text

    form = await client.get(f"/admin/users/{gateway.bob}/edit")
    assert 'id="name" name="name"' in form.text and 'value=""' in form.text
    await client.post(
        f"/admin/users/{gateway.bob}/edit", data={"email": "bob@example.test", "name": "Bob"}
    )
    assert store.get_user(gateway.bob)["name"] == "Bob"
    assert 'value="Bob"' in (await client.get(f"/admin/users/{gateway.bob}/edit")).text
    question = await client.get(f"/admin/users/{gateway.bob}/delete")
    assert "Delete Bob and everything" in question.text
    assert store.display_names()[gateway.bob] == "Bob"

    # An empty name shows the address again.
    await client.post(
        f"/admin/users/{gateway.bob}/edit", data={"email": "bob@example.test", "name": ""}
    )
    assert "name" not in store.get_user(gateway.bob)
    assert store.display_name(gateway.bob) == "bob@example.test"


async def test_a_person_names_themselves(client, gateway):
    store = gateway.store
    gateway.signed_in["uid"] = gateway.bob
    page = await client.get("/account")
    assert 'action="/account/name"' in page.text
    response = await client.post("/account/name", data={"name": "Robert <b>"})
    assert response.headers["location"] == "/account?notice=name_saved"
    assert store.get_user(gateway.bob)["name"] == "Robert <b>"
    page = await client.get(response.headers["location"])
    assert "Name saved." in page.text
    assert "<strong>Robert &lt;b&gt;</strong>" in page.text
    assert 'value="Robert &lt;b&gt;"' in page.text
    # Too long: cut, not refused.
    await client.post("/account/name", data={"name": "x" * 500})
    assert len(store.get_user(gateway.bob)["name"]) == 80
    refused = await client.post("/account/name", data={"name": "Eve", "csrf": "forged"})
    assert refused.status_code == 403
    assert store.get_user(gateway.bob)["name"] == "x" * 80


async def test_the_side_bar_shows_the_name_in_place_of_the_address(gateway):
    await gateway.store.update_user(gateway.bob, name="Bob Dupont")
    session = {"uid": gateway.bob, "epoch": 0, "email": "bob@example.test"}
    assert REAL_UID(SimpleNamespace(session=session)) == gateway.bob
    assert ui.USER_NAME.get() == "Bob Dupont"
    side = ui._masthead("bob@example.test")
    assert "Bob Dupont" in side and "bob@example.test" not in side and ">BD</span>" in side
    ui.USER_NAME.set("")
    assert "bob@example.test" in ui._masthead("bob@example.test")


def test_initials_of_names_in_any_script():
    assert ui._initials("François Rousselet") == "FR"
    assert ui._initials("山田 太郎") == "山太"
    assert ui._initials("bob@example.test") == "B"


# --- the activity log's retention ---------------------------------------------


def _calls(days_ago: list[float], owner: str = "usr_x") -> None:
    now = time.time()
    for days in days_ago:
        server.ACTIVITY.append(
            ActivityEntry(ts=now - days * 86400, tool=f"t{days}", owner_id=owner)
        )


async def test_a_longer_retention_is_saved_at_once(client, gateway):
    _calls([200, 1])
    response = await client.post("/admin/activity", data={"retention": "forever"})
    assert response.headers["location"] == "/admin?section=log&notice=retention"
    assert server.ACTIVITY.retention == "forever"
    assert gateway.store.activity_retention() == "forever"
    assert len(server.ACTIVITY.read(limit=None)) == 2
    page = await client.get("/admin?section=log&notice=retention")
    assert "Activity log retention saved." in page.text
    assert "Keeps every call" in page.text


async def test_a_shorter_retention_asks_before_deleting(client, gateway):
    _calls([200, 40, 1])
    asked = await client.post("/admin/activity", data={"retention": "30d"})
    assert asked.status_code == 200
    assert "Keep calls for 30 days and delete the older ones?" in asked.text
    assert "2 recorded calls will be deleted" in asked.text
    assert server.ACTIVITY.retention == "1y"  # nothing changed yet
    assert gateway.store.activity_retention() is None

    assert 'href="/admin?section=log"' in asked.text  # Cancel goes back to the log
    done = await client.post("/admin/activity", data={"retention": "30d", "confirm": "1"})
    assert done.headers["location"] == "/admin?section=log&notice=retention"
    assert server.ACTIVITY.retention == "30d"
    assert [entry.tool for entry in server.ACTIVITY.read(limit=None)] == ["t1"]
    assert "t200" not in server.ACTIVITY.path.read_text()


async def test_turning_the_log_off_deletes_it(client, gateway):
    _calls([1])
    asked = await client.post("/admin/activity", data={"retention": "off"})
    assert "Stop recording calls and delete the whole activity log?" in asked.text
    await client.post("/admin/activity", data={"retention": "off", "confirm": "1"})
    assert not server.ACTIVITY.path.exists()
    assert not server.ACTIVITY.enabled
    assert "Not recording" in (await client.get("/admin?section=log")).text


async def test_a_shorter_retention_with_nothing_to_delete_needs_no_question(client, gateway):
    _calls([1])
    response = await client.post("/admin/activity", data={"retention": "7d"})
    assert response.headers["location"] == "/admin?section=log&notice=retention"
    assert server.ACTIVITY.retention == "7d"


async def test_an_unknown_retention_changes_nothing(client, gateway):
    response = await client.post("/admin/activity", data={"retention": "2y"})
    assert response.status_code == 303
    assert server.ACTIVITY.retention == "1y"


async def test_the_saved_retention_applies_when_the_gateway_starts(gateway):
    await gateway.store.set_activity_retention("24h")
    _calls([3, 0.1])
    async with LifespanManager(web.build_app()):
        assert server.ACTIVITY.retention == "24h"
        assert [entry.tool for entry in server.ACTIVITY.read(limit=None)] == ["t0.1"]


async def test_the_system_section(client, gateway):
    page = await client.get("/admin?section=system")
    assert '<h2 id="system">System</h2>' in page.text
    assert "MCP tools" in page.text and "Valid access tokens" in page.text
    log = await client.get("/admin?section=log")
    assert '<h2 id="activity-log">Activity log</h2>' in log.text


# --- one mailbox in detail -----------------------------------------------------


def test_the_history_keeps_one_point_a_day(tmp_path, account):
    history = admin.MailHistory(tmp_path / "counts.json")
    identity = admin._identity(account)
    day = time.mktime((2026, 12, 1, 9, 0, 0, 0, 0, -1))
    for offset, total in ((0, 10), (3600, 12), (86400, 15)):
        history.record(account.account_id, identity,
                       admin.MailCount(total=total, counted_at=day + offset))
    history.record(account.account_id, identity, admin.MailCount(error="down", counted_at=day))
    points = admin.MailHistory(tmp_path / "counts.json").points(account)
    assert [(point.day, point.total) for point in points] == [
        ("2026-12-01", 12), ("2026-12-02", 15)
    ]
    assert oct((tmp_path / "counts.json").stat().st_mode)[-3:] == "600"
    # Another server or login: a new curve.
    moved = dataclasses.replace(account, imap_host="imap.elsewhere.test")
    assert history.points(moved) == []
    assert history.keep_only({"box_other"}) == 1
    assert history.points(account) == []


def test_the_change_over_days():
    points = [admin.HistoryPoint(f"2026-11-{day:02d}", 100 + day, 0, 0, None)
              for day in range(1, 31)]
    assert admin._change(points, 7) == 7
    assert admin._change(points, 30) is None  # the curve is not that long yet
    assert admin._change(points[:1], 7) is None


async def test_the_counter_writes_the_history(account, tmp_path):
    counter = admin.MailCounter(history=admin.MailHistory(tmp_path / "counts.json"))
    counter.refresh([account])
    await counter.wait()
    points = counter.history.points(account)
    assert len(points) == 1 and points[0].total == 3 and points[0].unseen == 2


async def test_the_mailbox_page(client, gateway, account, tmp_path, monkeypatch):
    history = admin.MailHistory(tmp_path / "counts.json")
    monkeypatch.setattr(web, "COUNTER", admin.MailCounter(history=history))
    _, account_id = await _mailbox(gateway.store, gateway.bob, account, index=True)
    stored = next(a for c in gateway.store.list_connections() for a in c.accounts
                  if a.account_id == account_id)
    identity = admin._identity(stored)
    start = time.mktime((2026, 11, 1, 12, 0, 0, 0, 0, -1))
    for day in range(10):
        history.record(account_id, identity,
                       admin.MailCount(total=1000 + day * 5, counted_at=start + day * 86400))
    server.INDEXER.wake()
    for _ in range(100):
        status = server.INDEX.status(account_id)
        if status and status["messages"] == 3:
            break
        await asyncio.sleep(0.05)

    page = await client.get(f"/admin/mailboxes/{account_id}")
    assert page.status_code == 200
    assert _heading(page.text, "h1", account.address)
    assert ">Messages<" in page.text
    assert "Reading the date of every message" in page.text
    assert "+35" in page.text  # the change over 7 days, from the daily counts
    await web.COUNTER.wait()
    page = await client.get(f"/admin/mailboxes/{account_id}")
    assert 'class="c-line"' in page.text
    assert "Mail received per month" in page.text
    assert ">Arrival times<" in page.text
    assert ">Folders<" in page.text and "Inbox" in page.text
    assert "See the numbers" not in page.text
    assert not re.search(r'<details(?! class="who user-menu")', page.text)
    assert f'href="/admin/users/{gateway.bob}"' in page.text

    listed = await client.get(f"/admin/users/{gateway.bob}")
    assert f'href="/admin/mailboxes/{account_id}"' in listed.text
    indexed = await client.get("/admin?section=index")
    assert f'href="/admin/mailboxes/{account_id}"' in indexed.text


async def test_a_mailbox_without_a_curve_or_index_says_so(client, gateway, account):
    _, account_id = await _mailbox(gateway.store, gateway.owner, account)
    web.COUNTER.dates = False  # the dates are never read: the curve says so
    page = await client.get(f"/admin/mailboxes/{account_id}")
    await web.COUNTER.wait()
    page = await client.get(f"/admin/mailboxes/{account_id}")
    assert "The dates of the messages have not been read yet." in page.text
    assert 'class="c-line"' not in page.text
    assert "The index is off for this mailbox." in page.text


async def test_an_unknown_mailbox_leads_back_to_the_admin_page(client):
    response = await client.get("/admin/mailboxes/box_nothing")
    assert response.status_code == 303
    assert response.headers["location"] == "/admin"


async def test_each_user_sees_the_page_of_their_own_mailboxes(
    client, gateway, account, tmp_path, monkeypatch
):
    history = admin.MailHistory(tmp_path / "counts.json")
    monkeypatch.setattr(web, "COUNTER", admin.MailCounter(history=history))
    bobs_connector, bobs_box = await _mailbox(gateway.store, gateway.bob, account)
    owners_connector, owners_box = await _mailbox(
        gateway.store, gateway.owner, dataclasses.replace(account, address="boss@example.test")
    )
    stored = next(a for c in gateway.store.list_connections() for a in c.accounts
                  if a.account_id == bobs_box)
    start = time.mktime((2026, 11, 1, 12, 0, 0, 0, 0, -1))
    for day in range(3):
        history.record(bobs_box, admin._identity(stored),
                       admin.MailCount(total=50 + day, counted_at=start + day * 86400))
    gateway.signed_in["uid"] = gateway.bob

    listed = await client.get("/connectors")
    link = f"/mailboxes/stats?connection_id={bobs_connector}&amp;account_id={bobs_box}"
    assert f'<a class="row-title" href="{link}">' in listed.text
    assert f'<a class="tree-node child" href="{link}">' in listed.text

    page = await client.get(
        "/mailboxes/stats", params={"connection_id": bobs_connector, "account_id": bobs_box}
    )
    assert page.status_code == 200
    assert _heading(page.text, "h1", account.address)
    await web.COUNTER.wait()
    page = await client.get(
        "/mailboxes/stats", params={"connection_id": bobs_connector, "account_id": bobs_box}
    )
    assert 'class="c-line"' in page.text
    assert 'href="/connectors" aria-current="page"' in page.text
    assert "Index this mailbox in its settings" in page.text
    assert "/admin" not in page.text  # no way into the admin pages from here
    # The way back to its connector, and its tabs.
    assert f'<a class="ws-up" href="/connectors/{bobs_connector}">' in page.text
    query = f"connection_id={bobs_connector}&amp;account_id={bobs_box}"
    assert f'<a href="/mailboxes/stats?{query}" aria-current="page">Summary</a>' in page.text
    for path, tab in (("filters", "Filters"), ("edit", "Setup"), ("calls", "Calls")):
        assert f'<a href="/mailboxes/{path}?{query}">{tab}</a>' in page.text

    # Somebody else's mailbox: not shown, whatever the ids.
    for connection_id, account_id in ((owners_connector, owners_box),
                                      (bobs_connector, owners_box)):
        other = await client.get(
            "/mailboxes/stats", params={"connection_id": connection_id, "account_id": account_id}
        )
        assert "boss@example.test" not in other.text


# --- the last 30 days, the calendars and the dashboard ------------------------------


def _fresh_mail(imap_server, sender="Carol <carol@example.test>"):
    import datetime

    imap_server.state.folders["INBOX"].add(
        _message(7, "Fresh", sender, "ada@example.test", "Mon, 21 Sep 2026 12:00:00 +0000",
                 "Arrived today"),
        set(), received=datetime.datetime.now().astimezone(),
    )


@pytest.fixture
def calendars(monkeypatch):
    """A fake CalDAV server, read by the gateway's calendar counter."""
    import datetime

    from fake_caldav import HOME, FakeCalDAVState, build_app

    from mail_mcp import calstats
    from mail_mcp.caldav_client import CalDavClient

    state = FakeCalDAVState()
    for name, offset in (("review", -3), ("lunch", 2)):
        day = (datetime.date.today() + datetime.timedelta(days=offset)).strftime("%Y%m%d")
        state.seed(f"{HOME}work/", (
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\nBEGIN:VEVENT\r\n"
            f"UID:{name}\r\nDTSTAMP:20261201T000000Z\r\nDTSTART:{day}T100000Z\r\n"
            f"DTEND:{day}T113000Z\r\nSUMMARY:{name}\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
        ).encode(), name)
    app = build_app(state)
    counter = calstats.CalendarCounter(
        lambda account: CalDavClient(account, transport=httpx.ASGITransport(app=app))
    )
    monkeypatch.setattr(web, "CAL_COUNTER", counter)
    return state


async def _calendar(store, connection_id, state):
    from mail_mcp.calendars import CalendarAccount

    calendar = CalendarAccount(address=state.username, url="https://caldav.test",
                               secret=state.password, timezone="Europe/Paris")
    await store.add_calendar(connection_id, calendar)
    return calendar.account_id


async def test_your_mailbox_page_shows_the_month_and_who_writes(
    client, gateway, account, imap_server
):
    _fresh_mail(imap_server)
    connection_id, account_id = await _mailbox(gateway.store, gateway.bob, account)
    gateway.signed_in["uid"] = gateway.bob
    params = {"connection_id": connection_id, "account_id": account_id}

    first = await client.get("/mailboxes/stats", params=params)
    assert 'data-poll="/stats/pending"' in first.text
    await web.COUNTER.wait()
    assert (await client.get("/stats/pending")).json() == {"pending": 0}

    page = await client.get("/mailboxes/stats", params=params)
    assert "data-poll" not in page.text
    assert "Last 30 days" in page.text and "Mail received per day" in page.text
    assert "Received in 30 days" in page.text
    # How much of it was read and answered: key figures, not a line below.
    assert "<dt>Read</dt>" in page.text and "<dt>Answered</dt>" in page.text
    # No file in the last 30 days: no Attachments section at all.
    assert not _heading(page.text, "h2", "Attachments", ident="files")
    assert "No Junk folder found." in page.text
    assert 'panel-title">Senders<' in page.text and "carol@example.test" in page.text
    assert ">Arrival times<" in page.text  # not indexed: the month gives the hours


async def test_an_administrator_does_not_see_who_writes_to_someone_else(
    client, gateway, account, imap_server
):
    from fake_imap import Mailbox

    _fresh_mail(imap_server)
    junk = imap_server.state.folders["Junk"] = Mailbox("Junk", "\\HasNoChildren \\Junk")
    junk.add(_message(8, "WIN", "prize@spam.test", "ada@example.test",
                      "Mon, 21 Sep 2026 12:00:00 +0000", "x"), set())
    _, account_id = await _mailbox(gateway.store, gateway.bob, account)
    await client.get(f"/admin/mailboxes/{account_id}")
    await web.COUNTER.wait()
    page = await client.get(f"/admin/mailboxes/{account_id}")
    assert _heading(page.text, "h2", "Spam", ident="spam") and "in Junk now" in page.text
    assert ">Senders<" not in page.text and ">Domains<" not in page.text
    assert "carol@example.test" not in page.text


async def test_your_calendar_page(client, gateway, calendars):
    connection = await gateway.store.create_connection(owner_id=gateway.owner, label="Cal")
    calendar_id = await _calendar(gateway.store, connection.connection_id, calendars)
    listed = await client.get("/connectors")
    link = (f"/calendars/stats?connection_id={connection.connection_id}"
            f"&amp;calendar_id={calendar_id}")
    assert f'<a class="row-title" href="{link}">' in listed.text

    params = {"connection_id": connection.connection_id, "calendar_id": calendar_id}
    first = await client.get("/calendars/stats", params=params)
    assert first.status_code == 200
    assert 'data-poll="/stats/pending"' in first.text
    await web.CAL_COUNTER.wait()
    page = await client.get("/calendars/stats", params=params)
    assert "Events per month" in page.text and "Hours booked per week" in page.text
    assert ">Invitations<" in page.text
    assert "Europe/Paris" in page.text
    assert (f'<a class="ws-up" href="/connectors/{connection.connection_id}"><span>Cal</span></a>'
            in _bare(page.text))
    assert (f'<a href="/calendars/edit?connection_id={connection.connection_id}'
            f'&amp;calendar_id={calendar_id}">Setup</a>') in page.text
    tree = f'href="/calendars/stats?connection_id={connection.connection_id}&amp;calendar_id={calendar_id}"'
    assert f'<a class="tree-node child" {tree} aria-current="page">' in page.text

    gateway.signed_in["uid"] = gateway.bob  # somebody else's calendar: not shown
    other = await client.get("/calendars/stats", params=params)
    assert "Events per month" not in other.text


async def test_the_dashboard_adds_up_your_mailboxes_and_calendars(
    client, gateway, account, imap_server, calendars
):
    _fresh_mail(imap_server)
    connection_id, _ = await _mailbox(gateway.store, gateway.owner, account)
    await _mailbox(gateway.store, gateway.owner,
                   dataclasses.replace(account, address="second@example.test"), label="Two")
    await _calendar(gateway.store, connection_id, calendars)

    first = await client.get("/")
    assert 'data-poll="/stats/pending"' in first.text
    await web.COUNTER.wait()
    await web.CAL_COUNTER.wait()
    page = await client.get("/")
    assert "data-poll" not in page.text
    # The figures of the mail and of the calendars are in their own views,
    # one tab away: the overview does not repeat them.
    assert not _heading(page.text, "h2", "Mail", ident="mail")
    assert not _heading(page.text, "h2", "Calendars", ident="calendars")
    # The year day by day, first thing under the key figures; the agenda and
    # what the agents changed after it.
    kpis = page.text.index("Unread")
    year = page.text.index("<span>Mail activity</span>")
    assert kpis < year < page.text.index('id="agenda"') < page.text.index('id="changes"')
    assert ">Invitations<" in page.text and "Overdue tasks" in page.text
    assert "Response time" not in page.text and "Calls per day" not in page.text
    assert '<table class="year">' in page.text and "8 messages in the last year" in page.text
    assert '<nav class="tabs" aria-label="Dashboard">' in page.text
    assert '<a href="/?view=mail">Mail</a>' in _bare(page.text)
    assert '<a href="/?view=calendars">Calendars</a>' in _bare(page.text)
    assert "Hours booked per week" not in page.text

    mail = await client.get("/", params={"view": "mail"})
    assert '<a href="/?view=mail" aria-current="page">Mail</a>' in _bare(mail.text)
    assert _heading(mail.text, "h1", "Mail") and "2 mailboxes" in mail.text
    # The same server twice: its 4 messages count for each mailbox.
    assert '<dt>Messages</dt><dd class="figure-value">8</dd>' in _bare(mail.text)
    # The curve, from the date of each message of both mailboxes: it ends on 8.
    assert ">Messages<" in mail.text and 'class="c-line"' in mail.text
    assert "to 8 on" in mail.text
    assert 'panel-title">Senders<' in mail.text and "carol@example.test" in mail.text
    # A long page: an index of its sections.
    assert '<nav class="jump" aria-label="On this page">' in mail.text
    assert ('<a href="#volume">Volume</a><a href="#people">Correspondents</a>'
            in mail.text)

    agenda = await client.get("/", params={"view": "calendars"})
    assert _heading(agenda.text, "h1", "Calendars")
    assert "Hours booked per week" in agenda.text

    # An unknown view is the overview.
    assert not _heading((await client.get("/", params={"view": "x"})).text, "h1", "Mail")


async def test_reading_progress_is_for_signed_in_users(client, gateway):
    gateway.signed_in["uid"] = None
    response = await client.get("/stats/pending")
    assert response.status_code == 401


async def test_your_indexed_mailbox_shows_who_wrote_all_of_it(client, gateway, account):
    connection_id, account_id = await _mailbox(gateway.store, gateway.bob, account, index=True)
    server.INDEXER.wake()
    for _ in range(100):
        status = server.INDEX.status(account_id)
        if status and status["messages"] == 3:
            break
        await asyncio.sleep(0.05)
    assert server.INDEX.senders([account_id]) == (
        {"billing@acme.test": 2, "bob@example.test": 1},
        {"acme.test": 2, "example.test": 1},
    )
    gateway.signed_in["uid"] = gateway.bob
    page = await client.get(
        "/mailboxes/stats", params={"connection_id": connection_id, "account_id": account_id}
    )
    assert "All indexed mail" in page.text and ">Sender domains<" in page.text
    assert "billing@acme.test" in page.text

    gateway.signed_in["uid"] = gateway.owner  # the administrator: no names
    admin_page = await client.get(f"/admin/mailboxes/{account_id}")
    assert ">Senders<" not in admin_page.text
    assert "billing@acme.test" not in admin_page.text


# --- the list of themes -------------------------------------------------------------


async def test_a_person_edits_their_list_of_themes(client, gateway):
    from mail_mcp import themes

    page = await client.get("/themes")
    assert page.status_code == 200
    assert "Factures : facture, montant à payer" in page.text  # the default list
    assert 'title="Themes listed">' in page.text and "20</span>" in page.text
    assert "Use the default list" not in page.text

    saved = await client.post("/themes", data={"themes": "Jardin : potager\r\nVélo", "action": "save"})
    assert saved.status_code == 303 and saved.headers["location"] == "/themes?notice=themes_saved"
    assert gateway.store.get_user(gateway.owner)["themes"] == "Jardin : potager\nVélo"
    page = await client.get("/themes?notice=themes_saved")
    assert "Themes saved." in page.text and "2</span>" in page.text
    assert "Use the default list" in page.text
    assert "themes" not in gateway.store.get_user(gateway.bob)  # one person's list only

    await client.post("/themes", data={"action": "default"})
    assert "themes" not in gateway.store.get_user(gateway.owner)
    # The default list sent back as it is stays the default one.
    await client.post("/themes", data={"themes": themes.DEFAULT_LIST, "action": "save"})
    assert "themes" not in gateway.store.get_user(gateway.owner)
    # An empty list: no theme offered, the model names every group.
    await client.post("/themes", data={"themes": "", "action": "save"})
    assert gateway.store.get_user(gateway.owner)["themes"] == ""


async def test_the_list_of_themes_needs_the_form_token(client, gateway):
    refused = await client.post("/themes", data={"themes": "x", "csrf": "wrong"})
    assert refused.status_code == 403
    assert "themes" not in gateway.store.get_user(gateway.owner)


# --- the naming of the themes, beside the index -------------------------------


def _naming(**changes):
    naming = {"enabled": True, "model": "Qwen3.5-2B-GGUF", "available": True, "problem": "",
              "threads": 2, "running": False, "since": 0.0, "groups": 0, "last_at": 0.0,
              "last_groups": 0, "last_seconds": 0.0, "named": 0, "busy_seconds": 0.0}
    return {**naming, **changes}


def _read_box():
    return _box(vectors=(10, 10), status={"messages": 10, "backlog": 0, "synced_at": 0,
                                          "error": ""})


def test_the_admin_shows_the_themes_being_named_while_the_index_is_up_to_date():
    now = time.time()
    view = _view([_read_box()], naming=_naming(running=True, since=now - 240, groups=12))
    assert admin.index_busy(view)  # the page updates by itself meanwhile
    html = ui.index_sections(view, now, busy=True)
    assert "Up to date" in html  # the index itself
    assert "12 themes to name" in html and "naming for 4 min, at low priority" in html
    assert "names the themes of the home page, apart from the index and at low priority, " \
           "on 2 threads" in html


def test_the_admin_shows_the_last_naming_or_why_it_stopped():
    now = time.time()
    done = _view([_read_box()],
                 naming=_naming(last_at=now - 600, last_groups=1, last_seconds=45))
    assert not admin.index_busy(done)
    html = ui.index_sections(done, now, busy=False)
    assert "10 min" in html and "last naming: 1 theme in 45 s" in html
    stopped = _view([_read_box()],
                    naming=_naming(available=False, problem="the language model failed"))
    assert "the language model failed" in ui.index_sections(stopped, now, busy=False)
    idle = ui.index_sections(_view([_read_box()], naming=_naming()), now, busy=False)
    assert "Idle" in idle and "theme naming" in idle
    assert "theme naming" not in ui.index_sections(_view([_read_box()]), now, busy=False)


def test_the_naming_view_reads_the_namer():
    assert admin.naming_view(None) == {"enabled": False}
    assert admin.naming_view(SimpleNamespace(info=None)) == {"enabled": False}
    namer = SimpleNamespace(
        info=SimpleNamespace(short_name="Qwen3.5-2B-GGUF"), available=True, problem="",
        threads=2, running_since=100.0, running_groups=3, last_finished_at=50.0,
        last_groups=2, last_seconds=30.0, named=5, busy_seconds=80.0,
    )
    view = admin.naming_view(namer)
    assert view["running"] and view["since"] == 100.0 and view["groups"] == 3
    assert view["last_groups"] == 2 and view["model"] == "Qwen3.5-2B-GGUF"


def test_the_file_index_has_its_own_section():
    from mail_mcp.shares import ShareAccount

    class Index:
        available, problem = True, ""

        def status(self, account_id):
            if account_id == "shr_2":
                return None
            return {"synced_at": 1.0, "error": "", "folders": 4, "files": 10, "pending": 3,
                    "read": 5, "names": 2, "failed": 0}

        def vector_status(self, account_id):
            return (2, 7)

        def disk_bytes(self):
            return 4096

    shares = [
        (ShareAccount(host="nas.test", share="docs", account_id="shr_1", index=True,
                      index_semantic=True), "owner@example.test"),
        (ShareAccount(host="nas.test", share="photos", account_id="shr_2", index=True),
         "bob@example.test"),
        (ShareAccount(host="nas.test", share="other", account_id="shr_3"), "bob@example.test"),
    ]
    files = admin.file_index_view(Index(), shares, semantic=object())
    assert [row["account_id"] for row in files["shares"]] == ["shr_1", "shr_2"]
    assert files["shares"][0]["text"] == (7, 10) and files["shares"][0]["vectors"] == (2, 7)
    assert files["files"] == 10 and files["pending"] == 3 and files["waiting"] == 1
    view = _view([], file_index=files)
    assert admin.index_busy(view)
    html = ui.index_sections(view, time.time(), busy=True, only="files")
    assert '<h2 id="file-index">File indexing</h2>' in html
    assert "10 files" in html and "4 folders" in html
    assert "smb://nas.test/photos" in html and "Waiting for its first round." in html
    assert "Calendar indexing" not in html and "Mail indexing" not in html
    assert admin.file_index_view(None, shares) == {"enabled": False}
