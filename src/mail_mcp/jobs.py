"""What the gateway does in the background, for the Tasks page.

The gateway works on its own: it indexes the mail and the calendars, counts
the mailboxes, downloads the lists of fraudulent domains, finds the themes
of the mail, and scans an inbox or tries rules on it when someone asks.
Each of these reports here, and the Tasks page (``/jobs``) shows it: every
task to an administrator, to everyone else the tasks of their own mailboxes
and calendars.

Most of this work comes back again and again (the index of a mailbox runs
at the mailbox's own pace): such a task is one entry, which is running,
queued behind others, failed, or scheduled until its next run, with what
its last run did. A scan or a trial of rules runs once: its entry stays,
finished, until the next scan or trial of the same mailbox replaces it. So
the board holds one entry per kind of work and mailbox, and nothing piles up.

The board lives in memory: after a restart it starts again empty.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace

# Where a task stands.
RUNNING = "running"  # doing it now
QUEUED = "queued"  # waiting for its turn: other work of the same kind goes first
SCHEDULED = "scheduled"  # done for now; runs again at ``next_at``, or when it is needed
FAILED = "failed"  # the last run failed; a recurring task tries again at ``next_at``
DONE = "done"  # ran once, and finished
STOPPED = "stopped"  # ran once, and was stopped before the end (a restart, a new one)
STATES = (RUNNING, QUEUED, FAILED, SCHEDULED, DONE, STOPPED)

# The kinds of work, in the order the page lists them within a state.
INDEX = "index"  # the full-text index of a mailbox
MEANING = "meaning"  # the vectors of a mailbox, for the search by meaning
CALENDAR_INDEX = "calendar_index"  # the index of a calendar account
FILE_INDEX = "file_index"  # the index of the files of a share
FEED_INDEX = "feed_index"  # the index of the articles of a FreshRSS account
WATCH = "watch"  # the watch of an inbox (rules, lists, new mail for the index)
SCAN = "scan"  # an inbox read with the lists, on demand
TRIAL = "trial"  # rules tried on a whole inbox, on demand
THEMES = "themes"  # the themes of a person's mail
COUNT = "count"  # the figures of a mailbox
CALENDAR_COUNT = "calendar_count"  # the figures of a calendar account
SHARE_COUNT = "share_count"  # the figures of a file share
FEED_COUNT = "feed_count"  # the figures of a FreshRSS account
CHECK = "check"  # a server checked
BLOCKLIST = "blocklist"  # a list of fraudulent domains downloaded
HOUSEKEEPING = "housekeeping"  # expired tokens, old calls, idle connections
KINDS = (
    INDEX, MEANING, CALENDAR_INDEX, FILE_INDEX, FEED_INDEX, WATCH, SCAN, TRIAL, THEMES, COUNT,
    CALENDAR_COUNT, SHARE_COUNT, FEED_COUNT, CHECK, BLOCKLIST, HOUSEKEEPING,
)
ONCE = frozenset({SCAN, TRIAL})


@dataclass
class Job:
    """One task: what it works on, where it stands, what its last run did."""

    kind: str
    account_id: str = ""  # the mailbox or calendar account; "" for the gateway's own work
    name: str = ""  # tells apart two tasks of a kind on one account (a list, a server)
    subject: str = ""  # what it works on, as shown: an address, a list's name
    owner_id: str = ""  # whose it is, when no account says it (the themes of a person)
    state: str = SCHEDULED
    since: float = 0.0  # when it entered its state
    started_at: float = 0.0  # the run under way, or the last one
    finished_at: float = 0.0  # the end of the last run
    last_seconds: float = 0.0  # how long the last run took
    next_at: float = 0.0  # the next run, when it is known
    runs: int = 0  # runs finished since the gateway started
    done: int = 0  # how far the run under way is, out of ``total`` (0: not known)
    total: int = 0
    step: str = ""  # what it reads now: a folder, a calendar (data, never translated)
    phase: str = ""  # a part of the run, by its key (the page words it)
    error: str = ""  # why the last run failed
    figures: dict[str, int] = field(default_factory=dict)  # what the last run did

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.kind, self.account_id, self.name)

    @property
    def once(self) -> bool:
        return self.kind in ONCE

    # --- moving between states --------------------------------------------------

    def queue(self, now: float | None = None) -> Job:
        """Wait for a turn; what the last run did stays to be seen."""
        if self.state != RUNNING:
            self.state, self.since = QUEUED, _now(now)
        return self

    def start(
        self, *, total: int = 0, step: str = "", phase: str = "", now: float | None = None
    ) -> Job:
        moment = _now(now)
        self.state, self.since, self.started_at = RUNNING, moment, moment
        self.done, self.total, self.step, self.phase = 0, max(0, total), step, phase
        return self

    def advance(
        self,
        done: int | None = None,
        *,
        total: int | None = None,
        step: str | None = None,
        phase: str | None = None,
        add: int = 0,
    ) -> Job:
        if done is not None:
            self.done = max(0, done)
        self.done += add
        if total is not None:
            self.total = max(0, total)
        if step is not None:
            self.step = step
        if phase is not None:
            self.phase = phase
        return self

    def finish(self, *, next_at: float = 0.0, now: float | None = None, **figures: int) -> Job:
        """The run went to its end: ``figures`` say what it did."""
        moment = self._end(now)
        self.state = DONE if self.once else SCHEDULED
        self.since, self.next_at, self.error = moment, next_at, ""
        self.figures = {key: int(value) for key, value in figures.items()}
        return self

    def fail(self, error: str, *, next_at: float = 0.0, now: float | None = None) -> Job:
        """The run failed; a recurring task tries again at ``next_at``."""
        moment = self._end(now)
        self.state, self.since, self.next_at = FAILED, moment, next_at
        self.error = error or "unknown error"
        return self

    def stop(self, now: float | None = None) -> Job:
        """Stopped before the end: the gateway is stopping, or a new run replaces it."""
        if self.state not in (RUNNING, QUEUED):
            return self
        moment = self._end(now)
        self.state, self.since = (STOPPED if self.once else SCHEDULED), moment
        return self

    def plan(self, next_at: float, *, again: bool = False) -> Job:
        """When the next run comes; ``again``: at once, behind the others."""
        self.next_at = next_at
        if again and self.state == SCHEDULED:
            self.state = QUEUED
        return self

    def _end(self, now: float | None) -> float:
        moment = _now(now)
        if self.state == RUNNING:
            self.runs += 1
            self.finished_at = moment
            self.last_seconds = max(0.0, moment - self.started_at)
        self.step, self.phase = "", ""
        return moment


def _now(now: float | None) -> float:
    return time.time() if now is None else now


class Board:
    """Every task of the gateway, one entry each."""

    def __init__(self) -> None:
        self._jobs: dict[tuple[str, str, str], Job] = {}
        self._lock = threading.Lock()
        self.started_at = time.time()

    def job(
        self, kind: str, account_id: str = "", *, name: str = "", subject: str = "",
        owner_id: str = "",
    ) -> Job:
        """The entry of a task, made the first time it is asked for."""
        key = (kind, account_id, name)
        with self._lock:
            found = self._jobs.get(key)
            if found is None:
                found = Job(kind, account_id, name, subject, owner_id, since=time.time())
                self._jobs[key] = found
            else:
                found.subject = subject or found.subject
                found.owner_id = owner_id or found.owner_id
            return found

    def fresh(
        self, kind: str, account_id: str = "", *, name: str = "", subject: str = "",
        owner_id: str = "",
    ) -> Job:
        """A new run of a task that runs once: it replaces the last one."""
        key = (kind, account_id, name)
        with self._lock:
            old = self._jobs.get(key)
            job = Job(kind, account_id, name, subject, owner_id, since=time.time())
            if old is not None:
                job.runs = old.runs
            self._jobs[key] = job
            return job

    def get(self, kind: str, account_id: str = "", *, name: str = "") -> Job | None:
        return self._jobs.get((kind, account_id, name))

    def forget(self, kind: str, account_id: str = "", *, name: str | None = None) -> None:
        """Drop a task (its mailbox is gone, or the work no longer applies)."""
        with self._lock:
            for key in list(self._jobs):
                if key[0] == kind and key[1] == account_id and (name is None or key[2] == name):
                    del self._jobs[key]

    def keep_only(self, kind: str, account_ids: Iterable[str]) -> None:
        """Drop the tasks of ``kind`` whose account is not in ``account_ids``."""
        wanted = set(account_ids)
        with self._lock:
            for key in [key for key in self._jobs if key[0] == kind and key[1] not in wanted]:
                del self._jobs[key]

    def keep_names(self, kind: str, names: Iterable[str]) -> None:
        """Drop the tasks of ``kind`` whose name is not in ``names``."""
        wanted = set(names)
        with self._lock:
            for key in [key for key in self._jobs if key[0] == kind and key[2] not in wanted]:
                del self._jobs[key]

    def snapshot(self) -> list[Job]:
        """A copy of every task, safe to read while the work goes on."""
        with self._lock:
            return [replace(job, figures=dict(job.figures)) for job in self._jobs.values()]


BOARD = Board()


def reset() -> Board:
    """A new, empty board (for the tests)."""
    global BOARD
    BOARD = Board()
    return BOARD


@contextlib.contextmanager
def running(job: Job, *, total: int = 0, step: str = "", phase: str = "") -> Iterator[Job]:
    """Run ``job`` for the length of the block.

    A block that ends normally finishes the run unless the block already
    ended it; an exception fails it (and goes on), a cancellation stops it.
    """
    job.start(total=total, step=step, phase=phase)
    try:
        yield job
    except asyncio.CancelledError:
        job.stop()
        raise
    except Exception as e:
        job.fail(getattr(e, "message", "") or str(e) or type(e).__name__)
        raise
    if job.state == RUNNING:
        job.finish()
