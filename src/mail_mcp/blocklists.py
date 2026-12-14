"""Community lists of fraudulent domains, checked against new mail.

Like a DNS filter such as NextDNS, for mail: a mailbox turns on the lists it
wants, on its Filters page, and each new message of its inbox is checked as it
arrives, with the gateway's own rules (:mod:`mail_mcp.watch`). Checked are the
domains of the sender (From, Sender, Reply-To) and those of the links in the
text. A domain on a list matches its subdomains too.

The lists (:data:`SOURCES`) are downloaded once a mailbox uses them, then once
a day, and kept in the gateway's data folder, so a restart does not download
them again. A list that cannot be downloaded keeps its last copy.

What a hit does is the mailbox's choice: the message goes to Junk, or it stays
in the inbox for the mailbox's rules, which see a header the gateway adds,
``X-Gateway-Blocklist: <list>``, and decide. A phishing list also gives the
message the ``$Phishing`` keyword, registered for this use: "a delivery agent
[marks] a message as highly likely to be a phishing email" (IANA, IMAP and
JMAP keywords).

Shared hosts: a list sometimes names a whole service where anybody publishes
(``docs.google.com``, ``sites.google.com``, an IPFS gateway). Taken whole,
every message with a Google Docs link would be caught; such an entry is set
aside (:data:`SHARED`). A list of links keeps, on those hosts, the link itself:
a message is caught only when it holds that very link.

The full-text index keeps, for each message of an inbox it holds, what the
lists look at (:func:`digest`): the sender's domains, the hosts of the links,
and the links themselves on shared hosts only. The scan of an inbox matches
that (:func:`match_digest`) without reading the mail again.
"""

from __future__ import annotations

import asyncio
import contextlib
import email
import email.policy
import hashlib
import ipaddress
import json
import logging
import os
import re
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from email.utils import getaddresses
from html import unescape
from pathlib import Path
from urllib.parse import urlsplit

from mail_mcp import jobs
from mail_mcp.i18n import N_

logger = logging.getLogger("mail-mcp.blocklists")

REFRESH_SECONDS = 86400.0  # a list is downloaded again once a day
RETRY_SECONDS = 3600.0  # after a failed download
MAX_BYTES = 64 * 1024 * 1024  # a list bigger than this is refused
TIMEOUT = 120.0
BODY_BYTES = 512 * 1024  # how much of a message is read for its links
MAX_LINKS = 500  # links looked at per message
MAX_PARTS = 20  # text parts looked at per message
ACTIONS = ("junk", "rules")  # what a hit does: moved to Junk, or left to the rules
HEADER = "X-Gateway-Blocklist"
PHISHING = "$Phishing"
JUNK = "$Junk"


@dataclass(frozen=True)
class Source:
    """One list the gateway offers."""

    key: str
    name: str
    url: str
    home: str
    licence: str
    what: str
    kind: str = "domains"  # "domains": a domain a line; "links": a link a line
    phishing: bool = True  # a hit gives the message $Phishing
    links: bool = True  # checked against the links too, not only the sender
    category: str = "phishing"  # a key of CATEGORIES, for the Filters page


# The groups the Filters page shows the lists in, in this order. A category
# only groups the lists on the page: a hit does the same whatever its list.
CATEGORIES: dict[str, str] = {
    "phishing": N_("Phishing"),
    "scams": N_("Scams"),
    "gambling": N_("Gambling"),
    "disposable": N_("Throwaway addresses"),
}

