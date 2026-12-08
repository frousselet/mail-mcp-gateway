"""The gateway does not connect to private addresses on a user's behalf."""

from __future__ import annotations

import httpx
import pytest

from mail_mcp import discovery, netguard
from mail_mcp.accounts import MailAccount
from mail_mcp.caldav_client import CalDavClient, CalDavError
from mail_mcp.calendars import CalendarAccount
from mail_mcp.imap_client import ImapClient, ImapError
from mail_mcp.smtp_client import SmtpError
from mail_mcp.smtp_client import check as smtp_check


@pytest.fixture
def guarded(monkeypatch):
    monkeypatch.setenv("MAIL_MULTITENANT", "1")
    monkeypatch.delenv(netguard.ALLOW_ENV, raising=False)


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "10.0.0.7", "172.17.0.1", "192.168.1.10", "169.254.169.254",
     "100.64.0.1", "::1", "fd00::1", "::ffff:127.0.0.1", "0.0.0.0"],
)
def test_private_and_local_addresses_are_forbidden(address):
    assert netguard.forbidden_address(address)


def test_public_addresses_are_not():
    assert not netguard.forbidden_address("17.253.144.10")
    assert not netguard.forbidden_address("2a01:4f8::1")


def test_localhost_by_name_is_refused(guarded):
    with pytest.raises(netguard.TargetError, match="MAIL_ALLOW_PRIVATE_TARGETS"):
        netguard.check_host("localhost")


def test_the_operator_can_allow_private_targets(monkeypatch):
    monkeypatch.setenv("MAIL_MULTITENANT", "1")
    monkeypatch.setenv(netguard.ALLOW_ENV, "1")
    netguard.check_host("127.0.0.1")


def test_single_mailbox_mode_is_not_guarded(monkeypatch):
    monkeypatch.delenv("MAIL_MULTITENANT", raising=False)
    monkeypatch.delenv(netguard.ALLOW_ENV, raising=False)
    netguard.check_host("127.0.0.1")


async def test_imap_to_a_private_host_is_refused_before_connecting(guarded):
    account = MailAccount(
        address="a@b.example", imap_host="127.0.0.1", imap_port=6379,
        imap_security="none", smtp_host="smtp.b.example", secret="p",
    )
    client = ImapClient(account)
    with pytest.raises(ImapError, match="local or private address"):
        await client.check()
    await client.close()


async def test_smtp_to_a_private_host_is_refused(guarded):
    account = MailAccount(
        address="a@b.example", imap_host="imap.b.example", smtp_host="10.0.0.7",
        smtp_port=25, smtp_security="none", secret="p",
    )
    with pytest.raises(SmtpError, match="local or private address"):
        await smtp_check(account)


async def test_caldav_to_the_metadata_service_is_refused(guarded):
    seen: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200)

    account = CalendarAccount(
        address="a@b.example", url="https://169.254.169.254/latest/", secret="p"
    )
    client = CalDavClient(account, transport=httpx.MockTransport(answer))
    with pytest.raises(CalDavError, match="local or private address"):
        await client.check()
    await client.close()
    assert seen == [], "a request left before the check"


async def test_a_redirect_to_a_private_host_is_refused(guarded):
    seen: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        return httpx.Response(301, headers={"Location": "https://10.0.0.7/dav/"})

    account = CalendarAccount(
        address="a@b.example", url="https://203.0.113.10/dav/", secret="p"
    )
    client = CalDavClient(account, transport=httpx.MockTransport(answer))
    with pytest.raises(CalDavError, match="local or private address"):
        await client.check()
    await client.close()
    assert "10.0.0.7" not in seen


@pytest.mark.parametrize(
    "address",
    ["x@127.0.0.1:8443", "x@internal/../admin", "x@[::1]", "x@exa mple.com", "x@"],
)
async def test_discovery_only_takes_a_domain_name(address, monkeypatch):
    async def fail(*_args, **_kwargs):
        raise AssertionError("an HTTP request was made")

    monkeypatch.setattr(httpx.AsyncClient, "get", fail)
    assert await discovery.discover(address) is None


# --- the connection goes to the address that was checked (no DNS rebinding) ------


