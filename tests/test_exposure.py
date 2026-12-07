"""What has to hold before the gateway is exposed to the internet.

Three things: sign-up closes once the owner has an account, the encryption key
does not sit next to the secrets it protects, and the public address comes from
the configuration, never from a request.
"""

from __future__ import annotations

import base64
import hashlib
import stat

import httpx
import pytest
from asgi_lifespan import LifespanManager
from conftest import FormClient
from cryptography.fernet import Fernet, InvalidToken

from mail_mcp import server, web
from mail_mcp.config import ConfigError
from mail_mcp.store import ConnectionStore, StoreKeyError


@pytest.fixture(autouse=True)
def _fresh_invite_budget():
    web._invite_failures.clear()
    yield
    web._invite_failures.clear()


@pytest.fixture
async def anonymous(monkeypatch):
    """A browser that is not signed in."""
    monkeypatch.setattr(web, "_uid", lambda request: None)
    async with LifespanManager(web.build_app()) as manager, FormClient(
        transport=httpx.ASGITransport(app=manager.app),
        base_url="https://gateway.test",
        follow_redirects=False,
    ) as http:
        yield http


def _owner_exists(monkeypatch, exists: bool) -> None:
    monkeypatch.setattr(server.STORE, "has_user", lambda: exists)


# --- 1. sign-up ------------------------------------------------------------------


async def test_the_first_visitor_can_create_the_owner_account(anonymous, monkeypatch):
    _owner_exists(monkeypatch, False)
    assert (await anonymous.get("/register")).status_code == 200
    response = await anonymous.post(
        "/webauthn/register/begin", json={"email": "owner@first.test"}
    )
    assert response.status_code == 200, response.text
    assert "challenge" in response.json()


async def test_sign_up_closes_once_the_owner_has_an_account(anonymous, monkeypatch):
    _owner_exists(monkeypatch, True)
    monkeypatch.delenv("MAIL_OPEN_REGISTRATION", raising=False)

    page = await anonymous.get("/register")
    assert page.status_code == 403
    assert "Sign-up is closed" in page.text

    response = await anonymous.post(
        "/webauthn/register/begin", json={"email": "stranger@example.test"}
    )
    assert response.status_code == 403
    assert "Sign-up is closed" in response.json()["error"]

    login = await anonymous.get("/login")
    assert 'href="/register"' not in login.text


async def test_a_ceremony_begun_before_the_owner_signed_up_cannot_finish(
    anonymous, monkeypatch
):
    _owner_exists(monkeypatch, False)
    begun = await anonymous.post(
        "/webauthn/register/begin", json={"email": "racer@example.test"}
    )
    assert begun.status_code == 200

    _owner_exists(monkeypatch, True)
    response = await anonymous.post(
        "/webauthn/register/complete", json={"credential": {}}
    )
    assert response.status_code == 403
    assert "Sign-up is closed" in response.json()["error"]


async def test_the_operator_can_open_sign_up_to_others(anonymous, monkeypatch):
    _owner_exists(monkeypatch, True)
    monkeypatch.setenv("MAIL_OPEN_REGISTRATION", "1")
    assert (await anonymous.get("/register")).status_code == 200
    response = await anonymous.post(
        "/webauthn/register/begin", json={"email": "colleague@example.test"}
    )
    assert response.status_code == 200, response.text


async def test_wrong_invite_codes_lock_the_source_out(anonymous, monkeypatch):
    _owner_exists(monkeypatch, False)
    monkeypatch.setenv("MAIL_ONBOARD_CODE", "correct-horse")

    for _ in range(web.INVITE_FAILURES_ALLOWED):
        response = await anonymous.post(
            "/webauthn/register/begin",
            json={"email": "guess@example.test", "code": "wrong"},
        )
        assert response.status_code == 403

    # Even the right code waits now: guessing cannot go on.
    response = await anonymous.post(
        "/webauthn/register/begin",
        json={"email": "guess@example.test", "code": "correct-horse"},
    )
    assert response.status_code == 429


async def test_the_right_invite_code_is_accepted(anonymous, monkeypatch):
    _owner_exists(monkeypatch, False)
    monkeypatch.setenv("MAIL_ONBOARD_CODE", "correct-horse")
    response = await anonymous.post(
        "/webauthn/register/begin",
        json={"email": "invited@example.test", "code": "correct-horse"},
    )
    assert response.status_code == 200, response.text


