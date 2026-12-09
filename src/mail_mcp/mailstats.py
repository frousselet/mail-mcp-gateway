"""What a mailbox received, sent and caught as spam over the last 30 days.

The full-text index only knows the mailboxes it reads. These figures come from
the mail server itself, for every mailbox: one ``SEARCH SINCE`` per folder,
then the envelope (sender, recipients, Message-ID), flags and MIME structure
of each message found. Bodies are never downloaded, so counting the files of
a month of mail costs a few hundred bytes per message.

Addresses stay in memory, with the count they belong to: nothing in this
module is written to disk.
"""

from __future__ import annotations

import datetime
import time
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from mail_mcp import bodystructure

WINDOW_DAYS = 30
FOLDER_LIMIT = 3000  # newest messages read per folder
MAX_FOLDERS = 40  # folders read for received mail, the inbox first
TOP = 10

# Folders whose mail was not received: what you wrote, threw away or was
# caught as spam, and the virtual folders that repeat mail held elsewhere.
NOT_RECEIVED = frozenset({"sent", "drafts", "trash", "junk", "all", "flagged"})

# Signatures ride along as parts with a name, but nobody attached them.
SIGNATURES = frozenset(
    {"application/pkcs7-signature", "application/x-pkcs7-signature", "application/pgp-signature"}
)

KINDS = (
    "PDF", "Images", "Documents", "Spreadsheets", "Presentations", "Archives",
    "Calendar invitations", "Attached messages", "Audio and video", "Other",
)
_EXTENSIONS = {
    "PDF": ("pdf",),
    "Images": ("jpg", "jpeg", "png", "gif", "heic", "heif", "webp", "tif", "tiff", "bmp",
               "svg", "avif"),
    "Documents": ("doc", "docx", "odt", "rtf", "pages", "txt", "md"),
    "Spreadsheets": ("xls", "xlsx", "xlsm", "ods", "csv", "numbers"),
    "Presentations": ("ppt", "pptx", "odp", "key"),
    "Archives": ("zip", "rar", "7z", "gz", "tgz", "tar", "bz2", "xz"),
    "Calendar invitations": ("ics", "vcs"),
    "Attached messages": ("eml", "msg"),
    "Audio and video": ("mp3", "m4a", "wav", "ogg", "mp4", "mov", "avi", "mkv", "webm"),
}
_BY_EXTENSION = {ext: kind for kind, extensions in _EXTENSIONS.items() for ext in extensions}
_BY_TYPE = {
    "application/pdf": "PDF",
    "text/calendar": "Calendar invitations",
    "message/rfc822": "Attached messages",
    "application/zip": "Archives",
    "text/csv": "Spreadsheets",
}


def kind_of(content_type: str, filename: str) -> str:
    """Which of :data:`KINDS` a file is, by its name first, then by its type."""
    name = (filename or "").lower().strip().rstrip(".")
    extension = name.rsplit(".", 1)[-1] if "." in name else ""
    if extension in _BY_EXTENSION:
        return _BY_EXTENSION[extension]
    content_type = (content_type or "").lower()
    if content_type in _BY_TYPE:
        return _BY_TYPE[content_type]
    major = content_type.partition("/")[0]
    if major == "image":
        return "Images"
    if major in ("audio", "video"):
        return "Audio and video"
    return "Other"


def files_of(structure: Any) -> list[tuple[str, int]]:
    """``(kind, size in bytes)`` of each file a message carries.

    A file is a part with a name or one marked as an attachment. Apple Mail
    marks its attachments ``inline``, so the disposition alone would miss
    them. The size is the decoded one, worked out from the encoded size.
    """
    out = []
    for part in bodystructure.leaf_parts(structure):
        if part.content_type in SIGNATURES:
            continue
        if not part.filename and part.disposition != "attachment":
            continue
        size = part.size * 3 // 4 if part.encoding == "base64" else part.size
        out.append((kind_of(part.content_type, part.filename), max(0, size)))
    return out


def _addresses(value: Any) -> list[str]:
    """The addresses of an envelope address list, in lower case.

    Each address is ``(name adl mailbox host)``; a group's start and end
    carry no host and are skipped (RFC 3501, 7.4.2).
    """
    out = []
    if not isinstance(value, list):
        return out
    for item in value:
        if not isinstance(item, list) or len(item) < 4:
            continue
        mailbox, host = item[2], item[3]
        if not isinstance(mailbox, bytes) or not isinstance(host, bytes) or not host:
            continue
        address = (mailbox + b"@" + host).decode("utf-8", errors="replace").strip().lower()
        if 3 <= len(address) <= 254 and " " not in address:
            out.append(address)
    return out


def domain_of(address: str) -> str:
    return address.rpartition("@")[2]


def _envelope(entry: dict[str, Any], index: int) -> Any:
    envelope = entry.get("envelope")
    if isinstance(envelope, list) and len(envelope) > index:
        return envelope[index]
    return None


