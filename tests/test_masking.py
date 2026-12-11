"""DLP, the other way: what the agent reads through a masking connector has
its one-time codes, sign-in links, card numbers and IBAN masked."""

from __future__ import annotations

import time
from email.message import EmailMessage

import httpx
import pytest
from asgi_lifespan import LifespanManager
from conftest import FormClient
from mcp import Client

from mail_mcp import activity, dlp, extract, server, ui, web
from mail_mcp.accounts import AccountSet
from mail_mcp.activity import ActivityEntry

BANK = """Bonjour,

Votre code de vérification est : 482913.
Réinitialisez votre mot de passe : https://accounts.example.test/reset?token=abc123XYZ.
Notre IBAN : FR76 3000 6000 0112 3456 7890 189, votre carte 4111 1111 1111 1111.
Notre blog : https://example.test/blog/article-1
"""


def test_what_is_masked():
    masked, count = dlp.mask(BANK)
    assert count == 4
    assert "482913" not in masked and "est : ••••••." in masked
    assert "token=abc123XYZ" not in masked and "https://accounts.example.test/••••." in masked
    assert "FR76 •••• 0189" in masked and "6000 0112" not in masked
    assert "•••• 1111" in masked and "4111 1111" not in masked
    assert "https://example.test/blog/article-1" in masked  # an ordinary link stays


@pytest.mark.parametrize(
    "link",
    [
        "https://example.test/login?next=/a",
        "https://example.test/auth/magic/abc",
        "https://example.test/account/verify-email?k=1",
        "https://example.test/mot-de-passe-oublie",
    ],
)
def test_links_that_let_someone_in_are_masked(link):
    masked, count = dlp.mask(f"Cliquez : {link}")
    assert count == 1 and link not in masked


def test_text_without_anything_to_mask_is_left_alone():
    text = "Rendez-vous jeudi à 10:00, salle 4111. Mot de passe : hunter2"
    assert dlp.mask(text) == (text, 0)


@pytest.fixture
def tools(monkeypatch, account, imap_server):
    monkeypatch.setattr(server, "_MULTITENANT", False)
    monkeypatch.setattr(server, "_ENV_ACCOUNTS", AccountSet([account], account.account_id))
    server._ENV_CLIENTS.clear()
    message = EmailMessage()
    message["From"] = "banque@example.test"
    message["To"] = "ada@example.test"
    message["Subject"] = "Connexion"
    message.set_content(BANK)
    uid = imap_server.state.folders["INBOX"].add(message.as_bytes())
    yield uid
    server._ENV_CLIENTS.clear()


async def _read(uid: int) -> str:
    async with Client(server.mcp, mode="legacy") as client:
        result = await client.call_tool("get_message", {"uid": uid})
    return "\n".join(part.text for part in result.content if hasattr(part, "text"))


async def test_a_masking_connector_hides_them_from_the_agent(tools, monkeypatch):
    monkeypatch.setenv("MAIL_MASKING", "1")
    text = await _read(tools)
    assert "482913" not in text and "abc123XYZ" not in text
    assert "FR76 •••• 0189" in text and "•••• 1111" in text


async def test_without_masking_the_agent_reads_everything(tools, monkeypatch):
    monkeypatch.delenv("MAIL_MASKING", raising=False)
    text = await _read(tools)
    assert "482913" in text and "abc123XYZ" in text


async def test_a_resource_is_masked_too(tools, monkeypatch, account):
    monkeypatch.setenv("MAIL_MASKING", "1")
    uri = f"mail://{account.address}/messages/INBOX/{tools}"
    async with Client(server.mcp, mode="legacy") as client:
        result = await client.read_resource(uri)
    text = "\n".join(getattr(item, "text", "") for item in result.contents)
    assert "Connexion" in text and "482913" not in text


# --- what would carry it unmasked -----------------------------------------------------


def _with_file(imap_server, data: bytes, maintype: str, subtype: str, filename: str) -> int:
    message = EmailMessage()
    message["From"] = "banque@example.test"
    message["Subject"] = "Pièce jointe"
    message.set_content("Voir la pièce jointe.")
    message.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename)
    return imap_server.state.folders["INBOX"].add(message.as_bytes())


async def test_the_raw_source_does_not_go_out_when_it_holds_what_is_masked(tools, monkeypatch):
    monkeypatch.setenv("MAIL_MASKING", "1")
    out = await server.get_raw_message(uid=tools)
    assert out.startswith(f"Error: message {tools} holds data this connector masks")
    assert "482913" not in out
    monkeypatch.delenv("MAIL_MASKING")
    assert "482913" in await server.get_raw_message(uid=tools)


async def test_the_raw_source_goes_out_when_there_is_nothing_to_mask(
    tools, monkeypatch, imap_server
):
    monkeypatch.setenv("MAIL_MASKING", "1")
    uid = _with_file(imap_server, b"Rien de secret.", "text", "plain", "note.txt")
    assert "raw source" in await server.get_raw_message(uid=uid)


async def test_a_file_with_a_code_inside_is_caught_in_the_raw_source(
    tools, monkeypatch, imap_server
):
    monkeypatch.setenv("MAIL_MASKING", "1")
    secret = "Votre code de vérification est : 482913".encode()
    uid = _with_file(imap_server, secret, "text", "plain", "code.txt")
    assert (await server.get_raw_message(uid=uid)).startswith("Error:")
    out = await server.get_attachment(uid=uid, part_id="2", raw=True)
    assert out.startswith("Error: code.txt (text/plain") and "masks" in out
    out = await server.get_attachment(uid=uid, part_id="2", raw=False)
    assert "482913" in out  # the text itself: the middleware masks it on its way out