def test_the_invite_code_is_compared_in_constant_time(monkeypatch):
    monkeypatch.setenv("MAIL_ONBOARD_CODE", "correct-horse")
    seen = []
    real = web.hmac.compare_digest

    def spy(a, b):
        seen.append((a, b))
        return real(a, b)

    monkeypatch.setattr(web.hmac, "compare_digest", spy)
    assert web._invite_check("ip:test", "correct-horse") == ""
    assert seen, "the invite code was not compared with hmac.compare_digest"


async def test_the_dashboard_warns_only_when_strangers_can_sign_up(monkeypatch):
    _owner_exists(monkeypatch, True)
    monkeypatch.delenv("MAIL_ONBOARD_CODE", raising=False)
    monkeypatch.delenv("MAIL_OPEN_REGISTRATION", raising=False)
    assert web._signup_open_to_anyone(server.STORE) is False
    monkeypatch.setenv("MAIL_OPEN_REGISTRATION", "1")
    assert web._signup_open_to_anyone(server.STORE) is True
    monkeypatch.setenv("MAIL_ONBOARD_CODE", "correct-horse")
    assert web._signup_open_to_anyone(server.STORE) is False


# --- 2. the encryption key ----------------------------------------------------------


def _paths(tmp_path):
    data = tmp_path / "data"
    keys = tmp_path / "keys"
    return data / "store.json", keys / "secret.key"


async def test_the_key_is_created_where_the_key_file_setting_says(tmp_path, monkeypatch):
    store_file, key_file = _paths(tmp_path)
    monkeypatch.delenv("MAIL_SECRET_KEY", raising=False)
    monkeypatch.setenv("MAIL_SECRET_KEY_FILE", str(key_file))

    store = ConnectionStore(str(store_file))
    connection = await store.create_connection(owner_id="usr_1", label="Work")

    assert key_file.exists()
    assert stat.S_IMODE(key_file.stat().st_mode) == 0o600
    assert not (store_file.parent / "secret.key").exists()
    reopened = ConnectionStore(str(store_file))
    assert reopened.get_connection(connection.connection_id).client_secret == (
        connection.client_secret
    )


async def test_a_key_left_on_the_data_volume_is_moved_out(tmp_path, monkeypatch):
    store_file, key_file = _paths(tmp_path)
    monkeypatch.delenv("MAIL_SECRET_KEY", raising=False)
    monkeypatch.delenv("MAIL_SECRET_KEY_FILE", raising=False)
    old = ConnectionStore(str(store_file))
    connection = await old.create_connection(owner_id="usr_1", label="Work")
    legacy = store_file.parent / "secret.key"
    old_key = legacy.read_bytes().strip()

    monkeypatch.setenv("MAIL_SECRET_KEY_FILE", str(key_file))
    moved = ConnectionStore(str(store_file))

    assert not legacy.exists(), "the key is still next to the secrets"
    assert key_file.read_bytes().strip() == old_key
    assert moved.get_connection(connection.connection_id).client_secret == (
        connection.client_secret
    )


async def test_a_lost_key_file_stops_the_start_instead_of_losing_secrets(
    tmp_path, monkeypatch
):
    store_file, key_file = _paths(tmp_path)
    monkeypatch.delenv("MAIL_SECRET_KEY", raising=False)
    monkeypatch.setenv("MAIL_SECRET_KEY_FILE", str(key_file))
    store = ConnectionStore(str(store_file))
    await store.create_connection(owner_id="usr_1", label="Work")

    key_file.unlink()
    with pytest.raises(StoreKeyError, match="does not exist"):
        ConnectionStore(str(store_file))


async def test_a_key_file_pointing_at_the_old_place_is_kept(tmp_path, monkeypatch):
    store_file, _ = _paths(tmp_path)
    monkeypatch.delenv("MAIL_SECRET_KEY", raising=False)
    monkeypatch.delenv("MAIL_SECRET_KEY_FILE", raising=False)
    old = ConnectionStore(str(store_file))
    connection = await old.create_connection(owner_id="usr_1", label="Work")

    legacy = store_file.parent / "secret.key"
    monkeypatch.setenv("MAIL_SECRET_KEY_FILE", str(legacy))
    same = ConnectionStore(str(store_file))
    assert legacy.exists()
    assert same.get_connection(connection.connection_id).client_secret == (
        connection.client_secret
    )


