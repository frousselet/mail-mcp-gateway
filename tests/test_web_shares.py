"""Attaching, changing and removing a file share in the web UI."""

from __future__ import annotations

import httpx
import pytest
from asgi_lifespan import LifespanManager
from conftest import FormClient
from fake_webdav import FakeWebDav
from test_web_calendar import _new_connector

from mail_mcp import server, web
from mail_mcp.smb_client import LocalBackend, SmbClient, SmbError
from mail_mcp.webdav_client import WebDavBackend

USER_ID = "usr_shares"
PASSWORD = "S3cret-pass"


@pytest.fixture
def file_server(monkeypatch, tmp_path):
    """The server the administrator listed, standing on a folder of the disk:
    it takes one password, and knows the shares "docs" and "photos"."""
    monkeypatch.setenv("MAIL_SMB_HOSTS", "nas.test, 192.168.1.20")
    for name in ("docs", "photos"):
        (tmp_path / name).mkdir()
    (tmp_path / "docs" / "hello.txt").write_text("Bonjour")

    class Server(LocalBackend):
        def check(self):
            if self.account.secret != PASSWORD:
                raise SmbError("The file server nas.test refused the username or the password.")
            if not (tmp_path / self.account.share).is_dir():
                raise SmbError(f"nas.test has no share named {self.account.share!r}.")
            return super().check()

    dav = FakeWebDav(tmp_path, password=PASSWORD)

    def factory(account):
        if account.protocol == "webdav":
            return SmbClient(account, backend=WebDavBackend(account, transport=dav.transport()))
        return SmbClient(account, backend=Server(tmp_path / account.share, account))

    monkeypatch.setattr(web, "SmbClient", factory)
    return tmp_path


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
    form = {
        "host": "nas.test", "share": "docs", "folder": "", "username": "mmg",
        "secret": PASSWORD, "read_only": "on",
    }
    form.update(overrides)
    return {key: value for key, value in form.items() if value is not None}


async def _attached(client, **overrides) -> tuple[str, str]:
    connection_id = await _new_connector(client, "Fichiers")
    response = await client.post(f"/connections/{connection_id}/shares", data=_form(**overrides))
    assert response.status_code == 303, response.text
    assert response.headers["location"] == f"/connectors/{connection_id}?notice=share_added"
    share = server.STORE.get_connection(connection_id).shares[0]
    return connection_id, share.account_id


async def test_no_listed_server_means_webdav_alone(client, file_server, monkeypatch):
    monkeypatch.delenv("MAIL_SMB_HOSTS", raising=False)
    connection_id = await _new_connector(client, "Fichiers")
    page = await client.get(f"/connectors/{connection_id}")
    assert f'href="/connections/{connection_id}/shares"' in page.text
    form = await client.get(f"/connections/{connection_id}/shares")
    assert '<input type="hidden" name="protocol" value="webdav">' in form.text
    assert 'name="url"' in form.text
    assert 'name="host"' not in form.text
    smb = await client.post(f"/connections/{connection_id}/shares", data=_form())
    assert smb.status_code == 400
    assert "Pick a server from the list." in smb.text


async def test_a_webdav_share_is_attached(client, file_server):
    connection_id = await _new_connector(client, "Cloud")
    form = await client.get(f"/connections/{connection_id}/shares")
    assert 'id="protocol_smb" name="protocol" value="smb" checked' in form.text
    assert 'id="protocol_webdav" name="protocol" value="webdav"' in form.text
    data = {"protocol": "webdav", "url": "https://cloud.test/dav/docs/", "folder": "",
            "username": "mmg", "secret": PASSWORD}
    wrong = await client.post(f"/connections/{connection_id}/shares",
                              data={**data, "secret": "nope"})
    assert wrong.status_code == 400 and "refused the username" in wrong.text
    assert 'id="protocol_webdav" name="protocol" value="webdav" checked' in wrong.text
    no_url = await client.post(f"/connections/{connection_id}/shares", data={**data, "url": ""})
    assert "starting with https://" in no_url.text
    response = await client.post(f"/connections/{connection_id}/shares", data=data)
    assert response.status_code == 303, response.text
    share = server.STORE.get_connection(connection_id).shares[0]
    assert (share.protocol, share.address, share.host) == (
        "webdav", "https://cloud.test/dav/docs", "cloud.test"
    )
    page = await client.get(f"/connectors/{connection_id}")
    assert "https://cloud.test/dav/docs" in page.text
    edit = await client.get(
        f"/shares/edit?connection_id={connection_id}&share_id={share.account_id}"
    )
    assert 'value="https://cloud.test/dav/docs"' in edit.text
    tested = (await client.post("/test-share", json={**data, "connection_id": connection_id})).json()
    assert tested == {"ok": True, "message": "Connected. Files and folders found: 1."}


