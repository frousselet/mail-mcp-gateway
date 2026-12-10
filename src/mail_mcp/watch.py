"""Watching each inbox for new mail: the gateway's own rules, and the index.

For each mailbox whose owner turned on "Apply rules in the gateway" or the
full-text index, a task watches the inbox: with IMAP IDLE when the server
offers it (the server says the moment mail arrives). For the rules, each new
message is read (its header only, without marking it read), the mailbox's
rules (:mod:`mail_mcp.rules`) decide, and the decision is carried out with
IMAP: flags first, then copies, then the move. Then the index is told, so the
message is searchable at once (``on_mail``).

A server without IDLE is asked at the mailbox's own pace
(:mod:`mail_mcp.habits`): every minute when its mail usually pours in, every
hour when it does not. For a mailbox that is only indexed, the index keeps
that pace itself, and the watch has nothing to do.

The last message the rules saw is kept in the store, per mailbox. Mail that
arrives while the gateway is stopped is sorted when it starts again; rules
turned off and on again start from the mail that arrives then. A message is
never sorted twice.

Before the rules, a mailbox may have new mail checked against community
lists of fraudulent domains (:mod:`mail_mcp.blocklists`): a message caught
goes to Junk, or stays for the rules, which then see which list caught it.
The scan of the mail already in the inbox reads, for the messages the
full-text index holds, the domains it keeps (:meth:`Watcher.start_scan`), and
asks the server only for the others.

What the rules did lately stays in memory, for the mailbox's Filters page and
for ``get_rules``: who sent it, its subject and where it went. What the lists
caught is kept apart, for the same page.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from mail_mcp import blocklists as listbook
from mail_mcp import mutf7
from mail_mcp import rules as rulebook
from mail_mcp.accounts import MailAccount
from mail_mcp.habits import HISTORY_DAYS, Habits
from mail_mcp.idle import IDLE_SECONDS, IdleSession
from mail_mcp.imap_client import ImapClient, ImapError
from mail_mcp.xoauth2 import TokenError

logger = logging.getLogger("mail-mcp.watch")

POLL_SECONDS = 120  # between two looks at an inbox without IDLE, until its habits are known
BATCH = 50  # messages read per FETCH
SCAN_CHUNK = 1000  # messages of a scan taken together when the index holds them
RECENT = 50  # actions remembered per mailbox
MAX_WAITING = 64  # mailboxes waiting with IDLE at once; the others are polled
NO_IDLE_RETRY = 6 * 3600  # how long a server without IDLE is polled before asking again
BACKOFF = (30, 60, 120, 300, 900)
UID_MAX = 4294967295


@dataclass
class Action:
    """What the rules did to one message."""

    at: float
    uid: int
    sender: str
    subject: str
    did: str
    problem: str = ""


@dataclass
class WatchState:
    """How the watch of one mailbox is going, for its page and for the agent."""

    mode: str = ""  # "idle", "poll", or "index" (no IDLE, the index keeps its own pace)
    pace: float = 0.0  # seconds between two looks, when polling
    started_at: float = 0.0
    checked_at: float = 0.0
    problem: str = ""
    problem_at: float = 0.0
    sorted_count: int = 0  # messages the rules acted on since the gateway started
    recent: deque[Action] = field(default_factory=lambda: deque(maxlen=RECENT))
    caught: deque[Action] = field(default_factory=lambda: deque(maxlen=RECENT))  # by the lists


@dataclass
class Scan:
    """A look, with the lists, at the mail already in an inbox.

    Nothing moves during the scan: what it found waits for the person, who
    moves what they keep ticked (:meth:`Watcher.move_scanned`).
    """

    started_at: float
    lists: tuple[str, ...]
    total: int = 0  # messages to read
    done: int = 0  # messages read
    finished_at: float = 0.0
    error: str = ""
    validity: int = 0
    found: list[dict[str, Any]] = field(default_factory=list)  # newest first
    from_index: int = 0  # of the messages read, those read in the full-text index
    moved: int = 0
    problem: str = ""  # of the last move

    @property
    def running(self) -> bool:
        return not self.finished_at


@dataclass
class Trial:
    """Rules tried on every message of an inbox. Nothing changes: the trial
    says what the rules would do (:meth:`Watcher.try_rules`)."""

    started_at: float
    total: int = 0  # messages to read
    done: int = 0  # messages read
    finished_at: float = 0.0
    error: str = ""
    found: list[dict[str, Any]] = field(default_factory=list)  # acted on, newest first

    @property
    def running(self) -> bool:
        return not self.finished_at


def _fingerprint(account: MailAccount) -> str:
    """What the watch's connections depend on: a change means reconnecting."""
    parts = [
        account.address,
        account.imap_host,
        str(account.imap_port),
        account.imap_security,
        account.imap_username,
        account.auth,
        str(account.verify_ssl),
        str(account.read_only),
        hashlib.sha256(account.secret.encode("utf-8")).hexdigest(),
    ]
    return "\x00".join(parts)