class _Resolver:
    """A DNS that answers a public address first, then a private one."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = 0

    def __call__(self, host, port, *args, **kwargs):
        self.calls += 1
        address = self.answers[min(self.calls, len(self.answers)) - 1]
        return [(2, 1, 6, "", (address, port or 0))]


def test_connect_uses_the_address_it_checked(guarded, monkeypatch):
    resolver = _Resolver("93.184.215.14", "10.0.0.7")
    monkeypatch.setattr(netguard.socket, "getaddrinfo", resolver)
    opened = []
    monkeypatch.setattr(
        netguard.socket,
        "create_connection",
        lambda address, *args: opened.append(address) or "socket",
    )
    assert netguard.connect("mail.rebind.test", 993, 5) == "socket"
    assert opened == [("93.184.215.14", 993)]
    assert resolver.calls == 1  # one lookup: nothing left to rebind


def test_connect_refuses_a_private_answer(guarded, monkeypatch):
    monkeypatch.setattr(netguard.socket, "getaddrinfo", _Resolver("10.0.0.7"))
    monkeypatch.setattr(
        netguard.socket, "create_connection", lambda *a: pytest.fail("connected")
    )
    with pytest.raises(netguard.TargetError):
        netguard.connect("mail.rebind.test", 993, 5)


def test_connect_is_plain_when_the_guard_is_off(monkeypatch):
    monkeypatch.setenv(netguard.ALLOW_ENV, "1")
    opened = []
    monkeypatch.setattr(
        netguard.socket,
        "create_connection",
        lambda address, *args, **kwargs: opened.append(address) or "socket",
    )
    netguard.connect("imap.example.test", 993)
    assert opened == [("imap.example.test", 993)]
    assert netguard.pinned_transport() is None


def _bare(cls, **attributes):
    """An instance without its constructor, which would talk to the server."""
    obj = cls.__new__(cls)
    for name, value in attributes.items():
        setattr(obj, name, value)
    return obj


def test_imap_and_smtp_open_their_socket_through_the_guard(monkeypatch):
    from mail_mcp import imap_client, smtp_client

    asked = []
    monkeypatch.setattr(
        netguard, "connect", lambda host, port, *args: asked.append((host, port)) or "sock"
    )
    imap = _bare(imap_client._GuardedIMAP4, host="imap.pinned.test", port=143)
    assert imap._create_socket(5) == "sock"
    smtp = _bare(smtp_client._GuardedSMTP, source_address=None)
    assert smtp._get_socket("smtp.pinned.test", 25, 5) == "sock"
    assert asked == [("imap.pinned.test", 143), ("smtp.pinned.test", 25)]


def test_tls_keeps_the_host_name_for_the_certificate(monkeypatch):
    from mail_mcp import imap_client, smtp_client

    class Context:
        def __init__(self):
            self.names = []

        def wrap_socket(self, sock, server_hostname=None):
            self.names.append(server_hostname)
            return "tls"

    monkeypatch.setattr(netguard, "connect", lambda host, port, *args: "sock")
    context = Context()
    imap = _bare(
        imap_client._GuardedIMAP4_SSL,
        host="imap.pinned.test",
        port=993,
        ssl_context=context,
    )
    assert imap._create_socket(5) == "tls"
    smtp = _bare(
        smtp_client._GuardedSMTP_SSL,
        source_address=None,
        context=context,
        _host="smtp.pinned.test",
        debuglevel=0,
    )
    assert smtp._get_socket("smtp.pinned.test", 465, 5) == "tls"
    assert context.names == ["imap.pinned.test", "smtp.pinned.test"]


async def test_http_clients_connect_to_the_checked_address(guarded, monkeypatch):
    import asyncio

    async def answer(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
        await writer.drain()
        writer.close()

    listener = await asyncio.start_server(answer, "127.0.0.1", 0)
    port = listener.sockets[0].getsockname()[1]
    resolver = _Resolver("127.0.0.1", "10.0.0.7")
    monkeypatch.setattr(netguard.socket, "getaddrinfo", resolver)
    # Let this test's server through; every other private address stays refused.
    real = netguard.forbidden_address
    monkeypatch.setattr(
        netguard, "forbidden_address", lambda a: a != "127.0.0.1" and real(a)
    )
    try:
        async with httpx.AsyncClient(transport=netguard.pinned_transport()) as client:
            response = await client.get(f"http://cal.rebind.test:{port}/")
        assert response.text == "ok"
        assert resolver.calls == 1

        monkeypatch.setattr(netguard.socket, "getaddrinfo", _Resolver("10.0.0.7"))
        async with httpx.AsyncClient(transport=netguard.pinned_transport()) as client:
            with pytest.raises(netguard.TargetError):
                await client.get(f"http://cal.rebind.test:{port}/")
    finally:
        listener.close()
        await listener.wait_closed()


@pytest.mark.parametrize("order", [("v4", "v6"), ("v6", "v4")])
def test_connect_reports_the_error_that_says_why(guarded, monkeypatch, order):
    """A refusal on IPv4 is not hidden by an unreachable IPv6 network."""
    import errno

    addresses = {"v4": "93.184.215.14", "v6": "2606:2800:21f:cb07:6820:80da:af6b:8b2c"}
    monkeypatch.setattr(
        netguard, "resolve_checked", lambda host, port: [addresses[k] for k in order]
    )

    def refuse(address, *args):
        if ":" in address[0]:
            raise OSError(errno.ENETUNREACH, "Network is unreachable")
        raise ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused")

    monkeypatch.setattr(netguard.socket, "create_connection", refuse)
    with pytest.raises(ConnectionRefusedError):
        netguard.connect("mail.example.test", 4190, 5)


def test_connect_without_the_guard_reports_the_error_that_says_why(monkeypatch):
    import errno

    monkeypatch.setenv(netguard.ALLOW_ENV, "1")

    def refuse(address, timeout=None, source_address=None, *, all_errors=False):
        assert all_errors
        raise ExceptionGroup(
            "create_connection failed",
            [OSError(errno.ENETUNREACH, "Network is unreachable"), TimeoutError("timed out")],
        )

    monkeypatch.setattr(netguard.socket, "create_connection", refuse)
    with pytest.raises(TimeoutError):
        netguard.connect("mail.example.test", 4190, 5)
    assert isinstance(netguard.telling([OSError(errno.ENETUNREACH, "x")]), OSError)
