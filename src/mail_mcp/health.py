"""Is every server the agents rely on answering?

Every few minutes (``MAIL_HEALTH_INTERVAL`` seconds, 600 by default; 0 turns
it off) the gateway signs in to the servers of every attached mailbox (IMAP,
and SMTP when the agent may send), calendar account (CalDAV), address book
(CardDAV) and file share (SMB), reads nothing (a share: its folder's list),
and signs out. A failure is tried once more after
``CONFIRM`` seconds before it counts, so a blip does not raise the alarm.

What it finds stays in memory. The home page shows a server that does not
answer, or refuses the login, and since when; a failed tool call alone never
does (a wrong argument is not an outage).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

logger = logging.getLogger("mail-mcp.health")

INTERVAL = 600
FIRST_DELAY = 60  # after start: the gateway settles first
CONFIRM = 30
TIMEOUT = 30
CONCURRENCY = 4

KINDS = {
    "imap": ("Incoming mail", "inbox"),
    "smtp": ("Outgoing mail", "send"),
    "caldav": ("Calendar", "calendar"),
    "carddav": ("Contacts", "book-user"),
    "smb": ("Share", "hard-drive"),
    "freshrss": ("FreshRSS", "rss"),
}


def interval_from_env() -> int:
    try:
        return max(0, int(os.environ.get("MAIL_HEALTH_INTERVAL", str(INTERVAL))))
    except ValueError:
        return INTERVAL


@dataclass
class Service:
    """One server of one attached account."""

    account_id: str
    kind: str  # a key of KINDS
    address: str
    host: str  # host:port, or the host of a URL
    owner_id: str
    connection_id: str
    probe: Callable[[], Awaitable[object]] = field(repr=False, compare=False)
    identity: str = ""  # the settings it was checked with: a change starts over

    @property
    def key(self) -> str:
        return f"{self.account_id}:{self.kind}"


@dataclass
class Health:
    ok: bool | None = None  # None: not checked yet
    checked_at: float = 0.0
    ok_at: float = 0.0
    down_since: float = 0.0
    problem: str = ""
    identity: str = ""


def fingerprint(*parts: object) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).lower().encode()).hexdigest()[:16]


def url_host(url: str) -> str:
    return (urlsplit(url).hostname or url or "").lower()


def reason(error: BaseException) -> str:
    """The failure in one line: the client's own message when it has one."""
    if isinstance(error, TimeoutError):
        return f"No answer within {TIMEOUT} seconds."
    text = getattr(error, "message", "") or str(error) or type(error).__name__
    return " ".join(str(text).split())[:300]


class HealthMonitor:
    """Checks every service on a timer and keeps what it found."""

    def __init__(
        self,
        *,
        interval: float | None = None,
        confirm: float = CONFIRM,
        timeout: float = TIMEOUT,
        first_delay: float = FIRST_DELAY,
        concurrency: int = CONCURRENCY,
    ):
        self.interval = interval_from_env() if interval is None else interval
        self.confirm = confirm
        self.timeout = timeout
        self.first_delay = first_delay
        self.concurrency = max(1, concurrency)
        self._states: dict[str, Health] = {}
        self._task: asyncio.Task | None = None
        self._running: dict[str, asyncio.Task] = {}
        self._semaphore: asyncio.Semaphore | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    @property
    def enabled(self) -> bool:
        return self.interval > 0

    # --- what it found ---------------------------------------------------

    def state(self, service: Service) -> Health | None:
        """What the last check of this service found, unless its settings changed since."""
        kept = self._states.get(service.key)
        if kept is None or kept.identity != service.identity:
            return None
        return kept

    def checking(self, service: Service) -> bool:
        return service.key in self._running

    def report(self, services: Iterable[Service]) -> list[tuple[Service, Health | None]]:
        return [(service, self.state(service)) for service in services]

    def forget(self, account_id: str) -> None:
        """Settings changed: what was found no longer says anything."""
        for key in [key for key in self._states if key.split(":", 1)[0] == account_id]:
            self._states.pop(key, None)

    # --- checking --------------------------------------------------------

    def _limit(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        if self._semaphore is None or self._loop is not loop:
            self._semaphore, self._loop = asyncio.Semaphore(self.concurrency), loop
        return self._semaphore

    async def _try(self, service: Service) -> None:
        await asyncio.wait_for(service.probe(), timeout=self.timeout)

    async def check(self, service: Service, *, now: Callable[[], float] = time.time) -> Health:
        """Check one service now, once more after a pause if it fails."""
        async with self._limit():
            try:
                await self._try(service)
                error = None
            except asyncio.CancelledError:
                raise
            except Exception as first:  # a check must never take the gateway down
                error = first
        if error is not None and self.confirm >= 0:
            await asyncio.sleep(self.confirm)
            async with self._limit():
                try:
                    await self._try(service)
                    error = None
                except asyncio.CancelledError:
                    raise
                except Exception as second:
                    error = second
        return self._record(service, error, now())

    def _record(self, service: Service, error: BaseException | None, moment: float) -> Health:
        kept = self.state(service) or Health(identity=service.identity)
        was_down = kept.ok is False
        kept.checked_at = moment
        if error is None:
            if was_down:
                logger.info("%s of %s answers again (%s)", service.kind, service.address,
                            service.host)
            kept.ok, kept.ok_at, kept.down_since, kept.problem = True, moment, 0.0, ""
        else:
            kept.problem = reason(error)
            if not was_down:
                kept.down_since = moment
                logger.warning("%s of %s does not answer (%s): %s", service.kind,
                               service.address, service.host, kept.problem)
            kept.ok = False
        self._states[service.key] = kept
        return kept

    def check_soon(self, services: Iterable[Service]) -> int:
        """Start checking these services in the background; returns how many started."""
        started = 0
        for service in services:
            if service.key in self._running:
                continue
            task = asyncio.get_running_loop().create_task(self.check(service))
            self._running[service.key] = task
            task.add_done_callback(lambda _t, key=service.key: self._running.pop(key, None))
            started += 1
        return started

    async def round(self, services: Iterable[Service]) -> None:
        """Check every service once, a few at a time, and forget the ones gone."""
        listed = list(services)
        wanted = {service.key for service in listed}
        for key in list(self._states):
            if key not in wanted:
                self._states.pop(key, None)
        self.check_soon(listed)
        await self.wait()

    async def wait(self) -> None:
        while self._running:
            await asyncio.gather(*list(self._running.values()), return_exceptions=True)

    async def start(self, services: Callable[[], list[Service]]) -> None:
        if not self.enabled or self._task is not None:
            return

        async def loop() -> None:
            await asyncio.sleep(self.first_delay)
            while True:
                try:
                    await self.round(services())
                except asyncio.CancelledError:
                    raise
                except Exception:  # pragma: no cover - keep watching whatever happens
                    logger.exception("A round of server checks failed")
                await asyncio.sleep(self.interval)

        self._task = asyncio.get_running_loop().create_task(loop())

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        for running in list(self._running.values()):
            running.cancel()
        await self.wait()