async def test_the_form_offers_the_listed_servers(client, file_server):
    connection_id = await _new_connector(client, "Fichiers")
    page = await client.get(f"/connectors/{connection_id}")
    assert f'href="/connections/{connection_id}/shares"' in page.text
    form = await client.get(f"/connections/{connection_id}/shares")
    assert form.status_code == 200
    assert '<option value="nas.test" selected>nas.test</option>' in form.text
    assert '<option value="192.168.1.20">192.168.1.20</option>' in form.text
    assert 'data-action="test-share"' in form.text


async def test_a_share_is_attached_and_listed(client, file_server):
    connection_id, share_id = await _attached(client)
    share = server.STORE.get_connection(connection_id).shares[0]
    assert (share.address, share.read_only, share.secret) == (
        "smb://nas.test/docs", True, PASSWORD
    )
    record = server.STORE._data["connections"][connection_id]["shares"][share_id]
    assert "secret" not in record and PASSWORD not in str(record)
    page = await client.get(f"/connectors/{connection_id}")
    assert "smb://nas.test/docs" in page.text
    assert "Read only" in page.text
    assert "Add a share" in page.text
    assert PASSWORD not in page.text


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"secret": "wrong"}, "refused the username or the password"),
        ({"share": "music"}, "has no share named"),
        ({"host": "elsewhere.test"}, "Pick a server from the list."),
        ({"secret": ""}, "A password is required."),
        ({"folder": "../.."}, "goes up"),
    ],
)
async def test_a_share_that_does_not_open_is_not_saved(client, file_server, overrides, message):
    connection_id = await _new_connector(client, "Fichiers")
    response = await client.post(
        f"/connections/{connection_id}/shares", data=_form(**overrides)
    )
    assert response.status_code == 400
    assert message in response.text
    assert "The share was not saved." in response.text
    assert server.STORE.get_connection(connection_id).shares == []


async def test_edit_keeps_the_password_and_remove_asks_first(client, file_server):
    connection_id, share_id = await _attached(client)
    page = await client.get(f"/shares/edit?connection_id={connection_id}&share_id={share_id}")
    assert "Edit a share" in page.text
    assert 'value="docs"' in page.text
    assert PASSWORD not in page.text

    response = await client.post(
        "/shares/update",
        data={**_form(secret="", read_only=None, share="photos"),
              "connection_id": connection_id, "share_id": share_id},
    )
    assert response.status_code == 303, response.text
    share = server.STORE.get_connection(connection_id).shares[0]
    assert (share.share, share.read_only, share.secret) == ("photos", False, PASSWORD)

    refused = await client.post(
        "/shares/update",
        data={**_form(secret="wrong"), "connection_id": connection_id, "share_id": share_id},
    )
    assert refused.status_code == 400
    assert "Nothing was changed." in refused.text
    assert server.STORE.get_connection(connection_id).shares[0].secret == PASSWORD

    confirm = await client.get(f"/shares/remove?connection_id={connection_id}&share_id={share_id}")
    assert "Remove share" in confirm.text
    response = await client.post(
        "/shares/delete",
        data={"connection_id": connection_id, "share_id": share_id, "confirm": "yes"},
    )
    assert response.status_code == 303
    assert server.STORE.get_connection(connection_id).shares == []