SOURCES: tuple[Source, ...] = (
    Source(
        "phishing-army",
        "Phishing Army",
        "https://phishing.army/download/phishing-army-domains.txt",
        "https://phishing.army/",
        N_("Free, under the terms of its sources"),
        N_("Phishing host names from several sources (PhishTank, OpenPhish, CERT Polska...). "
           "A shared platform is never listed whole."),
    ),
    Source(
        "hagezi-tif",
        "HaGeZi Threat Intelligence Feeds (medium)",
        "https://raw.githubusercontent.com/hagezi/dns-blocklists/main/wildcard/"
        "tif.medium-onlydomains.txt",
        "https://github.com/hagezi/dns-blocklists#tifmedium",
        "GPL-3.0",
        N_("Domains used for phishing, malware and scams, from common threat feeds."),
    ),
    Source(
        "phishing-database",
        "Phishing.Database",
        "https://raw.githubusercontent.com/Phishing-Database/Phishing.Database/master/"
        "phishing-domains-ACTIVE.txt",
        "https://github.com/Phishing-Database/Phishing.Database",
        "MIT",
        N_("Domains used for phishing and still active, checked by the project."),
    ),
    Source(
        "openphish",
        "OpenPhish",
        "https://raw.githubusercontent.com/openphish/public_feed/main/feed.txt",
        "https://openphish.com/",
        N_("Free for non-commercial use"),
        N_("Phishing links found in the last days, updated every 12 hours."),
        kind="links",
    ),
    Source(
        "hagezi-fake",
        "HaGeZi Fake",
        "https://raw.githubusercontent.com/hagezi/dns-blocklists/main/wildcard/"
        "fake-onlydomains.txt",
        "https://github.com/hagezi/dns-blocklists#fake",
        "GPL-3.0",
        N_("Fake shops and streaming sites, rip-offs and subscription traps."),
        phishing=False,
        category="scams",
    ),
    Source(
        "hagezi-gambling",
        "HaGeZi Gambling (medium)",
        "https://raw.githubusercontent.com/hagezi/dns-blocklists/main/wildcard/"
        "gambling.medium-onlydomains.txt",
        "https://github.com/hagezi/dns-blocklists#gamblingmedium",
        "GPL-3.0",
        N_("Gambling sites found on the lists of most visited sites."),
        phishing=False,
        category="gambling",
    ),
    Source(
        "disposable",
        "disposable-email-domains",
        "https://raw.githubusercontent.com/disposable-email-domains/disposable-email-domains/"
        "main/disposable_email_blocklist.conf",
        "https://github.com/disposable-email-domains/disposable-email-domains",
        "CC0",
        N_("Throwaway address services: checked against the sender only."),
        phishing=False,
        links=False,
        category="disposable",
    ),
)
BY_KEY = {source.key: source for source in SOURCES}

# Services where anybody publishes: a list entry naming one of them whole is
# set aside (see the module's docstring). Their subdomains stay matchable:
# ``evil.blogspot.com`` is somebody's page, ``blogspot.com`` is everybody's.
SHARED = frozenset({
    "1drv.ms", "appspot.com", "bit.ly", "blogspot.com", "canva.com", "cloudflare-ipfs.com",
    "docs.google.com", "drive.google.com", "dropbox.com", "dl.dropboxusercontent.com",
    "dweb.link", "firebaseapp.com", "firebasestorage.googleapis.com", "forms.gle",
    "forms.office.com", "gist.github.com", "github.com", "github.io", "gitbook.io",
    "glitch.me", "godaddysites.com", "ipfs.io", "linktr.ee", "lnkd.in", "netlify.app",
    "notion.site", "onedrive.live.com", "pages.dev", "pastebin.com", "r2.dev",
    "raw.githubusercontent.com", "sharepoint.com", "sites.google.com", "square.site",
    "storage.googleapis.com", "t.co", "t.me", "telegra.ph", "tinyurl.com", "vercel.app",
    "web.app", "webflow.io", "weebly.com", "weeblysite.com", "wetransfer.com", "we.tl",
    "wixsite.com", "workers.dev", "www.canva.com", "www.dropbox.com", "000webhostapp.com",
})

