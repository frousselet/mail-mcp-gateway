"""Activity log: what each agent did, through which connector and mailbox.

Every MCP tool call is recorded as one JSON line: when, which connector, which
mailbox, which tool, the arguments that are safe to keep, and how it ended.
The web UI reads it back at ``/logs``.

What is **not** recorded in the arguments: message bodies, HTML, attachment
payloads and any credential. Subjects, recipients, folders and UIDs are kept,
because an activity log that cannot answer "what did it send, and to whom?" is
not worth having. Values are truncated so one call cannot bloat the file. The
answer each call got is kept apart, cut and without files
(:mod:`mail_mcp.responses`).

The file is append-only JSONL next to the store. Once the store gives it a key
(:meth:`ActivityLog.seal_with`), each line is sealed with AES-GCM. An administrator chooses how
long it keeps calls (:data:`RETENTION`, 30 days by default): older calls are
hidden at once and deleted from the file within the hour. "None" records
nothing and empties the file.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import os
import secrets
import time
from collections.abc import Iterable
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from pathlib import Path
from threading import Lock
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from mail_mcp.i18n import N_, short_month, tr, trn
from mail_mcp.responses import Response, ResponseStore

logger = logging.getLogger("mail-mcp.activity")

VALUE_LIMIT = 160

# The key of the log and of the answers, derived from the store's key.
KEY_PURPOSE = b"mail-mcp activity log v1"
SEALED = "s1:"  # a sealed line: this, then base64 of nonce + AES-GCM ciphertext
_LINE_AAD = b"mail-mcp activity line v1"
_NONCE = 12

# How long the log keeps a call: key -> (what the admin page says, seconds).
# None keeps every call; 0 records nothing.
RETENTION: dict[str, tuple[str, int | None]] = {
    "off": (N_("None"), 0),
    "24h": (N_("24 hours"), 86400),
    "7d": (N_("7 days"), 7 * 86400),
    "30d": (N_("30 days"), 30 * 86400),
    "90d": (N_("90 days"), 90 * 86400),
    "1y": (N_("1 year"), 365 * 86400),
    "forever": (N_("Forever"), None),
}
DEFAULT_RETENTION = "30d"
PRUNE_EVERY = 3600.0  # expired calls leave the file at most this long after expiring


def default_retention() -> str:
    """The retention before an administrator picks one.

    ``MAIL_ACTIVITY_MAX_ENTRIES`` used to cap the log by count. It is no longer
    read, except that ``0`` (logging off) still means "None" so that an
    upgrade does not start recording what an operator had turned off.
    """
    raw = os.environ.get("MAIL_ACTIVITY_MAX_ENTRIES")
    if raw is None:
        return DEFAULT_RETENTION
    if raw.strip() == "0":
        return "off"
    logger.warning(
        "MAIL_ACTIVITY_MAX_ENTRIES is no longer used: the log now keeps calls "
        "for a duration an administrator sets in the admin view (default 30 days)."
    )
    return DEFAULT_RETENTION

# Arguments that would put message content or secrets on disk.
_NEVER_LOG = frozenset(
    {
        "body",
        "html",
        "attachments",
        "secret",
        "password",
        "content_base64",
        "content",
        "oauth_client_secret",
    }
)


@dataclass
class ActivityEntry:
    """One tool call, as it is written to disk and shown in the UI."""

    ts: float
    tool: str
    status: str = "ok"  # ok | error | denied
    owner_id: str = ""
    connection_id: str = ""
    connection_label: str = ""
    account: str = ""
    arguments: dict[str, Any] = field(default_factory=dict)
    detail: str = ""
    duration_ms: int = 0
    id: str = ""  # set when the answer of the call is kept
    # DLP: the sensitive data the call tried to send, masked (mail_mcp.dlp),
    # each {"category", "sample", "where", "action"}.
    findings: list[dict[str, str]] = field(default_factory=list)
    masked: int = 0  # values masked in the answer (a masking connector)
    feed: str = ""  # get_article: the feed of the article read (its title)

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, default=str)

    @classmethod
    def from_json(cls, line: str) -> ActivityEntry | None:
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            return None
        if not isinstance(payload, dict) or "tool" not in payload:
            return None
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in payload.items() if k in known})


def redact(arguments: dict[str, Any] | None) -> dict[str, Any]:
    """Keep the arguments worth auditing, drop content and secrets."""
    safe: dict[str, Any] = {}
    for name, value in (arguments or {}).items():
        if name in _NEVER_LOG:
            if value:
                safe[name] = f"<{name} omitted>"
            continue
        if isinstance(value, str):
            safe[name] = value[:VALUE_LIMIT] + ("..." if len(value) > VALUE_LIMIT else "")
        elif isinstance(value, (int, float, bool)) or value is None:
            safe[name] = value
        elif isinstance(value, list):
            safe[name] = [str(item)[:VALUE_LIMIT] for item in value[:20]]
        else:
            safe[name] = str(value)[:VALUE_LIMIT]
    return safe


# The entry being built for the call in flight, so the tools can name the
# mailbox they resolved and the error they turned into text.
_CURRENT: ContextVar[ActivityEntry | None] = ContextVar("mail_mcp_activity", default=None)


def start(entry: ActivityEntry) -> None:
    _CURRENT.set(entry)


def current() -> ActivityEntry | None:
    return _CURRENT.get()


def note_account(address: str) -> None:
    """Called once a tool knows which mailbox it is acting on."""
    entry = _CURRENT.get()
    if entry is not None and address:
        entry.account = address


def note_error(message: str, status: str = "error") -> None:
    """Called when a tool returns a failure to the agent instead of raising.

    ``status`` is ``denied`` when the gateway itself refused (a read-only
    mailbox), ``error`` when the server or the network did.
    """
    entry = _CURRENT.get()
    if entry is not None:
        entry.status = status
        entry.detail = message[:VALUE_LIMIT]


def note_findings(findings: list[dict[str, str]]) -> None:
    """The sensitive data a call sends or tried to send, masked already."""
    entry = _CURRENT.get()
    if entry is not None:
        entry.findings = [
            {key: str(item.get(key, ""))[:VALUE_LIMIT]
             for key in ("category", "sample", "where", "action")}
            for item in findings[:20]
        ]


def note_masked(count: int) -> None:
    """How many values the answer of a call had masked."""
    entry = _CURRENT.get()
    if entry is not None:
        entry.masked += count


def note_feed(title: str) -> None:
    """The feed of the article a call read, for the dashboard's "Read by the agent"."""
    entry = _CURRENT.get()
    if entry is not None and title:
        entry.feed = title[:VALUE_LIMIT]


