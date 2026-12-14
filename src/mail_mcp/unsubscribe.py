"""Mailing lists: who sends the most, and leaving a list in one call.

Bulk mail announces itself with ``List-Unsubscribe`` (RFC 2369): a list of
``<https://...>`` and ``<mailto:...>`` addresses that end the subscription.
With ``List-Unsubscribe-Post: List-Unsubscribe=One-Click`` (RFC 8058), one
POST to the HTTPS address is enough, with that line as its body and nothing
else: no cookie, no login, no form. A mailto address takes a message
instead, which is mail sent from the person's mailbox, so the sending rules
apply to it. An HTTPS address without one-click is a web page for a person to
open: the gateway does not fill in forms.

The header is written by the sender, so it is only as trustworthy as the
message. A message whose DKIM signature the receiving server found wrong may
be forged; nothing is done for it. A one-click request never goes to a
private address, whatever the operator allowed for their own servers (the
link is a stranger's), connects to the address it checked, and does not
follow redirects.
"""

from __future__ import annotations

import asyncio
import email.utils
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from email import message_from_bytes, policy
from email.message import Message
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import httpx

from mail_mcp import netguard

# The header fields the ranking reads.
LIST_FIELDS = "FROM LIST-ID LIST-UNSUBSCRIBE LIST-UNSUBSCRIBE-POST PRECEDENCE MESSAGE-ID"
ONE_CLICK_BODY = "List-Unsubscribe=One-Click"
TIMEOUT = 20.0
_URI_RE = re.compile(r"<\s*([^>]+?)\s*>")
_LIST_ID_RE = re.compile(r"<([^>]+)>")


@dataclass
class Methods:
    """The ways a message offers to leave its list."""

    https: list[str] = field(default_factory=list)
    mailto: list[str] = field(default_factory=list)
    one_click: bool = False

    def __bool__(self) -> bool:
        return bool(self.https or self.mailto)

    def describe(self) -> str:
        if self.one_click and self.https:
            return "one click"
        if self.mailto:
            return "by email"
        if self.https:
            return "web page only"
        return "none"


def methods(list_unsubscribe: str, list_unsubscribe_post: str = "") -> Methods:
    """Read ``List-Unsubscribe`` and ``List-Unsubscribe-Post``.

    Plain http addresses are left out: a one-click request carries the
    subscriber's token, which must not travel in clear.
    """
    found = Methods()
    for uri in _URI_RE.findall(list_unsubscribe or ""):
        uri = "".join(uri.split())  # folded headers may break a long address
        scheme = uri.split(":", 1)[0].lower()
        if scheme == "https" and urlsplit(uri).hostname:
            found.https.append(uri)
        elif scheme == "mailto" and "@" in uri:
            found.mailto.append(uri)
    post = " ".join((list_unsubscribe_post or "").split()).lower()
    found.one_click = post == ONE_CLICK_BODY.lower() and bool(found.https)
    return found


def mailto_parts(uri: str) -> tuple[str, str, str]:
    """``(address, subject, body)`` of a mailto address (RFC 6068)."""
    rest = uri.split(":", 1)[1] if ":" in uri else uri
    address, _, query = rest.partition("?")
    values = parse_qs(query, keep_blank_values=True)
    address = unquote(address).strip() or unquote((values.get("to") or [""])[0]).strip()
    subject = (values.get("subject") or [""])[0]
    body = (values.get("body") or [""])[0]
    return address, subject.strip(), body.strip()


def dkim_verdict(header: Message) -> str:
    """The DKIM result the receiving server wrote, or "" when it wrote none.

    Only the first ``Authentication-Results`` counts: the receiving server
    adds its own above those the message arrived with.
    """
    results = header.get_all("Authentication-Results") or []
    if not results:
        return ""
    match = re.search(r"\bdkim\s*=\s*([a-z]+)", str(results[0]), re.IGNORECASE)
    return match.group(1).lower() if match else ""


def parse_header(raw: bytes) -> Message:
    return message_from_bytes(raw or b"", policy=policy.default)


def _text(header: Message, name: str) -> str:
    try:
        value = header.get(name)
    except Exception:  # a header too broken to decode
        return ""
    return " ".join(str(value or "").split())


def list_id(header: Message) -> tuple[str, str]:
    """``(id, name)`` of a List-Id (RFC 2919): ``Acme News <news.acme.example>``."""
    value = _text(header, "List-Id")
    match = _LIST_ID_RE.search(value)
    if not match:
        return value.lower(), ""
    name = value[: match.start()].strip().strip('"')
    return match.group(1).strip().lower(), name


