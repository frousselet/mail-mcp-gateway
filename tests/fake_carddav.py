"""A small in-process CardDAV server, enough to drive CardDavClient for real.

It speaks what the gateway uses: PROPFIND for discovery (principal, home,
address books with their CTag, cards with their ETag) and REPORT
addressbook-multiget. Mounted as an ASGI app in the tests, so no socket.
"""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass, field
from xml.sax.saxutils import escape

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response
from starlette.routing import Route

USERNAME = "ada@example.test"
PASSWORD = "app-specific-password"
PRINCIPAL = "/principals/ada/"
HOME = "/addressbooks/ada/"

_OPEN = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<d:multistatus xmlns:d="DAV:" xmlns:card="urn:ietf:params:xml:ns:carddav" '
    'xmlns:cs="http://calendarserver.org/ns/">'
)


@dataclass
class FakeBook:
    href: str
    name: str
    cards: dict[str, tuple[str, str]] = field(default_factory=dict)  # href -> (vcard, etag)
    ctag: int = 0
    _seq: int = 0

    def put(self, name: str, vcard: str) -> str:
        self._seq += 1
        self.ctag += 1
        href = f"{self.href}{name}.vcf"
        self.cards[href] = (vcard, f'"e{self._seq}"')
        return href


class FakeCardDAVState:
    def __init__(self) -> None:
        self.username = USERNAME
        self.password = PASSWORD
        self.books: dict[str, FakeBook] = {
            f"{HOME}card/": FakeBook(f"{HOME}card/", "Contacts"),
        }
        self.requests: list[tuple[str, str, str]] = []  # (method, path, depth)
        self.multiget_hrefs: list[str] = []

    @property
    def book(self) -> FakeBook:
        return self.books[f"{HOME}card/"]


def vcard(uid: str, name: str, *lines: str) -> str:
    given, _, family = name.partition(" ")
    body = "\r\n".join(lines)
    return (
        "BEGIN:VCARD\r\nVERSION:3.0\r\n"
        f"UID:{uid}\r\nFN:{name}\r\nN:{family};{given};;;\r\n"
        + (body + "\r\n" if body else "")
        + "END:VCARD\r\n"
    )


def build_app(state: FakeCardDAVState) -> Starlette:
    def authorised(request: Request) -> bool:
        header = request.headers.get("authorization", "")
        if not header.startswith("Basic "):
            return False
        try:
            user, _, password = base64.b64decode(header[6:]).decode().partition(":")
        except Exception:
            return False
        return user == state.username and password == state.password

    async def handler(request: Request) -> Response:
        path = "/" + request.path_params.get("path", "")
        depth = request.headers.get("depth", "0")
        state.requests.append((request.method, path, depth))
        if not authorised(request):
            return Response("Unauthorized", status_code=401,
                            headers={"WWW-Authenticate": "Basic"})
        body = (await request.body()).decode("utf-8", errors="replace")
        if request.method == "PROPFIND":
            return _propfind(state, path, body, depth)
        if request.method == "REPORT":
            return _report(state, path, body)
        return PlainTextResponse("Not implemented", status_code=405)

    return Starlette(
        routes=[Route("/{path:path}", handler, methods=["PROPFIND", "REPORT", "GET"])]
    )


def _multistatus(parts: list[str]) -> Response:
    return Response(
        _OPEN + "".join(parts) + "</d:multistatus>",
        status_code=207,
        media_type="application/xml",
    )


def _propfind(state: FakeCardDAVState, path: str, body: str, depth: str) -> Response:
    if "current-user-principal" in body:
        return _multistatus([
            f"<d:response><d:href>{path}</d:href><d:propstat><d:prop>"
            f"<d:current-user-principal><d:href>{PRINCIPAL}</d:href>"
            "</d:current-user-principal></d:prop></d:propstat></d:response>"
        ])
    if "addressbook-home-set" in body:
        return _multistatus([
            f"<d:response><d:href>{PRINCIPAL}</d:href><d:propstat><d:prop>"
            f"<card:addressbook-home-set><d:href>{HOME}</d:href></card:addressbook-home-set>"
            "</d:prop></d:propstat></d:response>"
        ])
    if path == HOME and depth == "1":
        parts = [
            f"<d:response><d:href>{HOME}</d:href><d:propstat><d:prop>"
            "<d:resourcetype><d:collection/></d:resourcetype></d:prop></d:propstat></d:response>"
        ]
        for book in state.books.values():
            parts.append(
                f"<d:response><d:href>{book.href}</d:href><d:propstat><d:prop>"
                "<d:resourcetype><d:collection/><card:addressbook/></d:resourcetype>"
                f"<d:displayname>{escape(book.name)}</d:displayname>"
                f"<cs:getctag>ctag-{book.ctag}</cs:getctag>"
                "</d:prop></d:propstat></d:response>"
            )
        return _multistatus(parts)
    book = state.books.get(path)
    if book is not None and depth == "1":
        parts = [
            f"<d:response><d:href>{book.href}</d:href><d:propstat><d:prop>"
            "<d:resourcetype><d:collection/><card:addressbook/></d:resourcetype>"
            "</d:prop></d:propstat></d:response>"
        ]
        for href, (_, etag) in book.cards.items():
            parts.append(
                f"<d:response><d:href>{href}</d:href><d:propstat><d:prop>"
                f"<d:getetag>{escape(etag)}</d:getetag>"
                "<d:getcontenttype>text/vcard; charset=utf-8</d:getcontenttype>"
                "<d:resourcetype/></d:prop></d:propstat></d:response>"
            )
        return _multistatus(parts)
    return PlainTextResponse("Not found", status_code=404)


def _report(state: FakeCardDAVState, path: str, body: str) -> Response:
    book = state.books.get(path)
    if book is None or "addressbook-multiget" not in body:
        return PlainTextResponse("Not found", status_code=404)
    parts = []
    for href in re.findall(r"<d:href>([^<]+)</d:href>", body):
        state.multiget_hrefs.append(href)
        card = book.cards.get(href)
        if card is None:
            continue
        data, etag = card
        parts.append(
            f"<d:response><d:href>{href}</d:href><d:propstat><d:prop>"
            f"<d:getetag>{escape(etag)}</d:getetag>"
            f"<card:address-data>{escape(data)}</card:address-data>"
            "</d:prop></d:propstat></d:response>"
        )
    return _multistatus(parts)
