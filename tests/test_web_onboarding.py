"""The onboarding path: create a connector, attach a mailbox, see it listed."""

from __future__ import annotations

import re

import httpx
import pytest
from asgi_lifespan import LifespanManager
from conftest import FormClient

from mail_mcp import server, smtp_client, web

USER_ID = "usr_onboarding"


@pytest.fixture
async def client(monkeypatch):
    # Stand in for a signed-in session; passkey verification has its own path.
    monkeypatch.setattr(web, "_uid", lambda request: USER_ID)
    async with LifespanManager(web.build_app()) as manager:
        transport = httpx.ASGITransport(app=manager.app)
        async with FormClient(
            transport=transport,
            base_url="https://gateway.test",
            follow_redirects=False,
        ) as http:
            yield http


@pytest.fixture
def smtp_ok(monkeypatch):
    """The fake IMAP server has no SMTP counterpart; accept SMTP checks."""

    async def fake_check(account):
        return {"ok": True, "host": f"{account.smtp_host}:{account.smtp_port}"}

    monkeypatch.setattr(smtp_client, "check", fake_check)


def _mailbox_form(imap_server, password: str | None = None) -> dict[str, str]:
    return {
        "address": imap_server.state.username,
        "secret": password or imap_server.state.password,
        "imap_host": imap_server.host,
        "imap_port": str(imap_server.port),
        "imap_security": "none",
        "smtp_host": "127.0.0.1",
        "smtp_port": "587",
        "smtp_security": "starttls",
        "auth": "password",
    }


async def _new_connector(client: httpx.AsyncClient, label: str = "Work") -> str:
    """Create a connector and return its id, read back from the redirect.

    The wizard: its name, then a mailbox (skipped here), then its credentials.
    """
    response = await client.post("/connections/new", data={"label": label})
    assert response.status_code == 303, response.text
    location = response.headers["location"]
    connection_id = re.search(r"/connections/([^/?]+)\?step=2$", location).group(1)
    connection = server.STORE.get_connection(connection_id)
    assert connection is not None
    assert connection.label == label

    step2 = await client.get(location)
    assert step2.status_code == 200
    assert 'name="wizard" value="1"' in step2.text
    assert 'aria-label="New connector, step 2 of 3"' in step2.text
    skip = f"/connections/{connection_id}/credentials?fresh=1"
    assert skip in step2.text

    # The credentials page is a plain GET, so a refresh cannot re-create anything.
    page = await client.get(skip)
    assert page.status_code == 200
    assert connection.client_secret in page.text
    assert connection.client_id in page.text
    assert 'aria-label="New connector, step 3 of 3"' in page.text
    return connection_id


async def test_connector_creation_requires_a_name(client):
    response = await client.post("/connections/new", data={"label": "  "})
    assert response.status_code == 400
    assert "Give the connector a name" in response.text


async def test_attach_a_mailbox_and_see_it_listed(client, imap_server, smtp_ok):
    connection_id = await _new_connector(client)

    form = await client.get(f"/connections/{connection_id}")
    assert form.status_code == 200
    assert "Add a mailbox" in form.text

    response = await client.post(
        f"/connections/{connection_id}/mailboxes", data=_mailbox_form(imap_server)
    )
    assert response.status_code == 303, response.text
    assert response.headers["location"] == f"/connectors/{connection_id}?notice=mailbox_added"
    dashboard = await client.get(response.headers["location"])
    assert "Mailbox added" in dashboard.text
    assert imap_server.state.username in dashboard.text

    stored = server.STORE.get_connection(connection_id)
    assert [a.address for a in stored.accounts] == [imap_server.state.username]
    assert stored.default_account_id == stored.accounts[0].account_id


async def test_a_mailbox_that_does_not_connect_is_not_saved(
    client, imap_server, smtp_ok
):
    connection_id = await _new_connector(client)
    response = await client.post(
        f"/connections/{connection_id}/mailboxes",
        data=_mailbox_form(imap_server, password="wrong"),
    )
    assert response.status_code == 400
    assert "login rejected" in response.text.lower()
    # The server's own answer is what tells a wrong password from a blocked sign-in.
    assert "The server answered: [AUTHENTICATIONFAILED] Invalid credentials" in response.text
    assert "was not saved" in response.text
    assert server.STORE.get_connection(connection_id).accounts == []