def note_detail(message: str) -> None:
    """A word on a call that did not fail, such as a question put to the user."""
    entry = _CURRENT.get()
    if entry is not None:
        entry.detail = message[:VALUE_LIMIT]


class ActivityLog:
    """Append-only JSONL log that forgets calls older than its retention."""

    def __init__(self, path: str | None = None, retention: str | None = None):
        self._path = Path(
            path
            or os.environ.get("MAIL_ACTIVITY_LOG", "")
            or _default_path()
        )
        self._retention = retention if retention in RETENTION else default_retention()
        self._lock = Lock()
        self._pruned_at = 0.0
        self._sealers: list[AESGCM] = []
        self.responses: ResponseStore | None = None

    # --- sealing -----------------------------------------------------------

    def seal_with(self, keys: list[bytes], responses_path: str | Path | None = None) -> int:
        """Seal the log with ``keys`` (the current one first) and keep answers.

        Lines written in clear, or sealed with an older key, are sealed again
        with the current one. Returns how many lines that rewrote.
        """
        if not keys:
            return 0
        self._sealers = [AESGCM(key) for key in keys]
        self.responses = ResponseStore(
            responses_path or self._path.with_name(self._path.stem + "_responses.db"), keys
        )
        if not self._path.exists():
            return 0
        with self._lock:
            try:
                lines = self._lines()
            except OSError as e:
                logger.warning("Could not read the activity log: %s", e)
                return 0
            current = [line for line in lines if self._opens_with_current(line)]
            if len(current) == len(lines):
                return 0
            kept = []
            for line in lines:
                if self._opens_with_current(line):
                    kept.append(line)
                elif (entry := self._decode(line)) is not None:
                    kept.append(self._encode(entry))
            try:
                self._rewrite_locked(kept)
            except OSError as e:
                logger.warning("Could not seal the activity log: %s", e)
                return 0
        resealed = len(lines) - len(current)
        logger.info("Activity log: sealed %d line(s)", resealed)
        return resealed

    @property
    def sealed(self) -> bool:
        return bool(self._sealers)

    def _encode(self, entry: ActivityEntry) -> str:
        plain = entry.to_json()
        if not self._sealers:
            return plain
        nonce = os.urandom(_NONCE)
        body = self._sealers[0].encrypt(nonce, plain.encode(), _LINE_AAD)
        return SEALED + base64.b64encode(nonce + body).decode("ascii")

    def _unseal(self, line: str, sealers: list[AESGCM]) -> str | None:
        try:
            blob = base64.b64decode(line[len(SEALED):], validate=True)
        except (binascii.Error, ValueError):
            return None
        for sealer in sealers:
            try:
                return sealer.decrypt(blob[:_NONCE], blob[_NONCE:], _LINE_AAD).decode()
            except (InvalidTag, UnicodeDecodeError):
                continue
        return None

    def _decode(self, line: str) -> ActivityEntry | None:
        """One line back into a call: sealed, or in clear from before sealing."""
        if not line.startswith(SEALED):
            return ActivityEntry.from_json(line)
        plain = self._unseal(line, self._sealers)
        return ActivityEntry.from_json(plain) if plain is not None else None

    def _opens_with_current(self, line: str) -> bool:
        if not self._sealers:
            return not line.startswith(SEALED)
        return line.startswith(SEALED) and self._unseal(line, self._sealers[:1]) is not None

    # --- answers -----------------------------------------------------------

    @property
    def keeps_responses(self) -> bool:
        return self.enabled and self.responses is not None

    def keep_response(self, entry: ActivityEntry, response: Response) -> bool:
        """Keep what the call answered; gives the entry the id that finds it."""
        if not self.keeps_responses or not entry.owner_id:
            return False
        call_id = entry.id or secrets.token_hex(8)
        assert self.responses is not None
        if not self.responses.put(call_id, entry.ts, entry.owner_id, response):
            return False
        entry.id = call_id
        return True

    def response(self, call_id: str, owner_id: str) -> Response | None:
        """The kept answer of one call of ``owner_id`` (None once it expired)."""
        if not self.keeps_responses or not call_id:
            return None
        assert self.responses is not None
        # The answer leaves with its call: hidden as soon as the call is.
        return self.responses.get(call_id, owner_id, since=self.cutoff())

    @property
    def enabled(self) -> bool:
        return self._retention != "off"

    @property
    def path(self) -> Path:
        return self._path

    @property
    def retention(self) -> str:
        return self._retention

    def cutoff(self, now: float | None = None) -> float:
        """Calls older than this are gone (0 when the log keeps everything)."""
        seconds = RETENTION[self._retention][1]
        if seconds is None:
            return 0.0
        return (now if now is not None else time.time()) - seconds

    def set_retention(self, retention: str) -> int:
        """Keep calls this long from now on; returns how many calls it deleted."""
        if retention not in RETENTION:
            raise ValueError(f"unknown retention: {retention}")
        self._retention = retention
        return self.prune(force=True)

    def disk_bytes(self) -> int:
        """The log and the answers it keeps, on disk."""
        try:
            size = self._path.stat().st_size
        except OSError:
            size = 0
        return size + (self.responses.disk_bytes() if self.responses is not None else 0)

    def append(self, entry: ActivityEntry) -> None:
        """Write one entry. Never raises: logging must not break a tool call."""
        if not self.enabled:
            return
        try:
            with self._lock:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                new_file = not self._path.exists()
                with self._path.open("a", encoding="utf-8") as handle:
                    handle.write(self._encode(entry) + "\n")
                if new_file:
                    # It records subjects and recipients, so it is no more
                    # readable than the store it sits beside.
                    try:
                        self._path.chmod(0o600)
                    except OSError:
                        pass
                    self._pruned_at = time.time()
            self.prune()
        except OSError as e:
            logger.warning("Could not write the activity log: %s", e)

    def prune(self, *, force: bool = False, now: float | None = None) -> int:
        """Delete the calls older than the retention from the file.

        Runs at most once every :data:`PRUNE_EVERY` seconds unless ``force``.
        With "None", the whole file goes. Never raises.
        """
        moment = now if now is not None else time.time()
        if not force and moment - self._pruned_at < PRUNE_EVERY:
            return 0
        self._pruned_at = moment
        with self._lock:
            try:
                if not self.enabled:
                    if self.responses is not None:
                        self.responses.clear()
                    if not self._path.exists():
                        return 0
                    removed = sum(1 for _ in self._lines())
                    self._path.unlink()
                    logger.info("Activity log off: deleted %d recorded call(s)", removed)
                    return removed
                cutoff = self.cutoff(moment)
                if cutoff and self.responses is not None:
                    self.responses.prune(cutoff)
                if not cutoff or not self._path.exists():
                    return 0
                lines = self._lines()
                kept = [
                    line
                    for line in lines
                    if (entry := self._decode(line)) is not None
                    and entry.ts >= cutoff
                ]
                removed = len(lines) - len(kept)
                if removed:
                    self._rewrite_locked(kept)
                    logger.info("Deleted %d call(s) older than the log's retention", removed)
                return removed
            except OSError as e:
                logger.warning("Could not prune the activity log: %s", e)
                return 0

    def _lines(self) -> list[str]:
        return self._path.read_text(encoding="utf-8").splitlines()

    def _rewrite_locked(self, kept: list[str]) -> None:
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text("".join(line + "\n" for line in kept), encoding="utf-8")
        try:
            tmp.chmod(0o600)
        except OSError:
            pass
        tmp.replace(self._path)

    def read(
        self,
        *,
        owner_id: str | None = None,
        connection_id: str | None = None,
        account: str | None = None,
        tool: str | None = None,
        status: str | None = None,
        since: float | None = None,
        until: float | None = None,
        limit: int | None = 200,
    ) -> list[ActivityEntry]:
        """Most recent entries first, filtered. Unreadable lines are skipped.

        ``limit=None`` reads every call the retention keeps. ``since`` and
        ``until`` bound the time of the call (``until`` excluded).
        """
        if not self.enabled or not self._path.exists():
            return []
        floor = max(self.cutoff(), since or 0.0)
        try:
            lines = self._path.read_text(encoding="utf-8").splitlines()
        except OSError as e:
            logger.warning("Could not read the activity log: %s", e)
            return []

        out: list[ActivityEntry] = []
        for line in reversed(lines):
            entry = self._decode(line)
            if entry is None:
                continue
            if owner_id is not None and entry.owner_id != owner_id:
                continue
            if connection_id and entry.connection_id != connection_id:
                continue
            if account and entry.account != account:
                continue
            if tool and entry.tool != tool:
                continue
            if status and entry.status != status:
                continue
            if entry.ts < floor or (until is not None and entry.ts >= until):
                continue
            out.append(entry)
            if limit is not None and len(out) >= max(1, limit):
                break
        return out

    # --- the live log ------------------------------------------------------
    # A cursor is the file's inode and the length already read: new calls are
    # the bytes after it. A rewrite (pruning, a shorter retention) gives the
    # file a new inode, and the page then reads it whole again.

    def cursor(self) -> str:
        """Where the file ends now, to tell cheaply whether anything was written."""
        try:
            stat = self._path.stat()
        except OSError:
            return "0.0"
        return f"{stat.st_ino}.{stat.st_size}"

    def _read_from(self, offset: int) -> tuple[list[str], str]:
        """Whole lines from ``offset`` to the end, and the cursor after them."""
        try:
            with self._path.open("rb") as handle:
                inode = os.fstat(handle.fileno()).st_ino
                handle.seek(offset)
                data = handle.read()
        except OSError:
            return [], "0.0"
        # A call being written may not have its newline yet: leave it for later.
        end = data.rfind(b"\n") + 1
        lines = data[:end].decode("utf-8", errors="replace").splitlines()
        return lines, f"{inode}.{offset + end}"

    def _kept(self, lines: list[str], owner_id: str | None) -> list[ActivityEntry]:
        floor = self.cutoff()
        out = []
        for line in reversed(lines):
            entry = self._decode(line)
            if entry is None or entry.ts < floor:
                continue
            if owner_id is not None and entry.owner_id != owner_id:
                continue
            out.append(entry)
        return out

    def snapshot(self, *, owner_id: str | None = None) -> tuple[list[ActivityEntry], str]:
        """Every call kept (most recent first), and the cursor where the reading stopped."""
        if not self.enabled or not self._path.exists():
            return [], self.cursor()
        lines, cursor = self._read_from(0)
        return self._kept(lines, owner_id), cursor

    def read_after(
        self, cursor: str, *, owner_id: str | None = None
    ) -> tuple[list[ActivityEntry] | None, str]:
        """The calls written after ``cursor``, most recent first, and the new cursor.

        None instead of the calls when the file was rewritten since: read it
        whole again (:meth:`snapshot`).
        """
        try:
            inode, offset = (int(part) for part in cursor.split(".", 1))
        except ValueError:
            return None, self.cursor()
        if not self.enabled or not self._path.exists():
            return None, self.cursor()
        try:
            stat = self._path.stat()
        except OSError:
            return None, "0.0"
        if stat.st_ino != inode or stat.st_size < offset:
            return None, self.cursor()
        if stat.st_size == offset:
            return [], cursor
        lines, after = self._read_from(offset)
        if after.split(".", 1)[0] != str(inode):
            return None, after
        return self._kept(lines, owner_id), after

    def stats(self, owner_id: str | None = None) -> dict[str, Any]:
        """Counts for the header of the logs page."""
        return stats_of(self.read(owner_id=owner_id, limit=None))

    def forget_owner(self, owner_id: str) -> int:
        """Delete every entry of one user (their account was deleted)."""
        if owner_id and self.responses is not None:
            self.responses.forget_owner(owner_id)
        if not owner_id or not self._path.exists():
            return 0
        with self._lock:
            try:
                lines = self._path.read_text(encoding="utf-8").splitlines()
            except OSError as e:
                logger.warning("Could not read the activity log: %s", e)
                return 0
            kept = []
            for line in lines:
                entry = self._decode(line)
                if entry is None or entry.owner_id != owner_id:
                    kept.append(line)
            removed = len(lines) - len(kept)
            if not removed:
                return 0
            self._rewrite_locked(kept)
            return removed


