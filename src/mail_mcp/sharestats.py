"""What the file shares of a person hold: files, sizes, kinds, ages.

Each share is walked from the top of its folder, one folder at a time, links
left out, as ``find_files`` walks it: every file is counted,
however many there are. Like the mail and calendar counts, the figures are
worked out in the background and kept for an hour before the next visit
reads the share again. They name files and folders: on disk they are only
ever sealed (:mod:`mail_mcp.sealed`), and only their owner sees them.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import hashlib
import heapq
import logging
import time
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from mail_mcp import jobs
from mail_mcp.admin import COUNT_CONCURRENCY, COUNT_MAX_AGE, MailCounter
from mail_mcp.mailstats import kind_of
from mail_mcp.shares import clean_path, join

logger = logging.getLogger("mail-mcp.sharestats")

STATE_PURPOSE = b"mail-mcp share counts v1"
FILES_KEPT = 8  # the largest files and the latest changes listed on the page


@dataclass
class Item:
    """One file of a list: the largest, the latest changed."""

    share: str  # the share's label
    path: str  # inside the share's folder
    size: int = 0
    modified: float = 0.0  # a timestamp; 0 when the server gave none


@dataclass
class ShareStats:
    """What one share holds, or several added up (:func:`combine`)."""

    counted_at: float = 0.0
    error: str = ""
    shares: int = 1
    label: str = ""  # the share's name; empty for several
    files: int = 0
    folders: int = 0
    bytes: int = 0
    unreadable: int = 0  # folders the server would not list
    # The disk under the share, by volume (``volume``), so that two shares on
    # the same disk count it once: {volume: [size, free]}.
    space: dict[str, list[int]] = field(default_factory=dict)
    kinds: dict[str, list[int]] = field(default_factory=dict)  # kind -> [files, bytes]
    months: Counter = field(default_factory=Counter)  # "YYYY-MM" of the last change -> files
    days: Counter = field(default_factory=Counter)  # date.toordinal() of the last change -> files
    folder_bytes: Counter = field(default_factory=Counter)  # top folder -> bytes in it
    folder_files: Counter = field(default_factory=Counter)  # top folder -> files in it
    largest: list[Item] = field(default_factory=list)
    latest: list[Item] = field(default_factory=list)

    def changed_since(self, moment: float) -> int:
        """Files whose last change is on or after the day of ``moment``."""
        first = datetime.date.fromtimestamp(moment).toordinal()
        return sum(count for day, count in self.days.items() if day >= first)

    @property
    def total_space(self) -> int | None:
        return sum(size for size, _ in self.space.values()) if self.space else None

    @property
    def free_space(self) -> int | None:
        return sum(free for _, free in self.space.values()) if self.space else None

    def by_kind(self) -> list[tuple[str, int, int]]:
        """``(kind, files, bytes)``, the heaviest first."""
        return sorted(
            ((kind, files, size) for kind, (files, size) in self.kinds.items()),
            key=lambda item: (-item[2], -item[1], item[0]),
        )


def _identity(account: Any) -> str:
    """What the figures depend on: the server, the folder and the login."""
    parts = [account.protocol, account.address, account.username]
    return hashlib.sha256("|".join(parts).lower().encode()).hexdigest()


def _volume(account: Any) -> str:
    """The disk a share is on: the SMB share (its folders are on the same
    disk), or the WebDAV folder (a quota is per folder)."""
    if account.protocol == "webdav":
        return account.address
    return f"smb://{account.host}/{account.share}".lower()


def _keep(heap: list[tuple[Any, int, Item]], key: Any, number: int, item: Item) -> None:
    """Keep the ``FILES_KEPT`` items of largest ``key`` in ``heap``."""
    entry = (key, number, item)
    if len(heap) < FILES_KEPT:
        heapq.heappush(heap, entry)
    elif entry > heap[0]:
        heapq.heapreplace(heap, entry)


async def collect(client: Any, account: Any) -> ShareStats:
    """Walk the whole share and count what is in it."""
    label = account.label or account.address
    stats = ShareStats(label=label)
    with contextlib.suppress(Exception):
        found = await client.space()
        if found:
            stats.space[_volume(account)] = [int(found[0]), int(found[1])]
    largest: list[tuple[Any, int, Item]] = []
    latest: list[tuple[Any, int, Item]] = []
    queue: list[list[str]] = [[]]
    number = 0
    while queue:
        names = queue.pop()
        try:
            entries = await client.list_dir(join(names))
        except Exception as e:
            if not names:
                raise  # the share itself: the count fails
            stats.unreadable += 1
            logger.info("Skipping %s on %s: %s", join(names), account.address, e)
            continue
        for entry in entries:
            parts = clean_path(entry.path)
            top = parts[0] if len(parts) > 1 else ""
            if entry.link:
                continue  # never followed: what it points to is counted where it is
            if entry.is_dir:
                stats.folders += 1
                queue.append(parts)
                continue
            number += 1
            size = max(0, int(entry.size or 0))
            stats.files += 1
            stats.bytes += size
            kind = kind_of("", entry.name)
            counts = stats.kinds.setdefault(kind, [0, 0])
            counts[0] += 1
            counts[1] += size
            if top:
                stats.folder_bytes[top] += size
                stats.folder_files[top] += 1
            stamp = entry.modified.timestamp() if entry.modified is not None else 0.0
            if stamp > 0:
                local = datetime.date.fromtimestamp(stamp)
                stats.months[f"{local.year:04d}-{local.month:02d}"] += 1
                stats.days[local.toordinal()] += 1
            item = Item(share=label, path=entry.path, size=size, modified=stamp)
            _keep(largest, size, number, item)
            if stamp > 0:
                _keep(latest, stamp, number, item)
    stats.largest = [item for _, _, item in sorted(largest, reverse=True)]
    stats.latest = [item for _, _, item in sorted(latest, reverse=True)]
    stats.counted_at = time.time()
    return stats


def combine(parts: Iterable[ShareStats | None]) -> ShareStats | None:
    """Several shares as one: folders are named with their share when there
    are several."""
    present = [part for part in parts if part is not None and not part.error]
    if not present:
        return None
    out = ShareStats(
        shares=0, counted_at=min(part.counted_at for part in present),
        label=present[0].label if len(present) == 1 else "",
    )
    several = len({part.label for part in present}) > 1
    largest: list[tuple[Any, int, Item]] = []
    latest: list[tuple[Any, int, Item]] = []
    number = 0
    for part in present:
        out.shares += part.shares
        out.files += part.files
        out.folders += part.folders
        out.bytes += part.bytes
        out.unreadable += part.unreadable
        out.space.update(part.space)
        for kind, (files, size) in part.kinds.items():
            counts = out.kinds.setdefault(kind, [0, 0])
            counts[0] += files
            counts[1] += size
        out.months.update(part.months)
        out.days.update(part.days)
        for name, size in part.folder_bytes.items():
            key = f"{part.label}/{name}" if several else name
            out.folder_bytes[key] += size
            out.folder_files[key] += part.folder_files.get(name, 0)
        for item in part.largest:
            number += 1
            _keep(largest, item.size, number, item)
        for item in part.latest:
            number += 1
            _keep(latest, item.modified, number, item)
    out.largest = [item for _, _, item in sorted(largest, reverse=True)]
    out.latest = [item for _, _, item in sorted(latest, reverse=True)]
    return out


class ShareCounter(MailCounter):
    """Walks each share in the background and keeps the result."""

    kind = jobs.SHARE_COUNT
    result_type = ShareStats

    def __init__(
        self,
        client_factory: Callable[[Any], Any] | None = None,
        *,
        max_age: float = COUNT_MAX_AGE,
        concurrency: int = COUNT_CONCURRENCY,
    ):
        # No time limit for the whole walk: each listing has the share's own
        # timeout, and the Tasks page shows the walk while it runs.
        super().__init__(
            client_factory, max_age=max_age, timeout=0.0, concurrency=concurrency,
            recent=False, dates=False,
        )

    @staticmethod
    def identity(account: Any) -> str:
        return _identity(account)

    @staticmethod
    def figures(result: Any) -> dict[str, int]:
        return {"files": result.files}

    async def count(self, account: Any) -> ShareStats:  # type: ignore[override]
        """Walk the share; never raises (a failure is kept as the result's error)."""
        if self._factory is None:
            from mail_mcp.smb_client import SmbClient

            factory: Callable[[Any], Any] = SmbClient
        else:
            factory = self._factory
        try:
            client = factory(account)
        except Exception as e:
            return ShareStats(counted_at=time.time(), error=str(e) or type(e).__name__)
        try:
            return await collect(client, account)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # a count must never take the page down
            reason = getattr(e, "message", "") or str(e) or type(e).__name__
            logger.info("Reading the share %s failed: %s", account.address, e)
        finally:
            with contextlib.suppress(Exception):
                await client.close()
        return ShareStats(counted_at=time.time(), error=reason)
