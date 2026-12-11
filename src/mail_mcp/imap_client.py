"""IMAP client: one long-lived connection per mailbox, driven from asyncio.

``imaplib`` is synchronous and a single IMAP connection can only run one
command at a time, so every call is serialised behind a lock and executed in a
worker thread. A dropped connection is transparently re-established once.

Only UID commands are used: sequence numbers shift under concurrent expunges,
UIDs do not, so the identifiers handed to an agent stay valid.

A worker thread cannot be cancelled once started. When the task waiting on it
is (a client that disconnects, an agent that stops), the lock is kept until the
thread has finished, and the connection it was using is thrown away: a later
command must never share a socket that still has someone else's reply on it.
"""

from __future__ import annotations

import asyncio
import contextlib
import imaplib
import logging
import re
import ssl
import time
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any

from mail_mcp import bodystructure, mutf7, netguard
from mail_mcp.accounts import AUTH_XOAUTH2, SECURITY_NONE, SECURITY_SSL, MailAccount
from mail_mcp.i18n import tr
from mail_mcp.xoauth2 import TokenError, access_token_for, sasl_xoauth2_raw

logger = logging.getLogger("mail-mcp.imap")

# Servers with thousands of folders, or very long FETCH preambles, can emit a
# single line longer than imaplib's 1 MiB default, which would abort the read.
imaplib._MAXLINE = max(imaplib._MAXLINE, 10_000_000)  # type: ignore[attr-defined]

SUMMARY_HEADERS = (
    "FROM TO CC SUBJECT DATE MESSAGE-ID IN-REPLY-TO REFERENCES LIST-UNSUBSCRIBE"
)

_LIST_HEAD_RE = re.compile(rb'^\((?P<flags>[^)]*)\)\s+(?P<delim>"[^"]*"|NIL)\s*')
_UID_RE = re.compile(rb"UID\s+(\d+)")
_FLAGS_RE = re.compile(rb"FLAGS\s+\(([^)]*)\)")
_SIZE_RE = re.compile(rb"RFC822\.SIZE\s+(\d+)")
_INTERNALDATE_RE = re.compile(rb'INTERNALDATE\s+"([^"]+)"')
_APPENDUID_RE = re.compile(rb"APPENDUID\s+\d+\s+(\d+)")

# Special-use attributes (RFC 6154) mapped to the role the gateway needs.
_SPECIAL_USE = {
    rb"\\Sent": "sent",
    rb"\\Drafts": "drafts",
    rb"\\Trash": "trash",
    rb"\\Junk": "junk",
    rb"\\Archive": "archive",
    rb"\\All": "all",
    rb"\\Flagged": "flagged",
}

# Fallback names, by role, when the server advertises no special-use flags.
_FALLBACK_NAMES = {
    "sent": ("Sent", "Sent Items", "Sent Messages", "INBOX.Sent", "Éléments envoyés",
             "Messages envoyés", "Gesendet", "Enviados"),
    "drafts": ("Drafts", "INBOX.Drafts", "Brouillons", "Entwürfe", "Borradores"),
    "trash": ("Trash", "Deleted Items", "Deleted Messages", "INBOX.Trash", "Corbeille",
              "Papierkorb", "Papelera"),
    "junk": ("Junk", "Spam", "Junk E-mail", "INBOX.Junk", "Indésirables", "Pourriel"),
    "archive": ("Archive", "Archives", "INBOX.Archive"),
}


# A connection idle this long is checked with NOOP before a command that must
# not be run twice (APPEND, COPY): the reconnect-and-retry path cannot tell a
# command that never reached the server from one whose reply was lost.
_IDLE_CHECK_SECONDS = 60


@dataclass
class Outcome:
    """What a mutation really touched, as opposed to what it was asked to."""

    done: list[int] = field(default_factory=list)
    missing: list[int] = field(default_factory=list)
    # For moves: "moved", "uids" (copied, originals expunged one by one) or
    # "flagged" (copied, originals only flagged deleted: no MOVE, no UIDPLUS).
    how: str = ""

    @property
    def count(self) -> int:
        return len(self.done)


async def _in_thread(fn, on_abandon=None) -> Any:
    """Run ``fn`` in a worker thread without letting cancellation outrun it.

    ``asyncio.to_thread`` returns as soon as the awaiting task is cancelled,
    while the thread carries on. Here the caller keeps waiting (so whatever lock
    it holds stays held), then ``on_abandon`` gets the finished future to clean
    up after it, and only then is the cancellation passed on.
    """
    future = asyncio.ensure_future(asyncio.to_thread(fn))
    try:
        return await asyncio.shield(future)
    except asyncio.CancelledError:
        while not future.done():
            try:
                await asyncio.shield(future)
            except asyncio.CancelledError:
                continue
            except BaseException:
                break
        if not future.cancelled():
            future.exception()  # retrieved, so asyncio does not log it
        if on_abandon is not None:
            await on_abandon(future)
        raise


# SEARCH SINCE wants English month names, whatever the locale (RFC 3501, 9).
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _internaldate(value: Any) -> float | None:
    """``"22-Sep-2026 10:00:00 +0000"`` as a timestamp, or None when unreadable."""
    if not isinstance(value, bytes):
        return None
    text = value.decode("ascii", errors="replace").strip()
    try:
        day, month, rest = text.split("-", 2)
        year, clock, offset = rest.split()
        hours, minutes, seconds = (int(part) for part in clock.split(":"))
        sign = -1 if offset.startswith("-") else 1
        shift = sign * (int(offset[1:3]) * 3600 + int(offset[3:5]) * 60)
        moment = datetime(
            int(year), _MONTHS.index(month.title()) + 1, int(day), hours, minutes, seconds,
            tzinfo=UTC,
        )
    except (ValueError, IndexError):
        return None
    return moment.timestamp() - shift


def _uid_set(uids: list[int]) -> str:
    return ",".join(str(u) for u in uids)


def _uid_ranges(uids: list[int]) -> str:
    """``1:500,502,600:610``: a long run of UIDs in a few characters."""
    out: list[str] = []
    ordered = sorted(set(uids))
    start = previous = None
    for uid in [*ordered, None]:
        if uid is not None and previous is not None and uid == previous + 1:
            previous = uid
            continue
        if start is not None:
            out.append(str(start) if start == previous else f"{start}:{previous}")
        start = previous = uid
    return ",".join(out)


_FETCH_UID = re.compile(rb"\bUID (\d+)")
_FETCH_INTERNALDATE = re.compile(rb'INTERNALDATE "([^"]+)"')


def _dates_reply(data: list[Any]) -> dict[int, tuple[str | None, float | None]]:
    """A FETCH reply of ``UID INTERNALDATE BODY[HEADER.FIELDS (DATE)]``, per UID.

    imaplib hands each message over as ``(start of the line, header literal)``
    then the end of the line, or as one line when the server sent the header
    as a quoted string; the UID may come before or after the literal.
    """
    from email.parser import BytesHeaderParser
    from email.policy import compat32

    parser = BytesHeaderParser(policy=compat32)
    out: dict[int, tuple[str | None, float | None]] = {}
    pending: tuple[bytes, bytes] | None = None
    for item in data or []:
        if isinstance(item, tuple) and len(item) > 1:
            pending = (item[0] or b"", item[1] or b"")
            continue
        if not isinstance(item, bytes):
            continue
        if pending is not None:
            line, header = pending[0] + b" " + item, pending[1]
            pending = None
        else:
            line, header = item, b""
        uid = _FETCH_UID.search(line)
        if uid is None:
            continue
        received = _FETCH_INTERNALDATE.search(line)
        value = parser.parsebytes(header).get("Date") if header else None
        out[int(uid.group(1))] = (
            str(value) if value else None,
            _internaldate(received.group(1)) if received else None,
        )
    return out