async def test_another_users_share_stays_out_of_reach(client, file_server, monkeypatch):
    connection_id, share_id = await _attached(client)
    monkeypatch.setattr(web, "_uid", lambda request: "usr_someone_else")
    page = await client.get(f"/shares/edit?connection_id={connection_id}&share_id={share_id}")
    assert "That connector no longer exists." in page.text
    await client.post(
        "/shares/delete",
        data={"connection_id": connection_id, "share_id": share_id, "confirm": "yes"},
    )
    assert len(server.STORE.get_connection(connection_id).shares) == 1


async def test_the_test_button_checks_without_saving(client, file_server):
    connection_id = await _new_connector(client, "Fichiers")
    payload = {**_form(), "connection_id": connection_id}
    result = (await client.post("/test-share", json=payload)).json()
    assert result == {"ok": True, "message": "Connected. Files and folders found: 1."}
    wrong = (await client.post("/test-share", json={**payload, "secret": "x"})).json()
    assert wrong["ok"] is False and "refused" in wrong["message"]
    unlisted = (await client.post("/test-share", json={**payload, "host": "other"})).json()
    assert unlisted == {"ok": False, "message": "Pick a server from the list."}
    assert server.STORE.get_connection(connection_id).shares == []


async def test_an_edited_share_is_tested_with_its_stored_password(client, file_server):
    connection_id, share_id = await _attached(client)
    payload = {**_form(secret=""), "connection_id": connection_id, "share_id": share_id}
    result = (await client.post("/test-share", json=payload)).json()
    assert result["ok"] is True


async def test_the_index_of_a_share_is_turned_on_in_its_form(client, file_server):
    connection_id = await _new_connector(client, "Fichiers")
    form = await client.get(f"/connections/{connection_id}/shares")
    assert "File indexing" in form.text and 'name="index"' in form.text
    assert 'id="index_ocr_label"' in form.text and 'id="index_semantic_label"' in form.text
    # OCR without the index: not kept.
    response = await client.post(
        f"/connections/{connection_id}/shares", data=_form(index_ocr="on")
    )
    assert response.status_code == 303, response.text
    share = server.STORE.get_connection(connection_id).shares[0]
    assert (share.index, share.index_ocr, share.index_semantic) == (False, False, False)

    response = await client.post(
        "/shares/update",
        data={**_form(secret="", index="on", index_ocr="on", index_semantic="on"),
              "connection_id": connection_id, "share_id": share.account_id},
    )
    assert response.status_code == 303, response.text
    share = server.STORE.get_connection(connection_id).shares[0]
    assert (share.index, share.index_ocr, share.index_semantic) == (True, True, True)
    record = server.STORE._data["connections"][connection_id]["shares"][share.account_id]
    assert record["index"] is True
    page = await client.get(
        f"/shares/edit?connection_id={connection_id}&share_id={share.account_id}"
    )
    # The edit form shows every switch as it was saved.
    for name in ("read_only", "index", "index_ocr", "index_semantic"):
        assert f'id="{name}" name="{name}" value="1" checked>' in page.text, name


async def test_the_exclusions_are_set_in_the_form(client, file_server):
    connection_id = await _new_connector(client, "Maison")
    form = await client.get(f"/connections/{connection_id}/shares")
    assert 'name="exclude"' in form.text and ".*\nid_rsa*" in form.text
    _, share_id = await _attached(client, exclude=".*\n*.kdbx\nDocuments/Impôts")
    connection_id = next(
        c.connection_id for c in server.STORE.list_connections()
        if any(s.account_id == share_id for s in c.shares)
    )
    share = server.STORE.get_connection(connection_id).shares[0]
    assert share.exclude == [".*", "*.kdbx", "Documents/Impôts"]
    edit = await client.get(f"/shares/edit?connection_id={connection_id}&share_id={share_id}")
    assert ".*\n*.kdbx\nDocuments/Impôts</textarea>" in edit.text
    # Without the field (an older form), a new share keeps the default list.
    _, other = await _attached(client)
    kept = next(s for c in server.STORE.list_connections() for s in c.shares
                if s.account_id == other)
    assert kept.exclude[:1] == [".*"]
