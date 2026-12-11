"""Where the gateway may connect on somebody else's say-so.

In multi-user mode anyone who can sign in types a host name into a form, and
the gateway connects to it: IMAP, SMTP, CalDAV, autoconfig. Without a rule,
that turns the gateway into a way to reach what sits next to it (the Docker
network, a cloud metadata service, a database on localhost) and to read back
what those answer.

The rule: a host that resolves to a loopback, private, link-local, shared,
multicast or reserved address is refused. It is checked when the connection is
made, not only when the form is saved, and on every redirect hop. And the
connection goes to the very address that was checked: :func:`connect` and
:func:`pinned_transport` resolve the name once, check what came back and
connect to that, so a name that answers a public address to the check and a
private one to the connection (DNS rebinding) gets nowhere. An operator whose
mail server really is on the local network sets
``MAIL_ALLOW_PRIVATE_TARGETS=1``.

Single-mailbox mode is not guarded: there the operator typed the host into the
environment themselves.
"""

from __future__ import annotations

import errno
import ipaddress
import os
import re
import socket
from urllib.parse import urlsplit

ALLOW_ENV = "MAIL_ALLOW_PRIVATE_TARGETS"
_DEFAULT = socket._GLOBAL_DEFAULT_TIMEOUT  # what socket.create_connection takes

# Not all of these are flagged ``is_private`` by every Python version.
_ALSO_FORBIDDEN = (
    ipaddress.ip_network("100.64.0.0/10"),  # shared address space (CGNAT)
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("fc00::/7"),
)

_HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$",
    re.IGNORECASE,
)


class TargetError(ValueError):
    """Raised when a host is one the gateway will not connect to."""


def _truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def enforced() -> bool:
    return _truthy("MAIL_MULTITENANT") and not _truthy(ALLOW_ENV)


