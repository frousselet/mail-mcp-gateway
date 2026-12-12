"""The SMB client: what the gateway does on a file share.

It speaks SMB 2 and 3 through smbprotocol (pure Python), always signed and
always encrypted (SMB 3): a server that cannot encrypt is refused, as a mail
server without TLS is. It signs in with NTLM, the username and password of
the share account.

Where it connects: only to an address of a server the administrator listed
(:func:`mail_mcp.netguard.smb_addresses`), resolved once. smbprotocol follows
DFS referrals to other servers by itself, and keeps them in a cache shared by
the whole process; here every connection goes through a cache that refuses
any server but the checked address (:class:`_PinnedConnections`), and
referrals are never kept (:func:`_no_referrals`). Each share account has its
own connections, so two users never share an SMB session.

smbprotocol blocks: every call runs in a worker thread, one at a time for a
given share, within the account's timeout. A server that stops answering
loses its connection, and the next call opens a new one.

Exclusions (:meth:`mail_mcp.shares.ShareAccount.excluded`): the client
never lists, reads, writes, moves or deletes an excluded path, nor anything
in a folder that holds a :data:`mail_mcp.shares.MARKER` file. Every tool and
the index go through it, so none of them sees those files. Whether a folder
holds the marker is asked of the server and kept :data:`MARKER_SECONDS`.

The work itself is done by a *backend*, so that the tests can run the same
client on a folder of the disk (:class:`LocalBackend`); the gateway always
uses :class:`SmbBackend`.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import fnmatch
import logging
import os
import secrets
import threading
import time
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mail_mcp import netguard
from mail_mcp.shares import (
    MARKER,
    WEBDAV,
    ShareAccount,
    SharePathError,
    clean_path,
    join,
)

logger = logging.getLogger("mail-mcp.smb")

# FILE_ATTRIBUTE_* (MS-FSCC 2.6).
ATTR_HIDDEN = 0x2
ATTR_DIRECTORY = 0x10
ATTR_REPARSE_POINT = 0x400

# How long find_files walks the folders before it answers with what it found.
FIND_SECONDS = 60.0


# How long the answer "this folder holds the marker, or not" is kept.
MARKER_SECONDS = 60.0
# How many such answers a client keeps at most.
MARKER_CACHE = 20_000

# What a file or folder that is not there gives, whatever the protocol.
NOT_FOUND = "There is no such file or folder in the share."
# What a path through a file gives.
NOT_A_FOLDER = "That is a file, not a folder."


class SmbError(Exception):
    """A failure to show the agent: ``message`` for it, ``detail`` for the log."""

    def __init__(self, message: str, detail: str = "", account_id: str = ""):
        super().__init__(message)
        self.message = message
        self.detail = detail
        self.account_id = account_id

    def __str__(self) -> str:
        return self.message


class Excluded(SmbError):
    """A path the share's exclusions hide: to the index, as if not there."""


def missing(error: BaseException) -> bool:
    """True when the error says the file or folder is not there, or is
    excluded (the index then forgets it)."""
    return isinstance(error, Excluded) or (
        isinstance(error, SmbError) and error.message == NOT_FOUND
    )


@dataclass
class FileInfo:
    """One file or folder, as the agent sees it."""

    path: str  # inside the share's folder, "/" between names
    name: str
    is_dir: bool
    size: int = 0
    modified: datetime | None = None
    hidden: bool = False
    link: bool = False  # a reparse point (a link): never followed