def _present(conn: imaplib.IMAP4, uids: list[int]) -> list[int]:
    """The subset of ``uids`` that exists in the selected folder."""
    status, data = conn.uid("SEARCH", "UID", _uid_set(uids))
    if status != "OK":
        return list(uids)  # cannot tell: assume all, as before
    found = {int(u) for u in (data[0] or b"").split()}
    return [u for u in uids if u in found]


class ImapError(RuntimeError):
    """Raised for any IMAP-level failure, with a message fit for an agent.

    ``answer`` is set only when the server refused the login: it is the line
    it answered, which the connection test may show in the browser.
    ``account_id`` then names the mailbox whose password was refused.
    """

    def __init__(
        self, message: str, *, detail: str = "", answer: str = "", account_id: str = ""
    ):
        self.message = message
        self.detail = detail
        self.answer = answer
        self.account_id = account_id
        super().__init__(f"{message} {detail}".strip())


@dataclass
class FolderInfo:
    name: str  # decoded, human readable
    raw_name: str  # modified UTF-7, as the server wants it
    delimiter: str = "/"
    flags: list[str] = field(default_factory=list)
    role: str = ""  # sent/drafts/trash/junk/archive/all when known
    selectable: bool = True


def ssl_context(verify: bool) -> ssl.SSLContext:
    context = ssl.create_default_context()
    if not verify:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    return context


def quote(value: str) -> str:
    """Quote a string for an IMAP command argument.

    Control characters are refused rather than escaped: a CR or LF ends the
    command line early and turns the rest of the argument into a command of its
    own, which quoting cannot prevent.
    """
    for character in value:
        if character in "\r\n\x00" or (ord(character) < 0x20 and character != "\t"):
            raise ImapError(
                tr("That name contains a control character, which IMAP does not allow.")
            )
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _guarded_socket(conn: imaplib.IMAP4, timeout: float | None):
    """The socket imaplib would open, to an address the network guard checked."""
    if timeout is None:
        return netguard.connect(conn.host, conn.port)
    return netguard.connect(conn.host, conn.port, timeout)


class _GuardedIMAP4(imaplib.IMAP4):
    def _create_socket(self, timeout):
        return _guarded_socket(self, timeout)


class _GuardedIMAP4_SSL(imaplib.IMAP4_SSL):
    def _create_socket(self, timeout):
        # The host name, not the address, goes to TLS: SNI and the certificate.
        return self.ssl_context.wrap_socket(
            _guarded_socket(self, timeout), server_hostname=self.host
        )