_NAME = re.compile(r"^(?=.{1,253}$)[a-z0-9_](?:[a-z0-9_-]{0,62})(?:\.[a-z0-9_-]{1,63})+$")
# A link ends at a bracket, as in Markdown (``[text](https://...)``), except
# around an IPv6 address (``https://[2001:db8::1]/``).
_LINK = re.compile(
    r"""(?i)\bhttps?://(?:\[[0-9a-f:.]+\][^\s<>"'`\[\]]*|[^\s<>"'`\[\]]+)"""
)


def host_of(value: str) -> str:
    """A host name as the lists write it: lower case, ASCII, no final dot; "" if not one."""
    host = (value or "").strip().strip(".").lower()
    if not host:
        return ""
    if not host.isascii():
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError:
            return ""
    with contextlib.suppress(ValueError):
        return str(ipaddress.ip_address(host))
    return host if _NAME.match(host) else ""


def _link_key(url: str) -> str:
    """A link without its scheme and its final slash, for comparing two links;
    "" for a link that is not one.

    ``urlsplit`` refuses some text that the link pattern takes: a host in
    brackets that is not an IPv6 address (``https://[gitlab.com]/``), or a
    Markdown link glued to its address (``https://gitlab.com](https://...``).
    Such a link is skipped, rather than stopping the reading of the message.
    """
    try:
        parts = urlsplit(url.strip())
        host = host_of(parts.hostname or "")
    except ValueError:
        return ""
    if not host:
        return ""
    rest = parts.path.rstrip("/")
    if parts.query:
        rest += "?" + parts.query
    return host + rest


@dataclass
class Entries:
    """What one list holds, ready to match."""

    domains: frozenset[str] = frozenset()
    links: frozenset[str] = frozenset()  # on shared hosts, for a list of links

    def __len__(self) -> int:
        return len(self.domains) + len(self.links)


def parse(source: Source, text: str) -> Entries:
    """Read a downloaded list; what is not a domain (or a link) is skipped."""
    domains: set[str] = set()
    links: set[str] = set()
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(("#", "!", ";")):
            continue
        if source.kind == "links":
            key = _link_key(line)
            if not key:
                continue
            host = key.split("/", 1)[0].split("?", 1)[0]
            if host in SHARED:
                links.add(key)
            else:
                domains.add(host)
        else:
            host = host_of(line.split()[0])
            if host and host not in SHARED:
                domains.add(host)
    return Entries(frozenset(domains), frozenset(links))


# ---------------------------------------------------------------------------
# What a message holds
# ---------------------------------------------------------------------------


@dataclass
class Seen:
    """The domains of a message's sender, and its links."""

    senders: set[str] = field(default_factory=set)
    links: list[str] = field(default_factory=list)  # as written, deduplicated


def read_message(raw: bytes, *, with_links: bool = True) -> Seen:
    """The sender's domains and the links of the text of a message.

    ``raw`` may be the header only, or a message cut short: what is there is
    read.
    """
    seen = Seen()
    message = email.message_from_bytes(raw or b"", policy=email.policy.compat32)
    for name in ("From", "Sender", "Reply-To"):
        for _, address in getaddresses([str(value) for value in message.get_all(name, [])]):
            host = host_of(address.rpartition("@")[2]) if "@" in address else ""
            if host:
                seen.senders.add(host)
    if not with_links:
        return seen
    found: dict[str, None] = {}
    parts = 0
    for part in message.walk():
        if part.get_content_maintype() != "text" or part.get_content_subtype() not in (
            "plain", "html"
        ):
            continue
        parts += 1
        if parts > MAX_PARTS:
            break
        try:
            payload = part.get_payload(decode=True) or b""
        except Exception:
            continue
        charset = part.get_content_charset() or "utf-8"
        try:
            text = payload.decode(charset, errors="replace")
        except LookupError:
            text = payload.decode("utf-8", errors="replace")
        if part.get_content_subtype() == "html":
            text = unescape(text)
        for match in _LINK.finditer(text):
            link = match.group(0).rstrip(".,;:!?)]}>")
            if link not in found:
                found[link] = None
                if len(found) >= MAX_LINKS:
                    break
        if len(found) >= MAX_LINKS:
            break
    seen.links = list(found)
    return seen


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Hit:
    """A message's domain (or link) found on a list."""

    key: str  # the list
    entry: str  # what the list holds
    where: str  # "sender" or "link"

    @property
    def source(self) -> Source:
        return BY_KEY[self.key]