class Watcher:
    """Runs the rules of every mailbox that has them turned on."""

    def __init__(
        self,
        store: Any,
        *,
        client_factory=ImapClient,
        idle_factory=IdleSession,
        poll_seconds: float = POLL_SECONDS,
        idle_seconds: float = IDLE_SECONDS,
        use_idle: bool = True,
        habits: Habits | None = None,
        on_mail=None,
        blocklists: listbook.Blocklists | None = None,
        index: Any = None,
    ):
        self._store = store
        self.blocklists = blocklists
        # The full-text index (mail_mcp.fulltext.MailIndex): the scan reads
        # the domains it keeps of the inbox instead of the mail.
        self.index = index
        self.habits = habits
        self._on_mail = on_mail
        self._seeded: dict[str, float] = {}
        self._client_factory = client_factory
        self._idle_factory = idle_factory
        self.poll_seconds = poll_seconds
        self.idle_seconds = idle_seconds
        self.use_idle = use_idle
        self._tasks: dict[str, tuple[str, asyncio.Task]] = {}
        self._states: dict[str, WatchState] = {}
        self._compiled: dict[str, rulebook.Rules] = {}
        self._executor: ThreadPoolExecutor | None = None
        self._running = False
        self._scans: dict[str, Scan] = {}
        self._scan_tasks: dict[str, asyncio.Task] = {}
        self._trials: dict[str, Trial] = {}
        self._trial_tasks: dict[str, asyncio.Task] = {}

    # --- which mailboxes ------------------------------------------------------

    @staticmethod
    def rules_apply(account: MailAccount) -> bool:
        return account.rules_on and not account.read_only

    def lists_apply(self, account: MailAccount) -> bool:
        return bool(account.blocklists) and not account.read_only and self.blocklists is not None

    def sorts(self, account: MailAccount) -> bool:
        """Whether new mail of the inbox is read as it comes: rules, or lists."""
        return self.rules_apply(account) or self.lists_apply(account)

    def _watches(self, account: MailAccount) -> bool:
        return self.sorts(account) or (account.index and self._on_mail is not None)

    def wanted(self) -> dict[str, tuple[str, MailAccount]]:
        """``{account_id: (connection_id, mailbox)}`` of the mailboxes to watch."""
        out: dict[str, tuple[str, MailAccount]] = {}
        for connection in self._store.list_connections():
            for account in connection.accounts:
                if self._watches(account):
                    out[account.account_id] = (connection.connection_id, account)
        return out

    def _lookup(self, connection_id: str, account_id: str) -> MailAccount | None:
        connection = self._store.get_connection(connection_id)
        if connection is None:
            return None
        for account in connection.accounts:
            if account.account_id == account_id and self._watches(account):
                return account
        return None

    def pace(self, account: MailAccount) -> float:
        """Seconds between two looks at an inbox whose server has no IDLE."""
        if self.habits is None:
            return self.poll_seconds
        return self.habits.interval(account.account_id, self.poll_seconds)

    def state(self, account_id: str) -> WatchState | None:
        return self._states.get(account_id)

    # --- life cycle -----------------------------------------------------------

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._executor = ThreadPoolExecutor(MAX_WAITING, thread_name_prefix="imap-idle")
        self.reconcile()

    def reconcile(self) -> None:
        """Start, restart or stop watches to match the mailboxes' settings now."""
        if not self._running:
            return
        wanted = self.wanted()
        for account_id, (print_, task) in list(self._tasks.items()):
            target = wanted.get(account_id)
            if target is None or _fingerprint(target[1]) != print_ or task.done():
                task.cancel()
                self._tasks.pop(account_id, None)
        for account_id, (connection_id, account) in wanted.items():
            if account_id in self._tasks:
                continue
            task = asyncio.create_task(self._watch(connection_id, account_id))
            self._tasks[account_id] = (_fingerprint(account), task)
        for account_id in list(self._states):
            if account_id not in wanted:
                self._states.pop(account_id, None)
                self._seeded.pop(account_id, None)

    async def stop(self) -> None:
        self._running = False
        tasks = [task for _, task in self._tasks.values()] + list(self._scan_tasks.values())
        tasks += list(self._trial_tasks.values())
        self._tasks.clear()
        self._scan_tasks.clear()
        self._trial_tasks.clear()
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        executor, self._executor = self._executor, None
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)

    # --- one mailbox ----------------------------------------------------------

    async def _watch(self, connection_id: str, account_id: str) -> None:
        state = self._states.setdefault(account_id, WatchState())
        state.started_at = time.time()
        client: Any = None
        waiter: IdleSession | None = None
        retry_idle_at = 0.0
        failures = 0
        noticed = False
        try:
            while True:
                account = self._lookup(connection_id, account_id)
                if account is None:
                    return
                try:
                    if client is None:
                        client = self._client_factory(account)
                    if waiter is None and self.use_idle and time.time() >= retry_idle_at:
                        waiter = await self._open_waiter(account)
                        if waiter is None:
                            retry_idle_at = time.time() + NO_IDLE_RETRY
                    rules = self.sorts(account)
                    if waiter is not None:
                        state.mode = "idle"
                    else:
                        state.mode = "poll" if rules else "index"
                    await self._seed(account, client)
                    acted = await self.check(account, client) if rules else 0
                    if account.index and self._on_mail is not None and (noticed or acted):
                        self._on_mail(account.account_id)
                    state.checked_at = time.time()
                    state.problem = ""
                    failures = 0
                    if waiter is not None:
                        noticed = await waiter.wait(self.idle_seconds)
                    elif rules:
                        noticed = False
                        state.pace = self.pace(account)
                        await asyncio.sleep(state.pace)
                    else:
                        # Only indexed, and no IDLE: the index keeps its own pace.
                        client = await _closed(client)
                        await asyncio.sleep(max(1.0, retry_idle_at - time.time()))
                except asyncio.CancelledError:
                    raise
                except (ImapError, OSError, TokenError, rulebook.RuleError) as e:
                    failures += 1
                    message = getattr(e, "message", "") or str(e)
                    detail = getattr(e, "detail", "")
                    state.problem = message
                    state.problem_at = time.time()
                    logger.warning(
                        "Watching the inbox of %s paused: %s %s", account.address, message, detail
                    )
                    waiter = await _closed(waiter)
                    client = await _closed(client)
                    noticed = True  # what came meanwhile is looked for once back
                    await asyncio.sleep(BACKOFF[min(failures, len(BACKOFF)) - 1])
        finally:
            with contextlib.suppress(Exception):
                await asyncio.shield(_closed(waiter))
            with contextlib.suppress(Exception):
                await asyncio.shield(_closed(client))

    async def _seed(self, account: MailAccount, client: Any) -> None:
        """Read when mail reached the inbox lately, for a mailbox the index does not hold.

        An indexed mailbox's history comes from the index, all folders
        included. Read again once a day, or every hour while too short.
        """
        if self.habits is None or account.index or not self.sorts(account):
            return
        now = time.time()
        known = self.habits.known(account.account_id, now)
        last = self._seeded.get(account.account_id, 0.0)
        if now - last < (86400 if known else 3600):
            return
        since = now - HISTORY_DAYS * 86400
        stamps = await client.received_since(
            "INBOX", datetime.fromtimestamp(since, UTC).date()
        )
        self.habits.set(account.account_id, stamps, since=since, now=now)
        self._seeded[account.account_id] = now

    async def _open_waiter(self, account: MailAccount) -> IdleSession | None:
        if self._executor is None:
            return None
        waiter = self._idle_factory(account, self._executor)
        try:
            if await waiter.open():
                return waiter
        except BaseException:
            await _closed(waiter)
            raise
        await _closed(waiter)
        logger.info("%s offers no IDLE: its inbox is checked at its own pace", account.address)
        return None

    def _rules(self, account: MailAccount) -> rulebook.Rules:
        compiled = self._compiled.get(account.rules)
        if compiled is None:
            compiled = rulebook.compile_rules(account.rules)
            if len(self._compiled) > 256:
                self._compiled.clear()
            self._compiled[account.rules] = compiled
        return compiled

    async def check(self, account: MailAccount, client: Any) -> int:
        """Run the lists and the rules on what reached the inbox since the last look.

        Returns how many messages they acted on. The first look at a mailbox
        (or at an inbox the server renumbered) only notes where it stands.
        """
        try:
            rules = self._rules(account) if self.rules_apply(account) else _NO_RULES
        except rulebook.RuleError as e:
            raise rulebook.RuleError(f"The rules cannot run: {e}") from e
        lists = list(account.blocklists) if self.lists_apply(account) else []
        if lists:
            self.blocklists.nudge(lists)
        mark = self._store.rules_mark(account.account_id)
        after = mark[1] if mark is not None else UID_MAX - 1
        validity, following, new = await client.uids_after("INBOX", after)
        if mark is None or (validity and mark[0] != validity):
            if mark is not None:
                logger.info("The inbox of %s was renumbered: rules start from now",
                            account.address)
            top = following - 1 if following else max(
                (await client.folder_uids("INBOX"))[1], default=0
            )
            await self._store.set_rules_mark(account.account_id, validity, top)
            return 0
        if not new:
            return 0
        if self.habits is not None and not account.index:
            self.habits.add(account.account_id, [time.time()] * len(new))
        if rules.empty and not lists:
            await self._store.set_rules_mark(account.account_id, validity, new[-1])
            return 0
        folders = await client.list_folders()
        names = {folder.name for folder in folders} | {folder.raw_name for folder in folders}
        state = self._states.setdefault(account.account_id, WatchState())
        junk = await self._junk(client) if lists and account.blocklist_action == "junk" else ""
        links = any(listbook.BY_KEY[key].links for key in lists)
        acted = 0
        for start in range(0, len(new), BATCH):
            batch = new[start : start + BATCH]
            items = await client.fetch_for_rules(
                "INBOX", batch, body_bytes=listbook.BODY_BYTES if links else 0
            )
            groups: dict[rulebook.Decision, list[_Sorted]] = {}
            caught: list[_Sorted] = []
            for item in items:
                hits = await asyncio.to_thread(
                    self.blocklists.check, item.get("whole") or item["raw"], lists,
                    account.blocklist_allow,
                ) if lists else []
                message, decision = self._decide(account, item, rules, names, hits, junk)
                if decision.acts:
                    groups.setdefault(decision, []).append((item, message, hits))
                elif hits:
                    caught.append((item, message, hits))
            for decision, group in groups.items():
                problem, did = await self._apply(
                    client, decision, [item for item, _, _ in group],
                    keywords=any(hits for _, _, hits in group),
                )
                for item, message, hits in group:
                    self._note(state, item, message, hits, did, problem)
                acted += len(group)
            for item, message, hits in caught:
                self._note(state, item, message, hits, "left in the inbox", "")
            await self._store.set_rules_mark(account.account_id, validity, batch[-1])
        if acted:
            state.sorted_count += acted
            logger.info("Rules for %s acted on %d new message(s)", account.address, acted)
        return acted

    def _decide(
        self,
        account: MailAccount,
        item: dict[str, Any],
        rules: rulebook.Rules,
        names: set[str],
        hits: list[listbook.Hit],
        junk: str,
    ) -> tuple[rulebook.Message, rulebook.Decision]:
        """What becomes of one new message: the lists first, then the rules."""
        if not hits:
            message = rulebook.Message(item["raw"], item["size"])
            decision = rulebook.evaluate(rules, message, names) if not rules.empty else _KEEP
            return message, decision
        keywords = listbook.flags_for(hits)
        message = rulebook.Message(listbook.mark_header(item["raw"], hits), item["size"])
        if account.blocklist_action == "junk":
            filing = rulebook.Filing(junk, (listbook.JUNK, *keywords), create=True)
            return message, rulebook.Decision(keep=False, filings=(filing,))
        decision = rulebook.evaluate(rules, message, names) if not rules.empty else _KEEP
        return message, _with_flags(decision, keywords)

    @staticmethod
    def _note(
        state: WatchState,
        item: dict[str, Any],
        message: rulebook.Message,
        hits: list[listbook.Hit],
        did: str,
        problem: str,
    ) -> None:
        about = rulebook.summary(message)
        if hits:
            state.caught.appendleft(Action(
                time.time(), item["uid"], about["from"], about["subject"],
                f"{listbook.describe(hits)}; {did}", problem,
            ))
        else:
            state.recent.appendleft(
                Action(time.time(), item["uid"], about["from"], about["subject"], did, problem)
            )

    @staticmethod
    async def _junk(client: Any) -> str:
        """The name of the mailbox's Junk folder; "Junk", made if missing, when it has none."""
        raw = await client.folder_for_role("junk")
        return mutf7.decode(raw) if raw else "Junk"

    # --- carrying out a decision ----------------------------------------------

    async def _apply(
        self,
        client: Any,
        decision: rulebook.Decision,
        items: list[dict[str, Any]],
        *,
        keywords: bool = False,
    ) -> tuple[str, str]:
        """Carry out one decision on messages of the inbox: ``(problem, what was done)``.

        ``keywords``: the decision carries the lists' keywords ($Junk,
        $Phishing). A server that refuses them still gets the message moved:
        the decision is carried out again without them.
        """
        if not keywords:
            return await self._carry_out(client, decision, items)
        try:
            return await self._carry_out(client, decision, items)
        except ImapError as e:
            bare = _without_flags(decision, (listbook.JUNK, listbook.PHISHING))
            if bare == decision:
                raise
            logger.info("The server refused the blocklists' keywords: %s", e.message)
            problem, did = await self._carry_out(client, bare, items)
            refused = "the server refused the keywords"
            return (f"{problem}; {refused}" if problem else refused), did

    async def _carry_out(
        self, client: Any, decision: rulebook.Decision, items: list[dict[str, Any]]
    ) -> tuple[str, str]:
        uids = [item["uid"] for item in items]
        had = {item["uid"]: {flag.lower() for flag in item["flags"]} for item in items}
        problems: list[str] = []
        targets: list[tuple[rulebook.Filing, str]] = []
        for filing in decision.filings:
            raw = await self._target(client, filing)
            if raw is None:
                problems.append(f"the folder {filing.folder} does not exist")
            else:
                targets.append((filing, raw))
        moved: tuple[rulebook.Filing, str] | None = None
        if not decision.keep and targets and targets[-1][0] is decision.filings[-1]:
            moved = targets.pop()
        done: list[str] = []
        for filing, raw in targets:
            await self._copy(client, uids, raw, filing.flags, had)
            done.append(f"copied to {filing.folder}{rulebook.flag_note(filing.flags)}")
        if moved is not None:
            filing, raw = moved
            if filing.flags:
                await client.store_flags("INBOX", uids, list(filing.flags), add=True)
            await client.move("INBOX", uids, raw)
            done.append(f"moved to {filing.folder}{rulebook.flag_note(filing.flags)}")
        elif decision.keep and decision.keep_flags:
            await client.store_flags("INBOX", uids, list(decision.keep_flags), add=True)
            done.append(f"kept in the inbox{rulebook.flag_note(decision.keep_flags)}")
        elif problems:
            done.append("left in the inbox")
        return "; ".join(problems), "; ".join(done) or "left in the inbox"

    @staticmethod
    async def _target(client: Any, filing: rulebook.Filing) -> str | None:
        """The raw name of a rule's folder, created if the rule asks; None if missing."""
        raw = await client.resolve_folder(filing.folder)
        if raw == "INBOX":
            return raw
        for refresh in (False, True):
            folders = await client.list_folders(refresh=refresh)
            if any(folder.raw_name == raw and folder.selectable for folder in folders):
                return raw
        if not filing.create:
            return None
        await client.create_folder(filing.folder)
        return await client.resolve_folder(filing.folder)

    @staticmethod
    async def _copy(
        client: Any, uids: list[int], raw: str, flags: tuple[str, ...], had: dict[int, set[str]]
    ) -> None:
        """Copy with the rule's flags, which the message in the inbox does not keep."""
        if not flags:
            await client.copy("INBOX", uids, raw)
            return
        by_missing: dict[tuple[str, ...], list[int]] = {}
        for uid in uids:
            missing = tuple(flag for flag in flags if flag.lower() not in had.get(uid, set()))
            by_missing.setdefault(missing, []).append(uid)
        for missing, group in by_missing.items():
            if missing:
                await client.store_flags("INBOX", group, list(missing), add=True)
            await client.copy("INBOX", group, raw)
            if missing:
                await client.store_flags("INBOX", group, list(missing), add=False)

    # --- trying rules out -----------------------------------------------------

    async def try_rules(
        self, rules: rulebook.Rules, client: Any, trial: Trial | None = None
    ) -> Trial:
        """What ``rules`` would do to every message of the inbox, newest first;
        nothing changes. ``trial.found`` keeps the messages they act on."""
        trial = trial if trial is not None else Trial(time.time())
        _, uids = await client.folder_uids("INBOX")
        newest = sorted(uids, reverse=True)
        trial.total = len(newest)
        if newest:
            folders = await client.list_folders()
            names = {folder.name for folder in folders} | {folder.raw_name for folder in folders}
            absent: dict[str, bool] = {}
            for start in range(0, len(newest), BATCH):
                batch = newest[start : start + BATCH]
                items = await client.fetch_for_rules("INBOX", batch)
                for item in sorted(items, key=lambda i: -i["uid"]):
                    message = rulebook.Message(item["raw"], item["size"])
                    decision = rulebook.evaluate(rules, message, names)
                    if not decision.acts:
                        continue
                    missing = []
                    for filing in decision.filings:
                        if filing.create or filing.folder in names:
                            continue
                        if filing.folder not in absent:
                            absent[filing.folder] = (
                                await client.resolve_folder(filing.folder)
                            ) not in names
                        if absent[filing.folder]:
                            missing.append(filing.folder)
                    about = rulebook.summary(message)
                    trial.found.append(
                        {
                            "uid": item["uid"],
                            "from": about["from"],
                            "subject": about["subject"],
                            "did": decision.describe(),
                            "acts": decision.acts,
                            "missing": missing,
                        }
                    )
                trial.done += len(batch)
        if not trial.finished_at:
            trial.finished_at = time.time()
        return trial

    def trial(self, account_id: str) -> Trial | None:
        """The last trial of rules on a mailbox's inbox, running or done."""
        return self._trials.get(account_id)

    def start_trial(self, account: MailAccount, rules: rulebook.Rules) -> Trial:
        """Try ``rules`` on the whole inbox in the background; a trial still
        running for this mailbox is stopped, the new rules replace it."""
        running = self._trial_tasks.pop(account.account_id, None)
        if running is not None and not running.done():
            running.cancel()
            # A task cancelled before it starts never runs its own ending.
            previous = self._trials.get(account.account_id)
            if previous is not None and previous.running:
                previous.error, previous.finished_at = "stopped", time.time()
        trial = Trial(time.time())
        self._trials[account.account_id] = trial
        self._trial_tasks[account.account_id] = asyncio.create_task(
            self._trial(account, rules, trial)
        )
        return trial

    async def _trial(self, account: MailAccount, rules: rulebook.Rules, trial: Trial) -> None:
        client: Any = None
        try:
            client = self._client_factory(account)
            await self.try_rules(rules, client, trial)
        except asyncio.CancelledError:
            trial.error = "stopped"
            raise
        except (ImapError, TokenError) as e:
            trial.error = getattr(e, "message", "") or str(e)
        except Exception as e:  # shown on the page, rather than a trial that never ends
            logger.exception("Trying rules on %s failed", account.address)
            trial.error = str(e) or type(e).__name__
        finally:
            trial.finished_at = trial.finished_at or time.time()
            await _closed(client)

    # --- scanning the mail already there ------------------------------------

    def scan(self, account_id: str) -> Scan | None:
        """The last scan of a mailbox's inbox, running or done."""
        return self._scans.get(account_id)

    def start_scan(self, account: MailAccount) -> bool:
        """Read the inbox with the mailbox's lists, in the background; False if
        a scan is already running or the lists cannot act here."""
        if not self.lists_apply(account):
            return False
        running = self._scan_tasks.get(account.account_id)
        if running is not None and not running.done():
            return False
        scan = Scan(time.time(), tuple(account.blocklists))
        self._scans[account.account_id] = scan
        self._scan_tasks[account.account_id] = asyncio.create_task(self._scan(account, scan))
        return True

    async def _scan(self, account: MailAccount, scan: Scan) -> None:
        client: Any = None
        try:
            assert self.blocklists is not None
            due = self.blocklists.due(scan.lists)
            if due:
                await self.blocklists.refresh(due)
            if all(self.blocklists.entries(key) is None for key in scan.lists):
                scan.error = "the lists are not downloaded yet"
                return
            client = self._client_factory(account)
            scan.validity, uids = await client.folder_uids("INBOX")
            picked = sorted(uids, reverse=True)  # the whole inbox, newest first
            scan.total = len(picked)
            kept = self._kept(account, scan.validity)
            lists = self.blocklists.ready(scan.lists)
            links = any(listbook.BY_KEY[key].links for key in scan.lists)
            step = SCAN_CHUNK if kept else BATCH
            for start in range(0, len(picked), step):
                chunk = picked[start : start + step]
                known = [kept[uid] for uid in chunk if uid in kept]
                found = (
                    await asyncio.to_thread(_match_kept, known, lists, account.blocklist_allow)
                    if known else []
                )
                scan.from_index += len(known)
                scan.done += len(known)
                missing = [uid for uid in chunk if uid not in kept]
                for at in range(0, len(missing), BATCH):
                    batch = missing[at : at + BATCH]
                    items = await client.fetch_for_rules(
                        "INBOX", batch, body_bytes=listbook.BODY_BYTES if links else 0
                    )
                    for item in items:
                        hits = await asyncio.to_thread(
                            self.blocklists.check, item.get("whole") or item["raw"], scan.lists,
                            account.blocklist_allow,
                        )
                        if hits:
                            message = rulebook.Message(item["raw"], item["size"])
                            about = rulebook.summary(message)
                            found.append({
                                "uid": item["uid"],
                                "date": _date_of(message),
                                "from": about["from"],
                                "subject": about["subject"],
                                "said": listbook.describe(hits),
                                "flags": listbook.flags_for(hits),
                            })
                    scan.done += len(batch)
                scan.found.extend(sorted(found, key=lambda one: -one["uid"]))
            logger.info(
                "Scanned %d message(s) of %s with the lists (%d in the index): %d caught",
                scan.done, account.address, scan.from_index, len(scan.found),
            )
        except asyncio.CancelledError:
            scan.error = "stopped"
            raise
        except (ImapError, TokenError) as e:
            scan.error = getattr(e, "message", "") or str(e)
        except Exception as e:  # shown on the page, rather than a scan that never ends
            logger.exception("Scanning %s failed", account.address)
            scan.error = str(e) or type(e).__name__
        finally:
            scan.finished_at = time.time()
            await _closed(client)

    def _kept(self, account: MailAccount, validity: int) -> dict[int, Any]:
        """What the index keeps of the inbox's messages, by UID; nothing for a
        mailbox it does not index, or whose inbox the server renumbered."""
        if self.index is None or not account.index:
            return {}
        try:
            return self.index.inbox_kept(account.account_id, validity)
        except Exception:  # the scan reads the server instead
            logger.exception("Reading the domains of %s in the index failed", account.address)
            return {}

    async def move_scanned(self, account: MailAccount, uids: Any) -> int:
        """Move to Junk the messages of the last scan named by ``uids``, with
        the keywords of the lists; returns how many moved."""
        scan = self._scans.get(account.account_id)
        if scan is None or scan.running or not self.lists_apply(account):
            return 0
        chosen = {int(uid) for uid in uids}
        picked = [found for found in scan.found if found["uid"] in chosen]
        if not picked:
            return 0
        client = self._client_factory(account)
        try:
            validity, present = await client.folder_uids("INBOX")
            if validity and scan.validity and validity != scan.validity:
                scan.problem = "the inbox was renumbered since the scan: scan it again"
                return 0
            there = set(present)
            gone = [found for found in picked if found["uid"] not in there]
            picked = [found for found in picked if found["uid"] in there]
            junk = await self._junk(client)
            state = self._states.setdefault(account.account_id, WatchState())
            groups: dict[tuple[str, ...], list[dict[str, Any]]] = {}
            for found in picked:
                groups.setdefault(tuple(found["flags"]), []).append(found)
            problems: list[str] = []
            for flags, group in groups.items():
                decision = rulebook.Decision(keep=False, filings=(
                    rulebook.Filing(junk, (listbook.JUNK, *flags), create=True),
                ))
                items = [{"uid": found["uid"], "flags": []} for found in group]
                problem, did = await self._apply(client, decision, items, keywords=True)
                if problem:
                    problems.append(problem)
                for found in group:
                    state.caught.appendleft(Action(
                        time.time(), found["uid"], found["from"], found["subject"],
                        f"{found['said']}; {did}", problem,
                    ))
            done = {found["uid"] for found in picked} | {found["uid"] for found in gone}
            scan.found = [found for found in scan.found if found["uid"] not in done]
            scan.moved += len(picked)
            scan.problem = "; ".join(dict.fromkeys(problems))
            logger.info("Moved %d scanned message(s) of %s to %s",
                        len(picked), account.address, junk)
            return len(picked)
        finally:
            await client.close()