def by_owner(entries: list[ActivityEntry], now: float) -> dict[str, dict[str, Any]]:
    """Calls per user over the last 7 days, and when each last made one."""
    week_ago = now - 7 * 86400
    out: dict[str, dict[str, Any]] = {}
    for entry in entries:
        row = out.setdefault(entry.owner_id, {"calls_7d": 0, "failed_7d": 0, "last_ts": 0.0})
        row["last_ts"] = max(row["last_ts"], entry.ts)
        if entry.ts >= week_ago:
            row["calls_7d"] += 1
            if entry.status != "ok":
                row["failed_7d"] += 1
    return out


def stats_of(entries: list[ActivityEntry]) -> dict[str, Any]:
    """Counts over entries already read, so a page reads the file once."""
    day_ago = time.time() - 86400
    return {
        "total": len(entries),
        "errors": sum(1 for e in entries if e.status != "ok"),
        "last_24h": sum(1 for e in entries if e.ts >= day_ago),
        "tools": sorted({e.tool for e in entries}),
        "accounts": sorted({e.account for e in entries if e.account}),
    }


def mentions(entry: ActivityEntry, words: str) -> bool:
    """Whether every word of ``words`` is in the call: its tool, account,
    connector, arguments or answer (case and accents ignored)."""
    wanted = _folded(words).split()
    if not wanted:
        return True
    text = _folded(" ".join([
        entry.tool, entry.account, entry.connection_label, entry.detail,
        *(f"{key} {value}" for key, value in (entry.arguments or {}).items()),
    ]))
    return all(word in text for word in wanted)