class ImapClient:
    """Async facade over one authenticated IMAP connection."""

    def __init__(self, account: MailAccount):
        self.account = account
        self._conn: imaplib.IMAP4 | None = None
        self._lock = asyncio.Lock()
        self._selected: tuple[str, bool] | None = None
        self._capabilities: set[str] = set()
        self._folders: list[FolderInfo] | None = None
        self._last_used = 0.0

    # --- connection handling -------------------------------------------------

    def _connect_sync(self) -> imaplib.IMAP4:
        account = self.account
        context = ssl_context(account.verify_ssl)
        try:
            if account.imap_security == SECURITY_SSL:
                conn: imaplib.IMAP4 = _GuardedIMAP4_SSL(
                    account.imap_host,
                    account.imap_port,
                    ssl_context=context,
                    timeout=account.timeout,
                )
            else:
                conn = _GuardedIMAP4(
                    account.imap_host, account.imap_port, timeout=account.timeout
                )
                if account.imap_security != SECURITY_NONE:
                    conn.starttls(context)
        except netguard.TargetError as e:
            raise ImapError(str(e)) from e
        except (OSError, imaplib.IMAP4.error, ssl.SSLError) as e:
            raise ImapError(
                tr(
                    "Cannot reach the IMAP server {imap_host}:{imap_port}.",
                    imap_host=account.imap_host, imap_port=account.imap_port
                ),
                detail=str(e),
            ) from e
        return conn

    def _login_sync(self, conn: imaplib.IMAP4, access_token: str | None) -> None:
        account = self.account
        try:
            if account.auth == AUTH_XOAUTH2:
                conn.authenticate(
                    "XOAUTH2",
                    lambda _challenge: sasl_xoauth2_raw(
                        account.imap_username, access_token or ""
                    ),
                )
            else:
                conn.login(account.imap_username, account.secret)
        except imaplib.IMAP4.error as e:
            raise ImapError(
                tr("IMAP login rejected for {address}.", address=account.address),
                detail=_readable(e)
                + " Check the password (many providers require an app password).",
                answer=_readable(e),
                account_id=account.account_id,
            ) from e

    async def _ensure_conn(self) -> imaplib.IMAP4:
        if self._conn is not None and self._conn.state in ("AUTH", "SELECTED"):
            return self._conn
        access_token = None
        if self.account.auth == AUTH_XOAUTH2:
            try:
                access_token = await access_token_for(
                    provider=self.account.oauth_provider,
                    refresh_token=self.account.secret,
                    client_id=self.account.oauth_client_id,
                    client_secret=self.account.oauth_client_secret,
                    tenant=self.account.oauth_tenant,
                )
            except TokenError as e:
                raise ImapError(tr("OAuth token refresh failed."), detail=str(e)) from e

        def _open() -> imaplib.IMAP4:
            conn = self._connect_sync()
            self._login_sync(conn, access_token)
            return conn

        async def _close_orphan(future) -> None:
            # Cancelled while logging in: the socket exists but nobody owns it.
            if future.cancelled() or future.exception() is not None:
                return
            orphan = future.result()
            await asyncio.to_thread(_quiet_logout, orphan)

        conn = await _in_thread(_open, _close_orphan)
        self._conn = conn
        self._selected = None
        self._capabilities = {
            (c.decode() if isinstance(c, bytes) else c).upper()
            for c in (conn.capabilities or ())
        }
        logger.info(
            "IMAP connected: %s (%s)", self.account.address, self.account.imap_host
        )
        return conn

    async def _run(self, conn: imaplib.IMAP4, fn, *args, **kwargs) -> Any:
        async def _poisoned(_future) -> None:
            # The thread finished after its caller gave up. Whatever state it
            # left the connection in, nobody is reading it: start afresh.
            if self._conn is conn:
                await self._drop()

        return await _in_thread(lambda: fn(conn, *args, **kwargs), _poisoned)

    async def _alive(self) -> None:
        """Replace a connection that has gone quiet and may be dead."""
        conn = self._conn
        if conn is None or time.time() - self._last_used < _IDLE_CHECK_SECONDS:
            return
        try:
            await self._run(conn, lambda c: c.noop())
        except (imaplib.IMAP4.error, OSError, ssl.SSLError):
            await self._drop()

    async def _call(self, fn, *args, retry: bool = True, **kwargs) -> Any:
        """Run one IMAP command, reconnecting once if the link went away.

        ``retry=False`` is for commands that must not run twice (APPEND, COPY):
        if the link breaks mid-command, the server may already have done it.
        Those check an idle connection first instead, which covers the common
        case of a server that closed it while nothing was happening.
        """
        async with self._lock:
            if not retry:
                await self._alive()
            conn = await self._ensure_conn()
            try:
                result = await self._run(conn, fn, *args, **kwargs)
            except (imaplib.IMAP4.abort, OSError, ssl.SSLError) as e:
                logger.warning("IMAP connection lost (%s); reconnecting", e)
                await self._drop()
                if not retry:
                    raise ImapError(
                        "IMAP connection lost in the middle of a change; it may or "
                        "may not have been applied. Check before trying again.",
                        detail=str(e),
                    ) from e
                conn = await self._ensure_conn()
                try:
                    result = await self._run(conn, fn, *args, **kwargs)
                except (imaplib.IMAP4.error, OSError, ssl.SSLError) as e2:
                    raise ImapError("IMAP command failed.", detail=_readable(e2)) from e2
            except imaplib.IMAP4.error as e:
                raise ImapError("IMAP command failed.", detail=_readable(e)) from e
            self._last_used = time.time()
            return result

    async def _drop(self) -> None:
        conn, self._conn, self._selected = self._conn, None, None
        if conn is None:
            return

        await asyncio.to_thread(_quiet_logout, conn)

    async def close(self) -> None:
        async with self._lock:
            await self._drop()

    def has_capability(self, name: str) -> bool:
        """Whether the server advertises a capability.

        Only meaningful once connected: before that the set is empty, which is
        why the decisions that depend on it are taken inside the command, with
        the live connection in hand, rather than ahead of it.
        """
        return name.upper() in self._capabilities

    @staticmethod
    def _advertises(conn: imaplib.IMAP4, name: str) -> bool:
        """Read a capability off the live connection."""
        return name.upper() in {
            (capability.decode() if isinstance(capability, bytes) else capability).upper()
            for capability in (conn.capabilities or ())
        }

    async def check(self) -> dict[str, Any]:
        """Open a connection and report what the server supports."""
        await self._ensure_conn()
        folders = await self.list_folders()
        return {
            "ok": True,
            "host": f"{self.account.imap_host}:{self.account.imap_port}",
            "capabilities": sorted(self._capabilities),
            "folders": len(folders),
        }

    # --- folders -------------------------------------------------------------

    async def list_folders(self, refresh: bool = False) -> list[FolderInfo]:
        if self._folders is not None and not refresh:
            return self._folders

        def _list(conn: imaplib.IMAP4):
            return conn.list()

        status, data = await self._call(_list)
        if status != "OK":
            raise ImapError("Could not list folders.", detail=str(data))

        folders: list[FolderInfo] = []
        for line in data:
            if not line:
                continue
            if isinstance(line, tuple):
                # Literal form: (b'(\\Sent) "/" {5}', b'Sent')
                head, name_bytes = line[0] or b"", line[1] or b""
            else:
                head, name_bytes = line.strip(), b""
            match = _LIST_HEAD_RE.match(head)
            if not match:
                continue
            flags = match.group("flags")
            delim = match.group("delim")
            if not name_bytes:
                name_bytes = head[match.end():].strip()
                if name_bytes.startswith(b'"') and name_bytes.endswith(b'"'):
                    name_bytes = name_bytes[1:-1]
            flag_list = [f.decode(errors="replace") for f in flags.split()]
            raw = name_bytes.decode("ascii", errors="replace").replace('\\"', '"')
            role = ""
            for attr, value in _SPECIAL_USE.items():
                if re.search(attr, flags, re.IGNORECASE):
                    role = value
                    break
            folders.append(
                FolderInfo(
                    name=mutf7.decode(raw),
                    raw_name=raw,
                    delimiter=delim.decode().strip('"') if delim != b"NIL" else "/",
                    flags=flag_list,
                    role=role,
                    selectable=not any(f.lower() == "\\noselect" for f in flag_list),
                )
            )

        # Fill roles the server did not advertise, by well-known name.
        by_name = {f.name.lower(): f for f in folders}
        for role, names in _FALLBACK_NAMES.items():
            if any(f.role == role for f in folders):
                continue
            for candidate in names:
                folder = by_name.get(candidate.lower())
                if folder is not None and not folder.role:
                    folder.role = role
                    break

        self._folders = folders
        return folders

    async def folder_for_role(self, role: str) -> str | None:
        """Return the raw folder name playing ``role``, if the mailbox has one."""
        override = getattr(self.account, f"{role}_folder", "")
        if override:
            return mutf7.encode(override)
        for folder in await self.list_folders():
            if folder.role == role:
                return folder.raw_name
        return None

    async def resolve_folder(self, name: str | None) -> str:
        """Map a user-supplied folder name to the raw name the server expects.

        Accepts the decoded display name, the raw name, a role such as ``sent``
        or ``trash``, and defaults to ``INBOX``.
        """
        if not name or name.strip().lower() == "inbox":
            return "INBOX"
        wanted = name.strip()
        if wanted.lower() in _FALLBACK_NAMES or wanted.lower() in ("all", "archive"):
            raw = await self.folder_for_role(wanted.lower())
            if raw:
                return raw
        folders = await self.list_folders()
        for folder in folders:
            if folder.name.lower() == wanted.lower() or folder.raw_name == wanted:
                return folder.raw_name
        # Unknown: let the server decide (it may exist but not be listed).
        return mutf7.encode(wanted)

    async def create_folder(self, name: str) -> str:
        raw = mutf7.encode(name.strip())

        def _create(conn: imaplib.IMAP4):
            return conn.create(quote(raw))

        status, data = await self._call(_create)
        if status != "OK":
            raise ImapError(f"Could not create folder {name!r}.", detail=str(data))
        self._folders = None
        return name

    async def delete_empty_folder(self, name: str, *, dry_run: bool = False) -> dict[str, Any]:
        """Delete a folder only if it holds nothing, counted on the server just before.

        Allowed on a read-only mailbox: an empty folder holds no mail to lose.
        The inbox and the folders with a role (Sent, Drafts, Trash, Junk,
        Archive and the like) are refused, and so is a folder with subfolders.
        Returns ``{"name", "messages", "children", "deleted"}``.
        """
        raw = await self.resolve_folder(name)
        folders = await self.list_folders(refresh=True)
        folder = next((f for f in folders if f.raw_name == raw), None)
        if folder is None or raw.upper() == "INBOX":
            if raw.upper() == "INBOX":
                raise ImapError("The inbox cannot be deleted.")
            known = ", ".join(f.name for f in folders if f.selectable)
            raise ImapError(f"No folder named {name!r}. Folders: {known}.")
        role = folder.role
        for candidate in ("sent", "drafts", "trash", "junk", "archive"):
            if not role and await self.folder_for_role(candidate) == raw:
                role = candidate
        if role:
            raise ImapError(
                f"{folder.name!r} is the mailbox's {role} folder: the gateway does not "
                "delete it."
            )
        prefix = raw + (folder.delimiter or "/")
        children = [f.name for f in folders if f.raw_name.startswith(prefix)]

        def _delete(conn: imaplib.IMAP4):
            messages = 0
            if folder.selectable:
                status, data = conn.select(quote(raw), readonly=True)
                if status != "OK":
                    raise ImapError(
                        f"Could not open folder {folder.name!r} to count its messages.",
                        detail=_first(data),
                    )
                text = _first(data).strip()
                messages = int(text) if text.isdigit() else 0
                # Leave it: some servers refuse to delete the selected folder.
                # CLOSE on a folder opened read-only removes nothing.
                conn.close()
                self._selected = None
            if messages or children or dry_run:
                return messages, False
            status, data = conn.delete(quote(raw))
            if status != "OK":
                raise ImapError(
                    f"The server refused to delete {folder.name!r}.", detail=_first(data)
                )
            return 0, True

        # Never retried: a DELETE whose answer was lost may already be done.
        messages, deleted = await self._call(_delete, retry=False)
        if deleted:
            self._folders = None
        return {"name": folder.name, "messages": messages, "children": children,
                "deleted": deleted}

    async def status(self, folder: str | None = None) -> dict[str, Any]:
        raw = await self.resolve_folder(folder)

        def _status(conn: imaplib.IMAP4):
            return conn.status(quote(raw), "(MESSAGES UNSEEN RECENT UIDNEXT UIDVALIDITY)")

        status, data = await self._call(_status)
        if status != "OK" or not data or not data[0]:
            raise ImapError(f"Could not read the status of {folder or 'INBOX'}.")
        payload = data[0].decode(errors="replace")
        counts: dict[str, Any] = {"folder": mutf7.decode(raw)}
        for key in ("MESSAGES", "UNSEEN", "RECENT", "UIDNEXT", "UIDVALIDITY"):
            match = re.search(rf"{key}\s+(\d+)", payload)
            if match:
                counts[key.lower()] = int(match.group(1))
        return counts

    async def message_counts(self, raws: list[str]) -> dict[str, tuple[int, int]]:
        """``(messages, unseen)`` of each folder, read in one go.

        A folder the server refuses to report on is left out rather than
        failing the whole count.
        """

        def _count(conn: imaplib.IMAP4):
            out: dict[str, tuple[int, int]] = {}
            for raw in raws:
                status, data = conn.status(quote(raw), "(MESSAGES UNSEEN)")
                if status != "OK" or not data or not data[0]:
                    continue
                line = data[0]
                if isinstance(line, tuple):  # folder name sent as a literal
                    line = b"".join(part for part in line if isinstance(part, bytes))
                text = line.decode(errors="replace") if isinstance(line, bytes) else str(line)
                # The counts are in the last parenthesised group, after the name.
                items = text[text.rfind("(") :]
                messages = re.search(r"MESSAGES\s+(\d+)", items)
                unseen = re.search(r"UNSEEN\s+(\d+)", items)
                if messages:
                    out[raw] = (int(messages.group(1)), int(unseen.group(1)) if unseen else 0)
            return out

        return await self._call(_count)

    async def quota(self) -> dict[str, Any] | None:
        if not self.has_capability("QUOTA"):
            return None

        def _quota(conn: imaplib.IMAP4):
            return conn.getquotaroot("INBOX")

        try:
            status, data = await self._call(_quota)
        except ImapError:
            return None
        if status != "OK":
            return None
        for line in data[1] if len(data) > 1 else []:
            match = re.search(rb"STORAGE\s+(\d+)\s+(\d+)", line or b"")
            if match:
                used, limit = int(match.group(1)), int(match.group(2))
                return {
                    "used_kb": used,
                    "limit_kb": limit,
                    "used_percent": round(used * 100 / limit, 1) if limit else None,
                }
        return None

    # --- search --------------------------------------------------------------

    async def search(
        self,
        folder: str | None,
        criteria: list[bytes],
        *,
        limit: int = 25,
        newest_first: bool = True,
    ) -> tuple[list[int], int]:
        """Return ``(uids, total_matches)`` for a search in one folder."""
        raw = await self.resolve_folder(folder)
        args = criteria or [b"ALL"]
        use_sort = self.has_capability("SORT") and newest_first

        def _search(conn: imaplib.IMAP4):
            status, data = conn.select(quote(raw), readonly=True)
            if status != "OK":
                raise ImapError(
                    f"Could not open folder {mutf7.decode(raw)!r}.", detail=_first(data)
                )
            self._selected = (raw, True)
            if use_sort:
                result = conn.uid("SORT", "(REVERSE DATE)", "UTF-8", *args)
                if result[0] == "OK":
                    return result
            return conn.uid("SEARCH", "CHARSET", "UTF-8", *args)

        status, data = await self._call(_search)
        if status != "OK":
            # Some servers reject CHARSET UTF-8; retry in US-ASCII.
            def _retry(conn: imaplib.IMAP4):
                return conn.uid("SEARCH", *args)

            status, data = await self._call(_retry)
            if status != "OK":
                raise ImapError("Search failed.", detail=_first(data))

        uids = [int(u) for u in (data[0] or b"").split()]
        total = len(uids)
        if not use_sort and newest_first:
            uids.reverse()
        return uids[: max(0, limit)], total

    # --- fetch ---------------------------------------------------------------

    async def fetch_summaries(
        self, folder: str | None, uids: list[int]
    ) -> list[dict[str, Any]]:
        """Fetch flags, size, internal date and the headers used for listings."""
        if not uids:
            return []
        raw = await self.resolve_folder(folder)
        uid_set = ",".join(str(u) for u in uids)
        spec = (
            f"(UID FLAGS INTERNALDATE RFC822.SIZE "
            f"BODY.PEEK[HEADER.FIELDS ({SUMMARY_HEADERS})])"
        )

        def _fetch(conn: imaplib.IMAP4):
            status, data = conn.select(quote(raw), readonly=True)
            if status != "OK":
                raise ImapError(
                    f"Could not open folder {mutf7.decode(raw)!r}.", detail=_first(data)
                )
            self._selected = (raw, True)
            return conn.uid("FETCH", uid_set, spec)

        status, data = await self._call(_fetch)
        if status != "OK":
            raise ImapError("Could not fetch messages.", detail=_first(data))

        order = {uid: i for i, uid in enumerate(uids)}
        parsed = [p for p in (_parse_fetch_item(item) for item in data) if p]
        parsed.sort(key=lambda p: order.get(p["uid"], 1_000_000))
        return parsed

    async def fetch_raw(self, folder: str | None, uid: int) -> bytes:
        """Fetch one full message, without marking it read."""
        raw = await self.resolve_folder(folder)

        def _fetch(conn: imaplib.IMAP4):
            status, data = conn.select(quote(raw), readonly=True)
            if status != "OK":
                raise ImapError(
                    f"Could not open folder {mutf7.decode(raw)!r}.", detail=_first(data)
                )
            self._selected = (raw, True)
            return conn.uid("FETCH", str(uid), "(BODY.PEEK[])")

        status, data = await self._call(_fetch)
        if status != "OK":
            raise ImapError(f"Could not fetch message {uid}.", detail=_first(data))
        for item in data:
            if isinstance(item, tuple) and len(item) > 1 and item[1]:
                return item[1]
        raise ImapError(
            f"Message {uid} was not found in {mutf7.decode(raw)!r}. "
            "It may have been moved or deleted."
        )

    # --- full-text index -----------------------------------------------------

    async def folder_uids(self, raw: str) -> tuple[int, list[int]]:
        """``(UIDVALIDITY, every UID)`` of one folder, named by its raw name.

        The index compares this with what it holds: a UID it lacks is new mail,
        a UID it holds that is gone was deleted or moved away. A UIDVALIDITY of
        0 means the server did not say.
        """

        def _uids(conn: imaplib.IMAP4):
            status, data = conn.select(quote(raw), readonly=True)
            if status != "OK":
                raise ImapError(
                    f"Could not open folder {mutf7.decode(raw)!r}.", detail=_first(data)
                )
            self._selected = (raw, True)
            _, validity = conn.response("UIDVALIDITY")
            status, data = conn.uid("SEARCH", "ALL")
            return status, data, validity

        status, data, validity = await self._call(_uids)
        if status != "OK":
            raise ImapError(
                f"Could not list the messages of {mutf7.decode(raw)!r}.", detail=_first(data)
            )
        uidvalidity = 0
        for value in validity or []:
            text = value.decode(errors="replace") if isinstance(value, bytes) else str(value)
            if text.strip().isdigit():
                uidvalidity = int(text.strip())
        return uidvalidity, sorted(int(u) for u in (data[0] or b"").split())

    async def folder_states(self, raws: list[str]) -> dict[str, tuple[int, int, int]]:
        """``{raw: (UIDVALIDITY, UIDNEXT, MESSAGES)}``, from STATUS, nothing selected.

        Unchanged figures mean an unchanged list of messages: none came (the
        next UID is the same), none went (the count is the same). A folder
        the server will not report on is left out.
        """

        def _states(conn: imaplib.IMAP4):
            if conn.state == "SELECTED" and self._selected is not None:
                # STATUS on the selected folder may lag (RFC 3501, 6.3.10), so
                # leave it first. CLOSE only after a read-only selection: on a
                # folder opened for writing it would expunge.
                with contextlib.suppress(imaplib.IMAP4.error):
                    if self._selected[1]:
                        conn.close()
                        self._selected = None
                    elif self._advertises(conn, "UNSELECT"):
                        conn.unselect()
                        self._selected = None
            out: dict[str, tuple[int, int, int]] = {}
            for raw in raws:
                try:
                    status, data = conn.status(quote(raw), "(UIDVALIDITY UIDNEXT MESSAGES)")
                except imaplib.IMAP4.error:
                    continue
                if status != "OK" or not data or not data[0]:
                    continue
                head = data[0]
                text = head.decode(errors="replace") if isinstance(head, bytes) else str(head)
                found = {
                    key: int(match.group(1))
                    for key in ("UIDVALIDITY", "UIDNEXT", "MESSAGES")
                    if (match := re.search(rf"{key}\s+(\d+)", text))
                }
                if len(found) == 3:
                    out[raw] = (found["UIDVALIDITY"], found["UIDNEXT"], found["MESSAGES"])
            return out

        return await self._call(_states)

    async def received_since(self, raw: str, since: date) -> list[float]:
        """When the server received each message of a folder since a day (INTERNALDATE)."""
        day = f"{since.day:02d}-{_MONTHS[since.month - 1]}-{since.year:04d}"

        def _search(conn: imaplib.IMAP4):
            status, data = conn.select(quote(raw), readonly=True)
            if status != "OK":
                raise ImapError(
                    f"Could not open folder {mutf7.decode(raw)!r}.", detail=_first(data)
                )
            self._selected = (raw, True)
            status, data = conn.uid("SEARCH", "SINCE", day)
            if status != "OK":
                raise ImapError(
                    f"Could not search {mutf7.decode(raw)!r} by date.", detail=_first(data)
                )
            uids = sorted(int(u) for u in (data[0] or b"").split() if u.isdigit())
            if not uids:
                return []
            status, data = conn.uid("FETCH", _uid_ranges(uids), "(UID INTERNALDATE)")
            if status != "OK":
                raise ImapError("Could not read when messages arrived.", detail=_first(data))
            return data

        data = await self._call(_search)
        stamps: list[float] = []
        for item in data or []:
            line = item[0] if isinstance(item, tuple) else item
            if not isinstance(line, bytes):
                continue
            match = _INTERNALDATE_RE.search(line)
            stamp = _internaldate(match.group(1)) if match else None
            if stamp is not None:
                stamps.append(stamp)
        return sorted(stamps)

    async def fetch_for_index(
        self, raw: str, uids: list[int], max_bytes: int
    ) -> list[dict[str, Any]]:
        """The first ``max_bytes`` of each message, without marking it read.

        Headers and text parts come first in nearly every message, so a
        partial fetch is enough to index them without downloading attachments.
        """
        if not uids:
            return []
        spec = f"(UID RFC822.SIZE INTERNALDATE BODY.PEEK[]<0.{int(max_bytes)}>)"

        def _fetch(conn: imaplib.IMAP4):
            status, data = conn.select(quote(raw), readonly=True)
            if status != "OK":
                raise ImapError(
                    f"Could not open folder {mutf7.decode(raw)!r}.", detail=_first(data)
                )
            self._selected = (raw, True)
            return conn.uid("FETCH", _uid_set(uids), spec)

        status, data = await self._call(_fetch)
        if status != "OK":
            raise ImapError("Could not fetch messages to index.", detail=_first(data))
        return _parse_index_items(data)

    async def fetch_structures(self, raw: str, uids: list[int]) -> dict[int, Any]:
        """The parsed BODYSTRUCTURE of each message, by UID."""
        if not uids:
            return {}

        def _fetch(conn: imaplib.IMAP4):
            status, data = conn.select(quote(raw), readonly=True)
            if status != "OK":
                raise ImapError(
                    f"Could not open folder {mutf7.decode(raw)!r}.", detail=_first(data)
                )
            self._selected = (raw, True)
            return conn.uid("FETCH", _uid_set(uids), "(UID BODYSTRUCTURE)")

        status, data = await self._call(_fetch)
        if status != "OK":
            raise ImapError("Could not read the structure of messages.", detail=_first(data))
        out: dict[int, Any] = {}
        for entry in bodystructure.parse_fetch(data):
            uid = entry.get("UID")
            if isinstance(uid, bytes) and uid.isdigit() and "BODYSTRUCTURE" in entry:
                out[int(uid)] = entry["BODYSTRUCTURE"]
        return out

    async def arrivals_since(
        self, raw: str, since: date, *, limit: int | None = None, chunk: int = 500
    ) -> tuple[list[dict[str, Any]], int]:
        """What a folder received since a day: ``(newest messages, how many in all)``.

        For each message (the newest ``limit`` when one is given): its UID, when the server
        received it (INTERNALDATE, as a timestamp), its size, flags, envelope
        and MIME structure, as parsed lists. Bodies are not downloaded and
        nothing is marked read.
        """
        day = f"{since.day:02d}-{_MONTHS[since.month - 1]}-{since.year:04d}"

        def _search(conn: imaplib.IMAP4):
            status, data = conn.select(quote(raw), readonly=True)
            if status != "OK":
                raise ImapError(
                    f"Could not open folder {mutf7.decode(raw)!r}.", detail=_first(data)
                )
            self._selected = (raw, True)
            return conn.uid("SEARCH", "SINCE", day)

        status, data = await self._call(_search)
        if status != "OK":
            raise ImapError(
                f"Could not search {mutf7.decode(raw)!r} by date.", detail=_first(data)
            )
        uids = sorted(int(u) for u in (data[0] or b"").split() if u.isdigit())
        total = len(uids)
        if limit is not None:
            uids = uids[-max(0, limit):] if limit else []
        out: list[dict[str, Any]] = []
        for start in range(0, len(uids), max(1, chunk)):
            batch = uids[start : start + chunk]

            def _fetch(conn: imaplib.IMAP4, batch=batch):
                status, data = conn.select(quote(raw), readonly=True)
                if status != "OK":
                    raise ImapError(
                        f"Could not open folder {mutf7.decode(raw)!r}.", detail=_first(data)
                    )
                self._selected = (raw, True)
                return conn.uid(
                    "FETCH", _uid_set(batch),
                    "(UID FLAGS INTERNALDATE RFC822.SIZE ENVELOPE BODYSTRUCTURE)",
                )

            status, data = await self._call(_fetch)
            if status != "OK":
                raise ImapError("Could not read the envelopes of messages.", detail=_first(data))
            for entry in bodystructure.parse_fetch(data):
                uid = entry.get("UID")
                if not (isinstance(uid, bytes) and uid.isdigit()):
                    continue
                size = entry.get("RFC822.SIZE")
                flags = entry.get("FLAGS")
                out.append(
                    {
                        "uid": int(uid),
                        "received": _internaldate(entry.get("INTERNALDATE")),
                        "size": int(size) if isinstance(size, bytes) and size.isdigit() else 0,
                        "flags": [
                            flag.decode("ascii", errors="replace")
                            for flag in (flags if isinstance(flags, list) else [])
                            if isinstance(flag, bytes)
                        ],
                        "envelope": entry.get("ENVELOPE"),
                        "structure": entry.get("BODYSTRUCTURE"),
                    }
                )
        return out, total

    async def message_dates(
        self, raw: str, uids: list[int]
    ) -> dict[int, tuple[str | None, float | None]]:
        """``{uid: (Date header, INTERNALDATE as a timestamp)}`` for some messages.

        Only the Date line of each header is downloaded, and nothing is marked
        read. A message without a Date header gets None for it.
        """
        if not uids:
            return {}

        def _fetch(conn: imaplib.IMAP4):
            status, data = conn.select(quote(raw), readonly=True)
            if status != "OK":
                raise ImapError(
                    f"Could not open folder {mutf7.decode(raw)!r}.", detail=_first(data)
                )
            self._selected = (raw, True)
            return conn.uid(
                "FETCH", _uid_ranges(uids), "(UID INTERNALDATE BODY.PEEK[HEADER.FIELDS (DATE)])"
            )

        status, data = await self._call(_fetch)
        if status != "OK":
            raise ImapError("Could not read the dates of messages.", detail=_first(data))
        return _dates_reply(data)

    async def headers_since(
        self, raw: str, since: date, fields: str, *, limit: int | None = None, chunk: int = 500
    ) -> tuple[list[dict[str, Any]], int]:
        """Some header fields of what a folder received since a day.

        ``(messages, how many in all)``; for each (the newest ``limit`` when
        one is given): its UID, flags, INTERNALDATE (a timestamp) and the raw
        ``fields`` (``"FROM LIST-ID"``). Nothing is marked read.
        """
        day = f"{since.day:02d}-{_MONTHS[since.month - 1]}-{since.year:04d}"

        def _search(conn: imaplib.IMAP4):
            status, data = conn.select(quote(raw), readonly=True)
            if status != "OK":
                raise ImapError(
                    f"Could not open folder {mutf7.decode(raw)!r}.", detail=_first(data)
                )
            self._selected = (raw, True)
            return conn.uid("SEARCH", "SINCE", day)

        status, data = await self._call(_search)
        if status != "OK":
            raise ImapError(
                f"Could not search {mutf7.decode(raw)!r} by date.", detail=_first(data)
            )
        uids = sorted(int(u) for u in (data[0] or b"").split() if u.isdigit())
        total = len(uids)
        if limit is not None:
            uids = uids[-max(0, limit):] if limit else []
        spec = f"(UID FLAGS INTERNALDATE BODY.PEEK[HEADER.FIELDS ({fields})])"
        out: list[dict[str, Any]] = []
        for start in range(0, len(uids), max(1, chunk)):
            batch = uids[start : start + chunk]

            def _fetch(conn: imaplib.IMAP4, batch=batch):
                status, data = conn.select(quote(raw), readonly=True)
                if status != "OK":
                    raise ImapError(
                        f"Could not open folder {mutf7.decode(raw)!r}.", detail=_first(data)
                    )
                self._selected = (raw, True)
                return conn.uid("FETCH", _uid_set(batch), spec)

            status, data = await self._call(_fetch)
            if status != "OK":
                raise ImapError("Could not read the headers of messages.", detail=_first(data))
            out.extend(_parse_index_items(data))
        return out, total

    async def uids_after(self, raw: str, after: int) -> tuple[int, int, list[int]]:
        """``(UIDVALIDITY, UIDNEXT, UIDs above after)`` of one folder.

        Read-only (EXAMINE). When the server's UIDNEXT shows nothing new, no
        search is sent. A 0 means the server did not say.
        """

        def _new(conn: imaplib.IMAP4):
            status, data = conn.select(quote(raw), readonly=True)
            if status != "OK":
                raise ImapError(
                    f"Could not open folder {mutf7.decode(raw)!r}.", detail=_first(data)
                )
            self._selected = (raw, True)
            validity = _number_of(conn.response("UIDVALIDITY")[1])
            following = _number_of(conn.response("UIDNEXT")[1])
            if following and following <= after + 1:
                return validity, following, []
            status, data = conn.uid("SEARCH", "UID", f"{after + 1}:*")
            if status != "OK":
                raise ImapError(
                    f"Could not list the new messages of {mutf7.decode(raw)!r}.",
                    detail=_first(data),
                )
            # "n:*" always names the last message, even when its UID is below n.
            found = sorted(
                int(u) for u in (data[0] or b"").split() if u.isdigit() and int(u) > after
            )
            return validity, following, found

        return await self._call(_new)

    async def fetch_for_rules(
        self, raw: str, uids: list[int], *, body_bytes: int = 0
    ) -> list[dict[str, Any]]:
        """The header, size and flags of each message. Nothing is marked read.

        With ``body_bytes``, the start of each whole message too, under
        ``"whole"``: the blocklists read its links there.
        """
        if not uids:
            return []
        part = f"BODY.PEEK[]<0.{int(body_bytes)}>" if body_bytes > 0 else "BODY.PEEK[HEADER]"

        def _fetch(conn: imaplib.IMAP4):
            status, data = conn.select(quote(raw), readonly=True)
            if status != "OK":
                raise ImapError(
                    f"Could not open folder {mutf7.decode(raw)!r}.", detail=_first(data)
                )
            self._selected = (raw, True)
            return conn.uid("FETCH", _uid_set(uids), f"(UID FLAGS RFC822.SIZE {part})")

        status, data = await self._call(_fetch)
        if status != "OK":
            raise ImapError("Could not read the headers of new messages.", detail=_first(data))
        items = _parse_index_items(data)
        for item in items:
            head = item["raw"]
            if body_bytes > 0:
                item["whole"] = head
            # A server that sent the whole message: keep the header only.
            for end in (b"\r\n\r\n", b"\n\n"):
                if end in head:
                    item["raw"] = head.split(end, 1)[0] + end
                    break
        return items

    async def fetch_header(self, folder: str | None, uid: int) -> bytes:
        """The whole header of one message, without its body. Nothing is marked read."""
        raw = await self.resolve_folder(folder)

        def _fetch(conn: imaplib.IMAP4):
            status, data = conn.select(quote(raw), readonly=True)
            if status != "OK":
                raise ImapError(
                    f"Could not open folder {mutf7.decode(raw)!r}.", detail=_first(data)
                )
            self._selected = (raw, True)
            return conn.uid("FETCH", str(uid), "(UID BODY.PEEK[HEADER])")

        status, data = await self._call(_fetch)
        if status != "OK":
            raise ImapError(f"Could not fetch message {uid}.", detail=_first(data))
        for item in _parse_index_items(data):
            if item["uid"] == uid and item["raw"]:
                head = item["raw"]
                # A server that sent the whole message: keep the header only.
                for end in (b"\r\n\r\n", b"\n\n"):
                    if end in head:
                        return head.split(end, 1)[0] + end
                return head
        raise ImapError(
            f"Message {uid} was not found in {mutf7.decode(raw)!r}. "
            "It may have been moved or deleted."
        )

    async def fetch_sections(
        self, raw: str, uid: int, wanted: dict[str, int | None]
    ) -> dict[str, bytes]:
        """Some parts of one message, as stored (still base64 or quoted-printable).

        ``wanted`` maps a section number to the bytes to read from its start,
        or ``None`` for the whole part. Nothing is marked read.
        """
        items = []
        for section, limit in wanted.items():
            if not re.fullmatch(r"\d+(\.\d+)*", section):
                continue  # only numbers computed from the structure go out
            items.append(
                f"BODY.PEEK[{section}]" + (f"<0.{int(limit)}>" if limit else "")
            )
        if not items:
            return {}
        spec = "(UID " + " ".join(items) + ")"

        def _fetch(conn: imaplib.IMAP4):
            status, data = conn.select(quote(raw), readonly=True)
            if status != "OK":
                raise ImapError(
                    f"Could not open folder {mutf7.decode(raw)!r}.", detail=_first(data)
                )
            self._selected = (raw, True)
            return conn.uid("FETCH", str(int(uid)), spec)

        status, data = await self._call(_fetch)
        if status != "OK":
            raise ImapError(f"Could not fetch the attachments of {uid}.", detail=_first(data))
        out: dict[str, bytes] = {}
        for entry in bodystructure.parse_fetch(data):
            out.update(bodystructure.sections(entry))
        return out

    # --- mutations -----------------------------------------------------------

    def _guard_read_only(self, action: str) -> None:
        if self.account.read_only:
            raise ImapError(
                f"This mailbox is connected read-only, so {action} is not allowed."
            )

    async def store_flags(
        self, folder: str | None, uids: list[int], flags: list[str], *, add: bool = True
    ) -> Outcome:
        """Add or remove flags; reports which UIDs were really there.

        A server answers OK to a STORE on UIDs that do not exist, so the count
        comes from a search in the same selection, not from the request.
        """
        self._guard_read_only("changing flags")
        if not uids:
            return Outcome()
        raw = await self.resolve_folder(folder)
        command = "+FLAGS.SILENT" if add else "-FLAGS.SILENT"
        flag_arg = "(" + " ".join(flags) + ")"
        present: list[int] = []

        def _store(conn: imaplib.IMAP4):
            nonlocal present
            status, data = conn.select(quote(raw), readonly=False)
            if status != "OK":
                raise ImapError(
                    f"Could not open folder {mutf7.decode(raw)!r} for writing.",
                    detail=_first(data),
                )
            self._selected = (raw, False)
            present = _present(conn, uids)
            if not present:
                return "OK", [b""]
            return conn.uid("STORE", _uid_set(present), command, flag_arg)

        status, data = await self._call(_store)
        if status != "OK":
            raise ImapError("Could not update message flags.", detail=_first(data))
        return Outcome(done=present, missing=[u for u in uids if u not in present])

    async def move(
        self, folder: str | None, uids: list[int], destination: str
    ) -> Outcome:
        """Move messages; reports which UIDs moved and how.

        Without MOVE the gateway copies, then flags the originals deleted. With
        UIDPLUS it expunges exactly those; without it, it stops there, because
        the only expunge left would also destroy every other message someone
        flagged deleted in that folder.
        """
        self._guard_read_only("moving messages")
        if not uids:
            return Outcome()
        source = await self.resolve_folder(folder)
        target = await self.resolve_folder(destination)
        present: list[int] = []
        how = "moved"

        def _move(conn: imaplib.IMAP4):
            nonlocal present, how
            # Decided here, not above: before the first command the capability
            # set is empty, and guessing wrong means the destructive fallback.
            can_move = self._advertises(conn, "MOVE")
            status, data = conn.select(quote(source), readonly=False)
            if status != "OK":
                raise ImapError(
                    f"Could not open folder {mutf7.decode(source)!r} for writing.",
                    detail=_first(data),
                )
            self._selected = (source, False)
            present = _present(conn, uids)
            if not present:
                return "OK", [b""]
            uid_set = _uid_set(present)
            if can_move:
                return conn.uid("MOVE", uid_set, quote(target))
            status, data = conn.uid("COPY", uid_set, quote(target))
            if status != "OK":
                return status, data
            conn.uid("STORE", uid_set, "+FLAGS.SILENT", "(\\Deleted)")
            if self._advertises(conn, "UIDPLUS"):
                how = "uids"
                return conn.uid("EXPUNGE", uid_set)
            how = "flagged"
            return status, data

        # Never retried: a COPY that ran before the link dropped would be
        # copied a second time.
        status, data = await self._call(_move, retry=False)
        if status != "OK":
            raise ImapError(
                f"Could not move messages to {destination!r}.", detail=_first(data)
            )
        return Outcome(
            done=present, missing=[u for u in uids if u not in present], how=how
        )

    async def copy(
        self, folder: str | None, uids: list[int], destination: str
    ) -> Outcome:
        """Copy messages to another folder; the originals stay where they are."""
        self._guard_read_only("copying messages")
        if not uids:
            return Outcome()
        source = await self.resolve_folder(folder)
        target = await self.resolve_folder(destination)
        present: list[int] = []

        def _copy(conn: imaplib.IMAP4):
            nonlocal present
            status, data = conn.select(quote(source), readonly=False)
            if status != "OK":
                raise ImapError(
                    f"Could not open folder {mutf7.decode(source)!r} for writing.",
                    detail=_first(data),
                )
            self._selected = (source, False)
            present = _present(conn, uids)
            if not present:
                return "OK", [b""]
            return conn.uid("COPY", _uid_set(present), quote(target))

        # Never retried: a COPY that ran before the link dropped would run twice.
        status, data = await self._call(_copy, retry=False)
        if status != "OK":
            raise ImapError(
                f"Could not copy messages to {destination!r}.", detail=_first(data)
            )
        return Outcome(done=present, missing=[u for u in uids if u not in present])

    async def expunge(
        self,
        folder: str | None,
        uids: list[int] | None = None,
        *,
        allow_folder_wide: bool = True,
    ) -> str:
        """Permanently remove messages flagged ``\\Deleted``.

        With UIDPLUS the expunge is restricted to ``uids``; without it the
        server can only expunge the whole folder, so anything another client
        flagged as deleted goes too. With ``allow_folder_wide=False`` that
        fallback is not taken and the messages stay flagged ("flagged").
        The return value says which happened: "uids", "folder", "flagged" or
        "none".

        An empty ``uids`` list means "these messages", not "every message":
        it expunges nothing. Only ``uids=None`` asks for the folder-wide form.
        """
        self._guard_read_only("expunging messages")
        if uids is not None and not uids:
            return "none"
        raw = await self.resolve_folder(folder)
        uid_set = ",".join(str(u) for u in (uids or []))
        scope = "folder"

        def _expunge(conn: imaplib.IMAP4):
            nonlocal scope
            targeted = bool(uids) and self._advertises(conn, "UIDPLUS")
            scope = "uids" if targeted else "folder"
            if not targeted and uids and not allow_folder_wide:
                scope = "flagged"
                return "OK", [b""]
            status, data = conn.select(quote(raw), readonly=False)
            if status != "OK":
                raise ImapError(
                    f"Could not open folder {mutf7.decode(raw)!r} for writing.",
                    detail=_first(data),
                )
            self._selected = (raw, False)
            if targeted:
                return conn.uid("EXPUNGE", uid_set)
            return conn.expunge()

        status, data = await self._call(_expunge)
        if status != "OK":
            raise ImapError("Could not expunge the folder.", detail=_first(data))
        return scope

    async def append(
        self,
        folder: str,
        message: bytes,
        *,
        flags: str = "",
        when: datetime | None = None,
    ) -> int | None:
        """Store a message in a folder; returns its new UID when the server says.

        A server with UIDPLUS answers ``OK [APPENDUID <validity> <uid>]``, which
        is the only way to name the message that was just written. Without it
        the caller gets ``None`` and has to search for it.
        """
        self._guard_read_only("saving messages")
        raw = await self.resolve_folder(folder)
        stamp = imaplib.Time2Internaldate(when.timestamp() if when else time.time())

        def _append(conn: imaplib.IMAP4):
            return conn.append(quote(raw), flags, stamp, message)

        # Never retried: an APPEND whose reply was lost may already be stored.
        status, data = await self._call(_append, retry=False)
        if status != "OK":
            raise ImapError(
                f"Could not save the message to {mutf7.decode(raw)!r}.",
                detail=_first(data),
            )
        # The folder gained a message, so any cached selection is stale.
        self._selected = None
        match = _APPENDUID_RE.search(_first(data).encode())
        return int(match.group(1)) if match else None


