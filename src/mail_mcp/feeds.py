"""News feeds read through FreshRSS, and the articles they hold.

A *FreshRSS account* is the address of a FreshRSS server, a username and that
user's API password (FreshRSS, Settings, Profile, API management: a password
of its own, not the one of the web page). Like mailboxes, calendars, address
books and shares, it belongs to a connection, so the agent of one connector
reads the news of that connector's owner.

The gateway speaks FreshRSS's Google Reader compatible API (``/api/greader.php``,
documented at https://freshrss.github.io/FreshRSS/en/developers/06_GoogleReader_API.html):
the API password is exchanged for a token once (``accounts/ClientLogin``), and
the token goes with every request.

Read only by default: the agent lists and reads articles. Marking them read,
unread or starred needs the account to allow it. Where the owner turns it on,
the gateway keeps an index of the articles (:mod:`mail_mcp.feed_index`), so
``search_articles`` searches all of them at once. Where the owner turns on
full articles, ``get_article`` reads the page of an article whose feed gives
only an excerpt (:mod:`mail_mcp.article_page`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from mail_mcp.contacts import fold
from mail_mcp.i18n import tr

API_PATH = "/api/greader.php"
ITEM_PREFIX = "tag:google.com,2005:reader/item/"
READING_LIST = "user/-/state/com.google/reading-list"
READ = "user/-/state/com.google/read"
STARRED = "user/-/state/com.google/starred"
LABEL_PREFIX = "user/-/label/"

_HEX_ID_RE = re.compile(r"^[0-9a-f]{1,16}$", re.IGNORECASE)


class FeedConfigError(ValueError):
    """Raised when a FreshRSS account is incomplete or inconsistent."""


def base_url(url: str) -> str:
    """The address of FreshRSS as typed, without the API path or a final slash.

    ``https://rss.example.com``, ``https://rss.example.com/api/greader.php`` and
    ``https://rss.example.com/i/`` all give ``https://rss.example.com``.
    """
    url = (url or "").strip()
    for tail in (API_PATH, "/api", "/i", "/p"):
        while url.rstrip("/").endswith(tail):
            url = url.rstrip("/")[: -len(tail)]
    return url.rstrip("/")


@dataclass
class FeedAccount:
    """Everything needed to read one person's FreshRSS."""

    url: str  # the address of FreshRSS, e.g. https://rss.example.com
    username: str = ""
    secret: str = ""  # the API password, not the one of the web page
    account_id: str = ""
    label: str = ""
    read_only: bool = True
    verify_ssl: bool = True
    timeout: float = 30.0
    created_at: int = 0
    # The gateway keeps its own index of the articles (mail_mcp.feed_index),
    # and their vectors for the search in natural language too.
    index: bool = False
    index_semantic: bool = False
    # Where the feed gives an excerpt, get_article reads the article's page
    # (mail_mcp.article_page).
    full_text: bool = False

    def __post_init__(self) -> None:
        self.url = base_url(self.url)
        self.index_semantic = bool(self.index and self.index_semantic)
        self.username = self.username.strip()
        self.label = self.label.strip() or self.address

    @property
    def host(self) -> str:
        return (urlsplit(self.url).hostname or "").lower()

    @property
    def address(self) -> str:
        """``user@host/path``: what names the account in lists and the activity log."""
        parts = urlsplit(self.url)
        where = (parts.netloc + parts.path).lower() if parts.netloc else self.url
        return f"{self.username}@{where}" if self.username else where

    @property
    def api_url(self) -> str:
        return self.url + API_PATH

    def validate(self) -> None:
        """Raise :class:`FeedConfigError` if the account cannot be used."""
        parts = urlsplit(self.url)
        local = (parts.hostname or "").lower() in ("localhost", "127.0.0.1", "::1")
        secure = parts.scheme == "https" or (parts.scheme == "http" and local)
        if not parts.hostname or not secure or parts.username or parts.password:
            # The API password travels in the first request, the token in
            # every other one.
            raise FeedConfigError(tr("Enter the address of FreshRSS, starting with https://."))
        if not self.username:
            raise FeedConfigError(tr("A username is required."))
        if not self.secret:
            raise FeedConfigError(tr("A password is required."))

    def matches(self, selector: str) -> bool:
        wanted = selector.strip().lower()
        return wanted in {self.account_id.lower(), self.address.lower(), self.label.lower()} - {""}

    # --- serialisation (secrets handled by the store) ---

    def to_record(self) -> dict[str, Any]:
        return {
            key: value
            for key, value in self.__dict__.items()
            if not key.startswith("_") and key != "secret"
        }

    @classmethod
    def from_record(cls, record: dict[str, Any], secret: str = "") -> FeedAccount:
        known = set(cls.__dataclass_fields__)
        kwargs = {k: v for k, v in record.items() if k in known}
        kwargs["secret"] = secret
        return cls(**kwargs)


