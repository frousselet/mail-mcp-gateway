"""The whole text of an article whose feed gives only the start of it.

Many feeds carry an excerpt: the first lines, then "…" or a "Read more" link.
Where a FreshRSS account allows it (:attr:`mail_mcp.feeds.FeedAccount.full_text`),
``get_article`` reads the article's own page and takes the text from there.

When: :func:`judge` sorts the text of the feed.

* ``CUT``: no text, an ending that says so (an ellipsis, "Read more", "Lire
  la suite"...), a last link to the article itself, or fewer than
  :data:`SHORT_WORDS` words. The page is always read.
* ``MAYBE``: fewer than :data:`LONG_WORDS` words. The page is read, unless
  the last :data:`TRUSTED_AFTER` articles of that feed read this way were
  whole already: a feed that gives whole short posts is left alone for
  :data:`TRUST_SECONDS`.
* ``WHOLE``: the rest. The feed text stays.

The page wins only when its text is clearly longer and is the same article
(:func:`same_article`: the start of the feed text, or the title, is in it), so
a paywall, a cookie wall or a page of comments leaves the feed text in place.

How: the page is fetched through :func:`mail_mcp.netguard.pinned_transport`
with ``always=True`` (the address comes from a feed, which no operator setting
vouches for: public addresses only, each redirect checked the same way),
:data:`PAGE_BYTES` at most, HTML only, no cookie kept. Its article is found by
trafilatura (Apache 2.0) in the sandboxed reader of :mod:`mail_mcp.extract`,
so a page crafted against the HTML parser costs that child, never the gateway.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, replace
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from mail_mcp import extract, netguard
from mail_mcp.contacts import fold

logger = logging.getLogger("mail-mcp.article-page")

CUT, MAYBE, WHOLE = "cut", "maybe", "whole"
SHORT_WORDS = 60
LONG_WORDS = 400
TRUSTED_AFTER = 3
TRUST_SECONDS = 7 * 86400
FAILED_AFTER = 3  # pages of a feed that could not be read in a row...
FAILED_SECONDS = 86400  # ...before its MAYBE articles are left alone for this long
PAGE_BYTES = 3 * 1024 * 1024
PAGE_TIMEOUT = 20.0
MAX_REDIRECTS = 5
MARKUP_CHARS = 1_000_000  # HTML the reader may return
CACHE_SIZE = 256
CACHE_SECONDS = 6 * 3600
USER_AGENT = "Mozilla/5.0 (compatible; mail-mcp-gateway/0.1)"
HTML_TYPES = ("text/html", "application/xhtml+xml")

# How a cut text ends: an ellipsis, alone or in brackets.
_ELLIPSIS_RE = re.compile(r"(\.\.\.|…)\s*[\]\)»]?\s*$")
# Its last words, where they say that the rest is elsewhere.
_READ_MORE_RE = re.compile(
    r"(read|continue|keep)\s+(more|reading)|read\s+the\s+(full|rest|whole)|full\s+(story|article)"
    r"|lire\s+(la\s+suite|plus|l['\u2019]article)|voir\s+la\s+suite|suite\s+de\s+l['\u2019]article"
    r"|en\s+savoir\s+plus|continuer\s+(la\s+)?lecture"
    r"|weiterlesen|mehr\s+lesen|leer\s+m[aá]s|seguir\s+leyendo|continua(re)?\s+a\s+leggere"
    r"|leggi\s+(tutto|di\s+pi[uù]|l['\u2019]articolo)|ler\s+mais|continuar\s+lendo|leia\s+mais",
    re.IGNORECASE,
)
_LAST_HREF_RE = re.compile(r"""<a\s[^>]*href\s*=\s*["']([^"']+)["'][^>]*>(?:(?!<a\s).)*$""",
                           re.IGNORECASE | re.DOTALL)
_HREF_RE = re.compile(r"""(<a\s[^>]*?href\s*=\s*)(["'])([^"']*)\2""", re.IGNORECASE)
_WORD_RE = re.compile(r"\w+")


def words(text: str) -> list[str]:
    return _WORD_RE.findall(fold(text or ""))


def _same_page(href: str, url: str) -> bool:
    a, b = urlsplit(href), urlsplit(url)
    return bool(b.netloc) and (a.netloc or b.netloc).lower() == b.netloc.lower() and (
        a.path.rstrip("/") == b.path.rstrip("/")
    )


def judge(html: str, text: str, url: str) -> str:
    """``CUT``, ``MAYBE`` or ``WHOLE``: what the feed's text looks like."""
    count = len(words(text))
    if not count:
        return CUT
    tail = text.strip()[-160:]
    if _ELLIPSIS_RE.search(tail) or _READ_MORE_RE.search(tail[-60:]):
        return CUT
    if count >= LONG_WORDS:
        return WHOLE
    last = _LAST_HREF_RE.search((html or "")[-2000:])
    if count < SHORT_WORDS or (last and url and _same_page(last.group(1), url)):
        return CUT
    return MAYBE


def _share(part: list[str], whole: set[str]) -> float:
    return sum(word in whole for word in part) / len(part) if part else 0.0


def same_article(feed_text: str, title: str, page_text: str) -> bool:
    """The page holds this article: the start of the feed text, or its title."""
    page = set(words(page_text))
    start = [w for w in words(feed_text) if len(w) > 2][:40]
    if len(start) >= 8 and _share(start, page) >= 0.6:
        return True
    heading = [w for w in words(title) if len(w) > 2]
    return len(heading) >= 3 and _share(heading, page) >= 0.7


def better(feed_text: str, title: str, page_text: str) -> bool:
    """The page's text is clearly longer than the feed's, and the same article."""
    feed_count, page_count = len(words(feed_text)), len(words(page_text))
    if page_count < max(SHORT_WORDS, int(feed_count * 1.3) + 20):
        return False
    return not feed_count or same_article(feed_text, title, page_text)


def absolute_links(html: str, base: str) -> str:
    """Relative links of the page made absolute, so they still lead somewhere."""

    def fix(match: re.Match) -> str:
        href = match.group(3).strip()
        if not href or href.startswith(("#", "javascript:", "data:")):
            return match.group(0)
        return f"{match.group(1)}{match.group(2)}{urljoin(base, href)}{match.group(2)}"

    return _HREF_RE.sub(fix, html)


class PageError(RuntimeError):
    """The page of an article could not be read."""


@dataclass
class Outcome:
    """What :meth:`PageReader.complete` did with one article."""

    article: Any
    verdict: str = WHOLE
    source: str = "feed"  # "feed" or "page"
    error: str = ""


@dataclass
class _Track:
    """What the pages of one feed gave lately."""

    whole: deque  # True: the feed text of a MAYBE article was whole already
    failures: int = 0
    at: float = 0.0


class PageReader:
    """Fetches the pages of articles, finds their text, remembers what each
    feed gives. One for the whole gateway.

    ``transport`` exists for the test suite (an ASGI app instead of sockets);
    ``read`` too (the sandboxed reader by default).
    """

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None, read=None):
        self._transport = transport
        self._read = read or self._sandboxed
        self._cache: OrderedDict[tuple[str, str], tuple[float, str, str]] = OrderedDict()
        self._tracks: dict[tuple[str, str], _Track] = {}

    # --- the page -------------------------------------------------------------

    async def fetch(self, url: str) -> tuple[bytes, str]:
        """The page at ``url`` and its final address. Raises :class:`PageError`."""
        parts = urlsplit(url or "")
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise PageError("The article has no web address.")
        async with httpx.AsyncClient(
            timeout=PAGE_TIMEOUT,
            follow_redirects=True,
            max_redirects=MAX_REDIRECTS,
            transport=self._transport or netguard.pinned_transport(always=True),
            headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"},
        ) as client:
            try:
                async with client.stream("GET", url) as response:
                    if response.status_code != 200:
                        raise PageError(f"{parts.hostname} answered HTTP {response.status_code}.")
                    kind = response.headers.get("content-type", "").split(";")[0].strip().lower()
                    if kind and kind not in HTML_TYPES:
                        raise PageError(f"The page is not HTML ({kind}).")
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        body += chunk
                        if len(body) >= PAGE_BYTES:
                            break  # the start of a huge page still holds its article
                    return bytes(body[:PAGE_BYTES]), str(response.url)
            except netguard.TargetError as e:
                raise PageError(str(e)) from e
            except httpx.TooManyRedirects as e:
                raise PageError(f"{parts.hostname} redirects too many times.") from e
            except httpx.TimeoutException as e:
                raise PageError(f"{parts.hostname} did not answer in time.") from e
            except httpx.HTTPError as e:
                raise PageError(f"Cannot reach {parts.hostname}.") from e

    @staticmethod
    def _sandboxed(data: bytes) -> str:
        reading = extract._sandboxed("article", data, MARKUP_CHARS)
        if reading.failed:
            raise PageError("The page could not be read.")
        return reading.text

    async def page_html(self, url: str) -> str:
        """The article of the page at ``url``, as HTML with absolute links."""
        data, final = await self.fetch(url)
        html = await asyncio.to_thread(self._read, data)
        return absolute_links(html, final)

    # --- the decision -----------------------------------------------------------

    def _skips(self, key: tuple[str, str], verdict: str, now: float) -> bool:
        """Whether a MAYBE article of this feed is left as the feed gives it."""
        track = self._tracks.get(key)
        if verdict != MAYBE or track is None:
            return False
        if track.failures >= FAILED_AFTER and now - track.at < FAILED_SECONDS:
            return True
        recent = list(track.whole)[-TRUSTED_AFTER:]
        return (len(recent) == TRUSTED_AFTER and all(recent)
                and now - track.at < TRUST_SECONDS)

    def _note(self, key: tuple[str, str], verdict: str, *, whole: bool | None,
              now: float) -> None:
        track = self._tracks.setdefault(key, _Track(deque(maxlen=TRUSTED_AFTER)))
        track.at = now
        if whole is None:
            track.failures += 1
            return
        track.failures = 0
        if verdict == MAYBE:
            track.whole.append(whole)
        elif not whole:
            track.whole.clear()  # a cut article: the feed is not to be trusted

    async def complete(self, article: Any, *, account_id: str = "") -> Outcome:
        """``article`` with the text of its page where the feed's is cut.

        Never raises: a page that cannot be read leaves the feed's text, and
        says why in :attr:`Outcome.error`.
        """
        verdict = judge(article.html, article.text, article.url)
        if verdict == WHOLE:
            return Outcome(article, verdict)
        now = time.time()
        key = (account_id, article.feed_id or "")
        cached = self._cache.get((account_id, article.id))
        if cached and now - cached[0] < CACHE_SECONDS:
            self._cache.move_to_end((account_id, article.id))
            _, html, source = cached
            if source == "page":
                return Outcome(replace(article, html=html, _text=None), verdict, "page")
            return Outcome(article, verdict)
        if self._skips(key, verdict, now):
            return Outcome(article, verdict)
        try:
            html = await self.page_html(article.url)
        except PageError as e:
            self._note(key, verdict, whole=None, now=now)
            return Outcome(article, verdict, error=str(e))
        except Exception as e:  # a reader bug must not cost the article
            logger.warning("Reading the page of an article failed: %s", e)
            self._note(key, verdict, whole=None, now=now)
            return Outcome(article, verdict, error="The page could not be read.")
        page = replace(article, html=html, _text=None)
        wins = better(article.text, article.title, page.text)
        self._note(key, verdict, whole=not wins, now=now)
        self._remember((account_id, article.id), now, html if wins else "",
                       "page" if wins else "feed")
        return Outcome(page, verdict, "page") if wins else Outcome(article, verdict)

    def _remember(self, key: tuple[str, str], now: float, html: str, source: str) -> None:
        self._cache[key] = (now, html, source)
        self._cache.move_to_end(key)
        while len(self._cache) > CACHE_SIZE:
            self._cache.popitem(last=False)

    def forget(self, account_id: str) -> None:
        """Drop what is kept for one FreshRSS account (removed, or the option off)."""
        for key in [k for k in self._cache if k[0] == account_id]:
            del self._cache[key]
        for key in [k for k in self._tracks if k[0] == account_id]:
            del self._tracks[key]