def _quiet_logout(conn: imaplib.IMAP4) -> None:
    try:
        conn.logout()
    except Exception:
        pass


def _number_of(values: Any) -> int:
    """The number in an untagged response code (``[UIDNEXT 42]``), or 0."""
    for value in values or []:
        text = value.decode(errors="replace") if isinstance(value, bytes) else str(value)
        if text.strip().isdigit():
            return int(text.strip())
    return 0


def _first(data: Any) -> str:
    if isinstance(data, (list, tuple)) and data:
        head = data[0]
        if isinstance(head, bytes):
            return head.decode(errors="replace")
        return str(head)
    return str(data)


def _readable(error: Exception) -> str:
    text = str(error)
    if text.startswith("b'") or text.startswith('b"'):
        text = text[2:-1]
    return text


def _parse_fetch_item(item: Any) -> dict[str, Any] | None:
    """Turn one imaplib FETCH response item into a summary dict."""
    if not isinstance(item, tuple) or len(item) < 2:
        return None
    preamble, payload = item[0] or b"", item[1] or b""
    uid_match = _UID_RE.search(preamble)
    if not uid_match:
        return None
    flags_match = _FLAGS_RE.search(preamble)
    size_match = _SIZE_RE.search(preamble)
    date_match = _INTERNALDATE_RE.search(preamble)
    internal_date = None
    if date_match:
        try:
            internal_date = imaplib.Internaldate2tuple(
                b"INTERNALDATE \"" + date_match.group(1) + b"\""
            )
        except Exception:
            internal_date = None
    return {
        "uid": int(uid_match.group(1)),
        "flags": [f.decode(errors="replace") for f in (
            flags_match.group(1).split() if flags_match else []
        )],
        "size": int(size_match.group(1)) if size_match else None,
        "internal_date": (
            datetime.fromtimestamp(time.mktime(internal_date)) if internal_date else None
        ),
        "headers_raw": payload,
    }


