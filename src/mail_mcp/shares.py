"""File shares (SMB and WebDAV): the files of a file server an agent may read.

A *share account* is one sign-in on one share: for SMB, the server and the
share; for WebDAV, the address of a folder (Nextcloud, ownCloud, a NAS, any
WebDAV server). Then a folder inside it the agent stays in, a username and a
password.
Like mailboxes, calendars and address books, it belongs to a connection, so
the agent of one connector reaches the files of that connector's owner.

The gateway is the client here: it signs in to a share that a Samba server, a
NAS, a Mac or a Windows machine serves, never serves files itself. Over SMB it
only connects to the servers the administrator listed (``MAIL_SMB_HOSTS``, see
:func:`mail_mcp.netguard.smb_addresses`): SMB belongs on a local network,
never on the Internet. WebDAV goes over HTTPS like CalDAV, under the same rule
as the mail and calendar servers (no private address in multi-user mode).

Paths: the agent names a file by its path inside the share's folder, with
``/`` between folders (``Invoices/2026/march.pdf``). :func:`clean_path` turns
that into the folder names, and refuses what would leave the folder (``..``),
name a stream of a file (``name:stream``) or hold a character SMB forbids. The
folder is a boundary the gateway keeps, not the server: a link inside the
share that the server follows can lead elsewhere in the share. For a hard
boundary, give the gateway an account that can only open what it should.

Exclusions: what the gateway never shows the agent nor indexes, whatever the
tool. Each share has a list of patterns (:attr:`ShareAccount.exclude`, one a
line, ``*`` and ``?``): without ``/``, a pattern is the name of a file or a
folder anywhere in the share (``.*``, ``*.kdbx``); with ``/``, a path from
the share's folder down (``Documents/Taxes``). A folder excluded takes
everything under it. A new share starts with :data:`DEFAULT_EXCLUDE` (hidden
files and folders, private keys, password vaults), and so does a share saved
before the list existed. A folder holding a file named :data:`MARKER` is
excluded too, with everything under it (see :class:`mail_mcp.smb_client.SmbClient`).
"""

from __future__ import annotations

import fnmatch
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from mail_mcp.i18n import tr

DEFAULT_PORT = 445
SMB = "smb"
WEBDAV = "webdav"
PROTOCOLS = (SMB, WEBDAV)

# What a share name may not hold (Microsoft's rules for share names).
_SHARE_FORBIDDEN = re.compile(r'[\\/:*?"<>|+\[\];,=\x00-\x1f]')
# What a file or folder name may not hold over SMB: the Windows set, ":" too
# (it names a stream of a file), and control characters.
_NAME_FORBIDDEN = re.compile(r'[\\:*?"<>|\x00-\x1f]')


# A folder holding a file of this name is excluded, with everything under it.
MARKER = ".nommg"

# The exclusions of a new share: hidden files and folders (.ssh, .aws, .gnupg,
# .env, shell histories...), private keys and certificates with their key,
# password vaults.
DEFAULT_EXCLUDE = (
    ".*",
    "id_rsa*",
    "id_dsa*",
    "id_ecdsa*",
    "id_ed25519*",
    "*.pem",
    "*.p12",
    "*.pfx",
    "*.kdbx",
)


def _fold(text: str) -> str:
    """Case and accents set aside, as names are matched elsewhere."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def exclude_lines(value: Any) -> list[str]:
    """The patterns of a list or of a text (one a line), cleaned: ``\\``
    read as ``/``, ``/`` at both ends dropped, empty lines and ``#`` notes
    left out, each pattern once."""
    lines = value.splitlines() if isinstance(value, str) else list(value or [])
    patterns: list[str] = []
    for line in lines:
        pattern = re.sub(r"/+", "/", str(line).replace("\\", "/")).strip().strip("/").strip()
        if pattern and not pattern.startswith("#") and pattern not in patterns:
            patterns.append(pattern)
    return patterns


class ShareConfigError(ValueError):
    """Raised when a share account is incomplete or inconsistent."""


class SharePathError(ValueError):
    """Raised when a path names something outside the share's folder."""


def clean_path(path: str | None) -> list[str]:
    """The folder names of ``path``, inside the share's folder.

    ``/`` and ``\\`` both separate names; a leading one, ``.`` and empty names
    are dropped, so ``/a//b/./c`` is ``["a", "b", "c"]``. ``..`` is refused:
    the agent never names anything above the folder it was given.
    """
    names: list[str] = []
    for name in re.split(r"[\\/]+", (path or "").strip()):
        if name in ("", "."):
            continue
        if name == "..":
            raise SharePathError(
                f"{path!r} goes up out of the share's folder ('..'): name files from "
                "the folder down, as list_files shows them."
            )
        if _NAME_FORBIDDEN.search(name):
            raise SharePathError(
                f"{name!r} holds a character SMB does not allow in a name "
                '(\\ : * ? " < > | or a control character).'
            )
        names.append(name)
    return names


def join(names: list[str]) -> str:
    """The path the agent sees: names joined with ``/``."""
    return "/".join(names)


