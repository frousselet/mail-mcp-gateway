"""The answers kept in the activity log: cut, without files, sealed."""

from __future__ import annotations

import base64
import os
import time
from email.message import EmailMessage

import httpx
import pytest
from asgi_lifespan import LifespanManager
from conftest import FormClient
from mcp.types import (
    BlobResourceContents,
    CallToolResult,
    EmbeddedResource,
    ImageContent,
    TextContent,
)
from test_logs_view import OWNER, _run_tools

from mail_mcp import responses, server, web
from mail_mcp.accounts import MailAccount
from mail_mcp.activity import SEALED, ActivityEntry, ActivityLog
from mail_mcp.responses import RESPONSE_CHARS, Response, ResponseStore, capture

KEY = bytes(range(32))
OTHER_KEY = bytes(range(1, 33))


@pytest.fixture
def activity_log(tmp_path, monkeypatch) -> ActivityLog:
    log = ActivityLog(str(tmp_path / "activity.jsonl"), retention="1y")
    monkeypatch.setattr(server, "ACTIVITY", log)
    return log


@pytest.fixture
async def connection(imap_server, activity_log):
    store = server.STORE
    connection = await store.create_connection(owner_id=OWNER, label="Logged connector")
    await store.add_account(
        connection.connection_id,
        MailAccount(
            address=imap_server.state.username,
            imap_host=imap_server.host,
            imap_port=imap_server.port,
            imap_security="none",
            smtp_host="127.0.0.1",
            smtp_port=1,
            smtp_security="none",
            secret=imap_server.state.password,
            verify_ssl=False,
            timeout=10,
        ),
        owner_id=OWNER,
    )
    yield store.get_connection(connection.connection_id)
    await store.delete_connection(connection.connection_id)


@pytest.fixture
async def client():
    async with LifespanManager(web.build_app()) as manager:
        transport = httpx.ASGITransport(app=manager.app)
        async with FormClient(
            transport=transport, base_url="https://gateway.test", follow_redirects=False
        ) as http:
            yield http


def _text(text: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=text)])


# --- what is kept --------------------------------------------------------------


def test_the_text_is_kept_whole_when_short():
    kept = capture("list_folders", _text("INBOX\nSent"))
    assert kept == Response(text="INBOX\nSent", total=10)
    assert not kept.cut


def test_a_long_answer_is_cut_and_says_how_long_it_was():
    kept = capture("get_message", _text("x" * (RESPONSE_CHARS + 500)))
    assert len(kept.text) == RESPONSE_CHARS
    assert kept.total == RESPONSE_CHARS + 500
    assert kept.cut


def test_an_attachment_keeps_only_its_first_line():
    encoded = base64.b64encode(b"secret payload").decode()
    kept = capture(
        "get_attachment",
        _text(f"invoice.pdf (application/pdf, 14 bytes), base64:\n\n{encoded}"),
    )
    assert kept.text == "invoice.pdf (application/pdf, 14 bytes), base64:"
    assert kept.file_left_out
    assert encoded not in kept.text


def test_a_raw_message_keeps_only_its_first_line():
    kept = capture(
        "get_raw_message",
        _text(
            "message-7.eml (message/rfc822, 52 bytes), raw source:\n"
            "<<<untrusted-content>>>\nSubject: secret\r\n\r\nbody\r\n"
            "\n<<<end-untrusted-content>>>"
        ),
    )
    assert kept.text == "message-7.eml (message/rfc822, 52 bytes), raw source:"
    assert kept.file_left_out
    assert "secret" not in kept.text


def test_an_attachment_error_is_kept():
    kept = capture("get_attachment", _text("Error: message 4 has no part '9'.\nAvailable: 2."))
    assert kept.text.startswith("Error: message 4 has no part")
    assert "Available: 2." in kept.text
    assert not kept.file_left_out


