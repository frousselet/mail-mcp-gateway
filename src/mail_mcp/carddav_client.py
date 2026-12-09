"""CardDAV client: discovery and reading of address books (RFC 6352).

Discovery follows RFC 6764, as for calendars: from an entry point, find the
``current-user-principal``, then its ``addressbook-home-set``, then the address
books inside it.

Searching is done here rather than on the server. CardDAV servers differ in
which properties ``addressbook-query`` can filter on and in how they fold
case and accents, and an address book is small: every card is read once with
``addressbook-multiget``, kept in memory, and only the cards whose ETag
changed are read again. An address book whose ``getctag`` did not move since
the last read is not listed again at all.

Nothing is written: the agent can find and read contacts, not change them.
"""

from __future__ import annotations

import logging
import time as _time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlparse
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

import httpx

from mail_mcp import netguard
from mail_mcp.contacts import Contact, ContactsAccount, parse_vcard
from mail_mcp.i18n import tr

logger = logging.getLogger("mail-mcp.carddav")

DAV = "DAV:"
CARDDAV = "urn:ietf:params:xml:ns:carddav"
CS = "http://calendarserver.org/ns/"
NS = {"d": DAV, "card": CARDDAV, "cs": CS}

MULTIGET_BATCH = 50
MAX_CONTACTS = 20_000  # per account: a larger set is read up to this many
RECHECK_SECONDS = 30  # a search within this long after the last read uses it as is

_PROPFIND_PRINCIPAL = """<?xml version="1.0" encoding="utf-8"?>
<d:propfind xmlns:d="DAV:"><d:prop><d:current-user-principal/></d:prop></d:propfind>"""

_PROPFIND_HOME = """<?xml version="1.0" encoding="utf-8"?>
<d:propfind xmlns:d="DAV:" xmlns:card="urn:ietf:params:xml:ns:carddav">
  <d:prop><card:addressbook-home-set/></d:prop></d:propfind>"""

_PROPFIND_BOOKS = """<?xml version="1.0" encoding="utf-8"?>
<d:propfind xmlns:d="DAV:" xmlns:cs="http://calendarserver.org/ns/">
  <d:prop><d:resourcetype/><d:displayname/><cs:getctag/></d:prop></d:propfind>"""

_PROPFIND_CARDS = """<?xml version="1.0" encoding="utf-8"?>
<d:propfind xmlns:d="DAV:"><d:prop><d:getetag/><d:getcontenttype/><d:resourcetype/></d:prop>
</d:propfind>"""

_MULTIGET = """<?xml version="1.0" encoding="utf-8"?>
<card:addressbook-multiget xmlns:d="DAV:" xmlns:card="urn:ietf:params:xml:ns:carddav">
  <d:prop><d:getetag/><card:address-data/></d:prop>
  {hrefs}
</card:addressbook-multiget>"""

_XML = {"Content-Type": "application/xml; charset=utf-8"}


class CardDavError(RuntimeError):
    """A CardDAV failure, with a message fit for the person or the agent."""

    def __init__(self, message: str, *, detail: str = "", status: int = 0):
        super().__init__(message)
        self.message = message
        self.detail = detail
        self.status = status


@dataclass
class AddressBook:
    href: str
    name: str
    ctag: str = ""
    cards: dict[str, Contact] = field(default_factory=dict)  # by href
    read_at: float = 0.0