@dataclass
class FeedSet:
    """The FreshRSS accounts served by one connection."""

    accounts: list[FeedAccount] = field(default_factory=list)

    def __len__(self) -> int:
        return len(self.accounts)

    def __iter__(self):
        return iter(self.accounts)

    def resolve(self, selector: str | None = None) -> FeedAccount:
        """The account ``selector`` names (address, label or id), else the first."""
        if not self.accounts:
            raise FeedConfigError(
                "This connection has no FreshRSS account yet. Add one in the web UI first."
            )
        if not selector:
            return self.accounts[0]
        for account in self.accounts:
            if account.matches(selector):
                return account
        known = ", ".join(a.label for a in self.accounts)
        raise FeedConfigError(f"No FreshRSS account matches {selector!r}. Available: {known}.")


# ---------------------------------------------------------------------------
# What the API returns
# ---------------------------------------------------------------------------


@dataclass
class Feed:
    """One subscription."""

    id: str  # "feed/52"
    title: str
    url: str = ""  # the address of the feed itself
    site: str = ""  # the address of the site
    categories: list[str] = field(default_factory=list)
    unread: int = 0

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> Feed:
        return cls(
            id=str(data.get("id", "")),
            title=str(data.get("title", "")),
            url=str(data.get("url", "")),
            site=str(data.get("htmlUrl", "")),
            categories=[
                str(cat.get("label") or cat.get("id", "")).removeprefix(LABEL_PREFIX)
                for cat in data.get("categories") or []
                if isinstance(cat, dict)
            ],
        )


@dataclass
class Article:
    """One article, as FreshRSS's API gives it."""

    id: str  # the short form: 16 hexadecimal digits
    title: str
    url: str = ""
    published: datetime | None = None
    feed_id: str = ""
    feed_title: str = ""
    site: str = ""
    author: str = ""
    html: str = ""
    labels: list[str] = field(default_factory=list)  # categories and tags
    read: bool = False
    starred: bool = False
    media: list[str] = field(default_factory=list)  # enclosures: podcasts, pictures
    _text: str | None = field(default=None, repr=False)

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> Article:
        categories = [str(c) for c in data.get("categories") or []]
        links = data.get("canonical") or data.get("alternate") or []
        url = ""
        if links and isinstance(links[0], dict):
            url = str(links[0].get("href", ""))
        origin = data.get("origin") or {}
        body = data.get("summary") or data.get("content") or {}
        published = data.get("published")
        when = None
        if isinstance(published, (int, float)) or str(published or "").isdigit():
            when = datetime.fromtimestamp(int(published), tz=UTC)
        labels = []
        for category in categories:
            if category.startswith(LABEL_PREFIX):
                labels.append(category.removeprefix(LABEL_PREFIX))
            elif not category.startswith("user/"):
                labels.append(category)
        return cls(
            id=short_id(str(data.get("id", ""))),
            title=str(data.get("title", "")),
            url=url,
            published=when,
            feed_id=str(origin.get("streamId", "")),
            feed_title=str(origin.get("title", "")),
            site=str(origin.get("htmlUrl", "")),
            author=str(data.get("author", "")),
            html=str(body.get("content", "")) if isinstance(body, dict) else "",
            labels=labels,
            read=READ in categories,
            starred=STARRED in categories,
            media=[
                str(item.get("href"))
                for item in data.get("enclosure") or []
                if isinstance(item, dict) and item.get("href")
            ],
        )

    @property
    def text(self) -> str:
        """The article as plain text."""
        if self._text is None:
            from mail_mcp.message import html_to_text

            self._text = html_to_text(self.html).strip() if self.html else ""
        return self._text

    def matches(self, terms: list[str]) -> bool:
        """Every term in the title, the text, the feed, the author or a label."""
        haystack = fold(" ".join([
            self.title, self.text, self.feed_title, self.author, " ".join(self.labels),
        ]))
        return all(term in haystack for term in terms)


def short_id(item_id: str) -> str:
    """``tag:google.com,2005:reader/item/0006...`` -> ``0006...``."""
    return item_id.strip().rsplit("/", 1)[-1]


def long_id(value: str) -> str:
    """The id the API takes, from the short form an agent was shown (or the long one).

    Raises :class:`FeedConfigError` for anything else, so nothing but an id
    reaches the server.
    """
    value = value.strip()
    short = short_id(value)
    if not _HEX_ID_RE.match(short) or ("/" in value and not value.startswith(ITEM_PREFIX)):
        raise FeedConfigError(
            f"{value!r} is not an article id. Use the id list_articles showed."
        )
    return ITEM_PREFIX + short.lower().rjust(16, "0")