def _folded(text: str) -> str:
    import unicodedata

    decomposed = unicodedata.normalize("NFKD", str(text).casefold())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


Wanted = str | Iterable[str] | None
"""One value, or any of several (an empty set of them: no filter)."""

FACETS = ("connection_id", "account", "tool", "status")
"""What the calls can be filtered and counted by, besides words."""


def _wanted(value: Wanted) -> frozenset[str]:
    if value is None:
        return frozenset()
    if isinstance(value, str):
        return frozenset({value}) if value else frozenset()
    return frozenset(item for item in value if item)


def _facet_values(entry: ActivityEntry) -> dict[str, str]:
    status = entry.status if entry.status in ("ok", "error", "denied") else "error"
    return {"connection_id": entry.connection_id, "account": entry.account,
            "tool": entry.tool, "status": status}


def select(
    entries: list[ActivityEntry],
    *,
    connection_id: Wanted = None,
    account: Wanted = None,
    tool: Wanted = None,
    status: Wanted = None,
    words: str | None = None,
    before: float | None = None,
    limit: int | None = 200,
) -> list[ActivityEntry]:
    """Filter entries already read (most recent first), like ``read`` does.

    Each of ``connection_id``, ``account``, ``tool`` and ``status`` takes one
    value or several (a call matching any of them); ``words``: see
    :func:`mentions`; ``before``: only calls made earlier.
    """
    wanted = {"connection_id": _wanted(connection_id), "account": _wanted(account),
              "tool": _wanted(tool), "status": _wanted(status)}
    wanted = {key: values for key, values in wanted.items() if values}
    out: list[ActivityEntry] = []
    for entry in entries:
        if before is not None and entry.ts >= before:
            continue
        if wanted:
            values = _facet_values(entry)
            if any(values[key] not in keep for key, keep in wanted.items()):
                continue
        if words and not mentions(entry, words):
            continue
        out.append(entry)
        if limit is not None and len(out) >= max(1, limit):
            break
    return out