def sender(header: Message) -> tuple[str, str]:
    """``(name, address)`` of the From field."""
    name, address = email.utils.parseaddr(_text(header, "From"))
    return name.strip(), address.strip().lower()


def is_bulk(header: Message) -> bool:
    precedence = _text(header, "Precedence").lower()
    return bool(
        _text(header, "List-Unsubscribe")
        or _text(header, "List-Id")
        or precedence in ("bulk", "list", "junk")
    )


# ---------------------------------------------------------------------------
# Who sends the most
# ---------------------------------------------------------------------------


@dataclass
class Sender:
    key: str
    name: str = ""
    address: str = ""
    list_id: str = ""
    count: int = 0
    unread: int = 0
    last: float = 0.0
    methods: Methods = field(default_factory=Methods)
    uid: int = 0
    folder: str = ""  # the folder of the latest message, as the tools name it
    folders: set[str] = field(default_factory=set)


def rank(entries: Iterable[tuple[str, dict[str, Any]]]) -> list[Sender]:
    """Group bulk messages by list (List-Id, else the From address).

    ``entries`` are ``(folder, fetched message)`` pairs, the message as
    ``ImapClient.headers_since`` gives it. The same Message-ID in two folders
    (Gmail labels) counts once. Most messages first, then most unread.
    """
    groups: dict[str, Sender] = {}
    seen: set[str] = set()
    for folder, entry in entries:
        header = parse_header(entry.get("raw") or b"")
        if not is_bulk(header):
            continue
        message_id = _text(header, "Message-ID")
        if message_id:
            if message_id in seen:
                continue
            seen.add(message_id)
        identifier, list_name = list_id(header)
        name, address = sender(header)
        key = identifier or address
        if not key:
            continue
        group = groups.setdefault(key, Sender(key=key, list_id=identifier))
        group.count += 1
        group.folders.add(folder)
        if "\\seen" not in {flag.lower() for flag in entry.get("flags") or []}:
            group.unread += 1
        stamp = float(entry.get("internal_date") or 0)
        if stamp >= group.last or not group.uid:
            group.last = stamp
            group.uid = int(entry.get("uid") or 0)
            group.folder = folder
            group.name = name or list_name
            group.address = address
            group.methods = methods(
                _text(header, "List-Unsubscribe"), _text(header, "List-Unsubscribe-Post")
            )
    return sorted(groups.values(), key=lambda g: (-g.count, -g.unread, g.key))


# ---------------------------------------------------------------------------
# One click
# ---------------------------------------------------------------------------


@dataclass
class ClickResult:
    ok: bool
    status: int
    message: str


async def check_target(url: str) -> None:
    """Refuse a link to a private address, whatever the operator allowed.

    ``MAIL_ALLOW_PRIVATE_TARGETS`` vouches for servers the owner typed in;
    this link was written by whoever sent the message.
    """
    parts = urlsplit(url)
    await asyncio.to_thread(netguard.resolve_checked, parts.hostname or "", parts.port or 443)


async def one_click(url: str, *, transport: Any = None) -> ClickResult:
    """POST ``List-Unsubscribe=One-Click`` to ``url``, once, without redirects."""
    host = urlsplit(url).hostname or ""
    try:
        await check_target(url)
    except netguard.TargetError as e:
        return ClickResult(False, 0, str(e))
    except OSError:
        return ClickResult(False, 0, f"{host} does not resolve, so nothing was sent.")
    try:
        async with httpx.AsyncClient(
            transport=transport or netguard.pinned_transport(verify=True, always=True),
            timeout=TIMEOUT,
            follow_redirects=False,
            headers={"User-Agent": "multi-mcp-gateway/0.1 unsubscribe"},
        ) as client:
            response = await client.post(
                url,
                content=ONE_CLICK_BODY.encode(),
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
    except httpx.HTTPError as e:
        return ClickResult(False, 0, f"The request to {host} failed: {type(e).__name__}.")
    status = response.status_code
    if 200 <= status < 300:
        return ClickResult(True, status, f"{host} accepted the request (HTTP {status}).")
    if 300 <= status < 400:
        return ClickResult(
            False,
            status,
            f"{host} answered with a redirect (HTTP {status}), which one-click "
            "unsubscribing does not use; it was not followed. The request may "
            "still have worked.",
        )
    return ClickResult(False, status, f"{host} refused the request (HTTP {status}).")
