"""The encrypted store: connections, mailboxes, secrets, OAuth records."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from mail_mcp.accounts import MailAccount
from mail_mcp.store import ConnectionStore, OAuthCode, OAuthTokenRecord, StoreAccessError


def _account(address: str = "ada@example.test") -> MailAccount:
    return MailAccount(
        address=address,
        imap_host="imap.example.test",
        smtp_host="smtp.example.test",
        secret="hunter2",
    )


@pytest.fixture
def store(store_path) -> ConnectionStore:
    return ConnectionStore(store_path)


async def test_connection_round_trip(store, store_path):
    connection = await store.create_connection(owner_id="usr_1", label="Work")
    assert connection.client_id.startswith("mail_")
    assert len(connection.client_secret) > 20

    found = store.get_connection_by_client_id(connection.client_id)
    assert found is not None
    assert found.client_secret == connection.client_secret
    assert found.label == "Work"

    # Secrets must not be readable in the file.
    raw = json.loads(Path(store_path).read_text())
    record = raw["connections"][connection.connection_id]
    assert connection.client_secret not in json.dumps(raw)
    assert record["client_secret_enc"] != connection.client_secret


async def test_mailbox_secrets_are_encrypted_at_rest(store, store_path):
    connection = await store.create_connection(owner_id="usr_1", label="Work")
    await store.add_account(connection.connection_id, _account(), owner_id="usr_1")

    assert "hunter2" not in Path(store_path).read_text()
    reloaded = store.get_connection(connection.connection_id)
    assert reloaded.accounts[0].secret == "hunter2"
    assert reloaded.default_account_id == reloaded.accounts[0].account_id


async def test_several_mailboxes_per_connection(store):
    connection = await store.create_connection(owner_id="usr_1", label="All mail")
    first = await store.add_account(
        connection.connection_id, _account("one@example.test"), owner_id="usr_1"
    )
    second = await store.add_account(
        connection.connection_id, _account("two@example.test"), owner_id="usr_1"
    )
    reloaded = store.get_connection(connection.connection_id)
    assert [a.address for a in reloaded.accounts] == [
        "one@example.test",
        "two@example.test",
    ]
    assert reloaded.default_account_id == first.account_id

    await store.set_default_account(
        connection.connection_id, second.account_id, owner_id="usr_1"
    )
    assert store.get_connection(connection.connection_id).default_account_id == (
        second.account_id
    )


async def test_revision_changes_when_mailboxes_change(store):
    connection = await store.create_connection(owner_id="usr_1", label="Work")
    before = store.get_connection(connection.connection_id).revision
    await store.add_account(connection.connection_id, _account(), owner_id="usr_1")
    assert store.get_connection(connection.connection_id).revision > before


async def test_owner_isolation(store):
    mine = await store.create_connection(owner_id="usr_1", label="Mine")
    await store.create_connection(owner_id="usr_2", label="Theirs")

    assert [c.label for c in store.list_connections(owner_id="usr_1")] == ["Mine"]
    # Another user cannot delete or edit it.
    assert await store.delete_connection(mine.connection_id, owner_id="usr_2") is False
    assert await store.add_account(
        mine.connection_id, _account(), owner_id="usr_2"
    ) is None
    assert store.get_connection(mine.connection_id) is not None


async def test_rotate_secret_invalidates_tokens(store):
    connection = await store.create_connection(owner_id="usr_1", label="Work")
    await store.save_token(
        OAuthTokenRecord(
            token="at_x", client_id=connection.client_id, expires_at=time.time() + 60
        )
    )
    assert store.get_token("at_x") is not None

    new_secret = await store.rotate_client_secret(connection.connection_id, "usr_1")
    assert new_secret != connection.client_secret
    assert store.get_token("at_x") is None
    assert store.get_connection(connection.connection_id).client_secret == new_secret


async def test_deleting_a_connection_revokes_its_tokens(store):
    connection = await store.create_connection(owner_id="usr_1", label="Work")
    await store.save_token(
        OAuthTokenRecord(
            token="at_y", client_id=connection.client_id, expires_at=time.time() + 60
        )
    )
    await store.delete_connection(connection.connection_id, owner_id="usr_1")
    assert store.get_token("at_y") is None
    assert store.get_connection_by_client_id(connection.client_id) is None


async def test_tokens_and_codes_are_stored_hashed(store, store_path):
    await store.save_code(
        OAuthCode(
            code="code_secret",
            client_id="mail_x",
            redirect_uri="https://claude.ai/cb",
            code_challenge="abc",
            expires_at=time.time() + 60,
        )
    )
    await store.save_token(
        OAuthTokenRecord(token="at_secret", client_id="mail_x", expires_at=time.time() + 60),
        refresh_token="rt_secret",
    )
    contents = Path(store_path).read_text()
    for secret in ("code_secret", "at_secret", "rt_secret"):
        assert secret not in contents
    assert store.get_code("code_secret") is not None
    assert store.get_token("at_secret").client_id == "mail_x"
    assert store.get_refresh_access_hash("rt_secret") is not None

    await store.revoke("at_secret")
    assert store.get_token("at_secret") is None
    assert store.get_refresh_access_hash("rt_secret") is None


async def test_purge_expired(store):
    await store.save_token(
        OAuthTokenRecord(token="at_old", client_id="mail_x", expires_at=time.time() - 1)
    )
    await store.save_token(
        OAuthTokenRecord(token="at_new", client_id="mail_x", expires_at=time.time() + 600)
    )
    assert await store.purge_expired() == 1
    assert store.get_token("at_new") is not None


async def test_store_survives_a_reload(store, store_path):
    connection = await store.create_connection(owner_id="usr_1", label="Work")
    await store.add_account(connection.connection_id, _account(), owner_id="usr_1")

    reopened = ConnectionStore(store_path)
    reloaded = reopened.get_connection_by_client_id(connection.client_id)
    assert reloaded is not None
    assert reloaded.accounts[0].secret == "hunter2"
    assert reloaded.client_secret == connection.client_secret


async def test_a_refresh_token_outlives_its_access_token(store):
    connection = await store.create_connection(owner_id="usr_1", label="Work")
    await store.save_token(
        OAuthTokenRecord(
            token="at_1", client_id=connection.client_id, scopes=["mail"],
            expires_at=time.time() + 3600,
        ),
        refresh_token="rt_1",
        refresh_expires_at=time.time() + 86400,
    )

    await store.expire_access("at_1")
    assert store.get_token("at_1") is None
    surviving = store.get_refresh("rt_1")
    assert surviving is not None
    assert surviving.client_id == connection.client_id
    assert surviving.scopes == ["mail"]


async def test_revoking_still_takes_the_refresh_token_with_it(store):
    await store.save_token(
        OAuthTokenRecord(token="at_2", client_id="mail_x", expires_at=time.time() + 60),
        refresh_token="rt_2",
    )
    await store.revoke("at_2")
    assert store.get_refresh("rt_2") is None


async def test_an_expired_refresh_token_is_refused(store):
    await store.save_token(
        OAuthTokenRecord(token="at_3", client_id="mail_x", expires_at=time.time() + 60),
        refresh_token="rt_3",
        refresh_expires_at=time.time() - 1,
    )
    assert store.get_refresh("rt_3") is None


async def test_an_unreadable_store_is_kept_rather_than_overwritten(tmp_path):
    path = tmp_path / "store.json"
    path.write_text("{ this is not json")

    store = ConnectionStore(str(path))
    assert store.list_connections() == []

    kept = list(tmp_path.glob("store.json.unreadable-*"))
    assert kept, "the unreadable file must survive for the operator to recover"
    assert kept[0].read_text() == "{ this is not json"

    # And the fresh store writes to the normal path, not over the kept copy.
    await store.create_connection(owner_id="usr_1", label="New")
    assert path.exists()
    assert kept[0].read_text() == "{ this is not json"


@pytest.mark.skipif(not hasattr(os, "getuid") or os.getuid() == 0, reason="root writes anywhere")
@pytest.mark.parametrize("locked", ["folder", "file"])
def test_files_the_gateway_cannot_write_stop_it_untouched(tmp_path, monkeypatch, locked):
    data = tmp_path / "data"
    data.mkdir()
    store_file = data / "mail_connections.json"
    store_file.write_text('{"users": {"usr_1": {}}}')
    monkeypatch.setenv("MAIL_SECRET_KEY_FILE", str(tmp_path / "key" / "secret.key"))
    monkeypatch.delenv("MAIL_SECRET_KEY", raising=False)
    (data if locked == "folder" else store_file).chmod(0o500 if locked == "folder" else 0o200)
    try:
        with pytest.raises(StoreAccessError, match="chown -R"):
            ConnectionStore(str(store_file))
    finally:
        data.chmod(0o700)
        store_file.chmod(0o600)
    assert store_file.read_text() == '{"users": {"usr_1": {}}}'
    assert sorted(p.name for p in data.iterdir()) == ["mail_connections.json"]
    assert not (tmp_path / "key").exists()  # no key made either