async def test_incomplete_mailbox_is_refused_before_any_connection(client):
    connection_id = await _new_connector(client)
    response = await client.post(
        f"/connections/{connection_id}/mailboxes",
        data={"address": "not-an-email", "secret": "x"},
    )
    assert response.status_code == 400
    assert "not a valid email address" in response.text


async def test_several_mailboxes_on_one_connector(client, imap_server, smtp_ok):
    connection_id = await _new_connector(client, "All mail")
    first = _mailbox_form(imap_server)
    await client.post(f"/connections/{connection_id}/mailboxes", data=first)

    # The fake server accepts one account; a second entry differs by label only,
    # which is enough to prove two mailboxes coexist on one connector.
    second = dict(first, from_name="Second identity")
    await client.post(f"/connections/{connection_id}/mailboxes", data=second)

    stored = server.STORE.get_connection(connection_id)
    assert len(stored.accounts) == 2
    assert stored.accounts[1].from_name == "Second identity"


async def test_mailbox_removal(client, imap_server, smtp_ok):
    connection_id = await _new_connector(client)
    await client.post(
        f"/connections/{connection_id}/mailboxes", data=_mailbox_form(imap_server)
    )
    account_id = server.STORE.get_connection(connection_id).accounts[0].account_id

    # Removal is confirmed on a real page, not by a confirm() dialog.
    confirmation = await client.get(
        "/mailboxes/remove",
        params={"connection_id": connection_id, "account_id": account_id},
    )
    assert confirmation.status_code == 200
    assert "Remove this mailbox" in confirmation.text
    assert server.STORE.get_connection(connection_id).accounts  # nothing yet

    unconfirmed = await client.post(
        "/mailboxes/delete",
        data={"connection_id": connection_id, "account_id": account_id},
    )
    assert unconfirmed.status_code == 400
    assert server.STORE.get_connection(connection_id).accounts  # still nothing

    response = await client.post(
        "/mailboxes/delete",
        data={
            "connection_id": connection_id,
            "account_id": account_id,
            "confirm": "yes",
        },
    )
    assert response.status_code == 303
    assert server.STORE.get_connection(connection_id).accounts == []


async def test_rotating_the_secret_is_confirmed_then_shown(client):
    connection_id = await _new_connector(client)
    before = server.STORE.get_connection(connection_id).client_secret

    confirmation = await client.get(
        "/connections/rotate", params={"connection_id": connection_id}
    )
    assert "New secret" in confirmation.text
    assert server.STORE.get_connection(connection_id).client_secret == before

    response = await client.post(
        "/connections/rotate", data={"connection_id": connection_id, "confirm": "yes"}
    )
    assert response.status_code == 303
    after = server.STORE.get_connection(connection_id).client_secret
    assert after != before
    page = await client.get(response.headers["location"])
    assert after in page.text


async def _confirm_with_passkey(client, monkeypatch, user_id=USER_ID):
    """Go through /webauthn/reauth with a passkey of ``user_id``."""
    from types import SimpleNamespace

    from webauthn.helpers import bytes_to_base64url

    credential_id = bytes_to_base64url(f"passkey-of-{user_id}".encode())
    if server.STORE.get_credential(credential_id) is None:
        await server.STORE.add_credential(
            user_id=user_id, credential_id=credential_id, public_key="AAAA", sign_count=0
        )
    checked = {}

    def verify(**kwargs):
        checked.update(kwargs)
        return SimpleNamespace(new_sign_count=1)

    monkeypatch.setattr(web, "verify_authentication_response", verify)
    begin = await client.post("/webauthn/reauth/begin", json={})
    assert begin.status_code == 200, begin.text
    assert begin.json()["userVerification"] == "required"
    done = await client.post(
        "/webauthn/reauth/complete", json={"credential": {"id": credential_id}}
    )
    return begin.json(), done, checked, credential_id


