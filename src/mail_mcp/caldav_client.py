"""CalDAV client: discovery, reading, and writing calendar entries.

CalDAV (RFC 4791) is WebDAV with calendar verbs: ``PROPFIND`` to walk the
hierarchy, ``REPORT`` to query events in a time range, and plain ``PUT`` and
``DELETE`` to write. Discovery follows RFC 6764: from an entry point, find the
``current-user-principal``, then that principal's ``calendar-home-set``, then
the calendars inside it.

Writes are conditional. A ``PUT`` that replaces an existing event carries
``If-Match`` with the ETag the event was read with, so a change made elsewhere
between the read and the write is rejected (412) instead of being silently
overwritten. New events use ``If-None-Match: *`` so two agents cannot create
the same one twice.
"""

from __future__ import annotations

import logging
import re
import time as _time
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from typing import Any
from urllib.parse import unquote, urljoin, urlparse, urlsplit
from xml.etree import ElementTree as ET

import httpx
from icalendar import Calendar

from mail_mcp import netguard
from mail_mcp.calendars import CalendarAccount
from mail_mcp.events import (
    EventRecord,
    caldav_stamp,
    expand_events,
    master_of,
    parse_events,
    zone,
)
from mail_mcp.i18n import tr
from mail_mcp.tasks import TaskRecord, master_task, parse_tasks, sort_key

logger = logging.getLogger("mail-mcp.caldav")

DAV = "DAV:"
CALDAV = "urn:ietf:params:xml:ns:caldav"
APPLE = "http://apple.com/ns/ical/"
NS = {"d": DAV, "c": CALDAV, "a": APPLE}

for prefix, uri in (("d", DAV), ("c", CALDAV), ("a", APPLE)):
    ET.register_namespace(prefix, uri)

_PROPFIND_PRINCIPAL = """<?xml version="1.0" encoding="utf-8"?>
<d:propfind xmlns:d="DAV:"><d:prop><d:current-user-principal/></d:prop></d:propfind>"""

_PROPFIND_HOME = """<?xml version="1.0" encoding="utf-8"?>
<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
  <d:prop><c:calendar-home-set/></d:prop></d:propfind>"""

_PROPFIND_CALENDARS = """<?xml version="1.0" encoding="utf-8"?>
<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"
            xmlns:a="http://apple.com/ns/ical/">
  <d:prop>
    <d:resourcetype/><d:displayname/><d:current-user-privilege-set/>
    <c:supported-calendar-component-set/><c:calendar-description/>
    <a:calendar-color/>
  </d:prop></d:propfind>"""

_REPORT_TIME_RANGE = """<?xml version="1.0" encoding="utf-8"?>
<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
  <d:prop><d:getetag/><c:calendar-data/></d:prop>
  <c:filter>
    <c:comp-filter name="VCALENDAR">
      <c:comp-filter name="VEVENT">
        <c:time-range start="{start}" end="{end}"/>
      </c:comp-filter>
    </c:comp-filter>
  </c:filter>
</c:calendar-query>"""

_REPORT_BY_UID = """<?xml version="1.0" encoding="utf-8"?>
<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
  <d:prop><d:getetag/><c:calendar-data/></d:prop>
  <c:filter>
    <c:comp-filter name="VCALENDAR">
      <c:comp-filter name="{component}">
        <c:prop-filter name="UID">
          <c:text-match collation="i;octet">{uid}</c:text-match>
        </c:prop-filter>
      </c:comp-filter>
    </c:comp-filter>
  </c:filter>
</c:calendar-query>"""

_REPORT_TASKS = """<?xml version="1.0" encoding="utf-8"?>
<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
  <d:prop><d:getetag/><c:calendar-data/></d:prop>
  <c:filter>
    <c:comp-filter name="VCALENDAR">
      <c:comp-filter name="VTODO"/>
    </c:comp-filter>
  </c:filter>
</c:calendar-query>"""


# The entries of a collection with their ETags, for the index to see what
# changed (RFC 4918 9.1, depth 1): the collection answers too, and is skipped.
_PROPFIND_MEMBERS = """<?xml version="1.0" encoding="utf-8"?>
<d:propfind xmlns:d="DAV:"><d:prop><d:resourcetype/><d:getetag/></d:prop></d:propfind>"""

# Some entries of a collection, by href (RFC 4791 7.9).
_REPORT_MULTIGET = """<?xml version="1.0" encoding="utf-8"?>
<c:calendar-multiget xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
  <d:prop><d:getetag/><c:calendar-data/></d:prop>
{hrefs}
</c:calendar-multiget>"""