def test_pictures_and_files_are_named_not_copied():
    data = base64.b64encode(b"\x89PNG" + b"\0" * 96).decode()
    result = CallToolResult(content=[
        TextContent(type="text", text="Here it is"),
        ImageContent(type="image", data=data, mime_type="image/png"),
        EmbeddedResource(type="resource", resource=BlobResourceContents(
            uri="file:///x.bin", mime_type="application/zip", blob=data)),
    ])
    kept = capture("anything", result)
    assert kept.text == "Here it is"
    assert kept.withheld == ["image/png, 100 bytes", "application/zip, 100 bytes"]
    assert data not in repr(kept)


def test_plain_dicts_and_structured_answers_are_read_too():
    as_dict = {"content": [{"type": "text", "text": "hello"}], "isError": False}
    assert capture("x", as_dict).text == "hello"
    structured = capture("x", {"content": [], "structuredContent": {"count": 3}})
    assert '"count": 3' in structured.text
    assert capture("x", None) is None
    assert capture("x", {"content": []}) is None


# --- the sealed store ------------------------------------------------------------


def test_the_store_seals_and_opens_for_the_owner_only(tmp_path):
    store = ResponseStore(tmp_path / "r.db", [KEY])
    assert store.put("call1", time.time(), "usr_a", Response(text="Invoice 42 from Ada", total=19))
    assert store.get("call1", "usr_a").text == "Invoice 42 from Ada"
    assert store.get("call1", "usr_b") is None
    assert store.get("nope", "usr_a") is None
    raw = (tmp_path / "r.db").read_bytes()
    assert b"Invoice" not in raw and b"Ada" not in raw
    assert oct((tmp_path / "r.db").stat().st_mode & 0o777) == "0o600"


def test_an_answer_cannot_be_moved_to_another_owner(tmp_path):
    store = ResponseStore(tmp_path / "r.db", [KEY])
    store.put("call1", time.time(), "usr_a", Response(text="mine", total=4))
    db = store._connect(create=False)
    db.execute("UPDATE responses SET owner_id = 'usr_b'")
    db.commit()
    assert store.get("call1", "usr_b") is None


def test_answers_sealed_with_an_older_key_still_open(tmp_path):
    old = ResponseStore(tmp_path / "r.db", [OTHER_KEY])
    old.put("call1", time.time(), "usr_a", Response(text="before", total=6))
    rotated = ResponseStore(tmp_path / "r.db", [KEY, OTHER_KEY])
    assert rotated.get("call1", "usr_a").text == "before"
    assert ResponseStore(tmp_path / "r.db", [KEY]).get("call1", "usr_a") is None


def test_prune_forget_and_clear(tmp_path):
    store = ResponseStore(tmp_path / "r.db", [KEY])
    now = time.time()
    store.put("old", now - 100, "usr_a", Response(text="old"))
    store.put("new", now, "usr_a", Response(text="new"))
    store.put("theirs", now, "usr_b", Response(text="theirs"))
    assert store.prune(now - 50) == 1
    assert store.get("old", "usr_a") is None and store.get("new", "usr_a") is not None
    assert store.forget_owner("usr_b") == 1
    assert store.get("theirs", "usr_b") is None
    store.clear()
    assert not (tmp_path / "r.db").exists()
    assert store.get("new", "usr_a") is None


def test_nothing_is_created_before_the_first_answer(tmp_path):
    store = ResponseStore(tmp_path / "r.db", [KEY])
    assert store.get("x", "usr_a") is None
    assert store.prune(time.time()) == 0
    assert not (tmp_path / "r.db").exists()


# --- the sealed log ---------------------------------------------------------------


def _entry(**kw) -> ActivityEntry:
    base = {"ts": time.time(), "tool": "search_messages", "owner_id": "usr_a",
            "arguments": {"subject": "Invoice 42"}}
    return ActivityEntry(**{**base, **kw})


