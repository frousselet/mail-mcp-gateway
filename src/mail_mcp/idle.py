"""Waiting for new mail with IMAP IDLE (RFC 2177), on a connection of its own.

The watcher (:mod:`mail_mcp.watch`) learns that mail arrived the moment the
server says so, instead of asking every few minutes. IDLE holds the
connection: nothing else can run on it while it waits. So each watched
mailbox opens a second connection, used for nothing but waiting on its inbox,
while the regular one does the work.

``imaplib`` (before Python 3.14) has no IDLE, and its reads cannot be given a
deadline: a read that times out leaves its file object unusable. So imaplib
opens and authenticates the connection, then this module reads the socket
itself, a second at a time, which lets a wait end on time and stop when the
gateway stops. Every read and write of one session happens in one worker
thread: a TLS connection must not be used by two threads at once.

The wait is renewed every :data:`IDLE_SECONDS`, well within the 29 minutes
RFC 2177 allows and the few minutes home routers keep a quiet connection.
"""

from __future__ import annotations

import asyncio
import contextlib
import imaplib
import logging
import re
import socket
import ssl
import threading
import time
from concurrent.futures import Executor
from typing import Any

from mail_mcp.accounts import AUTH_XOAUTH2, MailAccount
from mail_mcp.imap_client import ImapClient, ImapError, _quiet_logout
from mail_mcp.xoauth2 import TokenError, access_token_for

logger = logging.getLogger("mail-mcp.idle")

IDLE_SECONDS = 9 * 60
STEP_SECONDS = 1.0  # how long one read waits before looking whether to stop
ANSWER_SECONDS = 30.0  # for the server to answer IDLE or DONE
MAX_LINE = 1024 * 1024
_ANNOUNCES = re.compile(rb"^\*\s+\d+\s+(EXISTS|RECENT)\b", re.IGNORECASE)
_LITERAL = re.compile(rb"\{(\d+)\+?\}$")