async def test_the_client_secret_needs_a_passkey_to_be_seen_again(client, monkeypatch):
    """Shown once when it is made; after that, only to someone who just confirmed."""
    connection_id = await _new_connector(client)  # it saw the secret once
    secret = server.STORE.get_connection(connection_id).client_secret
    page = await client.get(f"/connections/{connection_id}/credentials")
    assert page.status_code == 200
    assert secret not in page.text
    assert 'data-action="reveal-secret"' in page.text

    options, done, checked, credential_id = await _confirm_with_passkey(client, monkeypatch)
    assert [c["id"] for c in options["allowCredentials"]] == [credential_id]
    assert done.json() == {"ok": True}
    assert checked["require_user_verification"] is True
    page = await client.get(f"/connections/{connection_id}/credentials")
    assert secret in page.text


async def test_a_passkey_of_someone_else_does_not_reveal_the_secret(client, monkeypatch):
    connection_id = await _new_connector(client)
    secret = server.STORE.get_connection(connection_id).client_secret
    _, done, _, _ = await _confirm_with_passkey(client, monkeypatch, user_id="usr_somebody")
    assert done.status_code == 400
    page = await client.get(f"/connections/{connection_id}/credentials")
    assert secret not in page.text


async def test_a_confirmation_needs_a_challenge_first(client):
    done = await client.post("/webauthn/reauth/complete", json={"credential": {"id": "x"}})
    assert done.status_code == 400


async def test_a_new_secret_is_shown_once(client):
    connection_id = await _new_connector(client)
    response = await client.post(
        "/connections/rotate", data={"connection_id": connection_id, "confirm": "yes"}
    )
    assert response.status_code == 303
    secret = server.STORE.get_connection(connection_id).client_secret
    assert secret in (await client.get(response.headers["location"])).text
    assert secret not in (await client.get(response.headers["location"])).text


async def test_test_endpoint_reports_failures_without_saving(client, imap_server, smtp_ok):
    response = await client.post("/test", json=_mailbox_form(imap_server, password="nope"))
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is False
    assert "login rejected" in payload["message"].lower()
    assert "[AUTHENTICATIONFAILED] Invalid credentials" in payload["message"]

    response = await client.post("/test", json=_mailbox_form(imap_server))
    assert response.json()["ok"] is True


async def test_discover_requires_a_full_address(client):
    response = await client.post("/discover", json={"address": "nope"})
    assert response.status_code == 400


async def test_discover_uses_the_offline_presets(client):
    response = await client.post("/discover", json={"address": "someone@gmail.com"})
    payload = response.json()
    assert payload["found"] is True
    assert payload["settings"]["imap_host"] == "imap.gmail.com"
    assert payload["settings"]["source"] == "preset"


async def test_connectors_of_other_users_are_invisible(client, monkeypatch):
    connection_id = await _new_connector(client, "Mine")
    monkeypatch.setattr(web, "_uid", lambda request: "usr_someone_else")

    dashboard = await client.get("/")
    assert "Mine" not in dashboard.text

    response = await client.get(f"/connections/{connection_id}")
    assert "no longer exists" in response.text
    response = await client.post(
        "/connections/delete",
        data={"connection_id": connection_id, "confirm": "yes"},
    )
    assert response.status_code == 303
    assert server.STORE.get_connection(connection_id) is not None

    # And its credentials are not readable by them either.
    credentials = await client.get(f"/connections/{connection_id}/credentials")
    assert "no longer exists" in credentials.text


# ---------------------------------------------------------------------------
# The browser-facing hardening
# ---------------------------------------------------------------------------


async def test_html_responses_carry_a_strict_csp(client):
    response = await client.get("/")
    policy = response.headers["content-security-policy"]
    assert "script-src 'self'" in policy
    assert "unsafe-inline" not in policy
    assert "frame-ancestors 'none'" in policy
    assert response.headers["x-content-type-options"] == "nosniff"