def _suffixes(host: str) -> list[str]:
    """``a.b.example.com``, ``b.example.com``, ``example.com``: what a list entry may name."""
    with contextlib.suppress(ValueError):
        ipaddress.ip_address(host)
        return [host]
    labels = host.split(".")
    return [".".join(labels[i:]) for i in range(len(labels) - 1)]


def allowed(host: str, allow: Iterable[str]) -> bool:
    """Whether a mailbox exempted this host, or a domain it belongs to."""
    exempt = set(allow)
    return bool(exempt) and any(name in exempt for name in _suffixes(host))


def match(
    seen: Seen, lists: dict[str, Entries], allow: Iterable[str] = ()
) -> list[Hit]:
    """What of a message is on the lists, one hit per list and domain."""
    hosts: list[tuple[str, str, str]] = [(host, "", "sender") for host in sorted(seen.senders)]
    for link in seen.links:
        key = _link_key(link)
        if key:
            hosts.append((_key_host(key), key, "link"))
    return _match_hosts(hosts, lists, allow)


def _key_host(key: str) -> str:
    """The host a link key starts with (see :func:`_link_key`)."""
    return key.split("/", 1)[0].split("?", 1)[0]


def _match_hosts(
    hosts: list[tuple[str, str, str]], lists: dict[str, Entries], allow: Iterable[str]
) -> list[Hit]:
    """``hosts`` are ``(host, link key or "", "sender" or "link")``."""
    exempt = frozenset(allow)
    hits: dict[tuple[str, str], Hit] = {}
    for host, link, where in hosts:
        if allowed(host, exempt):
            continue
        candidates = _suffixes(host)
        for list_key, entries in lists.items():
            source = BY_KEY.get(list_key)
            if source is None or (where == "link" and not source.links):
                continue
            entry = next((name for name in candidates if name in entries.domains), "")
            if not entry and link and entries.links:
                entry = next(
                    (known for known in entries.links if link == known or link.startswith(
                        known + ("" if known.endswith(("/", "?")) else "/")
                    ) or link.startswith(known + "?")),
                    "",
                )
            if entry and (list_key, entry) not in hits:
                hits[(list_key, entry)] = Hit(list_key, entry, where)
    return list(hits.values())


# ---------------------------------------------------------------------------
# What the index keeps of a message
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Digest:
    """What the lists look at in a message, small enough to keep in the index.

    ``links`` holds the host of each link, in the order of the text, except
    on a shared host (:data:`SHARED`), where it holds the link without its
    scheme (:func:`_link_key`): the lists name a link only on those hosts.
    :func:`match_digest` gives the same hits as :func:`match` on the message.
    """

    senders: tuple[str, ...] = ()
    links: tuple[str, ...] = ()


# How a digest is made: when this changes (a host becomes shared, the limits
# move), the digests kept in the index are made again.
READING = hashlib.sha256(
    "\n".join([str(MAX_LINKS), str(MAX_PARTS), *sorted(SHARED)]).encode()
).hexdigest()[:16]


def digest(raw: bytes) -> Digest:
    """What the lists look at in a message (or the start of one)."""
    seen = read_message(raw)
    links: dict[str, None] = {}
    for link in seen.links:
        key = _link_key(link)
        if key:
            host = _key_host(key)
            links[key if host in SHARED else host] = None
    return Digest(tuple(sorted(seen.senders)), tuple(links))


def match_digest(
    found: Digest, lists: dict[str, Entries], allow: Iterable[str] = ()
) -> list[Hit]:
    """:func:`match`, on what the index kept of a message."""
    hosts = [(host, "", "sender") for host in found.senders]
    hosts += [(_key_host(key), key, "link") for key in found.links]
    return _match_hosts(hosts, lists, allow)