@dataclass
class Files:
    """The files carried by some messages."""

    files: int = 0
    messages: int = 0  # messages with at least one file
    bytes: int = 0
    largest: int = 0
    kinds: dict[str, list[int]] = field(default_factory=dict)  # kind: [files, bytes]

    def add(self, found: list[tuple[str, int]]) -> None:
        if not found:
            return
        self.messages += 1
        for kind, size in found:
            self.files += 1
            self.bytes += size
            self.largest = max(self.largest, size)
            entry = self.kinds.setdefault(kind, [0, 0])
            entry[0] += 1
            entry[1] += size

    def merge(self, other: Files) -> None:
        self.files += other.files
        self.messages += other.messages
        self.bytes += other.bytes
        self.largest = max(self.largest, other.largest)
        for kind, (files, size) in other.kinds.items():
            entry = self.kinds.setdefault(kind, [0, 0])
            entry[0] += files
            entry[1] += size

    def by_kind(self) -> list[tuple[str, int, int]]:
        """``(kind, files, bytes)``, the most frequent first."""
        return sorted(
            ((kind, files, size) for kind, (files, size) in self.kinds.items()),
            key=lambda item: (-item[1], KINDS.index(item[0]) if item[0] in KINDS else 99),
        )


@dataclass
class AllMail:
    """Everything the full-text index holds of some mailboxes, whatever its
    age (mail_mcp.fulltext.MailIndex.totals)."""

    messages: int = 0  # indexed whose files may be counted: Junk, Trash and Drafts left out
    received: int = 0  # Sent, Drafts, Junk and Trash left out
    spam: int = 0  # in Junk
    counted: int = 0  # messages whose files are counted
    has_sent: bool = False
    has_junk: bool = False
    recipients: Counter = field(default_factory=Counter)
    recipient_domains: Counter = field(default_factory=Counter)
    spam_senders: Counter = field(default_factory=Counter)
    spam_domains: Counter = field(default_factory=Counter)
    files_in: Files = field(default_factory=Files)
    files_out: Files = field(default_factory=Files)