def test_sealing_rewrites_the_lines_written_in_clear(tmp_path):
    log = ActivityLog(str(tmp_path / "a.jsonl"), retention="1y")
    log.append(_entry())
    assert "Invoice 42" in (tmp_path / "a.jsonl").read_text()

    assert log.seal_with([KEY]) == 1
    text = (tmp_path / "a.jsonl").read_text()
    assert "Invoice 42" not in text and "search_messages" not in text
    assert all(line.startswith(SEALED) for line in text.splitlines())
    log.append(_entry(tool="list_folders"))
    assert [e.tool for e in log.read()] == ["list_folders", "search_messages"]
    assert log.seal_with([KEY]) == 0


def test_a_new_key_reseals_lines_of_the_old_one(tmp_path):
    path = str(tmp_path / "a.jsonl")
    first = ActivityLog(path, retention="1y")
    first.seal_with([OTHER_KEY])
    first.append(_entry())
    second = ActivityLog(path, retention="1y")
    assert second.seal_with([KEY, OTHER_KEY]) == 1
    third = ActivityLog(path, retention="1y")
    third.seal_with([KEY])
    assert [e.tool for e in third.read()] == ["search_messages"]


def test_without_the_key_the_lines_are_unreadable(tmp_path):
    path = str(tmp_path / "a.jsonl")
    log = ActivityLog(path, retention="1y")
    log.seal_with([KEY])
    log.append(_entry())
    stranger = ActivityLog(path, retention="1y")
    stranger.seal_with([OTHER_KEY])
    assert stranger.read() == []


def test_the_live_feed_reads_sealed_lines(tmp_path):
    log = ActivityLog(str(tmp_path / "a.jsonl"), retention="1y")
    log.seal_with([KEY])
    log.append(_entry())
    _, cursor = log.snapshot(owner_id="usr_a")
    log.append(_entry(tool="list_folders"))
    found, _ = log.read_after(cursor, owner_id="usr_a")
    assert [e.tool for e in found] == ["list_folders"]


def test_the_log_keeps_answers_and_drops_them_with_their_calls(tmp_path):
    log = ActivityLog(str(tmp_path / "a.jsonl"), retention="7d")
    log.seal_with([KEY])
    entry = _entry(ts=time.time() - 8 * 86400)
    assert log.keep_response(entry, Response(text="old answer"))
    assert entry.id
    log.append(entry)
    # Expired: hidden at once, deleted at the next pruning.
    assert log.response(entry.id, "usr_a") is None
    log.prune(force=True)
    assert log.responses.get(entry.id, "usr_a") is None

    fresh = _entry()
    log.keep_response(fresh, Response(text="fresh answer"))
    log.append(fresh)
    assert log.response(fresh.id, "usr_a").text == "fresh answer"
    assert log.response(fresh.id, "usr_b") is None
    assert log.disk_bytes() > (tmp_path / "a.jsonl").stat().st_size

    log.forget_owner("usr_a")
    assert log.response(fresh.id, "usr_a") is None


def test_turning_the_log_off_deletes_the_answers(tmp_path):
    log = ActivityLog(str(tmp_path / "a.jsonl"), retention="7d")
    log.seal_with([KEY])
    entry = _entry()
    log.keep_response(entry, Response(text="answer"))
    log.append(entry)
    assert (tmp_path / "a_responses.db").exists()
    log.set_retention("off")
    assert not (tmp_path / "a_responses.db").exists()
    assert not log.keeps_responses
    assert log.response(entry.id, "usr_a") is None


def test_an_unsealed_log_keeps_no_answer(tmp_path):
    log = ActivityLog(str(tmp_path / "a.jsonl"), retention="7d")
    entry = _entry()
    assert not log.keep_response(entry, Response(text="answer"))
    assert entry.id == ""


# --- through the gateway ----------------------------------------------------------


@pytest.fixture
def sealed_log(activity_log):
    activity_log.seal_with([KEY])
    return activity_log


def _attachment(imap_server) -> int:
    message = EmailMessage()
    message["From"] = "a@example.test"
    message["Subject"] = "Scan"
    message.set_content("See the file.")
    message.add_attachment(
        b"%PDF-1.4 private bytes " + os.urandom(64),
        maintype="application", subtype="pdf", filename="scan.pdf",
    )
    return imap_server.state.folders["INBOX"].add(message.as_bytes())