def flags_for(hits: Iterable[Hit]) -> tuple[str, ...]:
    """The keywords a message gets: $Phishing when a phishing list caught it."""
    return (PHISHING,) if any(hit.source.phishing for hit in hits) else ()


def mark_header(header: bytes, hits: Iterable[Hit]) -> bytes:
    """The header the rules see: the message's own, less any field it carries
    under the gateway's name, with one ``X-Gateway-Blocklist`` per list."""
    lines = re.split(rb"(?<=\n)", header or b"")
    kept: list[bytes] = []
    dropping = False
    lowered = HEADER.lower().encode()
    for line in lines:
        if line[:1] in (b" ", b"\t") and dropping:
            continue
        dropping = line.lower().startswith(lowered)
        if not dropping:
            kept.append(line)
    added = b"".join(
        f"{HEADER}: {key}\r\n".encode() for key in dict.fromkeys(hit.key for hit in hits)
    )
    return added + b"".join(kept)


def describe(hits: Iterable[Hit]) -> str:
    """``on Phishing.Database (evil.example)``, for the list of sorted mail."""
    by_list: dict[str, list[str]] = {}
    for hit in hits:
        by_list.setdefault(hit.key, []).append(hit.entry)
    return "; ".join(
        f"on {BY_KEY[key].name} ({', '.join(entries[:3])})" for key, entries in by_list.items()
    )


# ---------------------------------------------------------------------------
# Keeping the lists
# ---------------------------------------------------------------------------


@dataclass
class ListState:
    """Where a list stands, for its mailbox pages."""

    fetched_at: float = 0.0  # last download that worked
    tried_at: float = 0.0
    count: int = 0
    etag: str = ""
    error: str = ""