def facets(
    entries: list[ActivityEntry],
    *,
    connection_id: Wanted = None,
    account: Wanted = None,
    tool: Wanted = None,
    status: Wanted = None,
    words: str | None = None,
) -> dict[str, dict[str, int]]:
    """How many calls each value of each filter would show, the other
    filters applied: ``{"tool": {"get_message": 12, ...}, ...}``.

    A filter does not narrow its own counts, so its other values stay
    countable while one is picked.
    """
    wanted = {"connection_id": _wanted(connection_id), "account": _wanted(account),
              "tool": _wanted(tool), "status": _wanted(status)}
    counts: dict[str, dict[str, int]] = {key: {} for key in FACETS}
    for entry in entries:
        values = _facet_values(entry)
        missed = [key for key, keep in wanted.items() if keep and values[key] not in keep]
        if len(missed) > 1:
            continue
        if words and not mentions(entry, words):
            continue
        for key in FACETS:
            if not missed or missed == [key]:
                counts[key][values[key]] = counts[key].get(values[key], 0) + 1
    return counts


def _default_path() -> str:
    """Sit next to the connection store, wherever that lives."""
    store = os.environ.get("MAIL_STORE", "") or "/data/mail_connections.json"
    return str(Path(store).with_name("mail_activity.jsonl"))


CHANGES_SHOWN = 10  # the latest changes listed on the dashboard
# The tools that change something, by what the dashboard calls the change.
# A call with ``dry_run`` set only showed what would happen.
CHANGES: dict[str, str] = {
    "send_message": "sent", "reply_message": "sent", "forward_message": "sent",
    "send_draft": "sent",
    "save_draft": "drafts", "update_draft": "drafts", "edit_message": "drafts",
    "move_messages": "moved",
    "delete_messages": "deleted",
    "mark_messages": "marked",
    "create_folder": "folders", "delete_folder": "folders",
    "unsubscribe": "unsubscribed",
    "create_event": "events", "update_event": "events", "delete_event": "events",
    "respond_to_event": "events",
    "create_task": "tasks", "update_task": "tasks", "complete_task": "tasks",
    "delete_task": "tasks",
    "set_filter": "filters", "delete_filter": "filters", "set_rules": "filters",
    "put_file": "files", "make_folder": "files", "move_file": "files", "delete_file": "files",
    "save_attachment": "files",
}


def changed_something(entry: ActivityEntry) -> bool:
    """A call that went through and changed mail, a calendar, a filter or a file."""
    return (
        entry.status == "ok"
        and entry.tool in CHANGES
        and not (entry.arguments or {}).get("dry_run")
    )