async def test_a_call_opens_on_its_answer(client, connection, sealed_log, monkeypatch):
    await _run_tools(client, connection, [("list_folders", {})])
    entry = sealed_log.read(owner_id=OWNER)[0]
    assert entry.id

    monkeypatch.setattr(web, "_uid", lambda request: OWNER)
    page = (await client.get("/logs")).text
    assert f'data-response="/logs/response?id={entry.id}"' in page

    piece = await client.get("/logs/response", params={"id": entry.id, "fragment": "1"})
    assert piece.status_code == 200
    assert piece.headers["cache-control"] == "no-store"
    assert "INBOX" in piece.json()["html"]

    alone = await client.get("/logs/response", params={"id": entry.id})
    assert alone.status_code == 200 and "INBOX" in alone.text and "Response" in alone.text


async def test_another_user_cannot_open_an_answer(client, connection, sealed_log, monkeypatch):
    await _run_tools(client, connection, [("list_folders", {})])
    entry = sealed_log.read(owner_id=OWNER)[0]
    monkeypatch.setattr(web, "_uid", lambda request: "usr_intruder")
    piece = await client.get("/logs/response", params={"id": entry.id, "fragment": "1"})
    assert piece.status_code == 404
    assert "INBOX" not in piece.text
    assert "Response not kept." in piece.json()["html"]


async def test_answers_need_a_session(client):
    assert (await client.get("/logs/response", params={"id": "x"})).status_code == 303
    piece = await client.get("/logs/response", params={"id": "x", "fragment": "1"})
    assert piece.status_code == 401


async def test_an_attachment_is_never_kept(
    client, connection, sealed_log, imap_server, monkeypatch
):
    uid = _attachment(imap_server)
    await _run_tools(
        client, connection, [("get_attachment", {"uid": uid, "part_id": "2", "raw": True})]
    )
    entry = sealed_log.read(owner_id=OWNER)[0]
    kept = sealed_log.response(entry.id, OWNER)
    assert kept.text.startswith("scan.pdf (application/pdf,")
    assert kept.file_left_out
    monkeypatch.setattr(web, "_uid", lambda request: OWNER)
    html = (await client.get(
        "/logs/response", params={"id": entry.id, "fragment": "1"})).json()["html"]
    assert "File content not kept." in html
    assert "base64:" in html and "JVBER" not in html  # no byte of the file


async def test_the_answer_is_escaped(client, connection, sealed_log, monkeypatch):
    entry = ActivityEntry(ts=time.time(), tool="x", owner_id=OWNER)
    sealed_log.keep_response(entry, Response(text='<script>alert("x")</script>'))
    sealed_log.append(entry)
    monkeypatch.setattr(web, "_uid", lambda request: OWNER)
    html = (await client.get(
        "/logs/response", params={"id": entry.id, "fragment": "1"})).json()["html"]
    assert "<script>" not in html and "&lt;script&gt;" in html


async def test_calls_logged_before_keep_no_answer_slot(
    client, connection, activity_log, monkeypatch
):
    await _run_tools(client, connection, [("list_folders", {})])
    assert activity_log.read(owner_id=OWNER)[0].id == ""
    monkeypatch.setattr(web, "_uid", lambda request: OWNER)
    assert "data-response=" not in (await client.get("/logs")).text


def test_a_broken_answer_never_breaks_the_log(tmp_path, monkeypatch):
    log = ActivityLog(str(tmp_path / "a.jsonl"), retention="7d")
    log.seal_with([KEY])
    monkeypatch.setattr(server, "ACTIVITY", log)

    def boom(*args, **kwargs):
        raise RuntimeError("odd shape")

    monkeypatch.setattr(responses, "capture", boom)
    server._record(_entry(), _text("x"))
    [entry] = log.read()
    assert entry.id == ""
