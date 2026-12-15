"""FreshRSS client: the Google Reader compatible API (``/api/greader.php``).

The requests (FreshRSS ``p/api/greader.php``, edge of 2026-12):

- ``POST accounts/ClientLogin`` with ``Email`` and ``Passwd`` (the API
  password) answers ``Auth=user/token``; the token then goes with every request
  in ``Authorization: GoogleLogin auth=user/token``.
- ``GET reader/api/0/subscription/list?output=json``: the feeds.
- ``GET reader/api/0/unread-count?output=json``: unread articles, per feed and
  per category.
- ``GET reader/api/0/stream/contents/<stream>``: articles, newest first
  (``r=o``: oldest first), ``n`` at a time, ``c`` the continuation of the
  previous page, ``xt``/``it`` to leave out or keep a state (read, starred),
  ``ot`` the oldest date.
- ``GET reader/api/0/stream/items/ids?s=<stream>``: the ids alone, in decimal,
  with the same ``n``, ``c``, ``xt``, ``it`` and ``ot`` (what the article
  index compares with what it holds).
- ``POST reader/api/0/stream/items/contents`` with ``i`` (repeated): articles by id.
- ``GET reader/api/0/token``, then ``POST reader/api/0/edit-tag`` (``i``,
  ``a``, ``r``, ``T``) and ``POST reader/api/0/mark-all-as-read`` (``s``,
  ``ts``, ``T``): the writes, with the token of the session.

Network: :func:`mail_mcp.netguard.pinned_transport`, the same rule as the mail
and calendar servers (no private address in multi-user mode unless the
operator allows it). Redirects are not followed: the password goes to the
address the user typed, nowhere else.
"""

from __future__ import annotations

import logging
import time as _time
from typing import Any
from urllib.parse import quote

import httpx

from mail_mcp import netguard
from mail_mcp.feeds import (
    LABEL_PREFIX,
    READ,
    READING_LIST,
    STARRED,
    Article,
    Feed,
    FeedAccount,
)

logger = logging.getLogger("mail-mcp.freshrss")

PAGE = 200  # articles asked at once when reading many
IDS_PAGE = 10_000  # ids asked at once
FEEDS_SECONDS = 60  # the list of feeds is kept this long


class FreshRssError(RuntimeError):
    """A FreshRSS failure, with a message fit for the person or the agent."""

    def __init__(self, message: str, *, detail: str = "", status: int = 0):
        super().__init__(message)
        self.message = message
        self.detail = detail
        self.status = status


def stream_of(*, feed: str = "", category: str = "", starred: bool = False) -> str:
    """The id of a stream: one feed, one category (or tag), the starred
    articles, or everything."""
    if feed:
        return feed
    if category:
        return LABEL_PREFIX + category
    return STARRED if starred else READING_LIST


def _stream_path(stream: str) -> str:
    """The path of a stream in ``stream/contents/...``.

    FreshRSS reads a label from the address as written, quoted (``%2F`` for a
    slash in its name), so the name is quoted whole.
    """
    if stream.startswith(LABEL_PREFIX):
        return LABEL_PREFIX + quote(stream.removeprefix(LABEL_PREFIX), safe="")
    return "/".join(quote(part, safe="") for part in stream.split("/"))