@dataclass
class Overview:
    """Everything the dashboard and the activity page plot, from one read.

    The log is a file: reading it once and deriving every figure keeps a busy
    page from re-reading it five times.
    """

    days: list[dict[str, Any]] = field(default_factory=list)
    tools: list[tuple[str, int]] = field(default_factory=list)
    by_connection: dict[str, dict[str, Any]] = field(default_factory=dict)
    total: int = 0
    failed: int = 0
    last_24h: int = 0
    accounts: list[str] = field(default_factory=list)
    # For the home dashboard.
    previous_24h: int = 0  # the 24 hours before the last 24
    failed_24h: int = 0
    window_calls: int = 0  # calls inside the ``days`` window
    window_failed: int = 0
    median_ms: int = 0  # typical duration of a call in the window
    by_account: list[tuple[str, int]] = field(default_factory=list)
    recent: list[ActivityEntry] = field(default_factory=list)
    recent_failures: list[ActivityEntry] = field(default_factory=list)
    # The last 7 days: what the agents changed, the latest first, and the rest.
    changes: list[ActivityEntry] = field(default_factory=list)
    change_counts: dict[str, int] = field(default_factory=dict)  # by CHANGES kind
    # Articles the agents read (get_article), by feed, the most read first.
    feeds_read: list[tuple[str, int]] = field(default_factory=list)
    reads_7d: int = 0  # calls that changed nothing

    @property
    def success_rate(self) -> float | None:
        """Share of calls in the window that succeeded, or None without calls."""
        if not self.window_calls:
            return None
        return (self.window_calls - self.window_failed) / self.window_calls