# Every entry of a calendar, with only its UIDs (RFC 4791 9.6): what is left to
# find an entry by UID on a server that refuses UID filters. A server that
# ignores the partial request sends the entries whole, which works too.
_REPORT_UIDS = """<?xml version="1.0" encoding="utf-8"?>
<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
  <d:prop>
    <d:getetag/>
    <c:calendar-data>
      <c:comp name="VCALENDAR"><c:comp name="{component}"><c:prop name="UID"/></c:comp></c:comp>
    </c:calendar-data>
  </d:prop>
  <c:filter>
    <c:comp-filter name="VCALENDAR">
      <c:comp-filter name="{component}"/>
    </c:comp-filter>
  </c:filter>
</c:calendar-query>"""


class CalDavError(RuntimeError):
    """Raised for any CalDAV failure, with a message fit for an agent.

    ``account_id`` names the calendar account whose password was refused, when one was.
    """

    def __init__(self, message: str, *, detail: str = "", status: int = 0, account_id: str = ""):
        self.message = message
        self.detail = detail
        self.status = status
        self.account_id = account_id
        super().__init__(f"{message} {detail}".strip())


@dataclass
class CalendarInfo:
    href: str
    name: str
    description: str = ""
    color: str = ""
    read_only: bool = False
    # What it may hold (VEVENT, VTODO...); empty when the server does not
    # say, which means anything (RFC 4791 5.2.3).
    components: frozenset[str] = frozenset()

    def holds(self, component: str) -> bool:
        return not self.components or component in self.components

    def matches(self, selector: str) -> bool:
        wanted = selector.strip().lower().rstrip("/")
        return wanted in (self.name.lower(), self.href.lower().rstrip("/"))


def resource_path(href: str) -> str:
    """The path of an href, as the server spelled it (an absolute URL loses its host)."""
    return urlsplit(href).path or href


def usable_etag(etag: str) -> str:
    """The ETag to put in ``If-Match``, or "" when there is none to trust.

    A weak validator (``W/"..."``) is not allowed in ``If-Match`` (RFC 9110,
    13.1.1), and an empty one means the server gave us nothing to be
    conditional about.
    """
    cleaned = (etag or "").strip()
    if not cleaned or cleaned.upper().startswith("W/"):
        return ""
    return cleaned


def _escape(value: str) -> str:
    return (
        value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    )