async def test_the_mcp_endpoint_is_not_given_html_headers(client):
    response = await client.post(
        "/mcp",
        headers={"Accept": "application/json, text/event-stream"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    )
    assert response.status_code == 401
    assert "content-security-policy" not in response.headers


async def test_the_assets_are_served_with_a_cacheable_fingerprint(client):
    from mail_mcp import assets

    css = await client.get("/assets/app.css")
    assert css.status_code == 200
    assert css.headers["content-type"].startswith("text/css")
    assert "immutable" in css.headers["cache-control"]
    assert css.headers["etag"] == f'"{assets.CSS_VERSION}"'

    again = await client.get(
        "/assets/app.css", headers={"If-None-Match": f'"{assets.CSS_VERSION}"'}
    )
    assert again.status_code == 304

    js = await client.get("/assets/app.js")
    assert js.status_code == 200
    assert js.headers["content-type"].startswith("text/javascript")


async def test_every_typeface_the_stylesheet_names_is_served(client):
    """A font URL that 404s would silently fall back to the system face."""
    import re

    from mail_mcp import assets

    urls = re.findall(r'url\("(/assets/fonts/[^"?]+)\?v=([0-9a-f]+)"\)', assets.APP_CSS)
    assert len(urls) == 5  # Inter (Latin, Latin Extended, Vietnamese), the mono (two)
    for path, version in urls:
        response = await client.get(f"{path}?v={version}")
        assert response.status_code == 200, path
        assert response.headers["content-type"] == "font/woff2"
        assert "immutable" in response.headers["cache-control"]
        assert response.headers["etag"] == f'"{version}"'
        assert response.content[:4] == b"wOF2"


async def test_only_the_shipped_typefaces_can_be_fetched(client):
    for name in ("app.css", "..%2Fweb.py", "OFL-atkinson-hyperlegible-next.txt", "x.woff2"):
        response = await client.get(f"/assets/fonts/{name}")
        assert response.status_code == 404, name


async def test_an_unknown_address_shows_the_page_not_found(client):
    page = await client.get("/nowhere", headers={"Accept": "text/html"})
    assert page.status_code == 404
    assert page.headers["content-type"].startswith("text/html")
    assert "<h1>Page not found</h1>" in page.text
    assert 'class="side masthead"' in page.text  # in the shell, signed in

    # A program asking for a page that does not exist keeps the plain answer.
    for path, accept in (("/nowhere", "application/json"), ("/.well-known/nothing", "text/html")):
        plain = await client.get(path, headers={"Accept": accept})
        assert plain.status_code == 404, path
        assert plain.headers["content-type"].startswith("text/plain"), path


async def test_the_session_cookie_is_secure_by_default(monkeypatch):
    from starlette.middleware.sessions import SessionMiddleware

    monkeypatch.delenv("MAIL_INSECURE_COOKIE", raising=False)
    app = web.build_app()
    session = next(
        m for m in app.user_middleware if m.cls is SessionMiddleware
    )
    assert session.kwargs["https_only"] is True

    monkeypatch.setenv("MAIL_INSECURE_COOKIE", "1")
    relaxed = next(
        m for m in web.build_app().user_middleware if m.cls is SessionMiddleware
    )
    assert relaxed.kwargs["https_only"] is False


async def test_the_session_key_survives_a_restart(monkeypatch):
    monkeypatch.delenv("MAIL_SECRET_KEY", raising=False)
    assert web._session_secret() == web._session_secret()
    assert web._session_secret() == server.STORE.session_secret()


async def test_signing_out_retires_the_cookie_that_was_already_issued(monkeypatch):
    """Clearing the session only tells this browser to forget; a copy would live on.

    No `client` fixture here: that one stubs out _uid, which is the function
    under test.
    """
    store = server.STORE
    await store.create_user("epoch@example.test")
    uid = store.find_user_by_email("epoch@example.test")

    # A cookie minted before the sign-out.
    stale_session = {"uid": uid, "email": "epoch@example.test", "epoch": 0}
    request = type("R", (), {"session": stale_session})()
    monkeypatch.setattr(web, "_store", lambda: store)
    assert web._uid(request) == uid

    await store.bump_session_epoch(uid)
    assert web._uid(request) is None, "the pre-sign-out cookie still worked"


async def test_a_probe_failure_shows_only_the_login_answer(client, imap_server):
    response = await client.post(
        "/test", json=_mailbox_form(imap_server, password="wrong")
    )
    payload = response.json()
    assert payload["ok"] is False
    assert payload["message"] == (
        f"IMAP: IMAP login rejected for {imap_server.state.username}. "
        "The server answered: [AUTHENTICATIONFAILED] Invalid credentials"
    )


async def test_a_probe_never_echoes_what_a_non_mail_server_sent(client, imap_server):
    """Pointed at a web server, the test must not become a way to read its pages."""
    import asyncio

    async def web_server(reader, writer):
        writer.write(b"HTTP/1.1 200 OK\r\n\r\n<h1>internal admin page</h1>\r\n")
        await writer.drain()
        writer.close()

    listener = await asyncio.start_server(web_server, "127.0.0.1", 0)
    port = listener.sockets[0].getsockname()[1]
    try:
        form = _mailbox_form(imap_server, password="wrong")
        form.update(imap_port=str(port), imap_security="none")
        payload = (await client.post("/test", json=form)).json()
    finally:
        listener.close()
        await listener.wait_closed()
    assert payload["ok"] is False
    assert "Cannot reach the IMAP server" in payload["message"]
    assert "internal admin page" not in payload["message"]
    assert "HTTP/1.1" not in payload["message"]


async def test_pages_with_secrets_are_not_cached(client):
    connection_id = await _new_connector(client)
    page = await client.get(f"/connections/{connection_id}/credentials")
    assert page.headers["cache-control"] == "no-store"
    assert (await client.get("/logs")).headers["cache-control"] == "no-store"
    # The fingerprinted assets stay cacheable; that is the point of the hash.
    assert "immutable" in (await client.get("/assets/app.css")).headers["cache-control"]


async def test_home_is_the_dashboard_and_connectors_have_their_own_page(
    client, monkeypatch
):
    # A user of its own: other tests have created connectors for USER_ID.
    monkeypatch.setattr(web, "_uid", lambda request: "usr_dashboard_only")
    first = await client.get("/")
    assert first.status_code == 200
    # Nothing created yet for this user: the way to the first connector.
    assert 'href="/connectors/new"' in first.text and "Create a connector" in first.text

    await _new_connector(client, label="Dashboard test")
    home = await client.get("/")
    assert ">Actions<" in home.text
    assert "Dashboard test" in home.text and "Attach a mailbox, a calendar or an address book" in home.text

    page = await client.get("/connectors")
    assert page.status_code == 200
    assert "New connector" in page.text and "Dashboard test" in page.text


async def test_a_signed_in_user_creates_connectors_without_the_invite_code(client, monkeypatch):
    # The code guards the creation of an account, not what an account does.
    monkeypatch.setenv("MAIL_ONBOARD_CODE", "correct-horse")
    page = await client.get("/connectors")
    assert 'name="onboard_code"' not in page.text
    response = await client.post("/connections/new", data={"label": "No code needed"})
    assert response.status_code == 303, response.text


def test_a_failure_shows_the_server_answer_without_the_password():
    from mail_mcp.accounts import MailAccount
    from mail_mcp.imap_client import ImapError
    from mail_mcp.smtp_client import SmtpError

    account = MailAccount(
        address="ada@example.test",
        imap_host="imap.example.test",
        smtp_host="smtp.example.test",
        secret="hunter2-secret",
    )
    echoed = ImapError(
        "IMAP login rejected for ada@example.test.",
        detail="NO bad password hunter2-secret. Check the password.",
        answer="NO bad password hunter2-secret",
    )
    assert web._failure(echoed, account) == (
        "IMAP login rejected for ada@example.test. "
        "The server answered: NO bad password [password]"
    )

    long_answer = SmtpError(
        "SMTP login rejected for ada@example.test.",
        answer="535 5.7.8 Username and Password not accepted.\n" + "x" * 1000,
    )
    text = web._failure(long_answer, account)
    assert text.startswith(
        "SMTP login rejected for ada@example.test. The server answered: 535 5.7.8"
    )
    assert "\n" not in text
    assert len(text) < 400
    assert text.endswith("…")

    # Without a login answer, only the message: the detail stays in the log.
    unreachable = ImapError("Cannot reach the IMAP server x:993.", detail="<h1>page</h1>")
    assert web._failure(unreachable, account) == "Cannot reach the IMAP server x:993."