class FreshRssClient:
    """Async client for one FreshRSS account.

    ``transport`` exists for the test suite, which mounts a fake FreshRSS as an
    ASGI app instead of opening a socket.
    """

    def __init__(
        self, account: FeedAccount, *, transport: httpx.AsyncBaseTransport | None = None
    ):
        self.account = account
        self._client = httpx.AsyncClient(
            timeout=account.timeout,
            verify=account.verify_ssl,
            follow_redirects=False,
            transport=transport or netguard.pinned_transport(verify=account.verify_ssl),
            headers={"User-Agent": "mail-mcp-gateway/0.1 FreshRSS"},
        )
        self._auth = ""
        self._write_token = ""
        self._feeds: list[Feed] | None = None
        self._feeds_at = 0.0
        self._last_used = 0.0  # read by the registry to close idle clients

    async def close(self) -> None:
        await self._client.aclose()

    # --- plumbing ------------------------------------------------------------

    async def _send(self, method: str, path: str, **kwargs) -> httpx.Response:
        self._last_used = _time.time()
        url = self.account.api_url + path
        try:
            return await self._client.request(method, url, **kwargs)
        except netguard.TargetError as e:
            raise FreshRssError(str(e)) from e
        except httpx.HTTPError as e:
            raise FreshRssError(
                f"Cannot reach FreshRSS at {self.account.url}.", detail=str(e)
            ) from e

    @staticmethod
    def _refused(response: httpx.Response, what: str) -> FreshRssError:
        # The body stays in the log: echoing it would let a connection test
        # read whatever page sits at the address.
        logger.debug("FreshRSS %s -> %s: %s", what, response.status_code, response.text[:500])
        if response.status_code == 503:
            return FreshRssError(
                "The FreshRSS API is off: an administrator turns it on in FreshRSS "
                "(Settings, Authentication, Allow API access).",
                status=503,
            )
        if response.status_code in (301, 302, 303, 307, 308):
            return FreshRssError(
                "FreshRSS answered with a redirect: check the address (https, no sign-in "
                "page in front of FreshRSS).",
                detail=response.headers.get("location", ""),
                status=response.status_code,
            )
        return FreshRssError(
            f"FreshRSS refused the {what}.", detail=f"HTTP {response.status_code}.",
            status=response.status_code,
        )

    async def _login(self) -> str:
        response = await self._send(
            "POST", "/accounts/ClientLogin",
            data={"Email": self.account.username, "Passwd": self.account.secret},
        )
        if response.status_code in (401, 403):
            raise FreshRssError(
                f"FreshRSS refused the login of {self.account.username}.",
                detail="FreshRSS wants the API password (Settings, Profile, API "
                "management), not the password of its web page.",
                status=response.status_code,
            )
        if response.status_code != 200:
            raise self._refused(response, "login")
        for line in response.text.splitlines():
            if line.startswith("Auth="):
                return line.removeprefix("Auth=").strip()
        raise FreshRssError(
            f"No FreshRSS API at {self.account.url}: check the address.",
            detail="No Auth= in the answer to ClientLogin.",
        )

    async def _call(
        self, method: str, path: str, *, what: str, write: bool = False, **kwargs
    ) -> httpx.Response:
        """One API call, signed in; a token that expired is renewed once."""
        for attempt in (1, 2):
            if not self._auth:
                self._auth = await self._login()
            headers = {"Authorization": f"GoogleLogin auth={self._auth}"}
            if write:
                if not self._write_token:
                    token = await self._send("GET", "/reader/api/0/token", headers=headers)
                    if token.status_code != 200:
                        if token.status_code == 401 and attempt == 1:
                            self._auth = ""
                            continue
                        raise self._refused(token, "token")
                    self._write_token = token.text.strip()
                data = dict(kwargs.pop("data", {}) or {})
                data["T"] = self._write_token
                kwargs["data"] = data
            response = await self._send(method, path, headers=headers, **kwargs)
            if response.status_code == 401 and attempt == 1:
                self._auth = self._write_token = ""
                continue
            if response.status_code != 200:
                raise self._refused(response, what)
            return response
        raise FreshRssError(f"FreshRSS refused the {what}.", status=401)

    async def _json(self, path: str, *, what: str, **kwargs) -> dict[str, Any]:
        response = await self._call("GET", path, what=what, **kwargs)
        try:
            data = response.json()
        except ValueError as e:
            raise FreshRssError(
                "FreshRSS sent a reply I could not read.", detail=str(e)
            ) from e
        if not isinstance(data, dict):
            raise FreshRssError("FreshRSS sent a reply I could not read.")
        return data

    # --- reading ---------------------------------------------------------------

    async def check(self) -> dict[str, int]:
        """Sign in and count the feeds and the unread articles."""
        feeds = await self.feeds(fresh=True)
        return {"feeds": len(feeds), "unread": sum(feed.unread for feed in feeds)}

    async def feeds(self, *, fresh: bool = False) -> list[Feed]:
        """The subscriptions, each with its unread count."""
        if not fresh and self._feeds is not None and _time.time() - self._feeds_at < FEEDS_SECONDS:
            return self._feeds
        listing = await self._json(
            "/reader/api/0/subscription/list", what="list of feeds", params={"output": "json"}
        )
        counts = await self.unread_counts()
        feeds = [
            Feed.from_api(item) for item in listing.get("subscriptions") or []
            if isinstance(item, dict)
        ]
        for feed in feeds:
            feed.unread = counts.get(feed.id, 0)
        self._feeds, self._feeds_at = feeds, _time.time()
        return feeds

    async def unread_counts(self) -> dict[str, int]:
        """Unread articles by stream id (feeds, categories, everything)."""
        data = await self._json(
            "/reader/api/0/unread-count", what="unread counts", params={"output": "json"}
        )
        counts: dict[str, int] = {}
        for item in data.get("unreadcounts") or []:
            if isinstance(item, dict):
                try:
                    counts[str(item.get("id", ""))] = int(item.get("count", 0))
                except (TypeError, ValueError):
                    continue
        return counts

    async def articles(
        self, stream: str = READING_LIST, *, count: int = 20, state: str = "",
        oldest_first: bool = False, since: int = 0, continuation: str = "",
    ) -> tuple[list[Article], str]:
        """One page of a stream, and the continuation of the next ("" at the end).

        ``state``: "unread", "read", "starred" or "" for all.
        """
        params: dict[str, Any] = {"n": max(1, count), "output": "json"}
        if oldest_first:
            params["r"] = "o"
        if since:
            params["ot"] = int(since)
        if continuation:
            params["c"] = continuation
        if state == "unread":
            params["xt"] = READ
        elif state == "read":
            params["it"] = READ
        elif state == "starred":
            params["it"] = STARRED
        data = await self._json(
            "/reader/api/0/stream/contents/" + _stream_path(stream),
            what="list of articles", params=params,
        )
        items = [
            Article.from_api(item) for item in data.get("items") or [] if isinstance(item, dict)
        ]
        return items, str(data.get("continuation") or "")

    async def scan(
        self, stream: str = READING_LIST, *, limit: int, state: str = "", since: int = 0,
    ):
        """The articles of a stream, newest first, up to ``limit``, page by page."""
        continuation = ""
        seen = 0
        while seen < limit:
            page, continuation = await self.articles(
                stream, count=min(PAGE, limit - seen), state=state, since=since,
                continuation=continuation,
            )
            for article in page:
                seen += 1
                yield article
            if not page or not continuation:
                return

    async def item_ids(
        self, stream: str = READING_LIST, *, state: str = "", limit: int = 0,
    ) -> list[str]:
        """The ids of a stream's articles, in the short form (16 hexadecimal
        digits), newest first; every one unless ``limit``.

        ``state``: "unread", "read", "starred" or "" for all.
        """
        found: list[str] = []
        continuation = ""
        while not limit or len(found) < limit:
            params: dict[str, Any] = {"s": stream, "output": "json",
                                      "n": IDS_PAGE if not limit else min(IDS_PAGE, limit)}
            if continuation:
                params["c"] = continuation
            if state == "unread":
                params["xt"] = READ
            elif state == "read":
                params["it"] = READ
            elif state == "starred":
                params["it"] = STARRED
            data = await self._json(
                "/reader/api/0/stream/items/ids", what="list of articles", params=params
            )
            page = []
            for ref in data.get("itemRefs") or []:
                value = str(ref.get("id", "")) if isinstance(ref, dict) else ""
                if value.isdigit() and int(value) > 0:
                    page.append(format(int(value), "016x"))
            found += page
            following = str(data.get("continuation") or "")
            if not page or not following or following == continuation:
                break
            continuation = following
        return found[:limit] if limit else found

    async def by_ids(self, ids: list[str]) -> list[Article]:
        """Articles by their long ids (``tag:google.com,2005:reader/item/...``)."""
        if not ids:
            return []
        response = await self._call(
            "POST", "/reader/api/0/stream/items/contents", what="articles",
            data={"i": list(ids)},
        )
        try:
            data = response.json()
        except ValueError as e:
            raise FreshRssError("FreshRSS sent a reply I could not read.", detail=str(e)) from e
        return [
            Article.from_api(item) for item in (data or {}).get("items") or []
            if isinstance(item, dict)
        ]

    # --- writing -----------------------------------------------------------------

    async def edit(self, ids: list[str], *, add: list[str], remove: list[str]) -> None:
        """Add and remove states (read, starred) on articles, by long id."""
        # FreshRSS reads each of i, a and r as often as it is repeated.
        data = {"i": list(ids), "a": list(add), "r": list(remove)}
        response = await self._call(
            "POST", "/reader/api/0/edit-tag", what="change", write=True, data=data
        )
        if response.text.strip() != "OK":
            raise FreshRssError("FreshRSS did not confirm the change.", detail=response.text[:200])
        self._feeds = None

    async def subscribe(self, url: str) -> tuple[str, str]:
        """Subscribe to the feed at ``url`` (a feed, or a page that names one:
        FreshRSS looks for it); returns ``(stream id, title)``.

        ``subscription/quickadd`` (FreshRSS fetches the address itself), which
        says why when it fails, where ``subscription/edit`` only answers 400.
        """
        response = await self._call(
            "POST", "/reader/api/0/subscription/quickadd", what="subscription", write=True,
            data={"quickadd": url},
        )
        try:
            data = response.json()
        except ValueError as e:
            raise FreshRssError("FreshRSS sent a reply I could not read.", detail=str(e)) from e
        self._feeds = None
        if not isinstance(data, dict) or not data.get("numResults") or not data.get("streamId"):
            reason = str(data.get("error") or "") if isinstance(data, dict) else ""
            raise FreshRssError(f"FreshRSS could not subscribe to {url}.", detail=reason[:300])
        return str(data["streamId"]), str(data.get("streamName") or "")

    async def edit_subscription(self, stream: str, *, title: str = "", category: str = "") -> None:
        """Rename a subscription, or move it to a category (made when missing)."""
        data = {"ac": "edit", "s": stream}
        if title:
            data["t"] = title
        if category:
            data["a"] = LABEL_PREFIX + category
        response = await self._call(
            "POST", "/reader/api/0/subscription/edit", what="change", write=True, data=data
        )
        if response.text.strip() != "OK":
            raise FreshRssError("FreshRSS did not confirm the change.", detail=response.text[:200])
        self._feeds = None

    async def mark_all_read(self, stream: str, *, before: int = 0) -> None:
        """Mark a stream read, up to ``before`` (a Unix time; 0: now)."""
        # FreshRSS compares it with the ids of the articles, which are the
        # microseconds at which each was added (EntryDAO::markReadFeed).
        ts = str(int(before) * 1_000_000) if before else str(_time.time_ns() // 1000)
        response = await self._call(
            "POST", "/reader/api/0/mark-all-as-read", what="change", write=True,
            data={"s": stream, "ts": ts},
        )
        if response.text.strip() != "OK":
            raise FreshRssError("FreshRSS did not confirm the change.", detail=response.text[:200])
        self._feeds = None