async def test_a_passphrase_goes_through_scrypt_and_old_secrets_are_resealed(
    tmp_path, monkeypatch
):
    store_file, _ = _paths(tmp_path)
    passphrase = "correct horse battery staple"
    sha256_key = base64.urlsafe_b64encode(hashlib.sha256(passphrase.encode()).digest())
    monkeypatch.delenv("MAIL_SECRET_KEY_FILE", raising=False)

    # What an earlier release did with that passphrase: a bare SHA-256.
    monkeypatch.setenv("MAIL_SECRET_KEY", sha256_key.decode())
    old = ConnectionStore(str(store_file))
    connection = await old.create_connection(owner_id="usr_1", label="Work")

    monkeypatch.setenv("MAIL_SECRET_KEY", passphrase)
    upgraded = ConnectionStore(str(store_file))
    assert upgraded.get_connection(connection.connection_id).client_secret == (
        connection.client_secret
    )

    import json

    record = json.loads(store_file.read_text())["connections"][connection.connection_id]
    with pytest.raises(InvalidToken):
        Fernet(sha256_key).decrypt(record["client_secret_enc"].encode())


def test_the_cookie_key_is_never_the_encryption_key(monkeypatch):
    raw = Fernet.generate_key().decode()
    monkeypatch.setenv("MAIL_SECRET_KEY", raw)
    assert web._session_secret() != raw


# --- 3. the public address -------------------------------------------------------


def test_the_gateway_refuses_to_start_without_its_public_address(monkeypatch):
    monkeypatch.delenv("MAIL_PUBLIC_URL", raising=False)
    with pytest.raises(ConfigError, match="MAIL_PUBLIC_URL is not set"):
        web.build_app()


def test_a_refused_start_writes_nothing(tmp_path, monkeypatch):
    """The check comes before the store, so no key is left behind on the volume."""
    monkeypatch.delenv("MAIL_PUBLIC_URL", raising=False)
    monkeypatch.delenv("MAIL_SECRET_KEY", raising=False)
    monkeypatch.delenv("MAIL_SECRET_KEY_FILE", raising=False)
    monkeypatch.setenv("MAIL_STORE", str(tmp_path / "store.json"))
    with pytest.raises(ConfigError):
        server._build_mcp()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "value",
    ["mail.example.org", "ftp://mail.example.org", "https://mail.example.org/mcp",
     "https://user:pw@mail.example.org"],
)
def test_a_public_address_that_is_not_an_origin_is_refused(monkeypatch, value):
    monkeypatch.setenv("MAIL_PUBLIC_URL", value)
    with pytest.raises(ConfigError):
        web.build_app()


async def test_a_forged_forwarded_host_changes_nothing(anonymous):
    forged = {"X-Forwarded-Host": "evil.example", "X-Forwarded-Proto": "https"}
    metadata = await anonymous.get("/.well-known/oauth-authorization-server", headers=forged)
    assert metadata.json()["issuer"] == "https://gateway.test"
    resource = await anonymous.get("/.well-known/oauth-protected-resource", headers=forged)
    assert resource.json()["resource"] == "https://gateway.test/mcp"


async def test_a_post_from_the_forged_origin_is_refused(monkeypatch):
    monkeypatch.setattr(web, "_uid", lambda request: "usr_exposure")
    async with LifespanManager(web.build_app()) as manager, FormClient(
        transport=httpx.ASGITransport(app=manager.app),
        base_url="https://gateway.test",
        follow_redirects=False,
    ) as http:
        response = await http.post(
            "/connections/new",
            data={"label": "Forged"},
            headers={"Origin": "https://evil.example", "X-Forwarded-Host": "evil.example"},
        )
    assert response.status_code == 403


# --- passkeys verify the person ---------------------------------------------------


async def test_passkeys_must_verify_the_person(anonymous, monkeypatch):
    """A tap on a security key is not enough: PIN, fingerprint or face is required."""
    _owner_exists(monkeypatch, False)
    begin = await anonymous.post(
        "/webauthn/register/begin", json={"email": "owner@first.test"}
    )
    assert begin.json()["authenticatorSelection"]["userVerification"] == "required"

    seen = {}

    def verify(**kwargs):
        seen.update(kwargs)
        raise ValueError("stop here")

    monkeypatch.setattr(web, "verify_registration_response", verify)
    await anonymous.post("/webauthn/register/complete", json={"credential": {}})
    assert seen.get("require_user_verification") is True

    _owner_exists(monkeypatch, True)
    login = await anonymous.post("/webauthn/login/begin", json={})
    assert login.json()["userVerification"] == "required"

    seen.clear()
    monkeypatch.setattr(web, "verify_authentication_response", verify)
    monkeypatch.setattr(
        server.STORE,
        "get_credential",
        lambda credential_id: {"user_id": "usr_x", "public_key": "AAAA", "sign_count": 0},
    )
    await anonymous.post("/webauthn/login/complete", json={"credential": {"id": "abc"}})
    assert seen.get("require_user_verification") is True