def forbidden_address(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(value.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or any(ip in network for network in _ALSO_FORBIDDEN if network.version == ip.version)
    )


def check_host(host: str) -> None:
    """Refuse ``host`` if it resolves to an address the gateway must not reach.

    Blocking (it resolves the name): call it from a worker thread, or through
    :func:`acheck_host`. A name that does not resolve is let through: the
    connection that follows fails on its own, with a clearer message.
    """
    if not enforced() or not host:
        return
    name = host.strip().strip("[]").rstrip(".")
    if name.lower() == "localhost" or name.lower().endswith(".localhost"):
        raise TargetError(_refusal(host, "localhost"))
    if forbidden_address(name):
        raise TargetError(_refusal(host, name))
    try:
        infos = socket.getaddrinfo(name, None, proto=socket.IPPROTO_TCP)
    except (OSError, UnicodeError):
        return
    for info in infos:
        address = str(info[4][0])
        if forbidden_address(address):
            raise TargetError(_refusal(host, address))


def resolve_checked(host: str, port: int) -> list[str]:
    """The addresses of ``host`` the gateway may connect to, from one lookup.

    Raises :class:`TargetError` if any of them is forbidden (as
    :func:`check_host` does), and ``OSError`` if the name does not resolve.
    Blocking: call it from a worker thread.
    """
    name = host.strip().strip("[]").rstrip(".")
    if name.lower() == "localhost" or name.lower().endswith(".localhost"):
        raise TargetError(_refusal(host, "localhost"))
    if forbidden_address(name):
        raise TargetError(_refusal(host, name))
    try:
        infos = socket.getaddrinfo(name, port, type=socket.SOCK_STREAM)
    except UnicodeError as e:
        raise OSError(f"{host} is not a valid host name") from e
    addresses: list[str] = []
    for info in infos:
        address = str(info[4][0])
        if forbidden_address(address):
            raise TargetError(_refusal(host, address))
        if address not in addresses:
            addresses.append(address)
    if not addresses:
        raise OSError(f"{host} has no address")
    return addresses


def connect(host: str, port: int, timeout=_DEFAULT, source_address=None) -> socket.socket:
    """``socket.create_connection``, to an address this module checked.

    With the guard off it is ``socket.create_connection`` itself. The caller
    keeps ``host`` for TLS (SNI and the certificate check), so pinning the
    address changes nothing there.
    """
    if not enforced():
        try:
            return socket.create_connection(
                (host, port), timeout, source_address, all_errors=True
            )
        except ExceptionGroup as group:
            raise telling(list(group.exceptions)) from None
    errors: list[OSError] = []
    for address in resolve_checked(host, port):
        try:
            return socket.create_connection((address, port), timeout, source_address)
        except OSError as e:
            errors.append(e)
    raise telling(errors) if errors else OSError(f"Cannot connect to {host}:{port}")


# What a machine without that kind of network says: an IPv6 address tried from
# a container that has no IPv6 route, for instance. The other address's error
# is the one that says why the server could not be reached.
_NO_ROUTE = {errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT}


def telling(errors: list[Exception]) -> Exception:
    """The error to report when every address of a host failed.

    The first one that is not "no route to that kind of address" (a refusal,
    a timeout), else the first one: reporting the last address tried, an
    unreachable IPv6 one, hid a refusal on the IPv4 address.
    """
    for error in errors:
        if getattr(error, "errno", None) not in _NO_ROUTE:
            return error
    return errors[0]


class _PinnedBackend:
    """An httpcore network backend that connects only to checked addresses.

    httpcore still uses the URL's host name for TLS, so the certificate is
    checked against the name, not the address.
    """

    def __init__(self) -> None:
        import httpcore

        self._inner = httpcore.AnyIOBackend()

    async def connect_tcp(
        self, host, port, timeout=None, local_address=None, socket_options=None
    ):
        import asyncio

        import httpcore

        try:
            addresses = await asyncio.to_thread(resolve_checked, host, port)
        except OSError as e:  # does not resolve: httpx reports a ConnectError
            raise httpcore.ConnectError(str(e)) from e
        errors: list[Exception] = []
        for address in addresses:
            try:
                return await self._inner.connect_tcp(
                    address,
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except Exception as e:  # httpcore.ConnectError, ConnectTimeout
                errors.append(e)
        # httpcore wraps the OSError: judge by the error underneath.
        causes = [e.__cause__ or e.__context__ or e for e in errors]
        raise errors[causes.index(telling(causes))]

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise TargetError("The gateway does not connect to local sockets.")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def pinned_transport(*, verify=True, always=False):
    """An httpx transport whose connections go to checked addresses only.

    None when the guard is off, so the client keeps httpx's default transport
    (and its proxy settings), unless ``always``: for an address a stranger
    chose (an unsubscribe link in a message), which no operator setting
    vouches for. Passing a transport turns httpx's environment proxies off,
    which is what is wanted here: the check is about where the gateway itself
    connects.
    """
    if not (enforced() or always):
        return None
    import httpx

    transport = httpx.AsyncHTTPTransport(verify=verify)
    transport._pool._network_backend = _PinnedBackend()
    return transport


class _PinnedSyncBackend:
    """:class:`_PinnedBackend` for httpx's blocking client (WebDAV runs in a
    worker thread, as SMB does)."""

    def __init__(self) -> None:
        import httpcore

        self._inner = httpcore.SyncBackend()

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        import httpcore

        try:
            addresses = resolve_checked(host, port)
        except OSError as e:
            raise httpcore.ConnectError(str(e)) from e
        errors: list[Exception] = []
        for address in addresses:
            try:
                return self._inner.connect_tcp(
                    address,
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except Exception as e:
                errors.append(e)
        causes = [e.__cause__ or e.__context__ or e for e in errors]
        raise errors[causes.index(telling(causes))]

    def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise TargetError("The gateway does not connect to local sockets.")

    def sleep(self, seconds: float) -> None:
        self._inner.sleep(seconds)


def pinned_sync_transport(*, verify=True):
    """:func:`pinned_transport` for httpx's blocking client; None when the
    guard is off."""
    if not enforced():
        return None
    import httpx

    transport = httpx.HTTPTransport(verify=verify)
    transport._pool._network_backend = _PinnedSyncBackend()
    return transport


async def acheck_host(host: str) -> None:
    import asyncio

    await asyncio.to_thread(check_host, host)


def check_url(url: str) -> None:
    check_host(urlsplit(url).hostname or "")


def valid_domain(domain: str) -> bool:
    """A plain DNS name: no port, path, credentials, spaces or bare IP."""
    return bool(_HOSTNAME_RE.match(domain or ""))


# ---------------------------------------------------------------------------
# File servers (SMB)
# ---------------------------------------------------------------------------

SMB_HOSTS_ENV = "MAIL_SMB_HOSTS"


def smb_hosts() -> list[str]:
    """The file servers users may attach shares from, as the administrator
    listed them in ``MAIL_SMB_HOSTS`` (names or addresses, commas or spaces
    between them). Empty: no share at all.

    A file server sits on the local network, where the rule above forbids
    everything, and SMB has no business on the Internet (Microsoft advises
    blocking its port at the edge). So shares do not follow that rule: the
    administrator names each server, and the gateway connects to those alone,
    whatever their addresses, and to nothing else over SMB.
    """
    found: list[str] = []
    for item in re.split(r"[\s,]+", os.environ.get(SMB_HOSTS_ENV, "")):
        name = item.strip().strip("[]").rstrip(".").lower()
        if name and name not in found:
            found.append(name)
    return found


def smb_addresses(host: str, port: int) -> list[str]:
    """Where a share on ``host`` is opened: the addresses of one lookup, IPv4
    first. The connection goes to one of these, never to the name again, nor
    to another server a referral names (:mod:`mail_mcp.smb_client`).

    Raises :class:`TargetError` for a server the administrator did not list,
    and ``OSError`` if the name does not resolve. Blocking: call it from a
    worker thread.
    """
    name = host.strip().strip("[]").rstrip(".").lower()
    if not name or name not in smb_hosts():
        listed = ", ".join(smb_hosts()) or "none"
        raise TargetError(
            f"{host or '(no server)'} is not one of the file servers this gateway may "
            f"open (its operator lists them in {SMB_HOSTS_ENV}: {listed})."
        )
    try:
        infos = socket.getaddrinfo(name, port, type=socket.SOCK_STREAM)
    except UnicodeError as e:
        raise OSError(f"{host} is not a valid host name") from e
    addresses: list[str] = []
    for info in infos:
        address = str(info[4][0])
        if address not in addresses:
            addresses.append(address)
    if not addresses:
        raise OSError(f"{host} has no address")
    return sorted(addresses, key=lambda a: ":" in a)  # IPv4 first, order kept


def _refusal(host: str, address: str) -> str:
    return (
        f"{host} points to a local or private address ({address}). This gateway "
        "does not connect to those on a user's behalf; its operator can allow it "
        f"with {ALLOW_ENV}=1."
    )