class Blocklists:
    """The lists in use, on disk and in memory, refreshed once a day."""

    def __init__(self, folder: str | Path, *, fetch=None, now=time.time):
        self.folder = Path(folder)
        self._fetch = fetch
        self._now = now
        self._entries: dict[str, Entries] = {}
        self._states: dict[str, ListState] = {}
        self._lock = asyncio.Lock()
        self._task: asyncio.Task | None = None
        self._load_states()

    # --- state ---------------------------------------------------------------

    def _state_path(self) -> Path:
        return self.folder / "state.json"

    def _load_states(self) -> None:
        try:
            raw = json.loads(self._state_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        for key in BY_KEY:
            record = raw.get(key) if isinstance(raw, dict) else None
            if isinstance(record, dict):
                known = ListState.__dataclass_fields__
                self._states[key] = ListState(
                    **{name: value for name, value in record.items() if name in known}
                )

    def _save_states(self) -> None:
        data = {key: state.__dict__ for key, state in self._states.items()}
        _write(self._state_path(), json.dumps(data, indent=1).encode())

    def state(self, key: str) -> ListState:
        return self._states.get(key) or ListState()

    # --- reading -------------------------------------------------------------

    def entries(self, key: str) -> Entries | None:
        """A list as last downloaded; None before its first download."""
        found = self._entries.get(key)
        if found is not None or key not in BY_KEY:
            return found
        path = self.folder / f"{key}.txt"
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            return None
        found = parse(BY_KEY[key], text)
        self._entries[key] = found
        return found

    def ready(self, keys: Iterable[str]) -> dict[str, Entries]:
        """The lists ``keys`` that are downloaded, ready to match."""
        return {key: entries for key in keys if (entries := self.entries(key)) is not None}

    def check(
        self, raw: bytes, keys: Iterable[str], allow: Iterable[str] = ()
    ) -> list[Hit]:
        """What of a message is on the lists ``keys``: none of a list not downloaded yet."""
        lists = self.ready(keys)
        if not lists:
            return []
        with_links = any(BY_KEY[key].links for key in lists)
        return match(read_message(raw, with_links=with_links), lists, allow)

    # --- downloading ---------------------------------------------------------

    def due(self, keys: Iterable[str]) -> list[str]:
        now = self._now()
        out = []
        for key in dict.fromkeys(keys):
            if key not in BY_KEY:
                continue
            state = self.state(key)
            if state.error and now - state.tried_at < RETRY_SECONDS:
                continue
            if not state.fetched_at or now - state.fetched_at >= REFRESH_SECONDS:
                out.append(key)
        return out

    def nudge(self, keys: Iterable[str]) -> None:
        """Download, in the background, the lists of ``keys`` that are due."""
        wanted = self.due(keys)
        if not wanted or (self._task is not None and not self._task.done()):
            return
        self._task = asyncio.create_task(self.refresh(wanted))

    async def refresh(self, keys: Iterable[str]) -> None:
        keys = [key for key in dict.fromkeys(keys) if key in BY_KEY]
        for key in keys:  # one list at a time: the others wait their turn
            jobs.BOARD.job(jobs.BLOCKLIST, name=key, subject=BY_KEY[key].name).queue()
        async with self._lock:
            for key in keys:
                job = jobs.BOARD.job(jobs.BLOCKLIST, name=key, subject=BY_KEY[key].name)
                job.start()
                try:
                    changed = await self._refresh_one(key)
                except asyncio.CancelledError:
                    job.stop()
                    raise
                except Exception as e:
                    job.fail(str(e) or type(e).__name__, next_at=self._now() + RETRY_SECONDS)
                    raise
                state = self.state(key)
                if state.error:
                    job.fail(state.error, next_at=state.tried_at + RETRY_SECONDS)
                else:
                    job.finish(
                        next_at=state.fetched_at + REFRESH_SECONDS,
                        entries=state.count, changed=int(changed),
                    )

    async def _refresh_one(self, key: str) -> bool:
        """Download one list; True when it changed since the last download."""
        source = BY_KEY[key]
        state = self._states.setdefault(key, ListState())
        state.tried_at = self._now()
        path = self.folder / f"{key}.txt"
        etag = state.etag if path.exists() else ""
        try:
            body, new_etag = await (self._fetch or _download)(source.url, etag)
        except Exception as e:  # the last copy stays in use
            state.error = str(e) or type(e).__name__
            logger.warning("Could not download the list %s: %s", source.name, state.error)
            self._save_states()
            return False
        if body is not None:
            text = body.decode("utf-8", errors="replace")
            entries = await asyncio.to_thread(parse, source, text)
            if not len(entries):
                state.error = "the list came back empty"
                self._save_states()
                return False
            _write(path, text.encode("utf-8"))
            self._entries[key] = entries
            state.count = len(entries)
            state.etag = new_etag
            logger.info("Downloaded the list %s: %d entries", source.name, state.count)
        state.fetched_at = self._now()
        state.error = ""
        self._save_states()
        return body is not None

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task


def _write(path: Path, data: bytes) -> None:
    """Write a file whole or not at all, readable by the gateway only."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)
    os.replace(temporary, path)


async def _download(url: str, etag: str) -> tuple[bytes | None, str]:
    """The list at ``url``: ``(None, etag)`` when it has not changed since ``etag``."""
    import httpx

    headers = {"User-Agent": "multi-mcp-gateway (blocklists)"}
    if etag:
        headers["If-None-Match"] = etag
    async with (
        httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as client,
        client.stream("GET", url, headers=headers) as response,
    ):
        if response.status_code == 304:
            return None, etag
        if response.status_code != 200:
            raise RuntimeError(f"the server answered {response.status_code}")
        chunks: list[bytes] = []
        size = 0
        async for chunk in response.aiter_bytes():
            size += len(chunk)
            if size > MAX_BYTES:
                raise RuntimeError(f"the list is bigger than {MAX_BYTES // (1024 * 1024)} MB")
            chunks.append(chunk)
        return b"".join(chunks), response.headers.get("etag", "")
