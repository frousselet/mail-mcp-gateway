"""What the admin pages show: every account, the mail it holds, the index.

The gateway's owner (the first account created on it) is its administrator.
These helpers gather the figures; :mod:`mail_mcp.web` checks who is asking and
:mod:`mail_mcp.ui` draws the pages.

Message counts come from the mail servers themselves (IMAP ``STATUS`` on every
folder), so they cover mailboxes that are not indexed too. That takes one
request per folder: the counts run in the background, a few mailboxes at a
time, and are kept for an hour before the next visit counts again. Each count
is also written to :class:`MailHistory`, one point a day per mailbox, for the
change over 7 and 30 days. How a mailbox grew is drawn from the date of each
of its messages instead (:mod:`mail_mcp.growth`): the counter reads them once,
then only the messages that arrived since.

The last counts and the date of every message are kept on disk too, sealed
(:mod:`mail_mcp.sealed`), so that a restart reads neither again.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import hashlib
import json
import logging
import os
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mail_mcp import growth, jobs, mailstats, sealed
from mail_mcp.accounts import MailAccount
from mail_mcp.calendars import CalendarAccount
from mail_mcp.imap_client import ImapClient

logger = logging.getLogger("mail-mcp.admin")

# Virtual folders that show mail already counted in another folder: Gmail's
# All Mail and Starred, the \All and \Flagged special-use folders of others.
UNCOUNTED_ROLES = frozenset({"all", "flagged"})
COUNT_MAX_AGE = 3600.0  # a count older than this is run again on the next visit
COUNT_TIMEOUT = 120.0  # per mailbox
RECENT_TIMEOUT = 300.0  # per mailbox, for its last 30 days
DATES_TIMEOUT = 600.0  # per mailbox, for the date of every message (the first time, all)
DATES_CHUNK = 1000  # messages whose date is asked in one FETCH
COUNT_CONCURRENCY = 3  # mailboxes counted at the same time
SAMPLE_EVERY = 6 * 3600.0  # every mailbox is counted this often, page visits or not
HISTORY_DAYS = 3 * 366  # points kept per mailbox, one a day
SAVE_DELAY = 10.0  # seconds after a count before the sealed file is written
STOP_WAIT = 3.0  # seconds the counts under way get to end when the gateway stops
STATE_VERSION = 1
STATE_PURPOSE = b"mail-mcp mail counts v1"


@dataclass
class MailCount:
    """How much mail one mailbox holds, as its server reported it."""

    total: int = 0  # every folder but the virtual ones
    inbox: int = 0
    unseen: int = 0  # in the inbox
    folders: int = 0
    used_kb: int | None = None  # from the QUOTA extension, when the server has it
    limit_kb: int | None = None
    counted_at: float = 0.0
    error: str = ""
    # The special folders, when the mailbox has them (None when it has not).
    junk: int | None = None
    junk_unseen: int | None = None
    sent: int | None = None
    trash: int | None = None
    # The last 30 days, read from the server (see mail_mcp.mailstats).
    recent: mailstats.RecentMail | None = None
    recent_error: str = ""
    # Messages per day, from the date of each one (see mail_mcp.growth).
    days: dict[int, int] | None = None
    days_error: str = ""


def _identity(account: MailAccount) -> str:
    """What makes a count belong to a mailbox: same server, same login."""
    parts = [account.address, account.imap_host, str(account.imap_port), account.imap_username]
    return hashlib.sha256("|".join(parts).lower().encode()).hexdigest()


@dataclass
class HistoryPoint:
    day: str  # YYYY-MM-DD, in the server's time zone
    total: int
    inbox: int
    unseen: int
    used_kb: int | None
    junk: int | None = None


class MailHistory:
    """How many messages each mailbox held, one point a day.

    The last count of a day replaces the earlier ones. The file sits next to
    the store and holds numbers keyed by mailbox id, never an address or a
    folder name. A mailbox whose server or login changes starts a new curve.
    """

    def __init__(self, path: str | Path | None = None):
        self._path = Path(path) if path else None
        self._data: dict[str, Any] | None = None

    @property
    def path(self) -> Path:
        if self._path is None:
            store = os.environ.get("MAIL_STORE", "") or "/data/mail_connections.json"
            self._path = Path(store).with_name("mail_counts.json")
        return self._path

    def _load(self) -> dict[str, Any]:
        if self._data is None:
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                raw = {}
            except (OSError, ValueError) as e:
                logger.warning("Could not read the message count history: %s", e)
                raw = {}
            self._data = raw if isinstance(raw, dict) else {}
        return self._data

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._data, separators=(",", ":")), encoding="utf-8")
            with contextlib.suppress(OSError):
                tmp.chmod(0o600)
            tmp.replace(self.path)
        except OSError as e:
            logger.warning("Could not write the message count history: %s", e)

    def record(self, account_id: str, identity: str, count: MailCount) -> None:
        if count.error or not count.counted_at:
            return
        data = self._load()
        kept = data.get(account_id)
        if not isinstance(kept, dict) or kept.get("identity") != identity:
            kept = {"identity": identity, "points": []}
            data[account_id] = kept
        day = datetime.date.fromtimestamp(count.counted_at).isoformat()
        point = [day, count.total, count.inbox, count.unseen, count.used_kb, count.junk]
        points = kept["points"]
        if points and points[-1][0] == day:
            points[-1] = point
        else:
            points.append(point)
        del points[:-HISTORY_DAYS]
        self._save()

    def points(self, account: MailAccount) -> list[HistoryPoint]:
        kept = self._load().get(account.account_id)
        if not isinstance(kept, dict) or kept.get("identity") != _identity(account):
            return []
        out = []
        for raw in kept.get("points", []):
            with contextlib.suppress(TypeError, ValueError, IndexError):
                junk = raw[5] if len(raw) > 5 else None  # absent from older points
                out.append(HistoryPoint(str(raw[0]), int(raw[1]), int(raw[2]), int(raw[3]),
                                        int(raw[4]) if raw[4] is not None else None,
                                        int(junk) if junk is not None else None))
        return out

    def keep_only(self, account_ids: set[str]) -> int:
        """Forget the mailboxes that are gone; returns how many."""
        data = self._load()
        gone = [account_id for account_id in data if account_id not in account_ids]
        for account_id in gone:
            data.pop(account_id, None)
        if gone:
            self._save()
        return len(gone)

    def disk_bytes(self) -> int:
        try:
            return self.path.stat().st_size
        except OSError:
            return 0


class MailCounter:
    """Counts the mail of each mailbox in the background and keeps the result.

    With :meth:`keep_sealed`, the results and the date of every message read
    are kept in a sealed file too: :meth:`load` reads it back when the
    gateway starts, and each count writes it again a little later.
    """

    kind = jobs.COUNT  # its tasks on the Tasks page
    result_type: type = MailCount

    def __init__(
        self,
        client_factory: Callable[[MailAccount], ImapClient] | None = None,
        *,
        max_age: float = COUNT_MAX_AGE,
        timeout: float = COUNT_TIMEOUT,
        concurrency: int = COUNT_CONCURRENCY,
        history: MailHistory | None = None,
        recent: bool = True,
        recent_timeout: float = RECENT_TIMEOUT,
        dates: bool = True,
        dates_timeout: float = DATES_TIMEOUT,
    ):
        self._factory = client_factory
        self.history = history
        self.max_age = max_age
        self.timeout = timeout
        self.recent = recent
        self.recent_timeout = recent_timeout
        self.dates = dates
        self.dates_timeout = dates_timeout
        self.concurrency = max(1, concurrency)
        self._results: dict[str, tuple[str, MailCount]] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        # The day of every message already read, per mailbox: (identity,
        # {folder: {"validity": UIDVALIDITY, "days": {uid: day}}}). In memory only.
        self._dates: dict[str, tuple[str, dict[str, dict[str, Any]]]] = {}
        self._semaphore: asyncio.Semaphore | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        # When every mailbox is counted again (the housekeeping sets it), for the Tasks page.
        self.next_round_at = 0.0
        # The sealed file (keep_sealed), and what is not in it yet.
        self._sealed: sealed.SealedFile | None = None
        self._dirty = False
        self._save_task: asyncio.Task | None = None
        self._save_lock: tuple[asyncio.AbstractEventLoop, asyncio.Lock] | None = None

    def result(self, account: MailAccount) -> MailCount | None:
        """The last count of this mailbox, unless its server or login changed since."""
        kept = self._results.get(account.account_id)
        if kept is None or kept[0] != self.identity(account):
            return None
        return kept[1]

    @staticmethod
    def identity(account: Any) -> str:
        return _identity(account)

    def pending(self, account_id: str) -> bool:
        return account_id in self._tasks

    def pending_count(self) -> int:
        return len(self._tasks)

    def refresh(
        self, accounts: Iterable[MailAccount], *, force: bool = False, now: float | None = None
    ) -> int:
        """Start counting the mailboxes whose count is missing or old; returns how many."""
        moment = now if now is not None else time.time()
        started = 0
        for account in accounts:
            if account.account_id in self._tasks:
                continue
            kept = self.result(account)
            if not force and kept is not None and moment - kept.counted_at < self.max_age:
                continue
            task = asyncio.get_running_loop().create_task(self._run(account))
            self._tasks[account.account_id] = task
            jobs.BOARD.job(self.kind, account.account_id, subject=account.address).queue()
            task.add_done_callback(
                lambda _t, account_id=account.account_id: self._tasks.pop(account_id, None)
            )
            started += 1
        return started

    async def wait(self) -> None:
        """Until every count under way has finished (for tests and shutdown)."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks.values()), return_exceptions=True)

    async def stop(self) -> None:
        """Stop the counts under way, then write what they read."""
        running = list(self._tasks.values())
        for task in running:
            task.cancel()
        if running:
            # A count cut short may wait on a server to sign out: not for long.
            await asyncio.wait(running, timeout=STOP_WAIT)
        save, self._save_task = self._save_task, None
        if save is not None and save.get_loop() is asyncio.get_running_loop():
            save.cancel()
        await self.save()

    def forget(self, account_ids: Iterable[str]) -> None:
        for account_id in account_ids:
            jobs.BOARD.forget(self.kind, account_id)
            if self._results.pop(account_id, None) is not None:
                self._changed()
            if self._dates.pop(account_id, None) is not None:
                self._changed()
            task = self._tasks.pop(account_id, None)
            if task is not None:
                task.cancel()

    def keep_only(self, account_ids: set[str]) -> int:
        """Forget the mailboxes that are gone; returns how many."""
        gone = (set(self._results) | set(self._dates)) - account_ids
        self.forget(gone)
        return len(gone)

    # --- the sealed file --------------------------------------------------------

    def keep_sealed(self, file: sealed.SealedFile | None) -> None:
        """Keep the results in ``file`` from now on (None: in memory only)."""
        self._sealed = file if file is not None and file.usable else None

    async def load(self) -> int:
        """Read the sealed file back; returns how many results it gave.

        Called when the gateway starts, before any count. A result whose
        mailbox changed server or login since is never shown (:meth:`result`
        compares the identity) and is counted again.
        """
        file = self._sealed
        if file is None:
            return 0
        state, stale = await asyncio.to_thread(file.read_json)
        if not isinstance(state, dict) or state.get("version") != STATE_VERSION:
            return 0
        loaded = 0
        for account_id, kept in (state.get("results") or {}).items():
            try:
                result = sealed.from_plain(self.result_type, kept["count"])
                identity = str(kept["identity"])
            except (KeyError, TypeError, ValueError) as e:
                logger.info("A kept count could not be read (%s): counted again.", e)
                continue
            if account_id not in self._results:
                self._results[account_id] = (identity, result)
                loaded += 1
        for account_id, kept in (state.get("dates") or {}).items():
            try:
                folders = {
                    str(raw): {
                        "validity": int(entry["validity"]),
                        "days": dict(
                            zip(
                                (int(uid) for uid in entry["uids"]),
                                (int(day) for day in entry["days"]),
                                strict=True,
                            )
                        ),
                    }
                    for raw, entry in kept["folders"].items()
                }
                identity = str(kept["identity"])
            except (KeyError, TypeError, ValueError) as e:
                logger.info("The kept dates of a mailbox could not be read (%s).", e)
                continue
            if account_id not in self._dates:
                self._dates[account_id] = (identity, folders)
        if stale:
            self._changed()  # written again under the current key
        logger.info("Read %d kept count(s) from %s.", loaded, file.path)
        return loaded

    def _state(self) -> dict[str, Any]:
        """What the sealed file holds, copied on the event loop."""
        return {
            "version": STATE_VERSION,
            "results": {
                account_id: {"identity": identity, "count": sealed.to_plain(result)}
                for account_id, (identity, result) in self._results.items()
            },
            "dates": {
                account_id: {
                    "identity": identity,
                    "folders": {
                        raw: {
                            "validity": entry["validity"],
                            "uids": list(entry["days"].keys()),
                            "days": list(entry["days"].values()),
                        }
                        for raw, entry in folders.items()
                    },
                }
                for account_id, (identity, folders) in self._dates.items()
            },
        }

    def _changed(self) -> None:
        """Something to write: the file follows a little later."""
        self._dirty = True
        if self._sealed is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = self._save_task
        if task is not None and not task.done() and task.get_loop() is loop:
            return
        self._save_task = loop.create_task(self._save_later())

    async def _save_later(self) -> None:
        await asyncio.sleep(SAVE_DELAY)
        await self.save()

    async def save(self) -> bool:
        """Write the sealed file if anything changed; True when written."""
        file = self._sealed
        if file is None or not self._dirty:
            return False
        loop = asyncio.get_running_loop()
        if self._save_lock is None or self._save_lock[0] is not loop:
            self._save_lock = (loop, asyncio.Lock())
        async with self._save_lock[1]:
            if not self._dirty:
                return False
            state = self._state()
            self._dirty = False
            try:
                if state["results"] or state["dates"]:
                    await asyncio.to_thread(file.write_json, state)
                else:
                    await asyncio.to_thread(file.remove)  # nothing left: no file at all
            except OSError as e:
                self._dirty = True
                logger.warning("Could not write %s: %s", file.path, e)
                return False
        return True

    def disk_bytes(self) -> int:
        return self._sealed.size() if self._sealed is not None else 0

    def _limit(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        if self._semaphore is None or self._loop is not loop:
            self._semaphore, self._loop = asyncio.Semaphore(self.concurrency), loop
        return self._semaphore

    async def _run(self, account: Any) -> None:
        job = jobs.BOARD.job(self.kind, account.account_id, subject=account.address)
        try:
            async with self._limit():  # a few at a time: the others wait their turn
                job.start()
                result = await self.count(account)
        except asyncio.CancelledError:
            job.stop()
            raise
        next_at = self.next_round_at if self.next_round_at > time.time() else 0.0
        if result.error:
            job.fail(result.error, next_at=next_at)
        else:
            job.finish(next_at=next_at, **self.figures(result))
        self._results[account.account_id] = (self.identity(account), result)
        self._changed()
        if self.history is not None:
            self.history.record(account.account_id, self.identity(account), result)

    @staticmethod
    def figures(result: Any) -> dict[str, int]:
        """What a count found, for its task."""
        return {"messages": result.total}

    async def count(self, account: MailAccount) -> MailCount:
        """Ask the server; never raises (a failure is kept as the result's error)."""
        factory = self._factory or ImapClient
        client = factory(account)
        try:
            try:
                result = await asyncio.wait_for(self._ask(client), timeout=self.timeout)
            except asyncio.CancelledError:
                raise
            except TimeoutError:
                reason = f"the server took more than {self.timeout:.0f} seconds to answer"
                return MailCount(counted_at=time.time(), error=reason)
            except Exception as e:  # a count must never take the page down
                reason = getattr(e, "message", "") or str(e) or type(e).__name__
                logger.info("Counting the mail of %s failed: %s", account.address, e)
                return MailCount(counted_at=time.time(), error=reason)
            if self.recent:
                # The counts stand even when the last 30 days cannot be read.
                try:
                    result.recent = await asyncio.wait_for(
                        mailstats.collect(client, await client.list_folders()),
                        timeout=self.recent_timeout,
                    )
                except asyncio.CancelledError:
                    raise
                except TimeoutError:
                    result.recent_error = (
                        f"reading the last 30 days took more than {self.recent_timeout:.0f} "
                        "seconds"
                    )
                except Exception as e:
                    result.recent_error = getattr(e, "message", "") or str(e) or type(e).__name__
                    logger.info("Reading the last 30 days of %s failed: %s", account.address, e)
            if self.dates:
                try:
                    result.days = await asyncio.wait_for(
                        self._message_days(client, account), timeout=self.dates_timeout
                    )
                except asyncio.CancelledError:
                    raise
                except TimeoutError:
                    result.days_error = (
                        f"reading the date of every message took more than "
                        f"{self.dates_timeout:.0f} seconds; the next count goes on from there"
                    )
                except Exception as e:
                    result.days_error = getattr(e, "message", "") or str(e) or type(e).__name__
                    logger.info("Reading the dates of %s failed: %s", account.address, e)
            return result
        finally:
            with contextlib.suppress(Exception):
                await client.close()

    async def _message_days(self, client: ImapClient, account: Any) -> dict[int, int]:
        """Messages per day, over the folders the count covers.

        Only messages not read before are asked for, a chunk at a time; what
        is read is kept as it comes, so a round cut short by its time limit is
        not lost. A folder the server will not open is left out, as in the count.
        """
        identity = self.identity(account)
        kept = self._dates.get(account.account_id)
        if kept is None or kept[0] != identity:
            kept = (identity, {})
            self._dates[account.account_id] = kept
            self._dirty = True
        cache = kept[1]
        folders = [
            folder.raw_name
            for folder in await client.list_folders()
            if folder.selectable and folder.role not in UNCOUNTED_ROLES
        ]
        for raw in list(cache):
            if raw not in folders:
                del cache[raw]
        now = time.time()
        for raw in folders:
            try:
                validity, uids = await client.folder_uids(raw)
            except Exception as e:  # refused: left out, like its count
                logger.info("Could not list the messages of a folder of %s: %s",
                            account.address, e)
                cache.pop(raw, None)
                continue
            entry = cache.get(raw)
            if entry is None or entry["validity"] != validity:
                entry = {"validity": validity, "days": {}}
                cache[raw] = entry
            present = set(uids)
            days: dict[int, int] = entry["days"]
            for uid in [uid for uid in days if uid not in present]:
                del days[uid]
            missing = [uid for uid in uids if uid not in days]
            for start in range(0, len(missing), DATES_CHUNK):
                batch = missing[start : start + DATES_CHUNK]
                found = await client.message_dates(raw, batch)
                # A message gone since the search is simply not in the reply.
                for uid, (header, received) in found.items():
                    days[uid] = growth.message_day(header, received, now)
                # Kept as it comes: a count cut short by a stop is not lost.
                self._dirty = True
        return growth.histogram(entry["days"] for entry in cache.values())

    @staticmethod
    async def _ask(client: ImapClient) -> MailCount:
        folders = [
            folder
            for folder in await client.list_folders(refresh=True)
            if folder.selectable and folder.role not in UNCOUNTED_ROLES
        ]
        counts = await client.message_counts([folder.raw_name for folder in folders])
        quota = await client.quota()
        inbox = next(
            (counts[raw] for raw in counts if raw.upper() == "INBOX"), (0, 0)
        )

        def role(name: str) -> tuple[int, int] | None:
            raw = next((folder.raw_name for folder in folders if folder.role == name), None)
            return counts.get(raw) if raw is not None else None

        junk, sent, trash = role("junk"), role("sent"), role("trash")
        return MailCount(
            total=sum(messages for messages, _ in counts.values()),
            inbox=inbox[0],
            unseen=inbox[1],
            folders=len(counts),
            used_kb=quota["used_kb"] if quota else None,
            limit_kb=quota["limit_kb"] if quota else None,
            counted_at=time.time(),
            junk=junk[0] if junk else None,
            junk_unseen=junk[1] if junk else None,
            sent=sent[0] if sent else None,
            trash=trash[0] if trash else None,
        )


# ---------------------------------------------------------------------------
# Figures for the pages
# ---------------------------------------------------------------------------


def signup_state(open_registration: bool, invite_code: bool, has_user: bool) -> str:
    """"closed", "invite" (open with an invite code) or "open" (to anyone)."""
    if has_user and not open_registration:
        return "closed"
    return "invite" if invite_code else "open"


def mailbox_view(
    account: MailAccount, connection: Any, counter: MailCounter, index: Any
) -> dict[str, Any]:
    status = detail = None
    if account.index and index is not None and index.available:
        status = index.status(account.account_id)
        if status is not None:
            detail = index.detail(account.account_id)
    return {
        "account_id": account.account_id,
        "address": account.address,
        "connector": connection.label,
        "connection_id": connection.connection_id,
        "read_only": account.read_only,
        "drafts_only": account.drafts_only,
        "indexed": account.index,
        "attachments": account.index and account.index_attachments,
        "index_status": status,
        "index_detail": detail,
        "count": counter.result(account),
        "counting": counter.pending(account.account_id),
    }


def user_view(
    user: dict[str, Any],
    *,
    store: Any,
    counter: MailCounter,
    index: Any,
    calls: dict[str, dict[str, Any]],
    owner_id: str | None,
) -> dict[str, Any]:
    user_id = user["user_id"]
    credentials = store.list_credentials(user_id)
    connections = store.list_connections(owner_id=user_id)
    mailboxes = [
        mailbox_view(account, connection, counter, index)
        for connection in connections
        for account in connection.accounts
    ]
    calendars = [
        {
            "address": calendar.address,
            "connector": connection.label,
            "url": calendar.entry_point(),
            "read_only": calendar.read_only,
        }
        for connection in connections
        for calendar in connection.calendars
    ]
    counted = [box["count"] for box in mailboxes if box["count"] and not box["count"].error]
    activity = calls.get(user_id, {})
    return {
        **user,
        "is_owner": user_id == owner_id,
        "passkeys": [
            {
                "created_at": record.get("created_at", 0),
                "last_used": record.get("last_used", 0),
                "short_id": record["credential_id"][:12] + "...",
            }
            for record in credentials
        ],
        "last_sign_in": max((record.get("last_used", 0) for record in credentials), default=0),
        "connectors": [
            {
                "connection_id": connection.connection_id,
                "label": connection.label,
                "created_at": connection.created_at,
                "mailboxes": len(connection.accounts),
                "calendars": len(connection.calendars),
            }
            for connection in connections
        ],
        "mailboxes": mailboxes,
        "calendars": calendars,
        "messages": sum(count.total for count in counted) if counted else None,
        "counted": len(counted),
        "counting": any(box["counting"] for box in mailboxes),
        "calls_7d": activity.get("calls_7d", 0),
        "failed_7d": activity.get("failed_7d", 0),
        "last_call": activity.get("last_ts", 0),
    }


def index_view(
    index: Any,
    indexer: Any,
    accounts: list[tuple[MailAccount, str]],
    semantic: Any = None,
    calendars: list[tuple[CalendarAccount, str]] | None = None,
    calendar_index: Any = None,
    namer: Any = None,
    shares: list[tuple[Any, str]] | None = None,
    file_index: Any = None,
    feeds: list[tuple[Any, str]] | None = None,
    feed_index: Any = None,
    *,
    views: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Where the full-text index stands, overall and for each indexed mailbox,
    and the index of the calendars.

    ``views``: the sections of the other indexes (``calendars``,
    ``file_index``, ``feed_index``) already read elsewhere, in place of
    reading them here.

    ``accounts`` are every mailbox with its owner's address; ``semantic`` the
    search by meaning (:class:`mail_mcp.semantic.SemanticIndexer`), if any;
    ``calendars`` every calendar account with its owner's address; ``namer``
    the language model that names the themes (:class:`mail_mcp.namer.Namer`).
    """
    if index is None:
        return {"enabled": False}
    boxes = []
    for account, owner in accounts:
        if not account.index:
            continue
        status = index.status(account.account_id) if index.available else None
        by_meaning = semantic is not None and account.index_semantic
        boxes.append(
            {
                "account_id": account.account_id,
                "address": account.address,
                "owner": owner,
                "attachments": account.index_attachments,
                "ocr": account.index_attachments and account.index_ocr,
                "semantic": by_meaning,
                # (messages with a vector, messages the search by meaning covers)
                "vectors": (
                    index.vector_status(account.account_id)
                    if by_meaning and status is not None
                    else None
                ),
                "status": status,
                "detail": index.detail(account.account_id) if status is not None else None,
                # What reading the attached files gave (extract.FileCounts, summed).
                "files": (
                    index.file_figures(account.account_id)
                    if account.index_attachments and status is not None
                    else None
                ),
            }
        )
    statuses = [box["status"] for box in boxes if box["status"]]
    counted = [box["files"] for box in boxes if box["files"]]
    ocr_on = [box["files"] for box in boxes if box["files"] and box["ocr"]]
    snapshot = index.snapshot_info()
    return {
        "enabled": True,
        "available": index.available,
        "problem": index.problem,
        "path": str(index.path) if index.path else "",
        "memory_bytes": index.memory_bytes() if index.available else 0,
        "snapshot_bytes": snapshot[0] if snapshot else None,
        "saved_at": snapshot[1] if snapshot else 0,
        "unsaved": bool(index.dirty),
        "interval": indexer.interval if indexer is not None else 0,
        "workers": indexer.workers if indexer is not None else 0,
        "running": bool(indexer is not None and indexer.running),
        "round_finished_at": indexer.round_finished_at if indexer is not None else 0,
        "round_seconds": indexer.round_seconds if indexer is not None else 0,
        "mailboxes": boxes,
        "messages": sum(status["messages"] for status in statuses),
        "backlog": sum(status["backlog"] for status in statuses),
        "failing": sum(1 for status in statuses if status["error"]),
        "waiting": sum(1 for box in boxes if box["status"] is None),
        "meaning": _meaning_view(index, semantic, [account for account, _ in accounts]),
        "meaning_left": sum(
            total - done for box in boxes if box["vectors"] for done, total in [box["vectors"]]
        ),
        "calendars": (views or {}).get("calendars")
        or calendar_index_view(calendar_index, calendars or [], semantic),
        "file_index": (views or {}).get("file_index")
        or file_index_view(file_index, shares or [], semantic),
        "feed_index": (views or {}).get("feed_index")
        or feed_index_view(feed_index, feeds or [], semantic),
        "naming": naming_view(namer),
        "files": {
            "mailboxes": len(counted),
            "files": sum(figures["files"] for figures in counted),
            "failed": sum(figures["failed"] for figures in counted),
            "ocr_mailboxes": len(ocr_on),
            "ocr": sum(figures["ocr"] for figures in ocr_on),
            "ocr_blank": sum(figures["ocr_blank"] for figures in ocr_on),
            "ocr_failed": sum(figures["ocr_failed"] for figures in ocr_on),
        },
    }


def calendar_index_view(
    index: Any, calendars: list[tuple[CalendarAccount, str]], semantic: Any = None
) -> dict[str, Any]:
    """Where the index of the events and tasks stands, for each indexed
    calendar account."""
    if index is None:
        return {"enabled": False}
    rows = []
    for calendar, owner in calendars:
        if not calendar.index:
            continue
        status = index.status(calendar.account_id) if index.available else None
        by_meaning = semantic is not None and calendar.index_semantic
        rows.append(
            {
                "account_id": calendar.account_id,
                "address": calendar.address,
                "owner": owner,
                "semantic": by_meaning,
                "vectors": (
                    index.vector_status(calendar.account_id)
                    if by_meaning and status is not None
                    else None
                ),
                "status": status,
            }
        )
    return {
        "enabled": True,
        "available": index.available,
        "problem": index.problem,
        "calendars": rows,
        "entries": sum(
            row["status"]["events"] + row["status"]["tasks"] for row in rows if row["status"]
        ),
        "waiting": sum(1 for row in rows if row["status"] is None),
        "failing": sum(1 for row in rows if row["status"] and row["status"]["error"]),
        "meaning_left": sum(
            total - done for row in rows if row["vectors"] for done, total in [row["vectors"]]
        ),
    }


def file_index_view(
    index: Any, shares: list[tuple[Any, str]], semantic: Any = None
) -> dict[str, Any]:
    """Where the index of the files stands, for each indexed share."""
    if index is None:
        return {"enabled": False}
    embedder = getattr(semantic, "embedder", None)
    # A stopped model leaves vectors to compute that nothing computes: not "reading".
    computing = semantic is not None and (embedder is None or embedder.available)
    rows = []
    for share, owner in shares:
        if not share.index:
            continue
        status = index.status(share.account_id) if index.available else None
        by_meaning = semantic is not None and share.index_semantic
        rows.append(
            {
                "account_id": share.account_id,
                "address": share.address,
                "owner": owner,
                "ocr": share.index_ocr,
                "semantic": by_meaning,
                # (files read, files listed): the text gauge
                "text": (
                    (status["files"] - status["pending"], status["files"])
                    if status is not None else None
                ),
                "vectors": (
                    index.vector_status(share.account_id)
                    if by_meaning and status is not None
                    else None
                ),
                "status": status,
            }
        )
    return {
        "enabled": True,
        "available": index.available,
        "problem": index.problem,
        "disk_bytes": index.disk_bytes() if index.available else 0,
        "shares": rows,
        "files": sum(row["status"]["files"] for row in rows if row["status"]),
        "waiting": sum(1 for row in rows if row["status"] is None),
        "pending": sum(row["status"]["pending"] for row in rows if row["status"]),
        "failing": sum(1 for row in rows if row["status"] and row["status"]["error"]),
        "meaning_left": sum(
            total - done for row in rows if row["vectors"] for done, total in [row["vectors"]]
        ) if computing else 0,
    }


def feed_index_view(
    index: Any, feeds: list[tuple[Any, str]], semantic: Any = None
) -> dict[str, Any]:
    """Where the index of the articles stands, for each indexed FreshRSS account."""
    if index is None:
        return {"enabled": False}
    embedder = getattr(semantic, "embedder", None)
    # A stopped model leaves vectors to compute that nothing computes: not "reading".
    computing = semantic is not None and (embedder is None or embedder.available)
    rows = []
    for feed, owner in feeds:
        if not feed.index:
            continue
        status = index.status(feed.account_id) if index.available else None
        by_meaning = semantic is not None and feed.index_semantic
        rows.append(
            {
                "account_id": feed.account_id,
                "address": feed.address,
                "owner": owner,
                "semantic": by_meaning,
                "vectors": (
                    index.vector_status(feed.account_id)
                    if by_meaning and status is not None
                    else None
                ),
                "status": status,
            }
        )
    return {
        "enabled": True,
        "available": index.available,
        "problem": index.problem,
        "disk_bytes": index.disk_bytes() if index.available else 0,
        "accounts": rows,
        "articles": sum(row["status"]["articles"] for row in rows if row["status"]),
        "waiting": sum(1 for row in rows if row["status"] is None),
        "failing": sum(1 for row in rows if row["status"] and row["status"]["error"]),
        "meaning_left": sum(
            total - done for row in rows if row["vectors"] for done, total in [row["vectors"]]
        ) if computing else 0,
    }


def index_busy(view: dict[str, Any]) -> bool:
    """True while an index still has something to read, or the themes are
    being named: the admin page then updates its index sections by itself."""
    if not view.get("enabled") or not view.get("available"):
        return False
    calendars = view.get("calendars") or {}
    files = view.get("file_index") or {}
    articles = view.get("feed_index") or {}
    return bool(
        view["backlog"] or view["waiting"] or view["meaning_left"]
        or (calendars.get("enabled") and (calendars["waiting"] or calendars["meaning_left"]))
        or (files.get("enabled") and (
            files["waiting"] or files["pending"] or files["meaning_left"]))
        or (articles.get("enabled") and (articles["waiting"] or articles["meaning_left"]))
        or (view.get("naming") or {}).get("running")
    )


# The periods of the chart of the mail received: the 30 days read on the
# mail server by default, the others from the index.
RECEIVED_PERIODS = ("24h", "7d", "30d", "90d", "1y", "all")
RECEIVED_DEFAULT = "30d"


def received_period(key: str | None) -> str:
    return key if key in RECEIVED_PERIODS else RECEIVED_DEFAULT


def received_chart(
    index: Any, account_ids: list[str], key: str, *, now: float | None = None
) -> dict[str, Any] | None:
    """The mail received over a period other than the last 30 days, and its
    spam, in columns of an hour, a day, a week or a month, from the index;
    None for the last 30 days or without an index."""
    from mail_mcp import activity

    key = received_period(key)
    if key == RECEIVED_DEFAULT or not account_ids or index is None or not index.available:
        return None
    now = time.time() if now is None else now
    oldest = index.oldest_arrival(account_ids) if key == "all" else None
    period = activity.parse_period(key, "", "", now=now, oldest=oldest or now - 86400)
    unit, buckets = activity.columns(
        index.arrival_marks(account_ids, period.start, period.end), period, years=True
    )
    return {"key": key, "unit": unit, "buckets": buckets, "label": period.label}


def naming_view(namer: Any) -> dict[str, Any]:
    """The language model that names the themes of the home page: the batch
    it is naming, or the last one. It runs apart from the index, at low
    priority, so the index can be up to date while it works."""
    if namer is None or namer.info is None:
        return {"enabled": False}
    return {
        "enabled": True,
        "model": namer.info.short_name,
        "available": namer.available,
        "problem": namer.problem,
        "threads": namer.threads,
        "running": bool(namer.running_since),
        "since": namer.running_since,
        "groups": namer.running_groups,
        "last_at": namer.last_finished_at,
        "last_groups": namer.last_groups,
        "last_seconds": namer.last_seconds,
        "named": namer.named,
        "busy_seconds": namer.busy_seconds,
    }


def _meaning_view(index: Any, semantic: Any, accounts: list[MailAccount]) -> dict[str, Any]:
    """The search by meaning, for the index section of the admin page."""
    covered = [a for a in accounts if a.index and a.index_semantic]
    if semantic is None or not index.available:
        return {"enabled": False}
    embedder = semantic.embedder
    done = total = 0
    for account in covered:
        have, of = index.vector_status(account.account_id)
        done, total = done + have, total + of
    return {
        "enabled": True,
        "model": embedder.info.short_name if embedder.info is not None else "",
        "available": embedder.available,
        "problem": embedder.problem,
        "running": embedder.running,
        "threads": embedder.threads,
        "mailboxes": len(covered),
        "done": done,
        "total": total,
        "computed": embedder.computed,
        "busy_seconds": embedder.busy_seconds,
    }


# ---------------------------------------------------------------------------
# One mailbox in detail, and the gateway itself
# ---------------------------------------------------------------------------

STARTED_AT = time.time()


def _change(points: list[HistoryPoint], days: int) -> int | None:
    """Messages gained (or lost) over the last ``days`` days of the curve."""
    if len(points) < 2:
        return None
    latest = points[-1]
    target = (datetime.date.fromisoformat(latest.day) - datetime.timedelta(days=days)).isoformat()
    earlier = [point for point in points[:-1] if point.day <= target]
    if not earlier:
        return None
    return latest.total - earlier[-1].total


def mailbox_stats(
    account: MailAccount,
    connection: Any,
    owner_email: str,
    *,
    counter: MailCounter,
    history: MailHistory | None,
    index: Any,
    people: bool = False,
    received: str = "",
) -> dict[str, Any]:
    """Everything the mailbox page shows about one mailbox.

    ``people`` adds who writes to it, read from the index: only for the
    mailbox's own user, never for an administrator looking at someone else's.
    ``received``: the period of the chart of the mail received
    (:data:`RECEIVED_PERIODS`).
    """
    points = history.points(account) if history is not None else []
    status = detail = figures = None
    senders = totals = chart = None
    if account.index and index is not None and index.available:
        status = index.status(account.account_id)
        if status is not None:
            detail = index.detail(account.account_id)
            figures = index.mailbox_figures(account.account_id)
            if people:
                senders = index.senders([account.account_id])
            totals = index.totals([account.account_id], people=people)
            chart = received_chart(index, [account.account_id], received)
    return {
        **mailbox_view(account, connection, counter, index),
        "owner": owner_email,
        "imap_host": account.imap_host,
        "sieve": account.sieve,
        "rules": account.rules_on,
        "history": points,
        "change_7d": _change(points, 7),
        "change_30d": _change(points, 30),
        "index_status": status,
        "index_detail": detail,
        "figures": figures,
        "people": people,
        "indexed_senders": senders,
        "indexed_totals": totals,
        "received": chart,
        "received_key": received_period(received),
    }


def _memory_bytes() -> int | None:
    """Resident memory of this process (Linux), or None elsewhere."""
    try:
        with open("/proc/self/status", encoding="ascii") as handle:
            for line in handle:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


def _file_bytes(path: Any) -> int | None:
    try:
        return Path(path).stat().st_size
    except (OSError, TypeError):
        return None


def system_view(
    *,
    store: Any,
    log: Any,
    history: MailHistory | None,
    entries: list[Any],
    tools: int,
    now: float | None = None,
) -> dict[str, Any]:
    """The gateway itself: versions, memory, files, tokens and totals.

    ``entries`` are every call the log keeps, already read for the page.
    """
    import platform
    import sqlite3

    from mail_mcp import __version__
    from mail_mcp.activity import RETENTION

    moment = now if now is not None else time.time()
    connections = store.list_connections()
    users = store.list_users()
    return {
        "version": __version__,
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "started_at": STARTED_AT,
        "uptime": moment - STARTED_AT,
        "memory_bytes": _memory_bytes(),
        "store_bytes": _file_bytes(store.path),
        "log_bytes": log.disk_bytes() if log is not None else None,
        "log_calls": len(entries),
        "log_oldest": min((entry.ts for entry in entries), default=0.0),
        "retention": log.retention if log is not None else "off",
        "retention_label": RETENTION[log.retention][0] if log is not None else "None",
        "history_bytes": history.disk_bytes() if history is not None else None,
        "tokens": store.token_counts(moment),
        "users": len(users),
        "passkeys": sum(len(store.list_credentials(user["user_id"])) for user in users),
        "connectors": len(connections),
        "mailboxes": sum(len(connection.accounts) for connection in connections),
        "calendars": sum(len(connection.calendars) for connection in connections),
        "tools": tools,
    }


# ---------------------------------------------------------------------------
# Several mailboxes as one, for a user's dashboard
# ---------------------------------------------------------------------------


def combine_figures(figures: list[dict[str, Any] | None]) -> dict[str, Any] | None:
    """The index figures of several mailboxes as one (see MailIndex.mailbox_figures).

    A median cannot be added up, so the combined figures leave it out.
    """
    present = [item for item in figures if item]
    if not present:
        return None
    months: dict[str, int] = {}
    roles: dict[str, int] = {}
    grid = [[0] * 24 for _ in range(7)]
    for item in present:
        for month, count in item["months"]:
            months[month] = months.get(month, 0) + count
        for role, count in item["roles"]:
            roles[role] = roles.get(role, 0) + count
        for day in range(7):
            for hour in range(24):
                grid[day][hour] += item["week_grid"][day][hour]
    return {
        "months": sorted(months.items()),
        "week_grid": grid,
        "roles": sorted(roles.items(), key=lambda entry: (-entry[1], entry[0])),
        "median_size": None,
        "largest_size": max(item["largest_size"] for item in present),
    }