class CardDavClient:
    """Async CardDAV client for one account, with its address books in memory.

    ``transport`` exists for the test suite, which mounts a fake CardDAV server
    as an ASGI app instead of opening a socket.
    """

    def __init__(
        self, account: ContactsAccount, *, transport: httpx.AsyncBaseTransport | None = None
    ):
        self.account = account
        self._entry_point = account.entry_point()
        if not self._entry_point:
            raise CardDavError(
                tr(
                    "No CardDAV server is known for {address}. Set the URL.",
                    address=account.address
                )
            )
        self._client = httpx.AsyncClient(
            auth=httpx.BasicAuth(account.username, account.secret),
            timeout=account.timeout,
            verify=account.verify_ssl,
            follow_redirects=True,
            max_redirects=5,
            transport=transport or netguard.pinned_transport(verify=account.verify_ssl),
            headers={"User-Agent": "mail-mcp-gateway/0.1 CardDAV"},
            # Every hop, redirects included, is checked against the network
            # policy before the request (and its credentials) leaves.
            event_hooks={"request": [_guard]},
        )
        self._home: str = account.discovered_home or ""
        self._books: dict[str, AddressBook] | None = None
        self._read_at = 0.0
        self._last_used = 0.0  # read by the registry to close idle clients

    async def close(self) -> None:
        await self._client.aclose()

    # --- plumbing ------------------------------------------------------------

    def absolute(self, href: str) -> str:
        if href.startswith(("http://", "https://")):
            return href
        parsed = urlparse(self._home or self._entry_point)
        return f"{parsed.scheme}://{parsed.netloc}{href}"

    async def _request(
        self, method: str, url: str, *, body: str, depth: str, what: str
    ) -> httpx.Response:
        self._last_used = _time.time()
        try:
            response = await self._client.request(
                method, url, content=body, headers={**_XML, "Depth": depth}
            )
        except netguard.TargetError as e:
            raise CardDavError(str(e)) from e
        except httpx.HTTPError as e:
            raise CardDavError(
                tr("Cannot reach the CardDAV server at {url}.", url=url), detail=str(e)
            ) from e
        if response.status_code in (401, 403):
            raise CardDavError(
                tr("CardDAV login rejected for {address}.", address=self.account.address),
                detail="Apple iCloud needs an app-specific password, not your "
                "Apple ID password.",
                status=response.status_code,
            )
        if response.status_code == 404:
            raise CardDavError("That address book no longer exists on the server.", status=404)
        if response.status_code not in (200, 207):
            # The body stays in the log: echoing it would let a connection
            # test read whatever page sits at the URL.
            logger.debug(
                "CardDAV %s %s -> %s: %s", method, url, response.status_code,
                response.text[:500],
            )
            raise CardDavError(
                f"The CardDAV server refused the {what}.",
                detail=f"HTTP {response.status_code}.",
                status=response.status_code,
            )
        return response

    @staticmethod
    def _tree(response: httpx.Response) -> ET.Element:
        try:
            return ET.fromstring(response.content)
        except ET.ParseError as e:
            raise CardDavError(
                tr("The CardDAV server sent a reply I could not parse."), detail=str(e)
            ) from e

    # --- discovery -----------------------------------------------------------

    async def _principal(self) -> str:
        candidates = [
            self._entry_point,
            urljoin(self._entry_point + "/", "/.well-known/carddav"),
        ]
        last_error: CardDavError | None = None
        for url in candidates:
            try:
                response = await self._request(
                    "PROPFIND", url, body=_PROPFIND_PRINCIPAL, depth="0",
                    what="principal lookup",
                )
            except CardDavError as e:
                last_error = e
                continue
            node = self._tree(response).find(".//d:current-user-principal/d:href", NS)
            if node is not None and node.text:
                return self.absolute(node.text.strip())
        if last_error is not None:
            raise last_error
        raise CardDavError(
            tr("The server did not say which principal this login belongs to."),
            detail="It may not be a CardDAV server, or the URL may point elsewhere.",
        )

    async def home(self) -> str:
        """The collection holding this account's address books, found once."""
        if self._home:
            return self._home
        principal = await self._principal()
        response = await self._request(
            "PROPFIND", principal, body=_PROPFIND_HOME, depth="0",
            what="address book home lookup",
        )
        node = self._tree(response).find(".//card:addressbook-home-set/d:href", NS)
        if node is None or not node.text:
            raise CardDavError(tr("The server exposed no address book for this account."))
        self._home = self.absolute(node.text.strip())
        self.account.discovered_home = self._home
        logger.info("CardDAV home for %s: %s", self.account.address, self._home)
        return self._home

    async def _list_books(self) -> list[AddressBook]:
        home = await self.home()
        response = await self._request(
            "PROPFIND", home, body=_PROPFIND_BOOKS, depth="1", what="address book listing"
        )
        books: list[AddressBook] = []
        for entry in self._tree(response).findall(".//d:response", NS):
            href = entry.find("d:href", NS)
            if href is None or not href.text:
                continue
            if entry.find(".//d:resourcetype/card:addressbook", NS) is None:
                continue
            display = entry.find(".//d:displayname", NS)
            ctag = entry.find(".//cs:getctag", NS)
            path = href.text.strip()
            books.append(
                AddressBook(
                    href=path,
                    name=(display.text or "").strip()
                    if display is not None and display.text
                    else path.rstrip("/").rpartition("/")[2],
                    ctag=(ctag.text or "").strip() if ctag is not None and ctag.text else "",
                )
            )
        books.sort(key=lambda book: book.name.lower())
        return books

    async def check(self) -> dict[str, Any]:
        """Log in and list the address books, for the connection test."""
        books = await self._list_books()
        return {"ok": True, "home": self._home, "books": [b.name for b in books]}

    # --- reading -------------------------------------------------------------

    async def contacts(self, *, refresh: bool = False) -> list[Contact]:
        """Every card of every address book, read again only where it changed."""
        now = _time.time()
        if self._books is not None and not refresh and now - self._read_at < RECHECK_SECONDS:
            return self._all()
        listed = await self._list_books()
        known = self._books or {}
        books: dict[str, AddressBook] = {}
        budget = MAX_CONTACTS
        for book in listed:
            previous = known.get(book.href)
            if previous is not None:
                book.cards = previous.cards
                if book.ctag and book.ctag == previous.ctag and not refresh:
                    books[book.href] = book
                    budget -= len(book.cards)
                    continue
            await self._sync(book, budget)
            budget -= len(book.cards)
            books[book.href] = book
        self._books = books
        self._read_at = now
        return self._all()

    def _all(self) -> list[Contact]:
        return [card for book in (self._books or {}).values() for card in book.cards.values()]

    async def _sync(self, book: AddressBook, budget: int) -> None:
        """List the cards of one book and read those that are new or changed."""
        response = await self._request(
            "PROPFIND", self.absolute(book.href), body=_PROPFIND_CARDS, depth="1",
            what="contact listing",
        )
        etags: dict[str, str] = {}
        for entry in self._tree(response).findall(".//d:response", NS):
            href = entry.find("d:href", NS)
            if href is None or not href.text:
                continue
            path = href.text.strip()
            if path.rstrip("/") == book.href.rstrip("/"):
                continue  # the collection itself
            if entry.find(".//d:resourcetype/d:collection", NS) is not None:
                continue
            kind = entry.find(".//d:getcontenttype", NS)
            if kind is not None and kind.text and "vcard" not in kind.text.lower():
                continue
            etag = entry.find(".//d:getetag", NS)
            etags[path] = (etag.text or "").strip() if etag is not None and etag.text else ""
        if len(etags) > budget:
            logger.warning(
                "%s holds more than %d contacts; only the first are read.",
                self.account.address, MAX_CONTACTS,
            )
            etags = dict(list(etags.items())[: max(0, budget)])
        cards = {href: card for href, card in book.cards.items() if href in etags}
        stale = [href for href, etag in etags.items()
                 if href not in cards or not etag or cards[href].etag != etag]
        for start in range(0, len(stale), MULTIGET_BATCH):
            chunk = stale[start : start + MULTIGET_BATCH]
            body = _MULTIGET.format(
                hrefs="\n  ".join(f"<d:href>{escape(href)}</d:href>" for href in chunk)
            )
            response = await self._request(
                "REPORT", self.absolute(book.href), body=body, depth="1",
                what="contact reading",
            )
            for entry in self._tree(response).findall(".//d:response", NS):
                href = entry.find("d:href", NS)
                data = entry.find(".//card:address-data", NS)
                if href is None or not href.text or data is None or not data.text:
                    continue
                path = href.text.strip()
                etag = entry.find(".//d:getetag", NS)
                card = parse_vcard(
                    data.text,
                    href=path,
                    etag=(etag.text or "").strip() if etag is not None and etag.text
                    else etags.get(path, ""),
                    book=book.name,
                )
                if card is not None:
                    cards[path] = card
        book.cards = cards


async def _guard(request: httpx.Request) -> None:
    await netguard.acheck_host(request.url.host)