def _match_kept(
    kept: list[Any], lists: dict[str, listbook.Entries], allow: Any
) -> list[dict[str, Any]]:
    """The scan's findings among messages the index keeps (fulltext.Kept)."""
    from email.utils import getaddresses

    found = []
    for item in kept:
        hits = listbook.match_digest(item.digest, lists, allow)
        if not hits:
            continue
        address = next(
            (address for _, address in getaddresses([item.sender]) if "@" in address),
            item.sender,
        )
        found.append({
            "uid": item.uid,
            "date": float(item.date or 0.0),
            "from": address,
            "subject": item.subject,
            "said": listbook.describe(hits),
            "flags": listbook.flags_for(hits),
        })
    return found


def _date_of(message: rulebook.Message) -> float:
    """When a message was sent, by its Date header; 0 if it says nothing usable."""
    from email.utils import parsedate_to_datetime

    try:
        return parsedate_to_datetime(message.first("date")).timestamp()
    except (TypeError, ValueError, IndexError, OverflowError):
        return 0.0


_NO_RULES = rulebook.compile_rules("")
_KEEP = rulebook.Decision()
# A new message, what the rules see of it, and the lists that caught it.
_Sorted = tuple[dict[str, Any], rulebook.Message, list[listbook.Hit]]


def _with_flags(decision: rulebook.Decision, flags: tuple[str, ...]) -> rulebook.Decision:
    """The same decision, the message given ``flags`` wherever it ends up."""
    if not flags:
        return decision

    def more(existing: tuple[str, ...]) -> tuple[str, ...]:
        out = list(existing)
        for flag in flags:
            if flag.lower() not in (f.lower() for f in out):
                out.append(flag)
        return tuple(out)

    return rulebook.Decision(
        keep=decision.keep,
        keep_flags=more(decision.keep_flags) if decision.keep else decision.keep_flags,
        filings=tuple(
            rulebook.Filing(f.folder, more(f.flags), f.copy, f.create) for f in decision.filings
        ),
    )


def _without_flags(decision: rulebook.Decision, flags: tuple[str, ...]) -> rulebook.Decision:
    """The same decision without ``flags``."""
    gone = {flag.lower() for flag in flags}

    def less(existing: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(flag for flag in existing if flag.lower() not in gone)

    return rulebook.Decision(
        keep=decision.keep,
        keep_flags=less(decision.keep_flags),
        filings=tuple(
            rulebook.Filing(f.folder, less(f.flags), f.copy, f.create) for f in decision.filings
        ),
    )


async def _closed(thing: Any) -> None:
    if thing is not None:
        with contextlib.suppress(Exception):
            await thing.close()
    return None