def overview(
    log: ActivityLog,
    owner_id: str,
    *,
    days: int = 14,
    now: float | None = None,
    entries: list[ActivityEntry] | None = None,
) -> Overview:
    """Aggregate this owner's activity over the last ``days`` days.

    ``entries`` spares a second read when the caller already has them.
    """
    import datetime as _dt

    moment = now if now is not None else time.time()
    today = _dt.datetime.fromtimestamp(moment).date()
    span = [today - _dt.timedelta(days=offset) for offset in range(days - 1, -1, -1)]
    index = {day: position for position, day in enumerate(span)}

    buckets = [
        {"date": day, "label": day.strftime("%d"), "full": day.isoformat(), "ok": 0, "failed": 0}
        for day in span
    ]
    tools: dict[str, int] = {}
    per_connection: dict[str, dict[str, Any]] = {}
    accounts: set[str] = set()
    account_calls: dict[str, int] = {}
    durations: list[int] = []
    recent: list[ActivityEntry] = []
    recent_failures: list[ActivityEntry] = []
    changes: list[ActivityEntry] = []
    change_counts: dict[str, int] = {}
    reads_7d = 0
    feeds_read: dict[str, int] = {}
    total = failed = last_24h = previous_24h = failed_24h = 0
    window_calls = window_failed = 0
    day_ago = moment - 86400
    two_days_ago = moment - 2 * 86400
    week_ago = moment - 7 * 86400

    if entries is None:
        entries = log.read(owner_id=owner_id, limit=None)
    for entry in entries:
        total += 1
        succeeded = entry.status == "ok"
        if not succeeded:
            failed += 1
        if entry.ts >= day_ago:
            last_24h += 1
            if not succeeded:
                failed_24h += 1
        elif entry.ts >= two_days_ago:
            previous_24h += 1
        if entry.account:
            accounts.add(entry.account)
        tools[entry.tool] = tools.get(entry.tool, 0) + 1
        if entry.feed and succeeded and entry.tool == "get_article":
            feeds_read[entry.feed] = feeds_read.get(entry.feed, 0) + 1
        # Entries come most recent first.
        if len(recent) < 8:
            recent.append(entry)
        if not succeeded and entry.ts >= week_ago and len(recent_failures) < 5:
            recent_failures.append(entry)
        if entry.ts >= week_ago:
            if changed_something(entry):
                kind = CHANGES[entry.tool]
                change_counts[kind] = change_counts.get(kind, 0) + 1
                if len(changes) < CHANGES_SHOWN:
                    changes.append(entry)
            else:
                reads_7d += 1

        bucket = per_connection.setdefault(
            entry.connection_id,
            {"last_ts": 0.0, "calls_7d": 0, "errors_7d": 0, "series": [0] * days},
        )
        bucket["last_ts"] = max(bucket["last_ts"], entry.ts)

        position = index.get(_dt.datetime.fromtimestamp(entry.ts).date())
        if position is None:
            continue
        window_calls += 1
        if not succeeded:
            window_failed += 1
        if entry.duration_ms:
            durations.append(entry.duration_ms)
        if entry.account:
            account_calls[entry.account] = account_calls.get(entry.account, 0) + 1
        buckets[position]["ok" if succeeded else "failed"] += 1
        bucket["series"][position] += 1
        if entry.ts >= moment - 7 * 86400:
            bucket["calls_7d"] += 1
            if not succeeded:
                bucket["errors_7d"] += 1

    ranked = sorted(tools.items(), key=lambda item: (-item[1], item[0]))
    durations.sort()
    return Overview(
        days=buckets,
        tools=ranked,
        by_connection=per_connection,
        total=total,
        failed=failed,
        last_24h=last_24h,
        accounts=sorted(accounts),
        previous_24h=previous_24h,
        failed_24h=failed_24h,
        window_calls=window_calls,
        window_failed=window_failed,
        median_ms=durations[len(durations) // 2] if durations else 0,
        by_account=sorted(account_calls.items(), key=lambda item: (-item[1], item[0])),
        recent=recent,
        recent_failures=recent_failures,
        changes=changes,
        feeds_read=sorted(feeds_read.items(), key=lambda item: (-item[1], item[0])),
        change_counts=change_counts,
        reads_7d=reads_7d,
    )


def summarise_by_connection(log: ActivityLog, owner_id: str) -> dict[str, dict[str, Any]]:
    """Per-connector activity for the dashboard: last use, recent volume, errors.

    One pass over the entries this owner can see, so showing "last used" on the
    dashboard costs no extra read.
    """
    week_ago = time.time() - 7 * 86400
    out: dict[str, dict[str, Any]] = {}
    for entry in log.read(owner_id=owner_id, limit=None):
        bucket = out.setdefault(
            entry.connection_id, {"last_ts": 0.0, "calls_7d": 0, "errors_7d": 0}
        )
        bucket["last_ts"] = max(bucket["last_ts"], entry.ts)
        if entry.ts >= week_ago:
            bucket["calls_7d"] += 1
            if entry.status != "ok":
                bucket["errors_7d"] += 1
    return out


def humanise_age(stamp: float, now: float) -> str:
    """'3 minutes ago' and friends, for a timestamp that may be zero."""
    if not stamp:
        return ""
    seconds = max(0, int(now - stamp))
    if seconds < 60:
        return tr("just now")
    if seconds < 3600:
        return trn("{count} minute ago", "{count} minutes ago", max(1, seconds // 60))
    if seconds < 86400:
        return trn("{count} hour ago", "{count} hours ago", max(1, seconds // 3600))
    if seconds < 604800:
        return trn("{count} day ago", "{count} days ago", max(1, seconds // 86400))
    return trn("{count} week ago", "{count} weeks ago", max(1, seconds // 604800))


# ---------------------------------------------------------------------------
# The period the activity page shows, and the figures drawn over it
# ---------------------------------------------------------------------------

# Preset periods: key -> (label, seconds). None shows every call kept.
PERIODS: dict[str, tuple[str, int | None]] = {
    "24h": (N_("Last 24 hours"), 86400),
    "7d": (N_("Last 7 days"), 7 * 86400),
    "30d": (N_("Last 30 days"), 30 * 86400),
    "90d": (N_("Last 90 days"), 90 * 86400),
    "1y": (N_("Last year"), 365 * 86400),
    "all": (N_("Everything recorded"), None),
}
DEFAULT_PERIOD = "7d"


@dataclass
class Period:
    """The calls a page looks at: from ``start`` to ``end`` (end excluded)."""

    key: str  # a key of PERIODS, or "custom"
    start: float
    end: float
    label: str
    since: str = ""  # the dates typed in the form, for a custom period
    until: str = ""
    problem: str = ""  # why the dates typed were not used

    @property
    def days(self) -> float:
        return max(0.0, self.end - self.start) / 86400


def _parse_day(text: str) -> float | None:
    """Local midnight of a YYYY-MM-DD date, or None."""
    import datetime as _dt

    try:
        day = _dt.date.fromisoformat(text.strip())
    except ValueError:
        return None
    return _dt.datetime(day.year, day.month, day.day).timestamp()


def parse_period(
    key: str, since: str, until: str, *, now: float, oldest: float | None
) -> Period:
    """The period asked for in the query string, falling back to the default.

    Dates are whole days in the server's time zone: ``until`` is included, so
    the period ends at the midnight after it. The dates count only with the
    "custom" key (or no key at all), so picking a preset in the form wins over
    dates left in it. ``oldest`` is the first call kept, which is where
    "Everything recorded" starts.
    """
    since, until = since.strip(), until.strip()
    if key == "custom" or (not key and (since or until)):
        start = _parse_day(since) if since else None
        end = _parse_day(until) if until else None
        problem = ""
        if (since and start is None) or (until and end is None):
            problem = tr("Enter dates as YYYY-MM-DD.")
        elif start is not None and end is not None and end < start:
            problem = tr("The end date comes before the start date.")
        if not problem:
            start = start if start is not None else (oldest or now - 7 * 86400)
            end = end + 86400 if end is not None else now
            label = tr("{start} to {end}", start=since or tr("the first call"),
                       end=until or tr("now"))
            return Period("custom", start, min(end, now), label, since, until)
        period = parse_period(DEFAULT_PERIOD, "", "", now=now, oldest=oldest)
        period.since, period.until, period.problem = since, until, problem
        return period
    if key not in PERIODS:
        key = DEFAULT_PERIOD
    label, seconds = PERIODS[key]
    start = now - seconds if seconds is not None else (oldest or now - 7 * 86400)
    return Period(key, start, now, tr(label))


def oldest_kept(entries: list[ActivityEntry]) -> float | None:
    """Time of the first call among entries read most recent first."""
    return min((entry.ts for entry in entries), default=None)


def within(entries: list[ActivityEntry], period: Period) -> list[ActivityEntry]:
    return [entry for entry in entries if period.start <= entry.ts < period.end]


@dataclass
class Bucket:
    label: str  # short, under the column
    full: str  # in the tooltip and the table
    ok: int = 0
    failed: int = 0


def timeline(entries: list[ActivityEntry], period: Period) -> tuple[str, list[Bucket]]:
    """Calls over the period in columns of an hour, a day, a week or a month.

    The unit keeps the chart between about 7 and 60 columns. Returns
    ``(unit, buckets)``, oldest first, in the server's time zone.
    """
    return columns(((entry.ts, entry.status == "ok") for entry in entries), period)


def columns(
    stamps: Iterable[tuple[float, bool]], period: Period, *, years: bool = False
) -> tuple[str, list[Bucket]]:
    """Moments over the period in columns of an hour, a day, a week or a
    month, as :func:`timeline` draws calls: ``(time, ok)``, ``ok`` False
    counting apart (a failure, a spam). ``years``: a period of more than
    five years goes in columns of a year."""
    import datetime as _dt

    start = _dt.datetime.fromtimestamp(period.start)
    end = _dt.datetime.fromtimestamp(max(period.start, period.end - 1))
    days = period.days
    if days <= 2:
        unit = "hour"
        first = start.replace(minute=0, second=0, microsecond=0)
    elif days <= 62:
        unit = "day"
        first = start.replace(hour=0, minute=0, second=0, microsecond=0)
    elif days <= 400:
        unit = "week"
        first = start.replace(hour=0, minute=0, second=0, microsecond=0)
        first -= _dt.timedelta(days=first.weekday())
    elif years and days > 5 * 366:
        unit = "year"
        first = start.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
    else:
        unit = "month"
        first = start.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    def step(moment: _dt.datetime) -> _dt.datetime:
        if unit == "hour":
            return moment + _dt.timedelta(hours=1)
        if unit == "day":
            return moment + _dt.timedelta(days=1)
        if unit == "week":
            return moment + _dt.timedelta(days=7)
        if unit == "year":
            return moment.replace(year=moment.year + 1)
        return (moment.replace(day=28) + _dt.timedelta(days=4)).replace(day=1)

    def names(moment: _dt.datetime) -> tuple[str, str]:
        if unit == "hour":
            return moment.strftime("%H"), moment.strftime("%Y-%m-%d %H:00")
        if unit == "day":
            return moment.strftime("%d"), moment.date().isoformat()
        if unit == "week":
            return moment.strftime("%d/%m"), tr("Week of {date}", date=moment.date().isoformat())
        if unit == "year":
            return moment.strftime("%Y"), moment.strftime("%Y")
        return short_month(moment.month), moment.strftime("%Y-%m")

    edges: list[_dt.datetime] = []
    moment = first
    while moment <= end and len(edges) < 800:
        edges.append(moment)
        moment = step(moment)
    buckets = [Bucket(*names(edge)) for edge in edges]
    edges_ts = [edge.timestamp() for edge in edges]

    import bisect

    for moment_ts, ok in stamps:
        if not period.start <= moment_ts < period.end:
            continue
        position = bisect.bisect_right(edges_ts, moment_ts) - 1
        if position < 0:
            continue
        if ok:
            buckets[position].ok += 1
        else:
            buckets[position].failed += 1
    return unit, buckets


def quantile(sorted_values: list[int], share: float) -> int:
    """The value below which ``share`` of the sorted values fall (nearest rank)."""
    if not sorted_values:
        return 0
    position = min(len(sorted_values) - 1, max(0, round(share * (len(sorted_values) - 1))))
    return sorted_values[position]


def tool_timings(entries: list[ActivityEntry]) -> list[dict[str, Any]]:
    """Per tool: calls, failures, and how long calls took (median, p95, slowest)."""
    grouped: dict[str, list[ActivityEntry]] = {}
    for entry in entries:
        grouped.setdefault(entry.tool, []).append(entry)
    rows = []
    for tool, calls in grouped.items():
        durations = sorted(entry.duration_ms for entry in calls)
        failed = sum(1 for entry in calls if entry.status != "ok")
        rows.append(
            {
                "tool": tool,
                "calls": len(calls),
                "failed": failed,
                "median_ms": quantile(durations, 0.5),
                "p95_ms": quantile(durations, 0.95),
                "max_ms": durations[-1] if durations else 0,
            }
        )
    rows.sort(key=lambda row: (-row["calls"], row["tool"]))
    return rows


def week_grid(entries: list[ActivityEntry]) -> list[list[int]]:
    """Calls by weekday (Monday first) and hour, in the server's time zone."""
    import datetime as _dt

    grid = [[0] * 24 for _ in range(7)]
    for entry in entries:
        moment = _dt.datetime.fromtimestamp(entry.ts)
        grid[moment.weekday()][moment.hour] += 1
    return grid