class CalDavClient:
    """Async CalDAV client for one account.

    ``transport`` exists for the test suite, which mounts a fake CalDAV server
    as an ASGI app instead of opening a socket.
    """

    def __init__(
        self, account: CalendarAccount, *, transport: httpx.AsyncBaseTransport | None = None
    ):
        self.account = account
        self._entry_point = account.entry_point()
        if not self._entry_point:
            raise CalDavError(
                tr("No CalDAV server is known for {address}. Set the URL.", address=account.address)
            )
        self._client = httpx.AsyncClient(
            auth=httpx.BasicAuth(account.username, account.secret),
            timeout=account.timeout,
            verify=account.verify_ssl,
            follow_redirects=True,
            max_redirects=5,
            transport=transport or netguard.pinned_transport(verify=account.verify_ssl),
            headers={"User-Agent": "multi-mcp-gateway/0.1 CalDAV"},
            # Every hop, redirects included, is checked against the network
            # policy before the request (and its credentials) leaves.
            event_hooks={"request": [_guard]},
        )
        self._home: str = account.discovered_home or ""
        self._collections: list[CalendarInfo] | None = None
        # iCloud answers every calendar-query with a UID filter with 412
        # (python-caldav issue 783): once a server has refused one, entries
        # are found by UID without it.
        self._uid_filter_refused = False
        self._last_used = 0.0  # read by the registry to close idle clients
        # Called after each write the server accepted (the calendar index
        # reads the account again).
        self.on_change: Any = None

    async def close(self) -> None:
        await self._client.aclose()

    # --- plumbing ------------------------------------------------------------

    def absolute(self, href: str) -> str:
        """Turn a server-relative href into an absolute URL."""
        if href.startswith(("http://", "https://")):
            return href
        base = self._home or self._entry_point
        parsed = urlparse(base)
        return f"{parsed.scheme}://{parsed.netloc}{href}"

    async def _request(
        self,
        method: str,
        url: str,
        *,
        body: str | bytes | None = None,
        headers: dict[str, str] | None = None,
        expected: tuple[int, ...] = (200, 201, 204, 207),
        what: str = "request",
    ) -> httpx.Response:
        # A 302 or 303 turns a PUT or DELETE into a GET (that is what the
        # status codes mean), which then answers 200: the write would be
        # reported as done without having happened. Writes do not follow.
        writes = method in ("PUT", "DELETE")
        self._last_used = _time.time()
        try:
            response = await self._client.request(
                method,
                url,
                content=body,
                headers=headers or {},
                follow_redirects=not writes,
            )
        except netguard.TargetError as e:
            raise CalDavError(str(e)) from e
        except httpx.HTTPError as e:
            raise CalDavError(
                tr("Cannot reach the CalDAV server at {url}.", url=url), detail=str(e)
            ) from e

        if writes and 300 <= response.status_code < 400:
            raise CalDavError(
                f"The CalDAV server redirected the {what} elsewhere, so nothing "
                "was written.",
                detail=f"HTTP {response.status_code} to "
                f"{response.headers.get('Location', '?')}. Check the calendar URL.",
                status=response.status_code,
            )

        if response.status_code == 401 or (response.status_code == 403 and not writes):
            raise CalDavError(
                tr("CalDAV login rejected for {address}.", address=self.account.address),
                detail="Apple iCloud needs an app-specific password, not your "
                "Apple ID password.",
                status=response.status_code,
                account_id=self.account.account_id,
            )
        if response.status_code == 403:
            # Signed in (the entry was just read), but this write is refused:
            # the server names the rule it applied, when it says one.
            raise CalDavError(
                f"The CalDAV server refused the {what}.",
                detail=_refusal(response),
                status=403,
            )
        if response.status_code == 412 and writes:
            raise CalDavError(
                "The server rejected the write because the entry changed "
                "underneath it. The change was re-applied to the newer version "
                "and rejected again, so something else is editing it right now.",
                detail=_preconditions(response),
                status=412,
            )
        if response.status_code == 404:
            raise CalDavError(
                "That calendar, list or entry no longer exists on the server.", status=404
            )
        if response.status_code not in expected:
            # The body stays in the log: echoing it would let a connection
            # test read whatever page sits at the URL.
            logger.debug(
                "CalDAV %s %s -> %s: %s", method, url, response.status_code,
                response.text[:500],
            )
            raise CalDavError(
                f"The CalDAV server refused the {what}.",
                detail=f"HTTP {response.status_code}.",
                status=response.status_code,
            )
        if writes and self.on_change is not None:
            self.on_change()
        return response

    @staticmethod
    def _tree(response: httpx.Response) -> ET.Element:
        try:
            return ET.fromstring(response.content)
        except ET.ParseError as e:
            raise CalDavError(
                tr("The CalDAV server sent a reply I could not parse."), detail=str(e)
            ) from e

    # --- discovery -----------------------------------------------------------

    async def _principal(self) -> str:
        """Find the current user's principal URL (RFC 5397 / RFC 6764)."""
        candidates = [self._entry_point, urljoin(self._entry_point + "/", "/.well-known/caldav")]
        last_error: CalDavError | None = None
        for url in candidates:
            try:
                response = await self._request(
                    "PROPFIND",
                    url,
                    body=_PROPFIND_PRINCIPAL,
                    headers={"Depth": "0", "Content-Type": "application/xml; charset=utf-8"},
                    what="principal lookup",
                )
            except CalDavError as e:
                last_error = e
                continue
            node = self._tree(response).find(".//d:current-user-principal/d:href", NS)
            if node is not None and node.text:
                return self.absolute(node.text.strip())
        if last_error is not None:
            raise last_error
        raise CalDavError(
            tr("The server did not say which principal this login belongs to."),
            detail="It may not be a CalDAV server, or the URL may point elsewhere.",
        )

    async def calendar_home(self) -> str:
        """The collection holding this account's calendars, discovered once."""
        if self._home:
            return self._home
        principal = await self._principal()
        response = await self._request(
            "PROPFIND",
            principal,
            body=_PROPFIND_HOME,
            headers={"Depth": "0", "Content-Type": "application/xml; charset=utf-8"},
            what="calendar home lookup",
        )
        node = self._tree(response).find(".//c:calendar-home-set/d:href", NS)
        if node is None or not node.text:
            raise CalDavError(tr("The server exposed no calendar home for this account."))
        self._home = self.absolute(node.text.strip())
        self.account.discovered_home = self._home
        logger.info("CalDAV home for %s: %s", self.account.address, self._home)
        return self._home

    async def _list_collections(self, refresh: bool = False) -> list[CalendarInfo]:
        """Every calendar collection of the account: events, tasks or both."""
        if self._collections is not None and not refresh:
            return self._collections
        home = await self.calendar_home()
        response = await self._request(
            "PROPFIND",
            home,
            body=_PROPFIND_CALENDARS,
            headers={"Depth": "1", "Content-Type": "application/xml; charset=utf-8"},
            what="calendar listing",
        )
        collections: list[CalendarInfo] = []
        for entry in self._tree(response).findall(".//d:response", NS):
            href_node = entry.find("d:href", NS)
            if href_node is None or not href_node.text:
                continue
            href = href_node.text.strip()
            if entry.find(".//d:resourcetype/c:calendar", NS) is None:
                continue
            components = entry.findall(".//c:supported-calendar-component-set/c:comp", NS)
            names = frozenset(c.get("name", "").upper() for c in components) - {""}
            privileges = entry.findall(".//d:current-user-privilege-set/d:privilege", NS)
            can_write = not privileges or any(
                privilege.find("d:write", NS) is not None
                or privilege.find("d:write-content", NS) is not None
                or privilege.find("d:all", NS) is not None
                for privilege in privileges
            )
            display = entry.find(".//d:displayname", NS)
            description = entry.find(".//c:calendar-description", NS)
            color = entry.find(".//a:calendar-color", NS)
            collections.append(
                CalendarInfo(
                    href=href,
                    name=(display.text or "").strip()
                    if display is not None and display.text
                    else href.rstrip("/").rpartition("/")[2],
                    description=(description.text or "").strip()
                    if description is not None and description.text
                    else "",
                    color=(color.text or "").strip()
                    if color is not None and color.text
                    else "",
                    read_only=not can_write,
                    components=names,
                )
            )
        collections.sort(key=lambda c: c.name.lower())
        self._collections = collections
        return collections

    async def list_calendars(self, refresh: bool = False) -> list[CalendarInfo]:
        """List the calendars that can hold events."""
        return [c for c in await self._list_collections(refresh) if c.holds("VEVENT")]

    async def list_task_lists(self, refresh: bool = False) -> list[CalendarInfo]:
        """List the collections that can hold tasks (VTODO)."""
        return [c for c in await self._list_collections(refresh) if c.holds("VTODO")]

    async def resolve_calendar(self, selector: str | None = None) -> CalendarInfo:
        """Pick the calendar a call is about, by name or href."""
        calendars = await self.list_calendars()
        if not calendars:
            raise CalDavError("This account has no calendar the agent can use.")
        wanted = (selector or self.account.default_calendar or "").strip()
        if wanted:
            for calendar in calendars:
                if calendar.matches(wanted):
                    return calendar
            known = ", ".join(c.name for c in calendars)
            raise CalDavError(
                f"No calendar named {wanted!r}. Available: {known}."
            )
        return calendars[0]

    async def resolve_task_list(self, selector: str | None = None) -> CalendarInfo:
        """Pick the task list a call is about, by name or href.

        Without a name: the account's default task list, else the first list
        that holds tasks only (a calendar that also takes tasks is rarely
        where a person keeps them), else the first one.
        """
        lists = await self.list_task_lists()
        if not lists:
            raise CalDavError(
                f"{self.account.address} has no task list: none of its calendar "
                "collections takes tasks (VTODO)."
            )
        wanted = (selector or self.account.default_task_list or "").strip()
        if wanted:
            for task_list in lists:
                if task_list.matches(wanted):
                    return task_list
            known = ", ".join(t.name for t in lists)
            raise CalDavError(f"No task list named {wanted!r}. Available: {known}.")
        only_tasks = [t for t in lists if t.components == frozenset({"VTODO"})]
        return (only_tasks or lists)[0]

    async def check(self) -> dict[str, Any]:
        """Log in and report what was found, for the connection test."""
        collections = await self._list_collections(refresh=True)
        return {
            "ok": True,
            "home": self._home,
            "calendars": [
                {"name": c.name, "href": c.href, "read_only": c.read_only}
                for c in collections
                if c.holds("VEVENT")
            ],
            "task_lists": [
                {"name": c.name, "href": c.href, "read_only": c.read_only}
                for c in collections
                if c.holds("VTODO")
            ],
        }

    # --- reading -------------------------------------------------------------

    def _parse_multistatus(
        self,
        response: httpx.Response,
        calendar: CalendarInfo,
        window: tuple[datetime, datetime] | None = None,
    ) -> list[EventRecord]:
        records: list[EventRecord] = []
        for entry in self._tree(response).findall(".//d:response", NS):
            href_node = entry.find("d:href", NS)
            data_node = entry.find(".//c:calendar-data", NS)
            if href_node is None or data_node is None or not data_node.text:
                continue
            etag_node = entry.find(".//d:getetag", NS)
            options = {
                "href": href_node.text.strip(),
                "etag": usable_etag(etag_node.text or "") if etag_node is not None else "",
                "calendar": calendar.name,
            }
            if window is not None:
                records += expand_events(data_node.text, *window, **options)
            else:
                records += parse_events(data_node.text, **options)
        return records

    async def events_between(
        self, start: datetime, end: datetime, *, calendar: str | None = None
    ) -> tuple[list[EventRecord], CalendarInfo]:
        """Occurrences overlapping a time range, recurring events expanded."""
        target = await self.resolve_calendar(calendar)
        body = _REPORT_TIME_RANGE.format(
            start=caldav_stamp(start), end=caldav_stamp(end)
        )
        response = await self._request(
            "REPORT",
            self.absolute(target.href),
            body=body,
            headers={"Depth": "1", "Content-Type": "application/xml; charset=utf-8"},
            what="event query",
        )
        records = self._parse_multistatus(response, target, window=(start, end))
        tz = zone(self.account.timezone)
        records.sort(key=lambda r: _sort_key(r, tz))
        return records, target

    async def find_by_uid(
        self, uid: str, *, calendar: str | None = None
    ) -> tuple[EventRecord | None, CalendarInfo]:
        """Find one event by its UID inside a calendar."""
        target = await self.resolve_calendar(calendar)
        found = await self._resource_by_uid(target, uid, "VEVENT")
        if found is None:
            return None, target
        href, raw, etag = found
        records = [
            r
            for r in parse_events(raw, href=href, etag=etag, calendar=target.name)
            if r.uid == uid
        ]
        return master_of(records), target

    async def _resource_by_uid(
        self, target: CalendarInfo, uid: str, component: str
    ) -> tuple[str, bytes, str] | None:
        """``(href, data, etag)`` of the entry of ``target`` carrying ``uid``.

        Three ways, cheapest first:

        1. Read it at ``<UID>.ics``, the name this gateway gives the entries
           it creates.
        2. Ask for it with a UID filter (RFC 4791 9.7.5), unless this server
           already refused one.
        3. List the UIDs of every entry, then read the one that matches.
        """
        guess = target.href.rstrip("/") + f"/{_safe_name(uid)}.ics"
        try:
            raw, etag = await self._get(guess, "entry fetch")
        except CalDavError as e:
            if e.status in (0, 401):
                raise
        else:
            if uid in _uids(raw, component):
                return guess, raw, etag

        if not self._uid_filter_refused:
            body = _REPORT_BY_UID.format(component=component, uid=_escape(uid))
            try:
                response = await self._request(
                    "REPORT",
                    self.absolute(target.href),
                    body=body,
                    headers={"Depth": "1", "Content-Type": "application/xml; charset=utf-8"},
                    what="lookup by UID",
                )
            except CalDavError as e:
                if e.status in (0, 401, 404):
                    raise
                self._uid_filter_refused = True
                logger.info(
                    "CalDAV server of %s refused a UID filter (HTTP %s); "
                    "listing the UIDs instead",
                    self.account.address,
                    e.status,
                )
            else:
                return self._only_one(
                    target, uid, self._entries(response, uid, component)
                )

        response = await self._request(
            "REPORT",
            self.absolute(target.href),
            body=_REPORT_UIDS.format(component=component),
            headers={"Depth": "1", "Content-Type": "application/xml; charset=utf-8"},
            what="UID listing",
        )
        match = self._only_one(target, uid, self._entries(response, uid, component))
        if match is None:
            return None
        href = match[0]
        raw, etag = await self._get(href, "entry fetch")
        return href, raw, etag

    def _entries(
        self, response: httpx.Response, uid: str, component: str
    ) -> list[tuple[str, bytes, str]]:
        """The entries of a multistatus that carry exactly this UID.

        A text-match is a substring match (RFC 4791 9.7.5): "abc" also finds
        "xabcx", so only an exact UID counts.
        """
        out: list[tuple[str, bytes, str]] = []
        for entry in self._tree(response).findall(".//d:response", NS):
            href_node = entry.find("d:href", NS)
            data_node = entry.find(".//c:calendar-data", NS)
            if href_node is None or not href_node.text or data_node is None:
                continue
            data = (data_node.text or "").encode()
            if uid not in _uids(data, component):
                continue
            etag_node = entry.find(".//d:getetag", NS)
            etag = usable_etag(etag_node.text or "") if etag_node is not None else ""
            out.append((href_node.text.strip(), data, etag))
        return out

    @staticmethod
    def _only_one(
        target: CalendarInfo, uid: str, entries: list[tuple[str, bytes, str]]
    ) -> tuple[str, bytes, str] | None:
        """Two resources claiming the same UID is a question, not a coin toss."""
        hrefs = {href for href, _, _ in entries}
        if len(hrefs) > 1:
            raise CalDavError(
                f"{len(hrefs)} entries in {target.name!r} carry the UID {uid}, so "
                "I will not guess which one you mean.",
                detail="Fix the duplicate in a calendar app.",
            )
        return entries[0] if entries else None

    async def _get(self, href: str, what: str) -> tuple[bytes, str]:
        response = await self._request(
            "GET", self.absolute(href), what=what, expected=(200,)
        )
        return response.content, usable_etag(response.headers.get("ETag", ""))

    async def fetch(self, href: str, calendar: str = "") -> EventRecord:
        """Read one calendar resource by its href."""
        raw, etag = await self._get(href, "event fetch")
        master = master_of(parse_events(raw, href=href, etag=etag, calendar=calendar))
        if master is None:
            raise CalDavError("That calendar entry holds no event.")
        return master

    # --- reading a whole collection (the calendar index) ---------------------

    async def collections(self, refresh: bool = False) -> list[CalendarInfo]:
        """Every collection that holds events or tasks."""
        found = await self._list_collections(refresh)
        return [c for c in found if c.holds("VEVENT") or c.holds("VTODO")]

    async def members(self, collection: CalendarInfo) -> dict[str, str]:
        """``{path: ETag}`` of every entry of a collection, paths as the server
        spells them.

        The ETag is kept as the server wrote it, weak or not: here it only
        tells whether an entry changed.
        """
        response = await self._request(
            "PROPFIND",
            self.absolute(collection.href),
            body=_PROPFIND_MEMBERS,
            headers={"Depth": "1", "Content-Type": "application/xml; charset=utf-8"},
            what="calendar listing",
        )
        own = unquote(resource_path(collection.href)).rstrip("/")
        found: dict[str, str] = {}
        for entry in self._tree(response).findall(".//d:response", NS):
            href_node = entry.find("d:href", NS)
            if href_node is None or not href_node.text:
                continue
            path = resource_path(href_node.text.strip())
            itself = unquote(path).rstrip("/") == own
            if itself or entry.find(".//d:resourcetype/d:collection", NS) is not None:
                continue
            etag_node = entry.find(".//d:getetag", NS)
            found[path] = (etag_node.text or "").strip() if etag_node is not None else ""
        return found

    async def fetch_many(
        self, collection: CalendarInfo, paths: list[str]
    ) -> list[tuple[str, str, bytes]]:
        """``(path, ETag, iCalendar)`` of these entries, in one request.

        A server that refuses the request has each entry fetched on its own.
        An entry gone meanwhile is left out.
        """
        if not paths:
            return []
        body = _REPORT_MULTIGET.format(
            hrefs="\n".join(f"  <d:href>{_escape(path)}</d:href>" for path in paths)
        )
        try:
            response = await self._request(
                "REPORT",
                self.absolute(collection.href),
                body=body,
                headers={"Depth": "1", "Content-Type": "application/xml; charset=utf-8"},
                what="calendar read",
            )
        except CalDavError as e:
            if e.status not in (400, 403, 404, 405, 415, 422, 501):
                raise
            return await self._fetch_each(paths)
        # The answer may spell an href otherwise (encoded or not): matched decoded.
        wanted = {unquote(path): path for path in paths}
        out: list[tuple[str, str, bytes]] = []
        for entry in self._tree(response).findall(".//d:response", NS):
            href_node = entry.find("d:href", NS)
            data_node = entry.find(".//c:calendar-data", NS)
            if href_node is None or not href_node.text or data_node is None:
                continue
            path = wanted.get(unquote(resource_path(href_node.text.strip())))
            if path is None or not data_node.text:
                continue
            etag_node = entry.find(".//d:getetag", NS)
            etag = (etag_node.text or "").strip() if etag_node is not None else ""
            out.append((path, etag, data_node.text.encode()))
        return out

    async def _fetch_each(self, paths: list[str]) -> list[tuple[str, str, bytes]]:
        out: list[tuple[str, str, bytes]] = []
        for path in paths:
            try:
                response = await self._request(
                    "GET", self.absolute(path), what="calendar read", expected=(200,)
                )
            except CalDavError as e:
                if e.status == 404:
                    continue
                raise
            out.append((path, response.headers.get("ETag", "").strip(), response.content))
        return out

    # --- tasks ---------------------------------------------------------------

    def _parse_tasks(self, response: httpx.Response, task_list: CalendarInfo) -> list[TaskRecord]:
        tasks: list[TaskRecord] = []
        for entry in self._tree(response).findall(".//d:response", NS):
            href_node = entry.find("d:href", NS)
            data_node = entry.find(".//c:calendar-data", NS)
            if href_node is None or data_node is None or not data_node.text:
                continue
            etag_node = entry.find(".//d:getetag", NS)
            try:
                records = parse_tasks(
                    data_node.text,
                    href=href_node.text.strip(),
                    etag=usable_etag(etag_node.text or "") if etag_node is not None else "",
                    task_list=task_list.name,
                )
            except ValueError as e:
                # One unreadable entry should not hide the whole list.
                logger.info("Skipping a task in %s: %s", task_list.name, e)
                continue
            master = master_task(records)
            if master is not None:
                tasks.append(master)
        return tasks

    async def tasks_in(self, task_list: str | None = None) -> tuple[list[TaskRecord], CalendarInfo]:
        """Every task of a list, open ones first, the soonest due first."""
        target = await self.resolve_task_list(task_list)
        response = await self._request(
            "REPORT",
            self.absolute(target.href),
            body=_REPORT_TASKS,
            headers={"Depth": "1", "Content-Type": "application/xml; charset=utf-8"},
            what="task query",
        )
        tasks = self._parse_tasks(response, target)
        tasks.sort(key=lambda t: sort_key(t, self.account.timezone))
        return tasks, target

    async def find_task(
        self, uid: str, *, task_list: str | None = None
    ) -> tuple[TaskRecord | None, CalendarInfo]:
        """Find one task by its UID inside a list."""
        target = await self.resolve_task_list(task_list)
        found = await self._resource_by_uid(target, uid, "VTODO")
        if found is None:
            return None, target
        href, raw, etag = found
        tasks = [
            t
            for t in parse_tasks(raw, href=href, etag=etag, task_list=target.name)
            if t.uid == uid
        ]
        return master_task(tasks), target

    async def fetch_task(self, href: str, task_list: str = "") -> TaskRecord:
        """Read one task by its href."""
        raw, etag = await self._get(href, "task fetch")
        master = master_task(parse_tasks(raw, href=href, etag=etag, task_list=task_list))
        if master is None:
            raise CalDavError("That calendar entry holds no task.")
        return master

    # --- writing -------------------------------------------------------------

    def _guard_read_only(self, action: str) -> None:
        if self.account.read_only:
            error = CalDavError(
                f"{self.account.address} is connected read-only, so {action} is "
                "not allowed. Change that in the web UI if you meant to."
            )
            error.activity_status = "denied"
            raise error

    async def create(
        self, ics: bytes, uid: str, *, calendar: str | None = None
    ) -> tuple[str, CalendarInfo]:
        """PUT a new event; returns its href."""
        self._guard_read_only("creating events")
        target = await self.resolve_calendar(calendar)
        if target.read_only:
            raise CalDavError(f"The calendar {target.name!r} is read-only on the server.")
        return await self._put_new(target, ics, uid, "new event"), target

    async def create_task(
        self, ics: bytes, uid: str, *, task_list: str | None = None
    ) -> tuple[str, CalendarInfo]:
        """PUT a new task; returns its href."""
        self._guard_read_only("creating tasks")
        target = await self.resolve_task_list(task_list)
        if target.read_only:
            raise CalDavError(f"The task list {target.name!r} is read-only on the server.")
        return await self._put_new(target, ics, uid, "new task"), target

    async def _put_new(self, target: CalendarInfo, ics: bytes, uid: str, what: str) -> str:
        href = target.href.rstrip("/") + f"/{_safe_name(uid)}.ics"
        await self._request(
            "PUT",
            self.absolute(href),
            body=ics,
            headers={
                "Content-Type": "text/calendar; charset=utf-8",
                "If-None-Match": "*",
            },
            expected=(200, 201, 204),
            what=what,
        )
        return href

    async def replace(
        self, href: str, ics: bytes, etag: str = "", *, action: str = "changing events"
    ) -> None:
        """PUT over an existing event, refusing to clobber a newer version."""
        self._guard_read_only(action)
        headers = {"Content-Type": "text/calendar; charset=utf-8"}
        if etag:
            headers["If-Match"] = etag
        await self._request(
            "PUT",
            self.absolute(href),
            body=ics,
            headers=headers,
            expected=(200, 201, 204),
            what="event update",
        )

    async def update_resource(
        self,
        href: str,
        transform,
        *,
        calendar: str = "",
        attempts: int = 2,
        read=None,
        action: str = "changing events",
    ) -> Any:
        """Read a resource, apply ``transform`` to its bytes, write it back.

        The validator comes from **this** GET, not from the REPORT that found
        the event: several servers, iCloud among them, hand out ETags in a
        ``calendar-query`` that do not match the resource's current validator,
        which would make every conditional write fail with 412 even when
        nobody else touched the event.

        If the write still loses a race, the whole read-modify-write is
        replayed once against the newer version before giving up, so a change
        the agent asked for is not dropped because of a concurrent edit it
        could not have known about.

        ``read`` turns an href into a record (events by default, or
        ``fetch_task``); the record read before the write is returned.
        """
        self._guard_read_only(action)
        read = read or self.fetch
        last_error: CalDavError | None = None
        for attempt in range(max(1, attempts)):
            current = await read(href, calendar)
            updated = transform(current.raw)
            try:
                await self.replace(href, updated, etag=current.etag, action=action)
                return current
            except CalDavError as e:
                if e.status != 412:
                    raise
                last_error = e
                logger.info(
                    "Conditional write on %s lost a race (attempt %d); re-reading",
                    href,
                    attempt + 1,
                )
        raise last_error or CalDavError("The entry could not be updated.")

    async def delete_resource(
        self,
        href: str,
        *,
        calendar: str = "",
        attempts: int = 2,
        read=None,
        action: str = "deleting events",
    ) -> Any:
        """Delete a resource, conditional on the version just read."""
        self._guard_read_only(action)
        read = read or self.fetch
        last_error: CalDavError | None = None
        for attempt in range(max(1, attempts)):
            current = await read(href, calendar)
            try:
                await self.delete(href, etag=current.etag, action=action)
                return current
            except CalDavError as e:
                if e.status != 412:
                    raise
                last_error = e
                logger.info(
                    "Conditional delete on %s lost a race (attempt %d); re-reading",
                    href,
                    attempt + 1,
                )
        raise last_error or CalDavError("The entry could not be deleted.")

    async def delete(self, href: str, etag: str = "", *, action: str = "deleting events") -> None:
        self._guard_read_only(action)
        headers = {"If-Match": etag} if etag else {}
        await self._request(
            "DELETE",
            self.absolute(href),
            headers=headers,
            expected=(200, 204, 404),
            what="event deletion",
        )