async def test_a_picture_with_a_code_in_it_is_read_not_shown(tools, monkeypatch, imap_server):
    from test_pictures import png

    monkeypatch.setenv("MAIL_MASKING", "1")
    uid = _with_file(imap_server, png(40, 30), "image", "png", "capture.png")
    seen = extract.Reading(text="Code de vérification : 482913", ocr=True, ocr_text=True)
    monkeypatch.setattr(extract, "read_file", lambda *a, **k: seen)
    out = await server.get_attachment(uid=uid, part_id="2")
    assert isinstance(out, str) and "text found by OCR" in out
    assert "holds data this connector masks" in out
    monkeypatch.setattr(extract, "read_file", lambda *a, **k: extract.Reading(ocr=True))
    out = await server.get_attachment(uid=uid, part_id="2")
    assert isinstance(out, list)  # nothing to hide: the picture itself


def test_the_answer_is_masked_in_place_and_counted():
    result = {
        "content": [{"type": "text", "text": "code de vérification 482913"}],
        "structuredContent": {"result": "code de vérification 482913"},
    }
    entry = ActivityEntry(ts=time.time(), tool="get_message")
    activity.start(entry)
    try:
        assert server._mask_result(result) == 2
    finally:
        activity.start(None)
    assert result["content"][0]["text"] == "code de vérification ••••••"
    assert result["structuredContent"]["result"] == "code de vérification ••••••"


# --- the setting -----------------------------------------------------------------------


async def test_a_new_connector_masks_and_an_older_one_does_not():
    store = server.STORE
    user_id = await store.create_user(f"mask-{time.time_ns()}@example.test")
    connection = await store.create_connection(owner_id=user_id, label="Neuf")
    assert connection.masking is True
    record = store._data["connections"][connection.connection_id]
    record.pop("masking")  # as a store written before the setting existed
    assert store.get_connection(connection.connection_id).masking is False
    assert await store.set_masking(connection.connection_id, True, owner_id=user_id)
    assert store.get_connection(connection.connection_id).masking is True
    assert not await store.set_masking(connection.connection_id, False, owner_id="someone")
    await store.delete_connection(connection.connection_id)


def test_the_connector_page_says_whether_it_masks():
    view = {
        "connection_id": "con_1",
        "label": "Work",
        "accounts": [],
        "calendars": [],
        "activity": {},
        "can_send": True,
        "masking": True,
    }
    side = ui._connector_pane(view).split('class="ws-side"', 1)[1]
    assert "Masking" in side and "Active" in side and "Deactivate" in side
    assert 'action="/connections/con_1/masking"' in side and 'name="on" value="0"' in side
    side = ui._connector_pane({**view, "masking": False}).split('class="ws-side"', 1)[1]
    assert "Not active" in side and 'name="on" value="1"' in side


@pytest.fixture
async def web_client(monkeypatch):
    monkeypatch.setattr(web, "_uid", lambda request: "usr_masking")
    async with LifespanManager(web.build_app()) as manager:
        transport = httpx.ASGITransport(app=manager.app)
        async with FormClient(
            transport=transport, base_url="https://gateway.test", follow_redirects=False
        ) as http:
            yield http


async def test_the_owner_turns_masking_off_and_on(web_client, monkeypatch):
    store = server.STORE
    connection = await store.create_connection(owner_id="usr_masking", label="Masque")
    path = f"/connections/{connection.connection_id}/masking"
    response = await web_client.post(path, data={"on": "0"})
    assert response.status_code == 303 and "masking_off" in response.headers["location"]
    assert store.get_connection(connection.connection_id).masking is False
    response = await web_client.post(path, data={"on": "1"})
    assert store.get_connection(connection.connection_id).masking is True
    # Someone else cannot change it.
    monkeypatch.setattr(web, "_uid", lambda request: "usr_someone_else")
    await web_client.post(path, data={"on": "0"})
    assert store.get_connection(connection.connection_id).masking is True
    await store.delete_connection(connection.connection_id)


async def test_a_file_of_a_share_is_held_back_the_same_way(monkeypatch, tmp_path, account):
    from test_shares import _share

    from mail_mcp.shares import ShareSet
    from mail_mcp.smb_client import LocalBackend, SmbClient

    root = tmp_path / "share"
    root.mkdir()
    (root / "iban.txt").write_text("IBAN : FR76 3000 6000 0112 3456 7890 189", encoding="utf-8")
    monkeypatch.setattr(server, "_MULTITENANT", False)
    monkeypatch.setattr(server, "_ENV_ACCOUNTS", AccountSet([account], account.account_id))
    monkeypatch.setattr(server, "_current_share_set", lambda: ShareSet([_share(label="Docs")]))
    monkeypatch.setattr(
        server, "SmbClient", lambda share: SmbClient(share, backend=LocalBackend(root, share))
    )
    monkeypatch.setenv("MAIL_MASKING", "1")
    out = await server.get_file(path="iban.txt", raw=True)
    assert out.startswith("Error: iban.txt") and "holds data this connector masks" in out
    monkeypatch.delenv("MAIL_MASKING")
    assert (await server.get_file(path="iban.txt", raw=True)).startswith("iban.txt")