def _fold(text: str) -> str:
    """Case and accents set aside, for matching names."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def _pattern_matches(name: str, pattern: str) -> bool:
    """``pattern`` (``*`` and ``?``) on a name, case set aside, as the
    servers match it."""
    return fnmatch.fnmatchcase(name.casefold(), pattern.casefold())


class NameMatcher:
    """Does a file name match what the agent looks for?

    With ``*`` or ``?``, a pattern on the whole name (``*.pdf``); otherwise
    every word must be in the name. Case and accents never count.
    """

    def __init__(self, query: str):
        self.query = query.strip()
        folded = _fold(self.query)
        self.pattern = folded if any(c in folded for c in "*?[") else ""
        self.words = [] if self.pattern else folded.split()

    def __call__(self, name: str) -> bool:
        folded = _fold(name)
        if self.pattern:
            return fnmatch.fnmatchcase(folded, self.pattern)
        return all(word in folded for word in self.words)


# ---------------------------------------------------------------------------
# Backends: blocking, called in a worker thread
# ---------------------------------------------------------------------------


class Backend:
    """The operations of a share, by folder names inside its folder."""

    def check(self) -> dict[str, Any]:
        raise NotImplementedError

    def list_dir(self, names: list[str], pattern: str = "*") -> list[FileInfo]:
        raise NotImplementedError

    def stat(self, names: list[str]) -> FileInfo:
        raise NotImplementedError

    def read(self, names: list[str], limit: int) -> bytes:
        """At most ``limit`` bytes of a file, from its start."""
        raise NotImplementedError

    def write_new(self, names: list[str], data: bytes) -> None:
        """Create a file; never replace one."""
        raise NotImplementedError

    def replace(self, source: list[str], target: list[str]) -> None:
        """Put the file ``source`` in place of the file ``target``."""
        raise NotImplementedError

    def make_dir(self, names: list[str]) -> None:
        """Create a folder; fail if anything of that name is there."""
        raise NotImplementedError

    def move(self, source: list[str], target: list[str]) -> None:
        """Rename or move, inside the share; never over something there."""
        raise NotImplementedError

    def remove(self, names: list[str], is_dir: bool) -> None:
        """Delete a file, a link, or an empty folder."""
        raise NotImplementedError

    def space(self) -> tuple[int, int] | None:
        """The size of the disk the share is on and what is free on it, in
        bytes, as the server tells them; None when it does not."""
        return None

    def close(self) -> None:
        pass

    def abort(self) -> None:
        """Drop the connection from another thread (a call that hangs)."""
        self.close()


def _status(error: BaseException) -> int:
    """The NT status an smbprotocol error carries, or 0."""
    status = getattr(error, "ntstatus", None)
    if status is None:
        try:
            status = getattr(error, "status", None)
        except Exception:  # SMBResponseException reads it from the header
            status = None
    return int(status or 0)


# NT status codes (MS-ERREF 2.3.1) and what the agent is told.
_STATUS_MESSAGES = {
    0xC000006D: "The file server {host} refused the username or the password.",  # LOGON_FAILURE
    0xC000006A: "The file server {host} refused the username or the password.",  # WRONG_PASSWORD
    0xC0000072: "The account {username} is disabled on {host}.",  # ACCOUNT_DISABLED
    0xC0000234: "The account {username} is locked out on {host}.",  # ACCOUNT_LOCKED_OUT
    0xC0000071: "The password of {username} on {host} has expired.",  # PASSWORD_EXPIRED
    0xC00000CC: "{host} has no share named {share!r}.",  # BAD_NETWORK_NAME
    0xC0000022: "The file server refused this to {username} (access denied).",  # ACCESS_DENIED
    0xC0000061: "The file server refused this to {username} (access denied).",
    0xC0000034: NOT_FOUND,  # OBJECT_NAME_NOT_FOUND
    0xC000003A: NOT_FOUND,  # OBJECT_PATH_NOT_FOUND
    0xC000000F: NOT_FOUND,  # NO_SUCH_FILE
    0xC0000225: NOT_FOUND,  # NOT_FOUND
    0xC0000035: "A file or folder of that name is already there.",  # OBJECT_NAME_COLLISION
    0xC00000BA: "That is a folder, not a file.",  # FILE_IS_A_DIRECTORY
    0xC0000103: NOT_A_FOLDER,  # NOT_A_DIRECTORY
    0xC0000043: "Another program holds that file open.",  # SHARING_VIOLATION
    0xC0000101: "That folder is not empty.",  # DIRECTORY_NOT_EMPTY
    0xC0000033: "The file server does not accept that name.",  # OBJECT_NAME_INVALID
    0xC000007F: "The share is full.",  # DISK_FULL
    0xC0000056: "That file is being deleted.",  # DELETE_PENDING
    0xC0000121: "The file server does not let that be deleted.",  # CANNOT_DELETE
    0xC00000D4: "The file server cannot move that from one of its disks to another.",
    # NOT_SAME_DEVICE
}
# The sign-in was refused: LOGON_FAILURE, WRONG_PASSWORD, PASSWORD_EXPIRED.
_REFUSED = {0xC000006D, 0xC000006A, 0xC0000071}
# The server dropped the session: the next call signs in again.
_SESSION_GONE = {0xC0000203, 0xC00000C9}  # USER_SESSION_DELETED, NETWORK_NAME_DELETED


def _when(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, int | float) and value > 0:
        return datetime.fromtimestamp(value, tz=UTC)
    return None


class _PinnedConnections(dict):
    """smbprotocol's connection cache, for one share account: it refuses any
    server but the address that was checked.

    smbprotocol looks a server up in the cache before it connects to it, for
    the server of the path and for any server a DFS referral names. A server
    other than the checked one stops there, before any connection is made.
    """

    def __init__(self) -> None:
        super().__init__()
        self.allowed: set[str] = set()

    def get(self, key, default=None):
        if key not in self.allowed:
            raise SmbError(
                "The file server pointed to another server (a DFS referral), and the "
                "gateway only opens the server it was given.",
                detail=f"refused connection key {key}",
            )
        return super().get(key, default)


def _no_referrals() -> None:
    """Never keep a DFS referral: smbprotocol keeps them for the whole process
    (any user's paths), and follows them to other servers."""
    from smbclient import ClientConfig

    config = ClientConfig(skip_dfs=True)
    config.cache_referral = lambda referral: None


class SmbBackend(Backend):
    """A share over SMB, through smbprotocol's ``smbclient`` functions."""

    def __init__(self, account: ShareAccount):
        self.account = account
        self._connections = _PinnedConnections()
        self._server = ""  # the checked address this backend connects to

    # --- connection ---

    def _kwargs(self) -> dict[str, Any]:
        return {
            "username": self.account.username,
            "password": self.account.secret,
            "port": self.account.port,
            "encrypt": True,
            "connection_timeout": self.account.timeout,
            "connection_cache": self._connections,
            "auth_protocol": "ntlm",
        }

    def _connect(self) -> str:
        import smbclient

        if self._server:
            return self._server
        _no_referrals()
        try:
            addresses = netguard.smb_addresses(self.account.host, self.account.port)
        except netguard.TargetError as e:
            raise SmbError(str(e)) from e
        except OSError as e:
            raise SmbError(
                f"The file server {self.account.host} cannot be found: {e}.") from e
        errors: list[Exception] = []
        for address in addresses:
            key = f"{address.lower()}:{self.account.port}"
            self._connections.allowed = {key}
            try:
                smbclient.register_session(address, **self._kwargs())
            except Exception as e:
                errors.append(e)
                self._drop()
                continue
            self._server = address
            return address
        self._connections.allowed = set()
        raise self._error(errors[0] if errors else OSError("no address"), during="connect")

    def _drop(self) -> None:
        import smbclient

        with contextlib.suppress(Exception):
            smbclient.reset_connection_cache(
                fail_on_error=False, connection_cache=self._connections
            )
        self._connections.clear()

    def close(self) -> None:
        self._drop()
        self._server = ""
        self._connections.allowed = set()

    def _unc(self, names: list[str]) -> str:
        server = self._connect()
        parts = [server, self.account.share, *self.account.folder_names(), *names]
        return "\\\\" + "\\".join(parts)

    def _call(self, during: str, function, *args, **kwargs):
        """Run one smbclient call, once more on a fresh connection if the old
        one was closed under it (the server restarted, an idle timeout)."""
        from smbprotocol.exceptions import SMBConnectionClosed

        try:
            return function(*args, **kwargs)
        except SmbError:
            raise
        except SMBConnectionClosed:
            server = self._server
            self.close()
            if self._connect() != server:  # the path names the old address
                raise SmbError(
                    f"The connection to {self.account.host} was lost; try again."
                ) from None
        except Exception as e:
            if _status(e) in _SESSION_GONE or (
                isinstance(e, ValueError) and "Failed to connect" in str(e)
            ):
                self.close()
            raise self._error(e, during=during) from e
        try:
            return function(*args, **kwargs)
        except SmbError:
            raise
        except Exception as e:
            self.close()
            raise self._error(e, during=during) from e

    def _error(self, error: Exception, *, during: str) -> SmbError:
        """What went wrong, in words for the agent; the library's text goes to
        the detail (the log)."""
        from smbprotocol.exceptions import SMBAuthenticationError, SMBException

        account = self.account
        detail = f"{type(error).__name__}: {error}"
        status = _status(error)
        message = _STATUS_MESSAGES.get(status, "")
        if message:
            message = message.format(
                host=account.host, share=account.share, username=account.username
            )
        elif isinstance(error, SMBAuthenticationError):
            message = f"The file server {account.host} refused the username or the password."
        elif isinstance(error, SMBException) and "encrypt" in str(error).lower():
            message = (
                f"The file server {account.host} cannot encrypt the connection (SMB 3), "
                "and the gateway does not open a share in the clear."
            )
        elif isinstance(error, ValueError) and "Failed to connect" in str(error):
            message = f"Cannot connect to the file server at {account.host}:{account.port}."
        elif isinstance(error, SMBException | OSError):
            message = f"The file server {account.host} answered with an error during {during}."
        else:
            message = f"Unexpected error during {during} on {account.host}."
        # Only a refused sign-in names the account: the agent's client may then
        # show the user a link to enter the password again.
        refused = status in _REFUSED or isinstance(error, SMBAuthenticationError)
        return SmbError(message, detail=detail, account_id=account.account_id if refused else "")

    # --- operations ---

    def check(self) -> dict[str, Any]:
        try:
            entries = self.list_dir([])
        except SmbError as e:
            if e.message != _STATUS_MESSAGES[0xC0000034]:
                raise
            # A missing share answers as a missing path once smbprotocol has
            # asked the server for a DFS referral: say what was looked for.
            where = f" (or no folder {self.account.folder!r} in it)" if self.account.folder else ""
            raise SmbError(
                f"{self.account.host} has no share named {self.account.share!r}{where}.",
                detail=e.detail,
            ) from e
        return {"server": self._server, "items": len(entries)}

    def list_dir(self, names: list[str], pattern: str = "*") -> list[FileInfo]:
        import smbclient

        unc = self._unc(names)

        def scan() -> list[FileInfo]:
            found: list[FileInfo] = []
            with smbclient.scandir(unc, search_pattern=pattern or "*", **self._kwargs()) as it:
                for entry in it:
                    info = entry.smb_info
                    attributes = int(info.file_attributes)
                    found.append(FileInfo(
                        path=join([*names, entry.name]),
                        name=entry.name,
                        is_dir=bool(attributes & ATTR_DIRECTORY),
                        size=int(info.end_of_file),
                        modified=_when(info.last_write_time),
                        hidden=bool(attributes & ATTR_HIDDEN),
                        link=bool(attributes & ATTR_REPARSE_POINT),
                    ))
            return found

        return self._call("the listing", scan)

    def stat(self, names: list[str]) -> FileInfo:
        import smbclient

        unc = self._unc(names)
        result = self._call(
            "the lookup", smbclient.stat, unc, follow_symlinks=False, **self._kwargs()
        )
        attributes = int(getattr(result, "st_file_attributes", 0) or 0)
        return FileInfo(
            path=join(names),
            name=names[-1] if names else "",
            is_dir=bool(attributes & ATTR_DIRECTORY),
            size=int(result.st_size),
            modified=_when(result.st_mtime),
            hidden=bool(attributes & ATTR_HIDDEN),
            link=bool(attributes & ATTR_REPARSE_POINT),
        )

    def read(self, names: list[str], limit: int) -> bytes:
        import smbclient

        unc = self._unc(names)

        def read() -> bytes:
            with smbclient.open_file(
                unc, mode="rb", share_access="r", buffering=0, **self._kwargs()
            ) as handle:
                chunks: list[bytes] = []
                left = limit
                while left > 0:
                    chunk = handle.read(left)
                    if not chunk:
                        break
                    chunks.append(chunk)
                    left -= len(chunk)
                return b"".join(chunks)

        return self._call("the reading", read)

    def write_new(self, names: list[str], data: bytes) -> None:
        import smbclient

        unc = self._unc(names)

        def write() -> None:
            with smbclient.open_file(unc, mode="xb", buffering=0, **self._kwargs()) as handle:
                view = memoryview(data)
                while view:
                    written = handle.write(view)
                    view = view[written:]

        self._call("the writing", write)

    def replace(self, source: list[str], target: list[str]) -> None:
        import smbclient

        self._call("the replacing", smbclient.replace, self._unc(source), self._unc(target),
                   **self._kwargs())

    def make_dir(self, names: list[str]) -> None:
        import smbclient

        self._call("the folder creation", smbclient.mkdir, self._unc(names), **self._kwargs())

    def move(self, source: list[str], target: list[str]) -> None:
        import smbclient

        self._call("the move", smbclient.rename, self._unc(source), self._unc(target),
                   **self._kwargs())

    def remove(self, names: list[str], is_dir: bool) -> None:
        import smbclient

        # Both open the name itself, a link included, never what it points to.
        function = smbclient.rmdir if is_dir else smbclient.remove
        self._call("the deletion", function, self._unc(names), **self._kwargs())

    def space(self) -> tuple[int, int] | None:
        import smbclient

        unc = self._unc([])
        try:
            volume = self._call("the disk size", smbclient.stat_volume, unc, **self._kwargs())
        except SmbError as e:
            logger.info("No disk size from %s: %s", self.account.host, e.detail or e)
            return None
        total = int(volume.total_size)
        return (total, min(total, int(volume.caller_available_size))) if total > 0 else None


# What the server says happened to a path, as the change notifications name it
# ([MS-FSCC] 2.7.1). ADDED: a file or folder appeared (created, moved or
# renamed there); REMOVED: it went (deleted, moved or renamed away); MODIFIED:
# its content or size changed.
ADDED = "added"
REMOVED = "removed"
MODIFIED = "modified"
_ACTIONS = {
    0x1: ADDED, 0x2: REMOVED, 0x3: MODIFIED, 0x4: REMOVED, 0x5: ADDED, 0x9: REMOVED,
}


class SmbWatch:
    """The changes of a share as its server tells them (SMB2 CHANGE_NOTIFY on
    the share's folder and every folder under it), on a connection of its
    own: the requests of the agent never wait behind it.

    Blocking calls, for a worker thread. :meth:`wait` gives ``[(action,
    path)]``, or ``None`` when the server lost count (too many changes at
    once): then the share must be listed again.
    """

    # Names, sizes and dates: what the index keeps of a file.
    FILTER = 0x1 | 0x2 | 0x8 | 0x10  # FILE_NAME, DIR_NAME, SIZE, LAST_WRITE

    def __init__(self, account: ShareAccount):
        self.account = account
        self._backend = SmbBackend(account)
        self._dir: Any = None
        self._watcher: Any = None

    def open(self) -> None:
        from smbclient._io import SMBDirectoryIO
        from smbprotocol.open import DirectoryAccessMask

        backend = self._backend

        def opened() -> Any:
            folder = SMBDirectoryIO(
                backend._unc([]), mode="r", share_access="rwd",
                desired_access=(
                    DirectoryAccessMask.FILE_LIST_DIRECTORY | DirectoryAccessMask.SYNCHRONIZE
                ),
                **backend._kwargs(),
            )
            folder.open()
            return folder

        self._dir = backend._call("watching the share", opened)

    def wait(self, timeout: float) -> list[tuple[str, str]] | bool | None:
        """The next changes; False when there were none for ``timeout`` seconds."""
        from smbprotocol.change_notify import ChangeNotifyFlags, FileSystemWatcher

        if self._dir is None:
            raise SmbError("The share is not watched.")
        if self._watcher is None:
            self._watcher = FileSystemWatcher(self._dir.fd)
            self._watcher.start(self.FILTER, flags=ChangeNotifyFlags.SMB2_WATCH_TREE)
        if not self._watcher.response_event.wait(timeout):
            return False
        watcher, self._watcher = self._watcher, None
        try:
            result = watcher.result
        except Exception as e:
            raise self._backend._error(e, during="watching the share") from e
        if not result:  # the server lost count, or the request was cancelled
            return None
        changes = []
        for entry in result:
            action = _ACTIONS.get(entry["action"].get_value())
            name = entry["file_name"].get_value()
            if action and name:
                changes.append((action, name.replace("\\", "/").strip("/")))
        return changes

    def close(self) -> None:
        watcher, self._watcher = self._watcher, None
        if watcher is not None:
            with contextlib.suppress(Exception):
                watcher.cancel()
        folder, self._dir = self._dir, None
        if folder is not None:
            with contextlib.suppress(Exception):
                folder.close()
        self._backend.close()


class LocalBackend(Backend):
    """A folder of the disk standing for a share: for the tests only."""

    def __init__(self, root: str | Path, account: ShareAccount | None = None):
        self.root = Path(root)
        self.account = account
        self.calls: list[str] = []

    def _path(self, names: list[str]) -> Path:
        folder = self.account.folder_names() if self.account else []
        return self.root.joinpath(*folder, *names)

    def _info(self, path: Path, names: list[str]) -> FileInfo:
        stat = path.lstat()
        return FileInfo(
            path=join(names), name=names[-1] if names else "",
            is_dir=path.is_dir() and not path.is_symlink(), size=stat.st_size,
            modified=datetime.fromtimestamp(stat.st_mtime, tz=UTC),
            hidden=(names[-1] if names else "").startswith("."), link=path.is_symlink(),
        )

    def _fail(self, error: OSError) -> SmbError:
        if isinstance(error, FileNotFoundError):
            return SmbError(NOT_FOUND)
        if isinstance(error, FileExistsError):
            return SmbError("A file or folder of that name is already there.")
        if isinstance(error, IsADirectoryError):
            return SmbError("That is a folder, not a file.")
        if isinstance(error, NotADirectoryError):
            return SmbError(NOT_A_FOLDER)
        if error.errno == errno.ENOTEMPTY:
            return SmbError("That folder is not empty.")
        return SmbError(f"Error: {error}")

    def check(self) -> dict[str, Any]:
        return {"server": "local", "items": len(self.list_dir([]))}

    def space(self) -> tuple[int, int] | None:
        import shutil

        usage = shutil.disk_usage(self._path([]))
        return usage.total, usage.free

    def list_dir(self, names: list[str], pattern: str = "*") -> list[FileInfo]:
        self.calls.append("list:" + join(names))
        try:
            entries = sorted(self._path(names).iterdir())
        except OSError as e:
            raise self._fail(e) from e
        return [
            self._info(entry, [*names, entry.name]) for entry in entries
            if fnmatch.fnmatch(entry.name.lower(), (pattern or "*").lower())
        ]

    def stat(self, names: list[str]) -> FileInfo:
        try:
            return self._info(self._path(names), names)
        except OSError as e:
            raise self._fail(e) from e

    def read(self, names: list[str], limit: int) -> bytes:
        try:
            with self._path(names).open("rb") as handle:
                return handle.read(limit)
        except OSError as e:
            raise self._fail(e) from e

    def write_new(self, names: list[str], data: bytes) -> None:
        try:
            with self._path(names).open("xb") as handle:
                handle.write(data)
        except OSError as e:
            raise self._fail(e) from e

    def replace(self, source: list[str], target: list[str]) -> None:
        try:
            if self._path(target).is_dir():
                raise IsADirectoryError(str(target))
            os.replace(self._path(source), self._path(target))
        except OSError as e:
            raise self._fail(e) from e

    def make_dir(self, names: list[str]) -> None:
        try:
            self._path(names).mkdir()
        except OSError as e:
            raise self._fail(e) from e

    def move(self, source: list[str], target: list[str]) -> None:
        try:
            if self._path(target).exists() or self._path(target).is_symlink():
                raise FileExistsError(str(target))
            self._path(source).rename(self._path(target))
        except OSError as e:
            raise self._fail(e) from e

    def remove(self, names: list[str], is_dir: bool) -> None:
        try:
            if is_dir:
                self._path(names).rmdir()
            else:
                self._path(names).unlink()
        except OSError as e:
            raise self._fail(e) from e


# ---------------------------------------------------------------------------
# The client the tools use
# ---------------------------------------------------------------------------


class SmbClient:
    """One share account's client, SMB or WebDAV (the backend): calls in turn,
    in a worker thread."""

    def __init__(self, account: ShareAccount, *, backend: Backend | None = None):
        self.account = account
        if backend is None and account.protocol == WEBDAV:
            from mail_mcp.webdav_client import WebDavBackend

            backend = WebDavBackend(account)
        self._backend = backend or SmbBackend(account)
        self._lock = asyncio.Lock()
        self._thread_lock = threading.Lock()
        self._last_used = 0.0
        # Folder (names folded) -> (holds the marker, when that was asked).
        self._markers: dict[tuple[str, ...], tuple[bool, float]] = {}

    def _clean(self, path: str | None) -> list[str]:
        try:
            return clean_path(path)
        except SharePathError as e:
            raise SmbError(str(e)) from e

    async def _names(self, path: str | None) -> list[str]:
        """The names of ``path``, once it is known not to be excluded."""
        names = self._clean(path)
        await self._allow(names)
        return names

    def _refuse(self, names: list[str]) -> Excluded:
        return Excluded(f"{join(names)} is excluded from the share in the gateway.")

    async def _allow(self, names: list[str]) -> None:
        """Raise :class:`Excluded` if a pattern excludes ``names``, or if the
        share's folder or a folder on the way holds the marker."""
        if self.account.excluded(names):
            raise self._refuse(names)
        for depth in range(len(names) + 1):
            if await self._marked(names[:depth]):
                raise self._refuse(names)

    async def _marked(self, folder: list[str]) -> bool:
        """Whether ``folder`` holds a :data:`MARKER` file (asked of the server
        at most every :data:`MARKER_SECONDS`). A file, or a path not there,
        holds none; any other failure is raised, so that nothing is shown
        that the server could not be asked about."""
        key = tuple(name.casefold() for name in folder)
        now = time.monotonic()
        known = self._markers.get(key)
        if known is not None and now - known[1] < MARKER_SECONDS:
            return known[0]
        try:
            await self._run(self._backend.stat, [*folder, MARKER])
            marked = True
        except SmbError as e:
            if not (missing(e) or e.message == NOT_A_FOLDER):
                raise
            marked = False
        self._remember(folder, marked)
        return marked

    def _remember(self, folder: list[str], marked: bool) -> None:
        if len(self._markers) >= MARKER_CACHE:
            self._markers.clear()
        self._markers[tuple(name.casefold() for name in folder)] = (marked, time.monotonic())

    def forget_markers(self) -> None:
        """A marker was added or removed: ask the server again."""
        self._markers.clear()

    async def _run(self, function, *args, timeout: float | None = None):
        async with self._lock:
            self._last_used = time.time()

            def work():
                with self._thread_lock:
                    return function(*args)

            try:
                return await asyncio.wait_for(
                    asyncio.to_thread(work), timeout or self.account.timeout + 5
                )
            except TimeoutError:
                # The thread may still wait on the socket: closing it frees it.
                await asyncio.to_thread(self._backend.abort)
                raise SmbError(
                    f"The file server {self.account.host} did not answer in time."
                ) from None

    async def check(self) -> dict[str, Any]:
        return await self._run(self._backend.check)

    async def space(self) -> tuple[int, int] | None:
        """The size of the share's disk and its free bytes, if the server says."""
        return await self._run(self._backend.space)

    async def list_dir(self, path: str | None = "", pattern: str = "*") -> list[FileInfo]:
        """The entries of a folder, without those excluded: a folder that
        holds the marker is refused, and a subfolder holding it is left out."""
        names = await self._names(path)
        entries = await self._run(self._backend.list_dir, names, "*")
        if any(entry.name.casefold() == MARKER for entry in entries if not entry.is_dir):
            self._remember(names, True)
            raise self._refuse(names)
        self._remember(names, False)
        kept = []
        wanted = pattern or "*"
        for entry in entries:
            parts = [*names, entry.name]
            if self.account.excluded(parts):
                continue
            if entry.is_dir and not entry.link and await self._marked(parts):
                continue
            if wanted == "*" or _pattern_matches(entry.name, wanted):
                kept.append(entry)
        return kept

    async def stat(self, path: str | None) -> FileInfo:
        names = await self._names(path)
        if not names:
            raise SmbError("Name a file inside the share.")
        return await self._run(self._backend.stat, names)

    async def read(self, path: str | None, limit: int) -> tuple[FileInfo, bytes]:
        """The file at ``path`` and at most ``limit`` bytes of it (one more
        than the caller's ceiling tells a whole file from a cut one)."""
        info = await self.stat(path)
        if info.is_dir:
            raise SmbError(
                f"{info.path} is a folder: list_files shows what it holds.")
        if info.link:
            raise SmbError(
                f"{info.path} is a link, and the gateway does not follow links.")
        data = await self._run(self._backend.read, await self._names(path), limit, timeout=max(
            self.account.timeout, 60.0
        ))
        return info, data

    def _writable(self) -> None:
        if self.account.read_only:
            raise SmbError(
                f"The share {self.account.label} is connected read-only, so the agent "
                "cannot change files there. Change that in the web UI if you meant to.")

    async def _named(self, path: str | None, what: str) -> list[str]:
        names = self._clean(path)
        if not names:
            raise SmbError(f"Name the {what} inside the share.")
        await self._allow(names)
        return names

    async def write_new(self, path: str | None, data: bytes) -> FileInfo:
        """Save a new file; a file already there is never replaced."""
        self._writable()
        names = await self._named(path, "file to save")
        await self._run(self._backend.write_new, names, data, timeout=max(
            self.account.timeout, 60.0
        ))
        return await self.stat(join(names))

    async def write_over(self, path: str | None, data: bytes) -> FileInfo:
        """Put new content in place of a file that is there.

        The content goes to a new file beside it first, which then takes the
        file's place in one step: a connection lost halfway leaves the old
        file as it was (and at worst the new one under a hidden name).
        """
        self._writable()
        names = await self._named(path, "file to replace")
        current = await self.stat(join(names))
        if current.is_dir:
            raise SmbError(f"{current.path} is a folder, not a file.")
        if current.link:
            raise SmbError(f"{current.path} is a link, and the gateway does not follow links.")
        spare = [*names[:-1], f".~mmg-{secrets.token_hex(4)}-{names[-1]}"]
        timeout = max(self.account.timeout, 60.0)
        await self._run(self._backend.write_new, spare, data, timeout=timeout)
        try:
            await self._run(self._backend.replace, spare, names)
        except SmbError:
            with contextlib.suppress(SmbError):
                await self._run(self._backend.remove, spare, False)
            raise
        return await self.stat(join(names))

    async def make_dir(self, path: str | None) -> FileInfo:
        """Create one folder, in a folder that is there."""
        self._writable()
        names = await self._named(path, "folder to create")
        await self._run(self._backend.make_dir, names)
        return await self.stat(join(names))

    async def move_target(
        self, path: str | None, to: str | None
    ) -> tuple[FileInfo, list[str]]:
        """What ``move`` would move, and where: ``to`` is the new path, or a
        folder that is there to put it in under its own name ("" for the top
        of the share's folder). Raises if anything is already at that place."""
        self._writable()
        source = await self._named(path, "file or folder to move")
        target = await self._names(to)
        item = await self.stat(join(source))
        if target:
            try:
                place = await self.stat(join(target))
            except SmbError:
                place = None
            if place is not None and place.is_dir and not place.link:
                target = [*target, source[-1]]
        else:
            target = [source[-1]]
        await self._allow(target)
        if target == source:
            raise SmbError(f"{item.path} is already there.")
        if item.is_dir and target[: len(source)] == source:
            raise SmbError(f"{item.path} cannot go inside itself.")
        try:
            there = await self.stat(join(target))
        except SmbError:
            there = None
        if there is not None:
            raise SmbError(
                f"{there.path} is already there, and the gateway never replaces anything "
                "when it moves: pick another name, or delete that one first.")
        if target[:-1]:
            parent = await self.stat(join(target[:-1]))
            if not parent.is_dir or parent.link:
                raise SmbError(f"{parent.path} is not a folder.")
        return item, target

    async def move(self, path: str | None, to: str | None) -> tuple[FileInfo, FileInfo]:
        """Rename or move a file or a folder inside the share (see
        :meth:`move_target`); returns what was moved, and where it is now."""
        item, target = await self.move_target(path, to)
        await self._run(self._backend.move, clean_path(item.path), target)
        return item, await self.stat(join(target))

    async def remove(self, path: str | None) -> FileInfo:
        """Delete a file, or a folder that is empty. A link is deleted itself,
        never what it points to. Returns what was deleted."""
        self._writable()
        names = await self._named(path, "file or folder to delete")
        item = await self.stat(join(names))
        # A link to a folder is a folder to SMB (removed as one, link only);
        # the disk folder of the tests marks links as files.
        await self._run(self._backend.remove, names, item.is_dir)
        return item

    async def find(
        self, query: str, path: str | None = "", *, limit: int = 100,
        seconds: float = FIND_SECONDS,
    ) -> tuple[list[FileInfo], dict[str, Any]]:
        """Files and folders whose name matches ``query``, from ``path`` down.

        Folders are read one at a time, breadth first; links are listed but
        never entered. It stops at ``limit`` matches, or after ``seconds``
        (it then says how far it got).
        """
        matcher = NameMatcher(query)
        start = await self._names(path)
        found: list[FileInfo] = []
        queue: list[list[str]] = [start]
        read = 0
        deadline = time.monotonic() + seconds
        stopped = ""
        while queue:
            if time.monotonic() > deadline:
                stopped = "time"
                break
            names = queue.pop(0)
            try:
                entries = await self.list_dir(join(names))
            except SmbError as e:
                if names == start:
                    raise
                logger.info("Skipping %s on %s: %s", join(names), self.account.address, e)
                continue
            read += 1
            for entry in sorted(entries, key=lambda e: e.name.lower()):
                if matcher(entry.name):
                    found.append(entry)
                    if len(found) >= limit:
                        stopped = "limit"
                        break
                if entry.is_dir and not entry.link:
                    queue.append(clean_path(entry.path))
            if stopped:
                break
        return found, {"folders_read": read, "left": len(queue), "stopped": stopped}

    async def close(self) -> None:
        with contextlib.suppress(Exception):
            await asyncio.to_thread(self._backend.close)