@dataclass
class ShareAccount:
    """Everything needed to open one share."""

    host: str  # the file server: as the administrator listed it (SMB), or the URL's
    share: str  # SMB: the share's name; WebDAV: empty
    folder: str = ""  # inside the share, "/" between names; empty: the whole share
    username: str = ""
    secret: str = ""
    port: int = DEFAULT_PORT
    # The agent may read; with read_only off, it may also save files there.
    read_only: bool = True

    account_id: str = ""
    label: str = ""
    timeout: float = 30.0
    created_at: int = 0
    protocol: str = SMB
    url: str = ""  # WebDAV: the address of the folder the share starts at
    # Keep an index of the files on the gateway (search_files), encrypted on disk.
    index: bool = False
    # And read pictures and scanned PDF pages by OCR (mail_mcp.ocr).
    index_ocr: bool = False
    # Search that index by meaning too: a vector per file.
    index_semantic: bool = False
    # What the gateway never shows the agent nor indexes: patterns, one a line.
    exclude: list[str] = field(default_factory=lambda: list(DEFAULT_EXCLUDE))

    def __post_init__(self) -> None:
        self.protocol = (self.protocol or SMB).strip().lower()
        self.url = self.url.strip()
        if self.protocol == WEBDAV:
            self.url = self.url.rstrip("/")
            self.host = (urlsplit(self.url).hostname or "").lower() if self.url else ""
            self.share = ""
        self.host = self.host.strip().rstrip(".").lower()
        self.share = self.share.strip().strip("\\/")
        self.username = self.username.strip()
        try:
            self.folder = join(clean_path(self.folder))
        except SharePathError:
            self.folder = self.folder.strip()  # validate() says why
        self.label = self.label.strip() or self.address
        self.port = int(self.port or DEFAULT_PORT)
        self.exclude = exclude_lines(self.exclude)
        self._rules = [
            [_fold(part) for part in pattern.split("/")] for pattern in self.exclude
        ]

    @property
    def address(self) -> str:
        """The share as a file manager writes it: ``smb://host/share/folder``,
        or the WebDAV folder's URL followed by the folder."""
        tail = f"/{self.folder}" if self.folder else ""
        if self.protocol == WEBDAV:
            return f"{self.url}{tail}"
        return f"smb://{self.host}/{self.share}{tail}"

    def folder_names(self) -> list[str]:
        return clean_path(self.folder)

    def validate(self) -> None:
        """Raise :class:`ShareConfigError` if the account cannot be used."""
        if self.protocol not in PROTOCOLS:
            raise ShareConfigError(f"Unknown protocol {self.protocol!r}.")
        if self.protocol == WEBDAV:
            parts = urlsplit(self.url)
            if parts.scheme not in ("https", "http") or not parts.hostname:
                raise ShareConfigError(tr("Enter the address of the folder, starting with https://."))
            if parts.query or parts.fragment or parts.username or parts.password:
                raise ShareConfigError(tr("Enter the address of the folder, starting with https://."))
        elif not self.host:
            raise ShareConfigError(tr("A server is required."))
        elif not self.share:
            raise ShareConfigError(tr("A share name is required."))
        elif _SHARE_FORBIDDEN.search(self.share) or len(self.share) > 80:
            raise ShareConfigError(
                tr("{share} is not a share name.", share=repr(self.share))
            )
        try:
            clean_path(self.folder)
        except SharePathError as e:
            raise ShareConfigError(str(e)) from e
        if not self.username:
            raise ShareConfigError(tr("A username is required."))
        if not self.secret:
            raise ShareConfigError(tr("A password is required."))
        if not 0 < self.port < 65536:
            raise ShareConfigError(tr("{name} port must be between 1 and 65535.", name="SMB"))

    def excluded(self, names: list[str]) -> bool:
        """Whether the path ``names`` (inside the share's folder) is excluded
        by a pattern, or is a :data:`MARKER` file. Case and accents never count."""
        folded = [_fold(name) for name in names]
        if folded and folded[-1] == MARKER:
            return True
        for rule in self._rules:
            if len(rule) == 1:
                if any(fnmatch.fnmatchcase(name, rule[0]) for name in folded):
                    return True
            elif len(folded) >= len(rule) and all(
                fnmatch.fnmatchcase(name, part) for name, part in zip(folded, rule, strict=False)
            ):
                return True
        return False

    def matches(self, selector: str) -> bool:
        wanted = selector.strip().lower()
        return wanted in {
            self.account_id.lower(), self.label.lower(), self.address.lower(),
            self.share.lower(),
        } - {""}

    # --- serialisation (secrets handled by the store) ---

    def to_record(self) -> dict[str, Any]:
        return {
            key: value
            for key, value in self.__dict__.items()
            if not key.startswith("_") and key != "secret"
        }

    @classmethod
    def from_record(cls, record: dict[str, Any], secret: str = "") -> ShareAccount:
        known = set(cls.__dataclass_fields__)
        kwargs = {k: v for k, v in record.items() if k in known}
        kwargs["secret"] = secret
        # A share saved before the exclusions existed gets those of a new one.
        kwargs.setdefault("exclude", list(DEFAULT_EXCLUDE))
        return cls(**kwargs)


@dataclass
class ShareSet:
    """The shares served by one connection; the first one is the default."""

    accounts: list[ShareAccount] = field(default_factory=list)

    def __len__(self) -> int:
        return len(self.accounts)

    def __iter__(self):
        return iter(self.accounts)

    def resolve(self, selector: str | None = None) -> ShareAccount:
        """The share ``selector`` names (label, address, share name or id), or
        the first one."""
        if not self.accounts:
            raise ShareConfigError(
                "This connection has no file share yet. Add one in the web UI first."
            )
        if not selector:
            return self.accounts[0]
        for account in self.accounts:
            if account.matches(selector):
                return account
        known = ", ".join(a.label for a in self.accounts)
        raise ShareConfigError(f"No share matches {selector!r}. Available: {known}.")