class IdleSession:
    """One connection that waits on a mailbox's inbox."""

    def __init__(self, account: MailAccount, executor: Executor):
        self.account = account
        self._executor = executor
        self._conn: imaplib.IMAP4 | None = None
        self._sock: socket.socket | None = None
        self._buffer = b""
        self._tags = 0
        self._stop = threading.Event()
        self._broken = False

    # --- life cycle -----------------------------------------------------------

    async def open(self) -> bool:
        """Connect, sign in and open the inbox; False if the server has no IDLE."""
        token = None
        if self.account.auth == AUTH_XOAUTH2:
            try:
                token = await access_token_for(
                    provider=self.account.oauth_provider,
                    refresh_token=self.account.secret,
                    client_id=self.account.oauth_client_id,
                    client_secret=self.account.oauth_client_secret,
                    tenant=self.account.oauth_tenant,
                )
            except TokenError as e:
                raise ImapError("OAuth token refresh failed.", detail=str(e)) from e
        return await self._run(self._open, token)

    def _open(self, token: str | None) -> bool:
        helper = ImapClient(self.account)
        conn = helper._connect_sync()
        try:
            helper._login_sync(conn, token)
            status, data = conn.capability()
            words = b" ".join(d for d in data if isinstance(d, bytes)).upper().split()
            if status != "OK" or b"IDLE" not in words:
                _quiet_logout(conn)
                return False
            status, data = conn.select("INBOX", readonly=True)
            if status != "OK":
                raise ImapError("Could not open the inbox to wait for mail.", detail=str(data))
        except BaseException:
            _quiet_logout(conn)
            raise
        self._conn = conn
        self._sock = conn.sock
        self._sock.settimeout(STEP_SECONDS)
        return True

    async def close(self) -> None:
        self._stop.set()
        conn, self._conn, self._sock = self._conn, None, None
        if conn is None:
            return
        await asyncio.to_thread(self._shut, conn, not self._broken)

    @staticmethod
    def _shut(conn: imaplib.IMAP4, polite: bool) -> None:
        sock = conn.sock
        with contextlib.suppress(OSError, ValueError):
            if polite:
                sock.settimeout(5)
                sock.sendall(b"Z0 LOGOUT\r\n")
        with contextlib.suppress(OSError, ValueError):
            sock.shutdown(socket.SHUT_RDWR)
        with contextlib.suppress(OSError, ValueError):
            sock.close()
        with contextlib.suppress(OSError, ValueError):
            conn.file.close()

    # --- waiting --------------------------------------------------------------

    async def wait(self, seconds: float = IDLE_SECONDS) -> bool:
        """Wait up to ``seconds``; True as soon as the server announces mail."""
        if self._sock is None:
            raise ImapError("The connection that waits for mail is closed.")
        self._stop.clear()
        return await self._run(self._wait, seconds)

    async def _run(self, fn, *args: Any) -> Any:
        """Run ``fn`` in the session's thread; a cancelled caller stops it first."""
        loop = asyncio.get_running_loop()
        future = loop.run_in_executor(self._executor, fn, *args)
        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            self._stop.set()
            while not future.done():
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await asyncio.shield(future)
            if not future.cancelled():
                future.exception()
            raise

    def _wait(self, seconds: float) -> bool:
        tag = self._tag()
        self._send(tag + b" IDLE\r\n")
        changed = False
        limit = time.monotonic() + ANSWER_SECONDS
        while True:
            line = self._line(limit)
            if line is None:
                return self._gave_up("IDLE")
            if line.startswith(b"+"):
                break
            if line.startswith(tag + b" "):
                raise ImapError("The IMAP server refused to wait for mail (IDLE).",
                                detail=line.decode(errors="replace"))
            changed |= self._news(line)
        limit = time.monotonic() + max(0.0, seconds)
        while not changed:
            line = self._line(limit)
            if line is None:
                break
            changed |= self._news(line)
        if self._stop.is_set():
            self._broken = True
            return changed
        self._send(b"DONE\r\n")
        limit = time.monotonic() + ANSWER_SECONDS
        while True:
            line = self._line(limit)
            if line is None:
                return self._gave_up("DONE")
            if line.startswith(tag + b" "):
                if not line[len(tag) + 1 :].upper().startswith(b"OK"):
                    raise ImapError("The IMAP server ended the wait with an error.",
                                    detail=line.decode(errors="replace"))
                return changed
            changed |= self._news(line)

    def _gave_up(self, command: str) -> bool:
        self._broken = True
        if self._stop.is_set():
            return False
        raise ImapError(f"The IMAP server did not answer {command} in time.")

    def _news(self, line: bytes) -> bool:
        if line[:5].upper() == b"* BYE":
            self._broken = True
            raise ImapError("The IMAP server closed the connection that waits for mail.",
                            detail=line.decode(errors="replace"))
        return bool(_ANNOUNCES.match(line))

    # --- the socket -----------------------------------------------------------

    def _tag(self) -> bytes:
        self._tags += 1
        return b"W%d" % self._tags

    def _send(self, data: bytes) -> None:
        sock = self._sock
        if sock is None:
            raise ImapError("The connection that waits for mail is closed.")
        try:
            sock.settimeout(ANSWER_SECONDS)
            sock.sendall(data)
        except OSError as e:
            self._broken = True
            raise ImapError("Lost the connection that waits for mail.", detail=str(e)) from e
        finally:
            with contextlib.suppress(OSError):
                sock.settimeout(STEP_SECONDS)

    def _line(self, limit: float) -> bytes | None:
        """The next response line, literals included; None at ``limit`` or on stop."""
        line = self._raw_line(limit)
        while line is not None:
            literal = _LITERAL.search(line)
            if literal is None:
                return line
            if not self._fill(int(literal.group(1)), limit):
                return None
            size = int(literal.group(1))
            self._buffer = self._buffer[size:]
            rest = self._raw_line(limit)
            if rest is None:
                return None
            line = line[: literal.start()] + b"<literal>" + rest
        return None

    def _raw_line(self, limit: float) -> bytes | None:
        while b"\r\n" not in self._buffer:
            if not self._read(limit):
                return None
            if len(self._buffer) > MAX_LINE:
                self._broken = True
                raise ImapError("The IMAP server sent a line too long to read.")
        line, _, self._buffer = self._buffer.partition(b"\r\n")
        return line

    def _fill(self, size: int, limit: float) -> bool:
        if size > MAX_LINE:
            self._broken = True
            raise ImapError("The IMAP server sent more than a notification holds.")
        while len(self._buffer) < size:
            if not self._read(limit):
                return False
        return True

    def _read(self, limit: float) -> bool:
        """Read what arrived; False once ``limit`` passed or stop was asked."""
        sock = self._sock
        while True:
            if self._stop.is_set() or time.monotonic() >= limit or sock is None:
                return False
            try:
                chunk = sock.recv(65536)
            except (TimeoutError, ssl.SSLWantReadError):
                continue
            except OSError as e:
                self._broken = True
                raise ImapError("Lost the connection that waits for mail.", detail=str(e)) from e
            if not chunk:
                self._broken = True
                raise ImapError("The IMAP server closed the connection that waits for mail.")
            self._buffer += chunk
            return True