@dataclass
class RecentMail:
    """A mailbox's last 30 days, one entry per day from the oldest."""

    days: list[str] = field(default_factory=list)  # YYYY-MM-DD, server time
    received: list[int] = field(default_factory=list)
    spam: list[int] = field(default_factory=list)
    sent: list[int] = field(default_factory=list)
    grid: list[list[int]] = field(default_factory=lambda: [[0] * 24 for _ in range(7)])
    sizes: list[int] = field(default_factory=list)  # of each message received
    read: int = 0
    answered: int = 0
    flagged: int = 0
    senders: Counter = field(default_factory=Counter)
    domains: Counter = field(default_factory=Counter)
    spam_senders: Counter = field(default_factory=Counter)
    spam_domains: Counter = field(default_factory=Counter)
    recipients: Counter = field(default_factory=Counter)
    recipient_domains: Counter = field(default_factory=Counter)
    files_in: Files = field(default_factory=Files)
    files_out: Files = field(default_factory=Files)
    has_junk: bool = False
    has_sent: bool = False
    capped: bool = False  # some folder held more than FOLDER_LIMIT new messages
    folders_read: int = 0
    folders_skipped: int = 0
    mailboxes: int = 1

    @property
    def total_received(self) -> int:
        return sum(self.received)

    @property
    def total_spam(self) -> int:
        return sum(self.spam)

    @property
    def total_sent(self) -> int:
        return sum(self.sent)

    @property
    def spam_share(self) -> float | None:
        """Spam out of everything that arrived, or None when nothing did."""
        arrived = self.total_received + self.total_spam
        return self.total_spam / arrived if arrived and self.has_junk else None

    @property
    def bytes_received(self) -> int:
        return sum(self.sizes)

    @property
    def median_size(self) -> int:
        ordered = sorted(self.sizes)
        return ordered[len(ordered) // 2] if ordered else 0


def window(now: float | None = None, days: int = WINDOW_DAYS) -> list[str]:
    """The days of the window, oldest first, today last (server time)."""
    today = datetime.date.fromtimestamp(now if now is not None else time.time())
    return [(today - datetime.timedelta(days=days - 1 - i)).isoformat() for i in range(days)]


def _received_folders(folders: Iterable[Any]) -> list[Any]:
    """The folders mail is received into: the inbox, archives, folders of one's own."""
    usable = [f for f in folders if f.selectable and f.role not in NOT_RECEIVED]

    def rank(folder: Any) -> tuple[int, str]:
        if folder.raw_name.upper() == "INBOX":
            return (0, "")
        return (1 if folder.role == "archive" else 2, folder.name.lower())

    return sorted(usable, key=rank)


async def collect(
    client: Any,
    folders: list[Any],
    *,
    now: float | None = None,
    days: int = WINDOW_DAYS,
    limit: int = FOLDER_LIMIT,
    max_folders: int = MAX_FOLDERS,
) -> RecentMail:
    """Read the last ``days`` days of one mailbox from its server."""
    keys = window(now, days)
    slot = {key: index for index, key in enumerate(keys)}
    first = datetime.date.fromisoformat(keys[0])
    stats = RecentMail(days=keys, received=[0] * days, spam=[0] * days, sent=[0] * days)

    def day_of(entry: dict[str, Any]) -> tuple[int, datetime.datetime] | None:
        stamp = entry.get("received")
        if stamp is None:
            return None
        moment = datetime.datetime.fromtimestamp(stamp)
        index = slot.get(moment.date().isoformat())
        return None if index is None else (index, moment)

    received = _received_folders(folders)
    stats.folders_skipped = max(0, len(received) - max_folders)
    # Gmail shows one message under each of its labels: a Message-ID seen
    # once is not counted again.
    seen: set[str] = set()
    for folder in received[:max_folders]:
        messages, total = await client.arrivals_since(folder.raw_name, first, limit=limit)
        stats.folders_read += 1
        stats.capped = stats.capped or total > len(messages)
        for entry in messages:
            found = day_of(entry)
            if found is None:
                continue
            message_id = _envelope(entry, 9)
            key = (
                message_id.decode("utf-8", errors="replace").strip()
                if isinstance(message_id, bytes) and message_id.strip()
                else f"{folder.raw_name}\0{entry['uid']}"
            )
            if key in seen:
                continue
            seen.add(key)
            index, moment = found
            stats.received[index] += 1
            stats.grid[moment.weekday()][moment.hour] += 1
            stats.sizes.append(int(entry.get("size") or 0))
            flags = {flag.lower() for flag in entry.get("flags") or []}
            stats.read += "\\seen" in flags
            stats.answered += "\\answered" in flags
            stats.flagged += "\\flagged" in flags
            for address in _addresses(_envelope(entry, 2))[:1]:
                stats.senders[address] += 1
                stats.domains[domain_of(address)] += 1
            stats.files_in.add(files_of(entry.get("structure")))

    junk = next((f for f in folders if f.selectable and f.role == "junk"), None)
    if junk is not None:
        stats.has_junk = True
        messages, total = await client.arrivals_since(junk.raw_name, first, limit=limit)
        stats.capped = stats.capped or total > len(messages)
        for entry in messages:
            found = day_of(entry)
            if found is None:
                continue
            stats.spam[found[0]] += 1
            for address in _addresses(_envelope(entry, 2))[:1]:
                stats.spam_senders[address] += 1
                stats.spam_domains[domain_of(address)] += 1

    sent = next((f for f in folders if f.selectable and f.role == "sent"), None)
    if sent is not None:
        stats.has_sent = True
        messages, total = await client.arrivals_since(sent.raw_name, first, limit=limit)
        stats.capped = stats.capped or total > len(messages)
        for entry in messages:
            found = day_of(entry)
            if found is None:
                continue
            stats.sent[found[0]] += 1
            people = set()
            for index in (5, 6, 7):  # To, Cc, Bcc
                people.update(_addresses(_envelope(entry, index)))
            for address in people:
                stats.recipients[address] += 1
            for domain in {domain_of(address) for address in people}:
                stats.recipient_domains[domain] += 1
            stats.files_out.add(files_of(entry.get("structure")))
    return stats


def combine(parts: Iterable[RecentMail | None]) -> RecentMail | None:
    """Several mailboxes as one, on the days of the most recent of them."""
    present = [part for part in parts if part is not None and part.days]
    if not present:
        return None
    keys = max(present, key=lambda part: part.days[-1]).days
    slot = {key: index for index, key in enumerate(keys)}
    out = RecentMail(
        days=list(keys), received=[0] * len(keys), spam=[0] * len(keys), sent=[0] * len(keys),
        mailboxes=0,
    )
    for part in present:
        for index, key in enumerate(part.days):
            target = slot.get(key)
            if target is None:
                continue
            out.received[target] += part.received[index]
            out.spam[target] += part.spam[index]
            out.sent[target] += part.sent[index]
        for day in range(7):
            for hour in range(24):
                out.grid[day][hour] += part.grid[day][hour]
        out.sizes += part.sizes
        out.read += part.read
        out.answered += part.answered
        out.flagged += part.flagged
        for name in ("senders", "domains", "spam_senders", "spam_domains", "recipients",
                     "recipient_domains"):
            getattr(out, name).update(getattr(part, name))
        out.files_in.merge(part.files_in)
        out.files_out.merge(part.files_out)
        out.has_junk = out.has_junk or part.has_junk
        out.has_sent = out.has_sent or part.has_sent
        out.capped = out.capped or part.capped
        out.folders_read += part.folders_read
        out.folders_skipped += part.folders_skipped
        out.mailboxes += part.mailboxes
    return out


def top(counter: Counter, count: int = TOP) -> list[tuple[str, int]]:
    """The largest entries, ties in alphabetical order so the list is stable."""
    return sorted(counter.items(), key=lambda item: (-item[1], item[0]))[:count]