def _preconditions(response: httpx.Response) -> str:
    """The CalDAV or WebDAV preconditions a refusal names (RFC 4918 16).

    Only the element names are kept, never text from the body: they say which
    rule the server applied (``no-uid-conflict``,
    ``allowed-attendee-scheduling-object-change``...) without echoing a page.
    """
    if b"error" not in response.content[:2000]:
        return ""
    try:
        root = ET.fromstring(response.content)
    except ET.ParseError:
        return ""
    if not root.tag.endswith("}error"):
        return ""
    names = [child.tag.rpartition("}")[2] for child in root]
    names = [name for name in names if re.fullmatch(r"[A-Za-z0-9-]{1,80}", name)]
    return f"Server rule: {', '.join(names)}." if names else ""


def _refusal(response: httpx.Response) -> str:
    rules = _preconditions(response)
    return rules or (
        "HTTP 403. The calendar may be shared with you read-only, or the server "
        "does not allow this change."
    )


async def _guard(request: httpx.Request) -> None:
    await netguard.acheck_host(request.url.host)


def _sort_key(record: EventRecord, tz) -> tuple[int, datetime]:
    """Order all-day and timed events on one clock: the account's."""
    start = record.start
    if start is None:
        return (1, datetime.min.replace(tzinfo=UTC))
    if isinstance(start, datetime):
        moment = start if start.tzinfo else start.replace(tzinfo=tz)
    elif isinstance(start, date):
        moment = datetime.combine(start, time(0, 0), tzinfo=tz)
    else:
        return (1, datetime.min.replace(tzinfo=UTC))
    return (0, moment.astimezone(UTC))


def _uids(raw: bytes, component: str) -> set[str]:
    """The UIDs of the ``component`` entries (VEVENT, VTODO) of one resource."""
    if not raw:
        return set()
    try:
        parsed = Calendar.from_ical(raw)
    except Exception:
        # Unparseable here does not mean absent: read the UID lines.
        text = raw.decode("utf-8", errors="replace").replace("\r\n ", "").replace("\n ", "")
        return {m.strip() for m in re.findall(r"^UID[^:\n]*:(.+)$", text, re.MULTILINE)}
    return {str(c.get("uid", "")).strip() for c in parsed.walk(component)} - {""}


def _safe_name(uid: str) -> str:
    """A filename derived from the UID: servers dislike odd characters."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "-", uid)
    return cleaned[:120] or "event"
