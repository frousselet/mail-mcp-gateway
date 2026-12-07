"""What the admin pages show: every account, the mail it holds, the index.

The gateway's owner (the first account created on it) is its administrator.
These helpers gather the figures; :mod:`mail_mcp.web` checks who is asking and
:mod:`mail_mcp.ui` draws the pages.

Message counts come from the mail servers themselves (IMAP ``STATUS`` on every
folder), so they cover mailboxes that are not indexed too. That takes one
request per folder: the counts run in the background, a few mailboxes at a
time, and are kept in memory for an hour.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from mail_mcp.accounts import MailAccount
from mail_mcp.imap_client import ImapClient

logger = logging.getLogger("mail-mcp.admin")

# Virtual folders that show mail already counted in another folder: Gmail's
# All Mail and Starred, the \All and \Flagged special-use folders of others.
UNCOUNTED_ROLES = frozenset({"all", "flagged"})
COUNT_MAX_AGE = 3600.0  # a count older than this is run again on the next visit
COUNT_TIMEOUT = 120.0  # per mailbox
COUNT_CONCURRENCY = 3  # mailboxes counted at the same time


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


def _identity(account: MailAccount) -> str:
    """What makes a count belong to a mailbox: same server, same login."""
    parts = [account.address, account.imap_host, str(account.imap_port), account.imap_username]
    return hashlib.sha256("|".join(parts).lower().encode()).hexdigest()


class MailCounter:
    """Counts the mail of each mailbox in the background and keeps the result."""

    def __init__(
        self,
        client_factory: Callable[[MailAccount], ImapClient] | None = None,
        *,
        max_age: float = COUNT_MAX_AGE,
        timeout: float = COUNT_TIMEOUT,
        concurrency: int = COUNT_CONCURRENCY,
    ):
        self._factory = client_factory
        self.max_age = max_age
        self.timeout = timeout
        self.concurrency = max(1, concurrency)
        self._results: dict[str, tuple[str, MailCount]] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._semaphore: asyncio.Semaphore | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    def result(self, account: MailAccount) -> MailCount | None:
        """The last count of this mailbox, unless its server or login changed since."""
        kept = self._results.get(account.account_id)
        if kept is None or kept[0] != _identity(account):
            return None
        return kept[1]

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
        for task in list(self._tasks.values()):
            task.cancel()
        await self.wait()

    def forget(self, account_ids: Iterable[str]) -> None:
        for account_id in account_ids:
            self._results.pop(account_id, None)
            task = self._tasks.pop(account_id, None)
            if task is not None:
                task.cancel()

    def _limit(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        if self._semaphore is None or self._loop is not loop:
            self._semaphore, self._loop = asyncio.Semaphore(self.concurrency), loop
        return self._semaphore

    async def _run(self, account: MailAccount) -> None:
        async with self._limit():
            result = await self.count(account)
        self._results[account.account_id] = (_identity(account), result)

    async def count(self, account: MailAccount) -> MailCount:
        """Ask the server; never raises (a failure is kept as the result's error)."""
        factory = self._factory or ImapClient
        client = factory(account)
        try:
            return await asyncio.wait_for(self._ask(client), timeout=self.timeout)
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            reason = f"the server took more than {self.timeout:.0f} seconds to answer"
        except Exception as e:  # a count must never take the page down
            reason = getattr(e, "message", "") or str(e) or type(e).__name__
            logger.info("Counting the mail of %s failed: %s", account.address, e)
        finally:
            with contextlib.suppress(Exception):
                await client.close()
        return MailCount(counted_at=time.time(), error=reason)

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
        return MailCount(
            total=sum(messages for messages, _ in counts.values()),
            inbox=inbox[0],
            unseen=inbox[1],
            folders=len(counts),
            used_kb=quota["used_kb"] if quota else None,
            limit_kb=quota["limit_kb"] if quota else None,
            counted_at=time.time(),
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
    index: Any, indexer: Any, accounts: list[tuple[MailAccount, str]]
) -> dict[str, Any]:
    """Where the full-text index stands, overall and for each indexed mailbox.

    ``accounts`` are every mailbox with its owner's address.
    """
    if index is None:
        return {"enabled": False}
    boxes = []
    for account, owner in accounts:
        if not account.index:
            continue
        status = index.status(account.account_id) if index.available else None
        boxes.append(
            {
                "address": account.address,
                "owner": owner,
                "attachments": account.index_attachments,
                "status": status,
                "detail": index.detail(account.account_id) if status is not None else None,
            }
        )
    statuses = [box["status"] for box in boxes if box["status"]]
    snapshot = index.snapshot_info()
    return {
        "enabled": True,
        "available": index.available,
        "problem": index.problem,
        "path": str(index.path) if index.path else "",
        "memory_bytes": index.size_bytes() if index.available else 0,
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
    }