def _parse_index_items(data: list[Any]) -> list[dict[str, Any]]:
    """Read ``UID``, ``RFC822.SIZE``, ``INTERNALDATE`` and the body of a FETCH.

    A server may send the attributes after the literal rather than before it,
    and imaplib then hands them over as a separate item: both are read.
    """
    records: list[list[Any]] = []  # [preamble + tail, payload]
    for item in data or []:
        if isinstance(item, tuple) and len(item) > 1:
            records.append([item[0] or b"", item[1] or b""])
        elif isinstance(item, bytes) and records:
            records[-1][0] += b" " + item
    out: list[dict[str, Any]] = []
    for attributes, payload in records:
        uid_match = _UID_RE.search(attributes)
        if not uid_match:
            continue
        size_match = _SIZE_RE.search(attributes)
        date_match = _INTERNALDATE_RE.search(attributes)
        internal_date = None
        if date_match:
            try:
                parsed = imaplib.Internaldate2tuple(
                    b'INTERNALDATE "' + date_match.group(1) + b'"'
                )
                internal_date = time.mktime(parsed) if parsed else None
            except Exception:
                internal_date = None
        flags_match = _FLAGS_RE.search(attributes)
        out.append(
            {
                "uid": int(uid_match.group(1)),
                "size": int(size_match.group(1)) if size_match else len(payload),
                "internal_date": internal_date,
                "flags": [
                    flag.decode(errors="replace")
                    for flag in (flags_match.group(1).split() if flags_match else [])
                ],
                "raw": payload,
            }
        )
    return out
