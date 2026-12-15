"""Full-text index of the mailboxes, kept by the gateway itself.

IMAP SEARCH is only as good as each provider makes it: some servers read every
message again for each query, some do not fold accents, some do not search
bodies at all. For the mailboxes whose owner turns it on, the gateway keeps its
own index and ``search_fulltext`` answers from it.

What it holds: for every message, the subject, the addresses, the attachment
names found in the part that was fetched and up to :data:`BODY_CHARS`
characters of text, in a SQLite FTS5 table whose tokenizer folds case and
accents ("dejeuner" finds "Déjeuner"). When the owner also turns on
attachments, up to :data:`ATTACHMENT_CHARS` characters read from the text, PDF
and office files attached (see :mod:`mail_mcp.extract`), except in Junk, whose
files are never read: only their names are indexed.

Trash and Junk are indexed with their role and kept apart: a search leaves
them out unless it asks for them (``search_trash``, ``search_spam``), and the
figures of the mail received do not count them.

For the inbox, the index also keeps what the blocklists look at in each
message (:func:`mail_mcp.blocklists.digest`): the domains of the sender and
the hosts of the links. The scan of the inbox with the lists reads that
instead of the mail. The messages of the inbox indexed before it are read
again once, in the background.

Where: in a SQLite file encrypted page by page by SQLCipher
(:mod:`mail_mcp.cipherdb`; ``MAIL_INDEX_PATH``, ``mail_index.db`` next to the
store), under a key derived from the store's key, which lives off the data
volume. No page reaches the disk in clear, the write-ahead log included, and
sorts stay in memory. Each change is written as it is made, so a restart, even
an abrupt one, loses nothing but the last commits.

What it costs: disk, about twice the text it holds; in memory, a cache of
:data:`CACHE_KIB` of pages and the vectors of the search by meaning. A
mailbox that leaves the index takes its mail out of the file at once (deleted
pages are overwritten); when none is left, the file is made again empty. The
file also keeps which folders were read in full and their STATUS then, so that
a restart lists only the folders that changed.

Releases before this one held the index in memory, with a sealed snapshot on
disk (``mail_index.enc``): it is copied into the file at the first start, then
deleted.

How it stays current: each mailbox at its own pace, from every minute when
its mail usually pours in to every hour when it does not
(:mod:`mail_mcp.habits`; ``MAIL_INDEX_INTERVAL``, 15 minutes by default,
until a mailbox has a few days of history), as soon as the watch of its inbox
hears of new mail (IMAP IDLE, :mod:`mail_mcp.watch`), and right after a
mailbox is added, changed or removed. A folder whose STATUS (UIDVALIDITY,
UIDNEXT, message count) has not changed since it was last read in full is
skipped; for the others, the UIDs are compared with the index. UIDs it lacks
are fetched (the first :data:`FETCH_BYTES` of each message, read-only, so
nothing is marked read); UIDs that disappeared are dropped; a new UIDVALIDITY
means the server renumbered the folder, which is then indexed again from
scratch.
"""

from __future__ import annotations

import asyncio
import contextlib
import email.utils
import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from mail_mcp import blocklists as listbook
from mail_mcp import bodystructure, cipherdb, extract, jobs, mailstats
from mail_mcp.accounts import MailAccount
from mail_mcp.habits import HISTORY_DAYS, Habits
from mail_mcp.imap_client import FolderInfo, ImapClient, ImapError
from mail_mcp.message import parse_message, truncate

logger = logging.getLogger("mail-mcp.index")

# Snapshot file of the releases that held the index in memory: header, 12-byte
# nonce, then the AES-GCM ciphertext and tag. The header is also the associated
# data, so it cannot be swapped. Read once, copied into the database, deleted.
HEADER = b"MAIL-MCP-INDEX\x00v1\n"
NONCE_BYTES = 12
SCHEMA_VERSION = "2"
KEY_PURPOSE = b"mail-mcp full-text index v1"

BODY_CHARS = 20_000  # text kept per message
FETCH_BYTES = 256 * 1024  # bytes fetched per message; attachments mostly stay out
ATTACHMENT_CHARS = 50_000  # text kept from a message's attached files, in all
TEXT_PART_BYTES = 128 * 1024  # bytes read from the start of an attached text file
DOCUMENT_BYTES = 10 * 1024 * 1024  # larger PDF and office files are not fetched
MAX_FILES = 10  # attached files read per message
BATCH = 50  # messages per FETCH
STRUCTURE_BATCH = 500  # messages per BODYSTRUCTURE fetch, for the files already indexed
STRUCTURE_ROUND = 5000  # of those per mailbox before the next mailbox gets its turn
ROUND = 500  # messages per mailbox before the next mailbox gets its turn
CACHE_KIB = 32 * 1024  # pages of the file kept in memory
READER_CACHE_KIB = 16 * 1024  # pages kept by the connection that only reads
STOP_WAIT = 3.0  # seconds a round cut short by a stop gets to end before the file is closed
DEFAULT_INTERVAL = 900
DEFAULT_WORKERS = 1  # attached files read at the same time
MAX_WORKERS = 16
SKIPPED_ROLES = frozenset({"flagged", "all"})  # views of mail held elsewhere
NOT_ARRIVALS = frozenset({"sent", "drafts", "trash", "junk"})  # say nothing of incoming mail
RESEED_SECONDS = 86400  # how often a mailbox's arrival history is read again from the index
APART_ROLES = ("trash", "junk")  # indexed, but searched only when asked for
NO_FILES_ROLES = frozenset({"junk"})  # attached files never read: spam carries malware
# Folders whose files are not counted (MailIndex.totals): spam, what was thrown
# away and what was never sent. Their structure is not even fetched.
UNCOUNTED_ROLES = frozenset({"junk", "trash", "drafts"})
SCOPES = ("mail", *APART_ROLES)
# The role of a message's folder, in a query over ``docs d``.
_ROLE_OF = (
    "(SELECT f2.role FROM folders f2 WHERE f2.account_id = d.account_id "
    "AND f2.raw = d.folder)"
)
_NOT_APART = f"coalesce({_ROLE_OF}, '') NOT IN ('trash', 'junk')"
# bm25 weights, in column order: subject, sender, recipients, body, attachment
# names, attachment text.
WEIGHTS = (5.0, 3.0, 2.0, 1.0, 2.0, 1.0)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS info (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS accounts (
    account_id TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL,
    synced_at REAL NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '',
    backlog INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS folders (
    account_id TEXT NOT NULL,
    raw TEXT NOT NULL,
    name TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT '',
    uidvalidity INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (account_id, raw)
);
CREATE TABLE IF NOT EXISTS docs (
    id INTEGER PRIMARY KEY,
    account_id TEXT NOT NULL,
    folder TEXT NOT NULL,
    uid INTEGER NOT NULL,
    date REAL,
    subject TEXT NOT NULL,
    sender TEXT NOT NULL,
    message_id TEXT NOT NULL,
    size INTEGER NOT NULL DEFAULT 0,
    UNIQUE (account_id, folder, uid)
);
CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(
    subject, sender, recipients, body, attachments, files,
    tokenize = 'unicode61 remove_diacritics 2'
);
"""
# Search by meaning (mail_mcp.semantic): one vector per message, added to
# files of the same schema version, so an index written before it keeps
# its mail and only the vectors are computed.
_VECTORS = """
CREATE TABLE IF NOT EXISTS vectors (doc_id INTEGER PRIMARY KEY, vec BLOB NOT NULL);
CREATE INDEX IF NOT EXISTS docs_date ON docs (date);
"""
# What reading the attached files of each message gave (extract.FileCounts),
# for the messages read with their files since this table came: added to
# files of the same schema version too.
_FILE_COUNTS = """
CREATE TABLE IF NOT EXISTS file_counts (
    doc_id INTEGER PRIMARY KEY,
    files INTEGER NOT NULL DEFAULT 0,
    failed INTEGER NOT NULL DEFAULT 0,
    ocr INTEGER NOT NULL DEFAULT 0,
    ocr_blank INTEGER NOT NULL DEFAULT 0,
    ocr_failed INTEGER NOT NULL DEFAULT 0
);
"""
# The names the language model gave the themes of the mail of a set of
# mailboxes (mail_mcp.themes): the middle of each group by meaning (float32)
# and its name, so that the model is not asked again after a restart. Sealed
# with the mail it comes from, and dropped with it; added to files of the
# same schema version too.
_THEME_NAMES = """
CREATE TABLE IF NOT EXISTS theme_names (
    accounts TEXT NOT NULL,
    position INTEGER NOT NULL,
    vec BLOB NOT NULL,
    name TEXT NOT NULL,
    PRIMARY KEY (accounts, position)
);
"""
# The files each message carries (mail_mcp.mailstats.files_of): one row per
# file, its kind as a position in mailstats.KINDS and its decoded size, read
# from the BODYSTRUCTURE, never from the file. A message without a file gets
# one row of kind -1, so that it is known to be read. Added to files of
# the same schema version too; the messages indexed before it are read again,
# their structure only.
_ATTACHED = """
CREATE TABLE IF NOT EXISTS attached (
    doc_id INTEGER NOT NULL,
    kind INTEGER NOT NULL,
    size INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS attached_doc ON attached (doc_id);
"""
NO_FILE = -1
# What the blocklists look at in each message of the inbox
# (mail_mcp.blocklists.Digest): the sender's domains and the hosts of the
# links, one per line. Added to files of the same schema version too; the
# messages of the inbox indexed before it are read again. ``info`` keeps the
# way they were read (blocklists.READING): when it changes, they are read again.
_HOSTS = """
CREATE TABLE IF NOT EXISTS hosts (
    doc_id INTEGER PRIMARY KEY,
    senders TEXT NOT NULL,
    links TEXT NOT NULL
);
"""
RRF_K = 60  # reciprocal rank fusion of the meaning and the words
FUSED = 100  # candidates taken from each ranking, at least; twice the results asked for


class QueryError(ValueError):
    """A search query that cannot be run (nothing to look for, bad syntax)."""


# ---------------------------------------------------------------------------
# The sealed snapshot of older releases, and the database
# ---------------------------------------------------------------------------


def seal(key: bytes, plaintext: bytes) -> bytes:
    nonce = os.urandom(NONCE_BYTES)
    return HEADER + nonce + AESGCM(key).encrypt(nonce, plaintext, HEADER)


def unseal(key: bytes, blob: bytes) -> bytes:
    """Open a snapshot; raises :class:`InvalidTag` for a wrong key or a damaged file."""
    if not blob.startswith(HEADER) or len(blob) < len(HEADER) + NONCE_BYTES + 16:
        raise InvalidTag()
    nonce = blob[len(HEADER) : len(HEADER) + NONCE_BYTES]
    return AESGCM(key).decrypt(nonce, blob[len(HEADER) + NONCE_BYTES :], HEADER)


def _write_sealed(path: Path, key: bytes, data: bytes) -> None:
    """Seal and write a snapshot of the older releases, atomically: what
    :meth:`MailIndex.load` reads once (the tests write them with it)."""
    blob = seal(key, data)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(blob)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    os.replace(tmp, path)


def database_paths(path: str | Path | None) -> tuple[Path | None, Path | None]:
    """``(database, snapshot of an older release)`` for ``MAIL_INDEX_PATH``.

    A name ending in ``.enc`` is the sealed snapshot that the index used to
    be: the database takes the same name ending in ``.db``, so that a Compose
    file written for an older release goes on working.
    """
    if not path:
        return None, None
    given = Path(path)
    if given.suffix == ".enc":
        return given.with_suffix(".db"), given
    return given, given.with_suffix(".enc")


def _upgrade(db: Any) -> None:
    """Bring a database of an older release of the same schema up to this
    one; raises ``DatabaseError`` for another schema."""
    row = db.execute("SELECT value FROM info WHERE key = 'schema'").fetchone()
    if not row or row[0] != SCHEMA_VERSION:
        raise sqlite3.DatabaseError(f"schema {row[0] if row else '?'}")
    db.executescript(_VECTORS + _FILE_COUNTS + _THEME_NAMES + _ATTACHED + _HOSTS)
    # Left by a release that dropped mail without its vectors.
    db.execute("DELETE FROM vectors WHERE doc_id NOT IN (SELECT id FROM docs)")
    db.execute("DELETE FROM file_counts WHERE doc_id NOT IN (SELECT id FROM docs)")
    db.execute("DELETE FROM attached WHERE doc_id NOT IN (SELECT id FROM docs)")
    db.execute("DELETE FROM hosts WHERE doc_id NOT IN (SELECT id FROM docs)")
    reading = db.execute("SELECT value FROM info WHERE key = 'hosts'").fetchone()
    if not reading or reading[0] != listbook.READING:
        # Read another way: the inbox is read again for them.
        db.execute("DELETE FROM hosts")
        db.execute(
            "INSERT OR REPLACE INTO info (key, value) VALUES ('hosts', ?)",
            (listbook.READING,),
        )
    db.commit()


def _read_unchanged(db: Any) -> dict[tuple[str, str, str], tuple[int, int, int]]:
    row = db.execute("SELECT value FROM info WHERE key = 'unchanged'").fetchone()
    out: dict[tuple[str, str, str], tuple[int, int, int]] = {}
    if not row:
        return out
    try:
        for account_id, print_, raw, validity, next_uid, messages in json.loads(row[0]):
            out[(str(account_id), str(print_), str(raw))] = (
                int(validity), int(next_uid), int(messages)
            )
    except (TypeError, ValueError):
        return {}  # every folder is listed again: nothing lost but time
    return out


def fingerprint(account: MailAccount) -> str:
    """What makes an index of this mailbox valid: the same server, login and scope.

    Turning attachments on or off changes it too, so the mailbox is read again
    with (or without) them; and so does OCR, marked by a ``:ocr`` suffix, so
    that :meth:`MailIndex.begin_account` can tell it apart and keep the vectors
    of the search by meaning, which do not read the files.
    """
    identity = "|".join(
        [
            account.address,
            account.imap_host,
            str(account.imap_port),
            account.imap_username,
            "files" if account.index_attachments else "",
        ]
    )
    digest = hashlib.sha256(identity.lower().encode()).hexdigest()
    return digest + (OCR_MARK if account.index_attachments and account.index_ocr else "")


OCR_MARK = ":ocr"


# ---------------------------------------------------------------------------
# Queries
# ---------------------------------------------------------------------------

_TERM_RE = re.compile(r'(-?)"([^"]*)"?|(\S+)')


def fts_query(text: str) -> str:
    """Turn what an agent types into an FTS5 expression, without its syntax.

    Every word is matched as a quoted string, so FTS5 operators, column
    filters and stray quotes in the input are only ever text. Supported:
    ``"an exact phrase"``, a trailing ``*`` for a prefix (``factur*``) and a
    leading ``-`` to exclude a word or a phrase. All the rest must match.
    """
    include: list[str] = []
    exclude: list[str] = []
    for match in _TERM_RE.finditer(text or ""):
        negate, phrase, word = match.groups()
        prefix = False
        if word is not None:
            negate = ""
            if word.startswith("-") and len(word) > 1:
                negate, word = "-", word[1:]
            if word.endswith("*") and len(word.rstrip("*")) >= 2:
                prefix = True
            value = word.rstrip("*") if prefix else word
        else:
            value = phrase
        if not any(character.isalnum() for character in value):
            continue
        quoted = '"' + value.replace('"', '""') + '"' + ("*" if prefix else "")
        (exclude if negate else include).append(quoted)
    if not include:
        raise QueryError(
            "Give at least one word to look for. A word that starts with - only "
            "excludes, it cannot be searched on its own."
        )
    return " AND ".join(include) + "".join(f" NOT {item}" for item in exclude)


@dataclass
class Document:
    uid: int
    date: float | None
    subject: str
    sender: str
    recipients: str
    body: str
    attachments: str
    message_id: str
    size: int
    files: str = ""  # text read from the attached files
    counts: extract.FileCounts | None = None  # what reading them gave, when they were read
    # (kind, size) of each attached file, from the BODYSTRUCTURE; None when unread
    attached: list[tuple[str, int]] | None = None
    # what the blocklists look at, for a message of the inbox; None elsewhere
    hosts: listbook.Digest | None = None


@dataclass(frozen=True)
class Kept:
    """A message of the inbox as the index keeps it for the blocklists."""

    uid: int
    date: float | None
    subject: str
    sender: str
    digest: listbook.Digest


def is_inbox(raw: str) -> bool:
    return raw.upper() == "INBOX"


def _digest(item: dict[str, Any]) -> listbook.Digest:
    try:
        return listbook.digest(item.get("raw") or b"")
    except Exception as e:  # a message nothing can be read from
        logger.debug("No domains read in message %s: %s", item.get("uid"), e)
        return listbook.Digest()


def digests(items: list[dict[str, Any]]) -> dict[int, listbook.Digest]:
    """What the blocklists look at in fetched messages, by UID."""
    return {int(item["uid"]): _digest(item) for item in items}


@dataclass
class Hit:
    account_id: str
    folder: str  # decoded name, as the other tools accept it
    uid: int
    subject: str
    sender: str
    date: float | None
    excerpt: str
    excerpt_from: str = "text"  # or "attachment"
    role: str = ""  # of the folder: "junk" and "trash" matter to the reader


def _attachment_files(item: dict[str, Any], ocr: bool = False) -> list[extract.File]:
    """The files of a fetched message: from its parts, or from the whole."""
    raw = item.get("raw") or b""
    try:
        if "parts" in item:
            return [
                (kind, part.filename, bodystructure.decode_transfer(payload, part.encoding),
                 part.charset, part.content_type)
                for kind, part, payload in item["parts"]
            ]
        if int(item.get("size") or 0) <= len(raw):
            return extract.message_files(raw, ocr=ocr)[:MAX_FILES]
    except Exception as e:
        logger.debug("Indexing message %s without its files: %s", item.get("uid"), e)
    return []


def _decoded_size(part: bodystructure.Part) -> int:
    """About how many bytes a part holds once its transfer encoding is undone."""
    return part.size * 3 // 4 if part.encoding.lower() == "base64" else part.size


async def _structures(client: ImapClient, raw: str, uids: list[int]) -> dict[int, Any] | None:
    """The BODYSTRUCTURE of some messages by UID, or None when the server refuses."""
    try:
        return await client.fetch_structures(raw, uids)
    except ImapError as e:
        logger.debug("No structure for %d messages of %s: %s", len(uids), raw, e)
        return None


def _address(found: tuple[str, str]) -> str:
    """The address of a parsed ``(name, address)``, in lower case; "" when it is none."""
    address = found[1].strip().lower()
    return address if "@" in address and " " not in address else ""


def _attachment_text(item: dict[str, Any]) -> str:
    return extract.files_text(_attachment_files(item), ATTACHMENT_CHARS)


def make_document(
    item: dict[str, Any], attachments: bool = False, files: str | None = None
) -> Document:
    """The text worth indexing in one fetched message (or what is left of it).

    ``files`` is the text already read from its attached files, if any.
    """
    raw = item.get("raw") or b""
    if files is None:
        files = _attachment_text(item) if attachments else ""
    try:
        parsed = parse_message(raw)
        body, _ = truncate(parsed.body, BODY_CHARS)
        date = parsed.date.timestamp() if parsed.date else item.get("internal_date")
        return Document(
            uid=int(item["uid"]),
            date=date,
            subject=parsed.subject,
            sender=parsed.from_,
            recipients=", ".join([*parsed.to, *parsed.cc, *parsed.bcc]),
            body=body,
            attachments=" ".join(a.filename for a in parsed.attachments),
            message_id=parsed.message_id,
            size=int(item.get("size") or len(raw)),
            files=files,
        )
    except Exception as e:  # a message the parser chokes on is still listed
        logger.debug("Indexing message %s without its text: %s", item.get("uid"), e)
        return Document(
            uid=int(item["uid"]),
            date=item.get("internal_date"),
            subject="",
            sender="",
            recipients="",
            body="",
            attachments="",
            message_id="",
            size=int(item.get("size") or len(raw)),
            files=files,
        )


def _documents(
    items: list[dict[str, Any]],
    attachments: bool = False,
    workers: int = 1,
    ocr: bool = False,
    hosts: bool = False,
) -> list[Document]:
    if not attachments:
        documents = [make_document(item) for item in items]
    else:
        read = extract.read_counted(
            [_attachment_files(item, ocr) for item in items], ATTACHMENT_CHARS, workers, ocr=ocr
        )
        documents = []
        for item, (text, counts) in zip(items, read, strict=True):
            document = make_document(item, files=text)
            document.counts = counts
            documents.append(document)
    if hosts:
        for item, document in zip(items, documents, strict=True):
            document.hosts = _digest(item)
    return documents


# ---------------------------------------------------------------------------
# The index
# ---------------------------------------------------------------------------


class MailIndex:
    """The SQLite FTS5 database, in a file encrypted page by page.

    The file is a SQLCipher database (:mod:`mail_mcp.cipherdb`) under a key
    derived from the store's key; without a path or keys, the database is in
    memory (the tests). Only a cache of :data:`CACHE_KIB` of pages and the
    vectors of the search by meaning stay in memory.

    Every method that touches the database is synchronous and called from the
    event loop thread, so two of them never interleave. Each one commits what
    it changed: the file is whole after each of them. The long reads of the
    pages (figures, senders, totals) go through :meth:`reading` instead: in a
    worker thread, on a second connection that only reads.
    """

    def __init__(self, path: str | Path | None, keys: list[bytes]):
        self.path, self.legacy = database_paths(path)
        self._keys = [key for key in keys if key]
        self.available = True
        self.problem = ""
        # Something changed that :meth:`save` has not written yet (the folders
        # read in full); the mail itself is in the file as soon as it is added.
        self.dirty = False
        self.saved_at = 0.0
        self.loaded = False
        # (account, fingerprint, folder) -> its STATUS (UIDVALIDITY, UIDNEXT,
        # MESSAGES) when it was last read in full. Kept in the file, so a
        # restart does not list every folder again.
        self.unchanged: dict[tuple[str, str, str], tuple[int, int, int]] = {}
        self._vectors_version = 0
        self._matrix: tuple[int, Any, Any] | None = None
        # Vectors of a mailbox read again for OCR, by (folder, UID), until the
        # message is back in the index.
        self._kept_vectors: dict[str, dict[tuple[str, int], bytes]] = {}
        self.found = "new"
        # The connection that only reads, for :meth:`reading`, and the one it
        # was opened beside (a new file means a new reader).
        self._local = threading.local()
        self._reader: Any = None
        self._reader_of: Any = None
        self._reader_lock = threading.Lock()
        self.db = self._open()

    @property
    def db(self) -> Any:
        """The connection: in a :meth:`reading` thread, the one that only
        reads; everywhere else, the one of the event loop."""
        return getattr(self._local, "db", None) or self._db

    @db.setter
    def db(self, value: Any) -> None:
        self._db = value

    @property
    def changes(self) -> int:
        """Grows with every row written: unchanged, figures read before still hold."""
        return int(self._db.total_changes)

    async def reading(self, read: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
        """``read(*args, **kwargs)`` in a worker thread, where this index's
        methods use a second connection that only reads: a long read (the
        figures of the dashboard) leaves the event loop, the indexer and the
        tools free. ``read`` must only read. Without a file (the tests) or a
        reader, it runs here, on the event loop."""
        if self.path is None or not self._keys or not self.available:
            return read(*args, **kwargs)

        def run() -> tuple[bool, Any]:
            with self._reader_lock:
                reader = self._reader_for(self._db)
                if reader is None:
                    return False, None
                self._local.db = reader
                try:
                    return True, read(*args, **kwargs)
                finally:
                    self._local.db = None

        done, value = await asyncio.to_thread(run)
        return value if done else read(*args, **kwargs)

    def _reader_for(self, db: Any) -> Any:
        """The reader beside ``db``, opened when missing (the lock held)."""
        if self._reader is not None and self._reader_of is db:
            return self._reader
        self._close_reader_locked()
        assert self.path is not None
        try:
            self._reader = cipherdb.reader(self.path, self._keys[0], cache_kib=READER_CACHE_KIB)
        except Exception as e:  # the pages read on the event loop, as before
            logger.warning("Full-text index: no second connection to read with (%s)", e)
            return None
        self._reader_of = db
        return self._reader

    def _close_reader_locked(self) -> None:
        reader, self._reader, self._reader_of = self._reader, None, None
        if reader is not None:
            with contextlib.suppress(Exception):
                reader.close()

    def _close_reader(self) -> None:
        """Before the file is closed, replaced or deleted."""
        with self._reader_lock:
            self._close_reader_locked()

    # --- the file ------------------------------------------------------------

    def _open(self) -> Any:
        """Open the file (or the memory), with the schema of this release."""
        schema = _SCHEMA + _VECTORS + _FILE_COUNTS + _THEME_NAMES + _ATTACHED + _HOSTS
        try:
            if self.path is None or not self._keys:
                db, self.found = (
                    cipherdb.memory(schema=schema, version=SCHEMA_VERSION, cache_kib=CACHE_KIB),
                    cipherdb.CREATED,
                )
            else:
                db, self.found = cipherdb.open_database(
                    self.path, self._keys, schema=schema, version=SCHEMA_VERSION,
                    cache_kib=CACHE_KIB,
                )
        except cipherdb.module().OperationalError as e:
            self.available = False
            self.problem = f"this SQLite build cannot create the index ({e}); it needs FTS5"
            logger.error("Full-text index disabled: %s", self.problem)
            return cipherdb.module().connect(":memory:", check_same_thread=False)
        # The file holds mail from an earlier run: when no mailbox is left,
        # it is deleted (see :meth:`save`).
        self._held = self.found in (cipherdb.OPENED, cipherdb.REKEYED)
        if self._held:
            _upgrade(db)
            self.unchanged = _read_unchanged(db)
        else:
            db.execute(
                "INSERT OR REPLACE INTO info (key, value) VALUES ('hosts', ?)",
                (listbook.READING,),
            )
            db.commit()
        return db

    async def load(self) -> str:
        """Read what the last run left: "none", "loaded" or "unreadable".

        The file itself was opened with the index. A snapshot of an older
        release (``mail_index.enc``, sealed, held in memory while it ran) is
        copied into the file once, then deleted.
        """
        self.loaded = True
        if not self.available or self.path is None or not self._keys:
            return "none"
        if self.legacy is not None and self.legacy.exists():
            moved = await self._move_legacy()
            if moved != "none":
                return moved
        with contextlib.suppress(OSError):
            self.saved_at = self.path.stat().st_mtime
        if self.found == cipherdb.SET_ASIDE:
            return "unreadable"
        if self.found == cipherdb.CREATED or not self.account_ids():
            return "none"
        count = self.db.execute("SELECT count(*) FROM docs").fetchone()[0]
        logger.info("Opened the full-text index %s: %d message(s).", self.path, count)
        return "loaded"

    async def _move_legacy(self) -> str:
        """Copy the sealed snapshot of an older release into the file."""
        legacy = self.legacy
        assert legacy is not None and self.path is not None
        try:
            blob = await asyncio.to_thread(legacy.read_bytes)
        except OSError as e:
            logger.error("Could not read the index snapshot %s: %s", legacy, e)
            return "none"
        data, _position = await asyncio.to_thread(self._open_blob, blob)
        if data is None:
            logger.warning(
                "The index snapshot %s cannot be decrypted with the current key: "
                "deleted, the indexed mailboxes are read again.",
                legacy,
            )
            await asyncio.to_thread(legacy.unlink, missing_ok=True)
            return "unreadable"
        try:
            copied = await asyncio.to_thread(self._copy_snapshot, data)
        except (sqlite3.DatabaseError, cipherdb.module().DatabaseError) as e:
            logger.warning("Discarding an index snapshot of another format (%s).", e)
            await asyncio.to_thread(legacy.unlink, missing_ok=True)
            return "unreadable"
        self._close_reader()
        cipherdb.close(self.db)
        cipherdb.delete(self.path)
        moving = self.path.with_name(self.path.name + ".new")
        for tail in ("", *cipherdb.EXTRA_FILES):
            with contextlib.suppress(FileNotFoundError):
                os.replace(f"{moving}{tail}", f"{self.path}{tail}")
        self.db = self._open()
        self._vectors_changed()
        await asyncio.to_thread(legacy.unlink, missing_ok=True)
        count = self.db.execute("SELECT count(*) FROM docs").fetchone()[0]
        logger.info(
            "Moved the index snapshot %s into %s: %d message(s), %d row(s).",
            legacy, self.path, count, copied,
        )
        return "loaded"

    def _copy_snapshot(self, data: bytes) -> int:
        """In a worker thread: the snapshot, brought up to this release in
        memory, then copied into a new file that takes the place of the open
        one (still empty: the indexer has not started)."""
        assert self.path is not None
        moving = self.path.with_name(self.path.name + ".new")
        plain = cipherdb.plain_from_snapshot(data)
        try:
            _upgrade(plain)
            cipherdb.delete(moving)
            target, _ = cipherdb.open_database(
                moving, self._keys[:1],
                schema=_SCHEMA + _VECTORS + _FILE_COUNTS + _THEME_NAMES + _ATTACHED + _HOSTS,
                version=SCHEMA_VERSION, cache_kib=CACHE_KIB,
            )
            try:
                copied = cipherdb.copy_tables(plain, target)
            finally:
                cipherdb.close(target)
        except BaseException:
            cipherdb.delete(moving)
            raise
        finally:
            plain.close()
        return copied

    def _open_blob(self, blob: bytes) -> tuple[bytes | None, int]:
        """Decrypt an old snapshot with the current key, then with the older ones."""
        for position, key in enumerate(self._keys):
            try:
                return unseal(key, blob), position
            except InvalidTag:
                continue
        return None, -1

    async def save(self, *, force: bool = False) -> bool:
        """Write the folders read in full, and fold the log into the file
        when ``force`` (a mailbox left, the gateway stops). The mail itself
        is written as it is added. True when something was written."""
        if not self.available or self.path is None or not self._keys:
            return False
        if not self.account_ids():
            # Nothing indexed any more: a new file, so that nothing of the mail
            # stays in the free pages or the full-text segments of the old one.
            if not (self.dirty or self._held):
                return False
            self._close_reader()
            cipherdb.close(self.db)
            cipherdb.delete(self.path)
            self.db = self._open()
            self.unchanged = {}
            self._vectors_changed()
            self.dirty, self.saved_at = False, time.time()
            logger.info("Emptied the index file: no mailbox is indexed any more.")
            return True
        written = self.dirty
        if self.dirty:
            self._write_unchanged()
            self.dirty = False
        if force:
            cipherdb.checkpoint(self.db)
        if written or force:
            self.saved_at = time.time()
        return written

    def close(self) -> None:
        """Fold the log into the file and close it (the gateway stops)."""
        if self.path is not None and self._keys:
            self._close_reader()
            cipherdb.close(self.db)

    def _write_unchanged(self) -> None:
        """Into the file, with the mail it speaks of."""
        held = self.account_ids()
        rows = [
            [*key, *state] for key, state in self.unchanged.items() if key[0] in held
        ]
        self.db.execute(
            "INSERT OR REPLACE INTO info (key, value) VALUES ('unchanged', ?)",
            (json.dumps(rows, separators=(",", ":"), ensure_ascii=False),),
        )
        self.db.commit()

    # --- what the index holds -----------------------------------------------

    def account_ids(self) -> set[str]:
        """Every mailbox the index holds anything of."""
        return {
            row[0]
            for row in self.db.execute(
                "SELECT account_id FROM accounts UNION SELECT account_id FROM folders "
                "UNION SELECT DISTINCT account_id FROM docs"
            )
        }

    def begin_account(self, account_id: str, print_: str) -> None:
        """Start a round on a mailbox; one whose server or login changed starts over."""
        row = self.db.execute(
            "SELECT fingerprint FROM accounts WHERE account_id = ?", (account_id,)
        ).fetchone()
        if row is not None and row[0] == print_:
            return
        if row is not None:
            if row[0].removesuffix(OCR_MARK) == print_.removesuffix(OCR_MARK):
                # OCR turned on or off: the files are read again, but the
                # vectors come from the subject and text only, so they stay.
                logger.info("OCR of mailbox %s changed: reading its files again.", account_id)
                self._kept_vectors[account_id] = {
                    (folder, int(uid)): vec
                    for folder, uid, vec in self.db.execute(
                        "SELECT d.folder, d.uid, v.vec FROM docs d "
                        "JOIN vectors v ON v.doc_id = d.id WHERE d.account_id = ?",
                        (account_id,),
                    )
                }
            else:
                logger.info("Mailbox %s now points elsewhere: indexing it again.", account_id)
            self.drop_account(account_id)
        self.db.execute(
            "INSERT INTO accounts (account_id, fingerprint) VALUES (?, ?)",
            (account_id, print_),
        )
        self.db.commit()
        self.dirty = True

    def finish_account(self, account_id: str, *, error: str = "", backlog: int = 0) -> None:
        if not error and not backlog:
            self._kept_vectors.pop(account_id, None)  # what is left was deleted meanwhile
        if error:
            self.db.execute(
                "UPDATE accounts SET error = ? WHERE account_id = ?", (error, account_id)
            )
        else:
            self.db.execute(
                "UPDATE accounts SET error = '', backlog = ?, synced_at = ? "
                "WHERE account_id = ?",
                (backlog, time.time(), account_id),
            )
        self.db.commit()

    def drop_account(self, account_id: str) -> int:
        for key in [key for key in self.unchanged if key[0] == account_id]:
            del self.unchanged[key]
        removed = self._delete_docs("account_id = ?", (account_id,))
        self.db.execute("DELETE FROM folders WHERE account_id = ?", (account_id,))
        self.db.execute("DELETE FROM accounts WHERE account_id = ?", (account_id,))
        self.db.execute(
            "DELETE FROM theme_names "
            "WHERE instr(char(10) || accounts || char(10), char(10) || ? || char(10)) > 0",
            (account_id,),
        )
        self.db.commit()
        self.dirty = True
        return removed

    def forget_except(self, keep: set[str]) -> int:
        """Drop every mailbox not in ``keep``; returns how many were dropped."""
        gone = self.account_ids() - keep
        for account_id in gone:
            self.drop_account(account_id)
        for account_id in set(self._kept_vectors) - keep:
            del self._kept_vectors[account_id]
        return len(gone)

    def folder_uidvalidity(self, account_id: str, raw: str) -> int | None:
        row = self.db.execute(
            "SELECT uidvalidity FROM folders WHERE account_id = ? AND raw = ?",
            (account_id, raw),
        ).fetchone()
        return None if row is None else int(row[0])

    def set_folder(self, account_id: str, folder: FolderInfo, uidvalidity: int) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO folders (account_id, raw, name, role, uidvalidity) "
            "VALUES (?, ?, ?, ?, ?)",
            (account_id, folder.raw_name, folder.name, folder.role, uidvalidity),
        )
        self.db.commit()

    def drop_folder(self, account_id: str, raw: str) -> int:
        removed = self._delete_docs("account_id = ? AND folder = ?", (account_id, raw))
        self.db.execute(
            "DELETE FROM folders WHERE account_id = ? AND raw = ?", (account_id, raw)
        )
        self.db.commit()
        self.dirty = True
        return removed

    def keep_folders(self, account_id: str, raws: set[str]) -> int:
        """Drop the folders of a mailbox that are no longer indexed."""
        held = {
            row[0]
            for row in self.db.execute(
                "SELECT raw FROM folders WHERE account_id = ?", (account_id,)
            )
        }
        held |= {
            row[0]
            for row in self.db.execute(
                "SELECT DISTINCT folder FROM docs WHERE account_id = ?", (account_id,)
            )
        }
        return sum(self.drop_folder(account_id, raw) for raw in held - raws)

    def indexed_uids(self, account_id: str, raw: str) -> set[int]:
        return {
            row[0]
            for row in self.db.execute(
                "SELECT uid FROM docs WHERE account_id = ? AND folder = ?", (account_id, raw)
            )
        }

    def arrival_times(self, account_id: str, since: float) -> list[float]:
        """When the mail a mailbox received since ``since`` is dated, oldest first.

        Sent, Drafts, Trash and Junk are left out: they say nothing of when
        mail comes in.
        """
        return [
            float(date)
            for (date,) in self.db.execute(
                "SELECT d.date FROM docs d LEFT JOIN folders f "
                "ON f.account_id = d.account_id AND f.raw = d.folder "
                "WHERE d.account_id = ? AND d.date >= ? AND d.date <= ? "
                "AND coalesce(f.role, '') NOT IN ('sent', 'drafts', 'trash', 'junk') "
                "ORDER BY d.date",
                (account_id, since, time.time() + 3600),
            )
        ]

    # Dates before this are a broken Date header, not mail that arrived.
    EARLIEST_ARRIVAL = 631_152_000.0  # 1990-01-01

    def arrival_marks(
        self, account_ids: list[str], since: float, until: float
    ) -> list[tuple[float, bool]]:
        """When the mail of some mailboxes is dated, from ``since`` to
        ``until``, oldest first: ``(date, received)``, ``received`` False
        for spam (in Junk). Sent, Drafts and Trash are left out."""
        if not account_ids:
            return []
        marks = ",".join("?" * len(account_ids))
        return [
            (float(date), not junk)
            for date, junk in self.db.execute(
                "SELECT d.date, coalesce(f.role, '') = 'junk' FROM docs d LEFT JOIN folders f "
                "ON f.account_id = d.account_id AND f.raw = d.folder "
                f"WHERE d.account_id IN ({marks}) AND d.date >= ? AND d.date < ? "
                "AND coalesce(f.role, '') NOT IN ('sent', 'drafts', 'trash') ORDER BY d.date",
                (*account_ids, max(since, self.EARLIEST_ARRIVAL), until),
            )
        ]

    def oldest_arrival(self, account_ids: list[str]) -> float | None:
        """The date of the oldest mail :meth:`arrival_marks` counts, if any."""
        if not account_ids:
            return None
        marks = ",".join("?" * len(account_ids))
        (oldest,) = self.db.execute(
            "SELECT min(d.date) FROM docs d LEFT JOIN folders f "
            "ON f.account_id = d.account_id AND f.raw = d.folder "
            f"WHERE d.account_id IN ({marks}) AND d.date >= ? "
            "AND coalesce(f.role, '') NOT IN ('sent', 'drafts', 'trash')",
            (*account_ids, self.EARLIEST_ARRIVAL),
        ).fetchone()
        return float(oldest) if oldest is not None else None

    def remove(self, account_id: str, raw: str, uids: set[int]) -> int:
        removed = 0
        ordered = sorted(uids)
        for start in range(0, len(ordered), 500):
            chunk = ordered[start : start + 500]
            marks = ",".join("?" * len(chunk))
            removed += self._delete_docs(
                f"account_id = ? AND folder = ? AND uid IN ({marks})",
                (account_id, raw, *chunk),
            )
        self.db.commit()
        if removed:
            self.dirty = True
        return removed

    def add(self, account_id: str, raw: str, documents: list[Document]) -> int:
        added = restored = 0
        kept = self._kept_vectors.get(account_id)
        for document in documents:
            cursor = self.db.execute(
                "INSERT OR IGNORE INTO docs (account_id, folder, uid, date, subject, "
                "sender, message_id, size) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    account_id,
                    raw,
                    document.uid,
                    document.date,
                    document.subject,
                    document.sender,
                    document.message_id,
                    document.size,
                ),
            )
            if not cursor.rowcount:
                continue
            vector = kept.pop((raw, document.uid), None) if kept else None
            if vector is not None:
                self.db.execute(
                    "INSERT OR REPLACE INTO vectors (doc_id, vec) VALUES (?, ?)",
                    (cursor.lastrowid, vector),
                )
                restored += 1
            self.db.execute(
                "INSERT INTO fts (rowid, subject, sender, recipients, body, attachments, "
                "files) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    cursor.lastrowid,
                    document.subject,
                    document.sender,
                    document.recipients,
                    document.body,
                    document.attachments,
                    document.files,
                ),
            )
            if document.counts is not None:
                self.db.execute(
                    "INSERT OR REPLACE INTO file_counts (doc_id, files, failed, ocr, "
                    "ocr_blank, ocr_failed) VALUES (?, ?, ?, ?, ?, ?)",
                    (cursor.lastrowid, *document.counts.values()),
                )
            if document.attached is not None:
                self._attach(cursor.lastrowid, document.attached)
            if document.hosts is not None:
                self._keep_hosts(cursor.lastrowid, document.hosts)
            added += 1
        self.db.commit()
        if restored:
            self._vectors_changed()
        if added:
            self.dirty = True
        return added

    # --- the files each message carries ---------------------------------------

    def _attach(self, doc_id: int, files: list[tuple[str, int]]) -> None:
        rows = [
            (doc_id, mailstats.KINDS.index(kind) if kind in mailstats.KINDS else
             len(mailstats.KINDS) - 1, max(0, int(size)))
            for kind, size in files
        ] or [(doc_id, NO_FILE, 0)]
        self.db.executemany("INSERT INTO attached (doc_id, kind, size) VALUES (?, ?, ?)", rows)

    def unstructured(self, account_id: str, raw: str) -> list[int]:
        """The UIDs of a folder whose files are not counted yet, newest first."""
        return [
            int(uid)
            for (uid,) in self.db.execute(
                "SELECT d.uid FROM docs d WHERE d.account_id = ? AND d.folder = ? "
                "AND NOT EXISTS (SELECT 1 FROM attached a WHERE a.doc_id = d.id) "
                "ORDER BY d.uid DESC",
                (account_id, raw),
            )
        ]

    def set_attached(
        self, account_id: str, raw: str, found: dict[int, list[tuple[str, int]]]
    ) -> int:
        """Keep the files of messages already indexed, by UID."""
        done = 0
        for uid, files in found.items():
            row = self.db.execute(
                "SELECT id FROM docs WHERE account_id = ? AND folder = ? AND uid = ?",
                (account_id, raw, uid),
            ).fetchone()
            if row is None:
                continue
            self.db.execute("DELETE FROM attached WHERE doc_id = ?", (row[0],))
            self._attach(row[0], files)
            done += 1
        self.db.commit()
        if done:
            self.dirty = True
        return done

    # --- what the blocklists look at, in the inbox ----------------------------

    def _keep_hosts(self, doc_id: int, found: listbook.Digest) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO hosts (doc_id, senders, links) VALUES (?, ?, ?)",
            (doc_id, "\n".join(found.senders), "\n".join(found.links)),
        )

    def waiting(self, account_id: str, raw: str, role: str, files: bool = False) -> bool:
        """Whether messages of a folder already indexed still wait for
        something a later release keeps (their files, their file counts with
        ``files``, the inbox's domains): such a folder is read again even when
        its STATUS did not change."""
        if files and role not in NO_FILES_ROLES and self.uncounted(account_id, raw, limit=1):
            return True
        if role not in UNCOUNTED_ROLES and self.db.execute(
            "SELECT 1 FROM docs d WHERE d.account_id = ? AND d.folder = ? "
            "AND NOT EXISTS (SELECT 1 FROM attached a WHERE a.doc_id = d.id) LIMIT 1",
            (account_id, raw),
        ).fetchone():
            return True
        return bool(
            is_inbox(raw)
            and self.db.execute(
                "SELECT 1 FROM docs d WHERE d.account_id = ? AND d.folder = ? "
                "AND NOT EXISTS (SELECT 1 FROM hosts h WHERE h.doc_id = d.id) LIMIT 1",
                (account_id, raw),
            ).fetchone()
        )

    def uncounted(self, account_id: str, raw: str, limit: int = -1) -> list[int]:
        """The UIDs of a folder whose files were read before the index counted
        them (or never read), newest first."""
        return [
            int(uid)
            for (uid,) in self.db.execute(
                "SELECT d.uid FROM docs d WHERE d.account_id = ? AND d.folder = ? "
                "AND NOT EXISTS (SELECT 1 FROM file_counts f WHERE f.doc_id = d.id) "
                "ORDER BY d.uid DESC LIMIT ?",
                (account_id, raw, limit),
            )
        ]

    def set_files(
        self, account_id: str, raw: str, documents: list[Document], asked: list[int]
    ) -> int:
        """Keep the text and the counts of the files of messages already
        indexed, read again. A message of ``asked`` the server no longer sent
        has no file to count: it is kept with none, rather than asked for at
        every round."""
        done = 0
        read = {document.uid: document for document in documents}
        for uid in asked:
            row = self.db.execute(
                "SELECT id FROM docs WHERE account_id = ? AND folder = ? AND uid = ?",
                (account_id, raw, uid),
            ).fetchone()
            if row is None:
                continue
            document = read.get(uid)
            if document is not None:
                self.db.execute("UPDATE fts SET files = ? WHERE rowid = ?",
                                (document.files, row[0]))
            counts = (document.counts if document is not None and document.counts is not None
                      else extract.FileCounts())
            self.db.execute(
                "INSERT OR REPLACE INTO file_counts (doc_id, files, failed, ocr, "
                "ocr_blank, ocr_failed) VALUES (?, ?, ?, ?, ?, ?)",
                (row[0], *counts.values()),
            )
            done += 1
        self.db.commit()
        if done:
            self.dirty = True
        return done

    def unhosted(self, account_id: str, raw: str) -> list[int]:
        """The UIDs of a folder whose domains are not kept yet, newest first."""
        return [
            int(uid)
            for (uid,) in self.db.execute(
                "SELECT d.uid FROM docs d WHERE d.account_id = ? AND d.folder = ? "
                "AND NOT EXISTS (SELECT 1 FROM hosts h WHERE h.doc_id = d.id) "
                "ORDER BY d.uid DESC",
                (account_id, raw),
            )
        ]

    def set_hosts(self, account_id: str, raw: str, found: dict[int, listbook.Digest]) -> int:
        """Keep the domains of messages already indexed, by UID."""
        done = 0
        for uid, digest in found.items():
            row = self.db.execute(
                "SELECT id FROM docs WHERE account_id = ? AND folder = ? AND uid = ?",
                (account_id, raw, uid),
            ).fetchone()
            if row is None:
                continue
            self._keep_hosts(row[0], digest)
            done += 1
        self.db.commit()
        if done:
            self.dirty = True
        return done

    def inbox_kept(self, account_id: str, uidvalidity: int) -> dict[int, Kept]:
        """The messages of a mailbox's inbox whose domains the index keeps, by
        UID; nothing when the index does not hold that inbox as the server
        numbers it now (``uidvalidity``)."""
        if not self.available or not uidvalidity:
            return {}
        row = self.db.execute(
            "SELECT raw, uidvalidity FROM folders WHERE account_id = ? AND upper(raw) = 'INBOX'",
            (account_id,),
        ).fetchone()
        if row is None or int(row[1]) != int(uidvalidity):
            return {}
        return {
            int(uid): Kept(
                int(uid), date, subject, sender,
                listbook.Digest(
                    tuple(senders.split("\n")) if senders else (),
                    tuple(links.split("\n")) if links else (),
                ),
            )
            for uid, date, subject, sender, senders, links in self.db.execute(
                "SELECT d.uid, d.date, d.subject, d.sender, h.senders, h.links "
                "FROM docs d JOIN hosts h ON h.doc_id = d.id "
                "WHERE d.account_id = ? AND d.folder = ?",
                (account_id, row[0]),
            )
        }

    def totals(self, account_ids: list[str], *, people: bool = True) -> mailstats.AllMail:
        """Everything indexed of some mailboxes, whatever its age: the people
        written to, the spam kept in Junk and the files received and sent.

        ``people`` adds the addresses (recipients, spam senders): only for the
        mailboxes' own user. Files are counted from the messages whose
        structure was read (``counted`` of ``messages``).
        """
        out = mailstats.AllMail()
        if not account_ids:
            return out
        marks = ",".join("?" * len(account_ids))
        joined = (
            "FROM docs d LEFT JOIN folders f ON f.account_id = d.account_id "
            f"AND f.raw = d.folder WHERE d.account_id IN ({marks})"
        )
        roles = {
            str(role)
            for (role,) in self.db.execute(
                f"SELECT DISTINCT role FROM folders WHERE account_id IN ({marks})", account_ids
            )
        }
        out.has_sent, out.has_junk = "sent" in roles, "junk" in roles
        for role, count in self.db.execute(
            f"SELECT coalesce(f.role, ''), count(*) {joined} GROUP BY 1", account_ids
        ):
            if role == "junk":
                out.spam += int(count)
            elif role not in ("sent", "drafts", "trash"):
                out.received += int(count)
            if role not in UNCOUNTED_ROLES:
                out.messages += int(count)
        kept = "coalesce(f.role, '') NOT IN ({})".format(
            ", ".join(f"'{role}'" for role in sorted(UNCOUNTED_ROLES))
        )
        out.counted = int(self.db.execute(
            f"SELECT count(*) {joined} AND {kept} AND EXISTS "
            "(SELECT 1 FROM attached a WHERE a.doc_id = d.id)",
            account_ids,
        ).fetchone()[0])
        side = "CASE WHEN coalesce(f.role, '') = 'sent' THEN 1 ELSE 0 END"
        sides = {0: out.files_in, 1: out.files_out}
        for sent, kind, files, size, largest in self.db.execute(
            f"SELECT {side}, a.kind, count(*), sum(a.size), max(a.size) FROM attached a "
            "JOIN docs d ON d.id = a.doc_id LEFT JOIN folders f ON f.account_id = d.account_id "
            f"AND f.raw = d.folder WHERE d.account_id IN ({marks}) AND a.kind >= 0 AND {kept} "
            "GROUP BY 1, 2",
            account_ids,
        ):
            tally = sides[int(sent)]
            name = mailstats.KINDS[kind] if 0 <= kind < len(mailstats.KINDS) else "Other"
            entry = tally.kinds.setdefault(name, [0, 0])
            entry[0] += int(files)
            entry[1] += int(size or 0)
            tally.files += int(files)
            tally.bytes += int(size or 0)
            tally.largest = max(tally.largest, int(largest or 0))
        for sent, messages in self.db.execute(
            f"SELECT {side}, count(DISTINCT a.doc_id) FROM attached a "
            "JOIN docs d ON d.id = a.doc_id LEFT JOIN folders f ON f.account_id = d.account_id "
            f"AND f.raw = d.folder WHERE d.account_id IN ({marks}) AND a.kind >= 0 AND {kept} "
            "GROUP BY 1",
            account_ids,
        ):
            sides[int(sent)].messages = int(messages)
        if not people:
            return out
        for (recipients,) in self.db.execute(
            "SELECT t.recipients FROM docs d JOIN folders f ON f.account_id = d.account_id "
            f"AND f.raw = d.folder JOIN fts t ON t.rowid = d.id WHERE d.account_id IN ({marks}) "
            "AND f.role = 'sent'",
            account_ids,
        ):
            for address in {_address(found) for found in
                            email.utils.getaddresses([str(recipients or "")])}:
                if address:
                    out.recipients[address] += 1
                    out.recipient_domains[address.rpartition("@")[2]] += 1
        for sender, count in self.db.execute(
            "SELECT d.sender, count(*) FROM docs d JOIN folders f ON f.account_id = d.account_id "
            f"AND f.raw = d.folder WHERE d.account_id IN ({marks}) AND f.role = 'junk' "
            "GROUP BY d.sender",
            account_ids,
        ):
            found = email.utils.getaddresses([str(sender)])
            address = _address(found[0]) if found else ""
            if address:
                out.spam_senders[address] += int(count)
                out.spam_domains[address.rpartition("@")[2]] += int(count)
        return out

    def _delete_docs(self, where: str, params: tuple[Any, ...]) -> int:
        ids = [row[0] for row in self.db.execute(f"SELECT id FROM docs WHERE {where}", params)]
        for start in range(0, len(ids), 500):
            chunk = ids[start : start + 500]
            marks = ",".join("?" * len(chunk))
            self.db.execute(f"DELETE FROM fts WHERE rowid IN ({marks})", chunk)
            self.db.execute(f"DELETE FROM vectors WHERE doc_id IN ({marks})", chunk)
            self.db.execute(f"DELETE FROM file_counts WHERE doc_id IN ({marks})", chunk)
            self.db.execute(f"DELETE FROM attached WHERE doc_id IN ({marks})", chunk)
            self.db.execute(f"DELETE FROM hosts WHERE doc_id IN ({marks})", chunk)
            self.db.execute(f"DELETE FROM docs WHERE id IN ({marks})", chunk)
        if ids:
            self._vectors_changed()
        return len(ids)

    # --- vectors, for the search by meaning (mail_mcp.semantic) ---------------

    def _vectors_changed(self) -> None:
        self._vectors_version += 1
        self._matrix = None

    def vector_model(self) -> str:
        row = self.db.execute("SELECT value FROM info WHERE key = 'vectors_model'").fetchone()
        return row[0] if row else ""

    def set_vector_model(self, model_id: str) -> None:
        """The model the vectors come from; another one's vectors are dropped."""
        if self.vector_model() == model_id:
            return
        dropped = self.db.execute("DELETE FROM vectors").rowcount
        self.db.execute("DELETE FROM theme_names")  # middles in the old model's space
        self.db.execute(
            "INSERT OR REPLACE INTO info (key, value) VALUES ('vectors_model', ?)", (model_id,)
        )
        self.db.commit()
        self.dirty = True
        self._vectors_changed()
        if dropped:
            logger.info("The model changed: computing %d vector(s) again.", dropped)

    def pending_vectors(self, account_ids: list[str], limit: int) -> list[tuple[int, str, str]]:
        """``(doc id, subject, text)`` of messages without a vector, newest first.

        Trash and Junk are left out: the search by meaning does not cover them.
        """
        if not account_ids:
            return []
        marks = ",".join("?" * len(account_ids))
        return [
            (int(doc_id), subject or "", body or "")
            for doc_id, subject, body in self.db.execute(
                "SELECT d.id, d.subject, fts.body FROM docs d "
                "JOIN fts ON fts.rowid = d.id "
                f"WHERE d.account_id IN ({marks}) AND {_NOT_APART} "
                "AND NOT EXISTS (SELECT 1 FROM vectors v WHERE v.doc_id = d.id) "
                "ORDER BY d.date IS NULL, d.date DESC, d.id DESC LIMIT ?",
                [*account_ids, max(0, limit)],
            )
        ]

    def add_vectors(self, rows: list[tuple[int, str, bytes]]) -> int:
        """Store ``(doc id, subject, vector)``; a message gone meanwhile is skipped.

        The subject must still match: the id of a message dropped while its
        vector was computed may already belong to another one.
        """
        added = 0
        for doc_id, subject, vector in rows:
            added += self.db.execute(
                "INSERT OR REPLACE INTO vectors (doc_id, vec) SELECT ?, ? "
                "WHERE EXISTS (SELECT 1 FROM docs WHERE id = ? AND subject = ?)",
                (doc_id, vector, doc_id, subject),
            ).rowcount
        self.db.commit()
        if added:
            self.dirty = True
            self._vectors_changed()
        return added

    def keep_vectors(self, account_ids: set[str]) -> int:
        """Drop the vectors of every mailbox not in ``account_ids``."""
        marks = ",".join("?" * len(account_ids))
        outside = f"WHERE account_id NOT IN ({marks})" if account_ids else ""
        removed = self.db.execute(
            f"DELETE FROM vectors WHERE doc_id IN (SELECT id FROM docs {outside})",
            sorted(account_ids),
        ).rowcount
        # Theme names of a set that holds a mailbox no longer searched by meaning.
        names_gone = [
            key
            for (key,) in self.db.execute("SELECT DISTINCT accounts FROM theme_names")
            if not set(key.split("\n")) <= account_ids
        ]
        for key in names_gone:
            self.db.execute("DELETE FROM theme_names WHERE accounts = ?", (key,))
        self.db.commit()
        if removed or names_gone:
            self.dirty = True
        if removed:
            self._vectors_changed()
        return removed

    # --- names of the themes ----------------------------------------------

    @staticmethod
    def _theme_key(account_ids: list[str]) -> str:
        return "\n".join(sorted(set(account_ids)))

    def theme_names(self, account_ids: list[str]) -> list[tuple[bytes, str]]:
        """``(middle of the group, float32 bytes; name)`` kept for a set of
        mailboxes (:mod:`mail_mcp.themes`)."""
        return [
            (bytes(vec), str(name))
            for vec, name in self.db.execute(
                "SELECT vec, name FROM theme_names WHERE accounts = ? ORDER BY position",
                (self._theme_key(account_ids),),
            )
        ]

    def set_theme_names(self, account_ids: list[str], names: list[tuple[bytes, str]]) -> bool:
        """Keep these names for a set of mailboxes, in place of the last ones;
        False when nothing changed."""
        rows = [(bytes(vec), str(name)) for vec, name in names]
        if not account_ids or rows == self.theme_names(account_ids):
            return False
        key = self._theme_key(account_ids)
        self.db.execute("DELETE FROM theme_names WHERE accounts = ?", (key,))
        self.db.executemany(
            "INSERT INTO theme_names (accounts, position, vec, name) VALUES (?, ?, ?, ?)",
            [(key, position, vec, name) for position, (vec, name) in enumerate(rows)],
        )
        self.db.commit()
        self.dirty = True
        return True

    def vector_status(self, account_id: str) -> tuple[int, int]:
        """``(messages with a vector, messages the search by meaning covers)``."""
        row = self.db.execute(
            "SELECT count(*), count(v.doc_id) FROM docs d "
            "LEFT JOIN vectors v ON v.doc_id = d.id "
            f"WHERE d.account_id = ? AND {_NOT_APART}",
            (account_id,),
        ).fetchone()
        return int(row[1] or 0), int(row[0] or 0)

    def vector_count(self) -> int:
        return int(self.db.execute("SELECT count(*) FROM vectors").fetchone()[0])

    def _vector_matrix(self) -> tuple[Any, Any]:
        """``(doc ids, int8 matrix)`` of every vector, kept until one changes."""
        from mail_mcp.semantic import stack

        if self._matrix is not None and self._matrix[0] == self._vectors_version:
            return self._matrix[1], self._matrix[2]
        doc_ids, matrix = stack(self.db.execute("SELECT doc_id, vec FROM vectors ORDER BY doc_id"))
        self._matrix = (self._vectors_version, doc_ids, matrix)
        return doc_ids, matrix

    def nearest(
        self, vector: Any, clause: str, params: list[Any], limit: int
    ) -> list[tuple[int, float]]:
        """``(doc id, similarity)`` of the messages closest to ``vector`` that
        ``clause`` (over ``docs d``) keeps, closest first."""
        from mail_mcp.semantic import closest

        doc_ids, matrix = self._vector_matrix()
        if not len(doc_ids):
            return []
        rows = self.db.execute(f"SELECT d.id FROM docs d WHERE {clause}", params)
        allowed = (row[0] for row in rows)
        return closest(doc_ids, matrix, allowed, vector, limit)

    # --- reading ------------------------------------------------------------

    def knows(self, account_id: str, address: str) -> bool | None:
        """Whether ``address`` wrote to, or was written to by, this mailbox,
        Junk left out; None when the mailbox is not indexed."""
        address = address.strip().lower()
        words = re.findall(r"\w+", address)
        if "@" not in address or not words:
            return False
        if self.db.execute(
            "SELECT 1 FROM accounts WHERE account_id = ?", (account_id,)
        ).fetchone() is None:
            return None
        phrase = '"' + " ".join(words) + '"'
        exact = re.compile(rf"(?<![\w.+-]){re.escape(address)}(?![\w-]|\.\w)")
        rows = self.db.execute(
            "SELECT fts.sender, fts.recipients FROM fts JOIN docs d ON d.id = fts.rowid "
            "LEFT JOIN folders f ON f.account_id = d.account_id AND f.raw = d.folder "
            "WHERE d.account_id = ? AND coalesce(f.role, '') != 'junk' "
            "AND fts MATCH ? LIMIT 200",
            (account_id, "{sender recipients} : " + phrase),
        ).fetchall()
        return any(exact.search(f"{sender} {recipients}".lower()) for sender, recipients in rows)

    def status(self, account_id: str) -> dict[str, Any] | None:
        """Where the index of one mailbox stands, for the UI and the tools."""
        row = self.db.execute(
            "SELECT synced_at, error, backlog FROM accounts WHERE account_id = ?",
            (account_id,),
        ).fetchone()
        if row is None:
            return None
        count = self.db.execute(
            "SELECT count(*) FROM docs WHERE account_id = ?", (account_id,)
        ).fetchone()[0]
        return {
            "messages": int(count),
            "synced_at": float(row[0] or 0),
            "error": row[1] or "",
            "backlog": int(row[2] or 0),
        }

    def file_figures(self, account_id: str) -> dict[str, int]:
        """What reading the attached files of one mailbox gave, in all.

        ``counted`` messages were read with their files since the counts
        began, of ``readable``: the messages whose files are read (all but
        Junk). The others were read before, and are not in the figures.
        """
        row = self.db.execute(
            "SELECT count(*), coalesce(sum(f.files), 0), coalesce(sum(f.failed), 0), "
            "coalesce(sum(f.ocr), 0), coalesce(sum(f.ocr_blank), 0), "
            "coalesce(sum(f.ocr_failed), 0) FROM docs d "
            "JOIN file_counts f ON f.doc_id = d.id WHERE d.account_id = ?",
            (account_id,),
        ).fetchone()
        readable = self.db.execute(
            "SELECT count(*) FROM docs WHERE account_id = ? AND folder NOT IN "
            "(SELECT raw FROM folders WHERE account_id = ? AND role IN "
            f"({','.join('?' * len(NO_FILES_ROLES))}))",
            (account_id, account_id, *sorted(NO_FILES_ROLES)),
        ).fetchone()[0]
        names = ("counted", "files", "failed", "ocr", "ocr_blank", "ocr_failed")
        figures = {name: int(value or 0) for name, value in zip(names, row, strict=True)}
        figures["readable"] = int(readable or 0)
        return figures

    def size_bytes(self) -> int:
        """The size of the database, wherever it is."""
        pages = self.db.execute("PRAGMA page_count").fetchone()[0]
        size = self.db.execute("PRAGMA page_size").fetchone()[0]
        return int(pages) * int(size)

    def memory_bytes(self) -> int:
        """What the index holds in memory: its cache of pages, at most, and
        the vectors of the search by meaning once a search loaded them."""
        cache = CACHE_KIB * 1024 if self.path is not None and self._keys else self.size_bytes()
        matrix = self._matrix[2] if self._matrix is not None else None
        return cache + (int(getattr(matrix, "nbytes", 0)) if matrix is not None else 0)

    def snapshot_info(self) -> tuple[int, float] | None:
        """``(size, last written)`` of the encrypted file and its log, or None
        without one."""
        if self.path is None or not self._keys:
            return None
        try:
            stat = self.path.stat()
        except OSError:
            return None
        return cipherdb.disk_bytes(self.path), stat.st_mtime

    def detail(self, account_id: str) -> dict[str, Any]:
        """Folders, size and date range of what one mailbox has in the index.

        Read from the small ``docs`` and ``folders`` tables only, never the
        text, so it stays cheap on a large index. Messages and size count
        everything indexed; the date range leaves Trash and Junk out, where
        spam carries made-up dates.
        """
        folders = self.db.execute(
            "SELECT count(*) FROM folders WHERE account_id = ?", (account_id,)
        ).fetchone()[0]
        row = self.db.execute(
            "SELECT count(*), coalesce(sum(size), 0) FROM docs WHERE account_id = ?",
            (account_id,),
        ).fetchone()
        dates = self.db.execute(
            f"SELECT min(d.date), max(d.date) FROM docs d WHERE d.account_id = ? AND {_NOT_APART}",
            (account_id,),
        ).fetchone()
        return {
            "folders": int(folders or 0),
            "messages": int(row[0] or 0),
            "bytes": int(row[1] or 0),
            "oldest": float(dates[0]) if dates[0] else None,
            "newest": float(dates[1]) if dates[1] else None,
        }

    def mailbox_figures(self, account_id: str, *, now: float | None = None) -> dict[str, Any]:
        """When the indexed mail of one mailbox arrived, where it sits, how big it is.

        From the ``docs`` and ``folders`` tables only. Dates are those of the
        messages (their Date header, else when the server received them), in
        the server's time zone; dates before 1980 or in the future are left out.
        Arrivals and sizes leave Trash and Junk out; ``roles`` counts them.
        """
        ceiling = (now if now is not None else time.time()) + 86400
        bounds = (account_id, 315532800, ceiling)
        dated = f"d.account_id = ? AND d.date >= ? AND d.date < ? AND {_NOT_APART}"
        months = [
            (str(month), int(count))
            for month, count in self.db.execute(
                "SELECT strftime('%Y-%m', d.date, 'unixepoch', 'localtime') AS m, count(*) "
                f"FROM docs d WHERE {dated} GROUP BY m ORDER BY m",
                bounds,
            )
        ]
        grid = [[0] * 24 for _ in range(7)]
        for weekday, hour, count in self.db.execute(
            "SELECT CAST(strftime('%w', d.date, 'unixepoch', 'localtime') AS INTEGER), "
            "CAST(strftime('%H', d.date, 'unixepoch', 'localtime') AS INTEGER), count(*) "
            f"FROM docs d WHERE {dated} GROUP BY 1, 2",
            bounds,
        ):
            grid[(int(weekday) + 6) % 7][int(hour)] = int(count)
        roles: dict[str, int] = {}
        for raw, role, count in self.db.execute(
            "SELECT d.folder, coalesce(f.role, ''), count(*) FROM docs d "
            "LEFT JOIN folders f ON f.account_id = d.account_id AND f.raw = d.folder "
            "WHERE d.account_id = ? GROUP BY d.folder",
            (account_id,),
        ):
            name = "inbox" if str(raw).upper() == "INBOX" else (role or "other")
            roles[name] = roles.get(name, 0) + int(count)
        sizes = [
            int(size)
            for (size,) in self.db.execute(
                f"SELECT d.size FROM docs d WHERE d.account_id = ? AND {_NOT_APART} "
                "ORDER BY d.size",
                (account_id,),
            )
        ]
        return {
            "months": months,
            "week_grid": grid,
            "roles": sorted(roles.items(), key=lambda item: (-item[1], item[0])),
            "median_size": sizes[len(sizes) // 2] if sizes else 0,
            "largest_size": sizes[-1] if sizes else 0,
        }

    def senders(self, account_ids: list[str]) -> tuple[Counter, Counter]:
        """``(messages per sender address, per domain)`` of all the indexed mail
        received: Sent, Drafts, Junk and Trash are left out.
        """
        senders: Counter = Counter()
        if not account_ids:
            return senders, Counter()
        marks = ",".join("?" * len(account_ids))
        for sender, count in self.db.execute(
            "SELECT d.sender, count(*) FROM docs d "
            "LEFT JOIN folders f ON f.account_id = d.account_id AND f.raw = d.folder "
            f"WHERE d.account_id IN ({marks}) "
            "AND coalesce(f.role, '') NOT IN ('sent', 'drafts', 'junk', 'trash') "
            "GROUP BY d.sender",
            account_ids,
        ):
            found = email.utils.getaddresses([str(sender)])
            address = _address(found[0]) if found else ""
            if address:
                senders[address] += int(count)
        domains: Counter = Counter()
        for address, count in senders.items():
            domains[address.rpartition("@")[2]] += count
        return senders, domains

    def received_page(
        self, account_ids: list[str], *, after: int = 0, limit: int = 5000
    ) -> list[tuple[int, float | None, str, bytes]]:
        """One page of ``(doc id, date, subject, vector)`` of the mail received
        that has a vector, by doc id, from just after ``after`` (the id of the
        last row of the previous page). Sent, Drafts, Junk and Trash are left
        out. A page at a time leaves the event loop free between pages,
        however much mail there is; by id, each page is a short walk."""
        if not account_ids:
            return []
        marks = ",".join("?" * len(account_ids))
        return self.db.execute(
            "SELECT d.id, d.date, d.subject, v.vec FROM docs d "
            "JOIN vectors v ON v.doc_id = d.id "
            "LEFT JOIN folders f ON f.account_id = d.account_id AND f.raw = d.folder "
            f"WHERE d.id > ? AND +d.account_id IN ({marks}) "
            "AND coalesce(f.role, '') NOT IN ('sent', 'drafts', 'junk', 'trash') "
            "ORDER BY d.id LIMIT ?",
            [after, *account_ids, limit],
        ).fetchall()

    def received_vectors(
        self, account_ids: list[str], since: float
    ) -> tuple[list[float], list[str], Any]:
        """``(dates, subjects, int8 matrix)`` of the mail received since then
        that has a vector, oldest first. Sent, Drafts, Junk and Trash are left
        out, and so is a vector of another width than the first."""
        from mail_mcp.semantic import stack

        if not account_ids:
            return [], [], stack([])[1]
        marks = ",".join("?" * len(account_ids))
        rows = self.db.execute(
            "SELECT d.date, d.subject, v.vec FROM docs d "
            "JOIN vectors v ON v.doc_id = d.id "
            "LEFT JOIN folders f ON f.account_id = d.account_id AND f.raw = d.folder "
            f"WHERE d.account_id IN ({marks}) AND d.date >= ? AND d.date <= ? "
            "AND coalesce(f.role, '') NOT IN ('sent', 'drafts', 'junk', 'trash') "
            "ORDER BY d.date, d.id",
            [*account_ids, since, time.time() + 3600],
        ).fetchall()
        kept, matrix = stack((position, row[2]) for position, row in enumerate(rows))
        return (
            [float(rows[i][0]) for i in kept],
            [rows[i][1] or "" for i in kept],
            matrix,
        )

    def matching_folders(self, account_ids: list[str], folder: str) -> list[tuple[str, str]]:
        """``(account_id, raw)`` of the indexed folders a name or role designates."""
        wanted = folder.strip()
        lowered = wanted.casefold()
        out: list[tuple[str, str]] = []
        marks = ",".join("?" * len(account_ids))
        for account_id, raw, name, role in self.db.execute(
            f"SELECT account_id, raw, name, role FROM folders WHERE account_id IN ({marks})",
            account_ids,
        ):
            if (
                raw == wanted
                or name.casefold() == lowered
                or (role and role == lowered)
                or (lowered == "inbox" and raw.upper() == "INBOX")
            ):
                out.append((account_id, raw))
        return out

    def search(
        self,
        query: str | None,
        account_ids: list[str],
        *,
        folder: str | None = None,
        hidden: dict[str, list[str]] | None = None,
        scope: str = "mail",
        since: float | None = None,
        before: float | None = None,
        limit: int = 20,
        newest_first: bool = False,
    ) -> tuple[list[Hit], int]:
        """``(hits, total)`` for a query over some mailboxes.

        ``scope`` "mail" searches every folder but Trash and Junk, unless
        ``folder`` names one; "trash" and "junk" search only those. In Trash
        and Junk the query may be left empty: the newest messages come back.
        ``hidden``: per mailbox, the protected folders left out (mail_mcp.protected).
        """
        if scope not in SCOPES:
            raise ValueError(f"unknown scope {scope!r}")
        if not account_ids:
            return [], 0
        listing = scope != "mail" and not (query or "").strip()
        expression = "" if listing else fts_query(query or "")
        filters = self._filters(account_ids, folder, scope, since, before, hidden)
        if filters is None:
            return [], 0
        clause, params = filters
        if listing:
            return self._newest(clause, params, limit)
        weights = ", ".join(str(weight) for weight in WEIGHTS)
        order = "d.date DESC" if newest_first else f"bm25(fts, {weights})"
        # CROSS JOIN keeps the FTS lookup outermost: left to itself, SQLite
        # may walk every message of the mailbox and test each one instead.
        # The excerpts are cut afterwards, for the rows kept only: in the
        # sorted query they would be cut for every match.
        try:
            total = self.db.execute(
                f"SELECT count(*) FROM fts CROSS JOIN docs d ON d.id = fts.rowid "
                f"WHERE fts MATCH ? AND {clause}",
                [expression, *params],
            ).fetchone()[0]
            rows = self.db.execute(
                "SELECT d.id, d.account_id, coalesce(f.name, d.folder), d.uid, "
                "d.subject, d.sender, d.date, coalesce(f.role, '') "
                "FROM fts CROSS JOIN docs d ON d.id = fts.rowid "
                "LEFT JOIN folders f ON f.account_id = d.account_id AND f.raw = d.folder "
                f"WHERE fts MATCH ? AND {clause} ORDER BY {order} LIMIT ?",
                [expression, *params, max(0, limit)],
            ).fetchall()
            hits = []
            for row in rows:
                # From the message's text, or from a file when the match is there.
                text, files = self.db.execute(
                    "SELECT snippet(fts, 3, '**', '**', '…', 24), "
                    "snippet(fts, 5, '**', '**', '…', 24) FROM fts "
                    "WHERE fts MATCH ? AND rowid = ?",
                    (expression, row[0]),
                ).fetchone() or ("", "")
                from_file = "**" not in (text or "") and "**" in (files or "")
                hits.append(
                    Hit(
                        account_id=row[1],
                        folder=row[2],
                        uid=int(row[3]),
                        subject=row[4],
                        sender=row[5],
                        date=row[6],
                        excerpt=(files if from_file else text) or "",
                        excerpt_from="attachment" if from_file else "text",
                        role=row[7],
                    )
                )
        except cipherdb.module().OperationalError as e:
            raise QueryError(f"That query cannot be run: {e}.") from e
        return hits, int(total)

    def _filters(
        self,
        account_ids: list[str],
        folder: str | None,
        scope: str,
        since: float | None,
        before: float | None,
        hidden: dict[str, list[str]] | None = None,
    ) -> tuple[str, list[Any]] | None:
        """The WHERE clause over ``docs d`` of a search, or None when ``folder``
        names no indexed folder."""
        where = [f"d.account_id IN ({','.join('?' * len(account_ids))})"]
        params: list[Any] = [*account_ids]
        if scope != "mail":
            where.append(f"{_ROLE_OF} = ?")
            params.append(scope)
        elif not folder:
            where.append(_NOT_APART)
        if folder:
            pairs = self.matching_folders(account_ids, folder)
            if not pairs:
                return None
            where.append(
                "(" + " OR ".join("(d.account_id = ? AND d.folder = ?)" for _ in pairs) + ")"
            )
            for pair in pairs:
                params.extend(pair)
        for account_id, names in (hidden or {}).items():
            raws = self.hidden_raws(account_id, names)
            if raws:
                where.append(
                    f"NOT (d.account_id = ? AND d.folder IN ({','.join('?' * len(raws))}))"
                )
                params.extend([account_id, *raws])
        if since is not None:
            where.append("d.date >= ?")
            params.append(since)
        if before is not None:
            where.append("d.date < ?")
            params.append(before)
        return " AND ".join(where), params

    def hidden_raws(self, account_id: str, names: list[str]) -> list[str]:
        """The raw names of the indexed folders of a mailbox that ``names``
        protect, subfolders included (mail_mcp.protected)."""
        if not names:
            return []
        from mail_mcp.protected import covers

        return [
            raw
            for raw, name, role in self.db.execute(
                "SELECT raw, name, role FROM folders WHERE account_id = ?", (account_id,)
            )
            if covers(names, name=name, raw=raw, role=role)
        ]

    def search_meaning(
        self,
        query: str,
        vector: Any,
        account_ids: list[str],
        *,
        folder: str | None = None,
        hidden: dict[str, list[str]] | None = None,
        since: float | None = None,
        before: float | None = None,
        limit: int = 20,
    ) -> list[Hit]:
        """The messages closest in meaning to ``query``, best first.

        Two rankings are fused (reciprocal rank fusion): by meaning, from the
        vectors, and by words, from the full-text index, so that a message
        both close in meaning and holding the words comes first. Trash and
        Junk are left out unless ``folder`` names them (they have no
        vectors: only their words count there).
        """
        if not account_ids or limit <= 0:
            return []
        filters = self._filters(account_ids, folder, "mail", since, before, hidden)
        if filters is None:
            return []
        clause, params = filters
        candidates = max(FUSED, 2 * limit)
        by_meaning = [doc_id for doc_id, _ in self.nearest(vector, clause, params, candidates)]
        by_words: list[int] = []
        snippets: dict[int, tuple[str, str]] = {}
        try:
            expression = fts_query(query)
        except QueryError:
            expression = ""
        if expression:
            weights = ", ".join(str(weight) for weight in WEIGHTS)
            try:
                for doc_id, text, files in self.db.execute(
                    "SELECT d.id, snippet(fts, 3, '**', '**', '…', 24), "
                    "snippet(fts, 5, '**', '**', '…', 24) "
                    "FROM fts CROSS JOIN docs d ON d.id = fts.rowid "
                    f"WHERE fts MATCH ? AND {clause} ORDER BY bm25(fts, {weights}) LIMIT ?",
                    [expression, *params, candidates],
                ):
                    by_words.append(int(doc_id))
                    snippets[int(doc_id)] = (text or "", files or "")
            except cipherdb.module().OperationalError:
                by_words = []
        fused: dict[int, float] = {}
        for ranking in (by_meaning, by_words):
            for rank, doc_id in enumerate(ranking):
                fused[doc_id] = fused.get(doc_id, 0.0) + 1.0 / (RRF_K + rank + 1)
        chosen = sorted(fused, key=lambda doc_id: -fused[doc_id])[:limit]
        return self._hits(chosen, snippets)

    def _hits(self, doc_ids: list[int], snippets: dict[int, tuple[str, str]]) -> list[Hit]:
        """Hits for these messages, in this order: the snippet where the words
        matched, else the start of the text."""
        hits = []
        for doc_id in doc_ids:
            row = self.db.execute(
                "SELECT d.account_id, coalesce(f.name, d.folder), d.uid, d.subject, d.sender, "
                "d.date, coalesce(f.role, ''), substr(fts.body, 1, 400) FROM docs d "
                "JOIN fts ON fts.rowid = d.id "
                "LEFT JOIN folders f ON f.account_id = d.account_id AND f.raw = d.folder "
                "WHERE d.id = ?",
                (doc_id,),
            ).fetchone()
            if row is None:
                continue
            text, files = snippets.get(doc_id, ("", ""))
            from_file = "**" not in text and "**" in files
            excerpt = (files if from_file else text) if "**" in text + files else ""
            if not excerpt:
                start = " ".join((row[7] or "").split())
                excerpt = start[:240] + ("…" if len(start) > 240 else "")
            hits.append(
                Hit(
                    account_id=row[0],
                    folder=row[1],
                    uid=int(row[2]),
                    subject=row[3],
                    sender=row[4],
                    date=row[5],
                    excerpt=excerpt,
                    excerpt_from="attachment" if from_file else "text",
                    role=row[6],
                )
            )
        return hits

    def _newest(self, clause: str, params: list[Any], limit: int) -> tuple[list[Hit], int]:
        """The newest messages that ``clause`` keeps, without excerpts."""
        total = self.db.execute(
            f"SELECT count(*) FROM docs d WHERE {clause}", params
        ).fetchone()[0]
        rows = self.db.execute(
            "SELECT d.account_id, coalesce(f.name, d.folder), d.uid, d.subject, d.sender, "
            "d.date, coalesce(f.role, '') FROM docs d "
            "LEFT JOIN folders f ON f.account_id = d.account_id AND f.raw = d.folder "
            f"WHERE {clause} ORDER BY d.date DESC, d.id DESC LIMIT ?",
            [*params, max(0, limit)],
        ).fetchall()
        hits = [
            Hit(
                account_id=row[0],
                folder=row[1],
                uid=int(row[2]),
                subject=row[3],
                sender=row[4],
                date=row[5],
                excerpt="",
                role=row[6],
            )
            for row in rows
        ]
        return hits, int(total)


# ---------------------------------------------------------------------------
# Keeping it current
# ---------------------------------------------------------------------------


def indexed_folders(folders: list[FolderInfo], account: MailAccount) -> list[FolderInfo]:
    """The folders worth indexing: all mail once, then Trash and Junk.

    A server with an "All Mail" folder (Gmail) holds every message there once,
    except those in Trash and Spam, so that folder is indexed with those two;
    anywhere else, every selectable folder but the virtual "Flagged" view.
    The folders the mailbox names as its Trash and Junk carry those roles,
    whatever the server says, so that searches keep them apart.
    """
    named = {
        role: name.casefold()
        for role, name in (("trash", account.trash_folder), ("junk", account.junk_folder))
        if name
    }
    selectable: list[FolderInfo] = []
    for folder in folders:
        if not folder.selectable:
            continue
        role = next(
            (role for role, name in named.items() if folder.name.casefold() == name),
            folder.role,
        )
        selectable.append(folder if role == folder.role else replace(folder, role=role))
    apart = [folder for folder in selectable if folder.role in APART_ROLES]
    every = [folder for folder in selectable if folder.role == "all"]
    if every:
        return every[:1] + apart
    return [folder for folder in selectable if folder.role not in SKIPPED_ROLES]


class Indexer:
    """Keeps the index current in the background for the web gateway.

    Each mailbox has its own pace: with :class:`~mail_mcp.habits.Habits`,
    from every minute when its mail usually pours in to every hour when it
    does not; without, or until a mailbox has enough history,
    ``interval``. :meth:`poke` brings one mailbox up to date now (the watch
    of its inbox heard of new mail), :meth:`wake` every mailbox (settings
    changed). A folder whose STATUS has not changed since it was last read
    in full is not listed again.
    """

    def __init__(
        self,
        index: MailIndex,
        accounts: Callable[[], list[MailAccount]],
        *,
        interval: float = DEFAULT_INTERVAL,
        workers: int = DEFAULT_WORKERS,
        client_factory: Callable[[MailAccount], ImapClient] = ImapClient,
        habits: Habits | None = None,
        on_added: Callable[[], None] | None = None,
    ):
        self.index = index
        self.on_added = on_added  # new mail went in (the search by meaning follows)
        self._accounts = accounts
        self.interval = max(30.0, float(interval))
        self.workers = max(1, min(MAX_WORKERS, int(workers)))
        self._client_factory = client_factory
        self.habits = habits
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._next: dict[str, float] = {}  # when each mailbox is due
        self._poked: set[str] = set()
        self._everyone = True
        self._seeded: dict[str, float] = {}
        # Folders found whole since this indexer started. One the file
        # says is whole is checked once for what a later release reads again
        # (MailIndex.waiting) before it is skipped.
        self._checked: set[tuple[str, str, str]] = set()
        # For the admin page: when the last round ran, and for how long.
        self.round_started_at = 0.0
        self.round_finished_at = 0.0
        self.round_seconds = 0.0

    @property
    def running(self) -> bool:
        """A round is under way right now."""
        return self.round_started_at > self.round_finished_at

    def wake(self) -> None:
        """Bring every mailbox up to date now: one was added, changed or removed."""
        self._everyone = True
        self._wake.set()

    def poke(self, account_id: str) -> None:
        """Bring one mailbox up to date now: new mail reached it."""
        self._poked.add(account_id)
        self._wake.set()

    def cadence(self, account: MailAccount, now: float | None = None) -> float:
        """Seconds between two rounds of this mailbox, at this time of day."""
        if self.habits is None:
            return self.interval
        return self.habits.interval(account.account_id, self.interval, now)

    def due_at(self, account_id: str) -> float | None:
        return self._next.get(account_id)

    async def start(self) -> None:
        if self._task is not None or not self.index.available:
            return
        if not self.index.loaded:
            await self.index.load()
        self._wake = asyncio.Event()
        self._everyone = True
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            # A round cut short may wait on a server to sign out: not for
            # long, the file is closed first. The index is whole between two
            # batches.
            await asyncio.wait([task], timeout=STOP_WAIT)
        await self.index.save(force=True)

    async def _run(self) -> None:
        while True:
            more = False
            try:
                more = await self._due_round()
                await self.index.save()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Index round failed; trying again later")
            if more:
                await asyncio.sleep(0)
                continue
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout=self._until_next())
            self._wake.clear()

    def _until_next(self) -> float:
        if not self._next:
            return self.interval
        return max(1.0, min(self._next.values()) - time.time())

    def _wanted(self) -> dict[str, MailAccount]:
        return {account.account_id: account for account in self._accounts() if account.index}

    async def _due_round(self) -> bool:
        """One round over the mailboxes that are due; True while some have mail left."""
        wanted = self._wanted()
        jobs.BOARD.keep_only(jobs.INDEX, wanted)
        if self.index.forget_except(set(wanted)):
            # A mailbox left the index: its mail must not stay on disk.
            await self.index.save(force=True)
        self._next = {key: due for key, due in self._next.items() if key in wanted}
        now = time.time()
        if self._everyone:
            due = list(wanted.values())
            self._everyone = False
        else:
            due = [
                account
                for key, account in wanted.items()
                if key in self._poked or self._next.get(key, 0) <= now
            ]
        self._poked -= {account.account_id for account in due}
        if not due:
            return False
        for account in due:  # read one after the other: the others wait their turn
            jobs.BOARD.job(jobs.INDEX, account.account_id, subject=account.address).queue()
        self.round_started_at = time.time()
        more = False
        try:
            for account in due:
                left = await self.sync_account(account)
                more = more or left
                self._next[account.account_id] = (
                    time.time() if left else time.time() + self.cadence(account)
                )
                jobs.BOARD.job(jobs.INDEX, account.account_id).plan(
                    self._next[account.account_id], again=left
                )
        finally:
            self.round_finished_at = time.time()
            self.round_seconds = self.round_finished_at - self.round_started_at
        return more

    async def run_once(self) -> bool:
        """One round over every indexed mailbox; True while some have mail left."""
        self.round_started_at = time.time()
        try:
            return await self._round()
        finally:
            self.round_finished_at = time.time()
            self.round_seconds = self.round_finished_at - self.round_started_at

    async def _round(self) -> bool:
        wanted = self._wanted()
        if self.index.forget_except(set(wanted)):
            # A mailbox left the index: its mail must not stay on disk.
            await self.index.save(force=True)
        more = False
        for account in wanted.values():
            if await self.sync_account(account):
                more = True
        return more

    def _seed(self, account: MailAccount) -> None:
        """Read a mailbox's arrival history from the index, now and then."""
        if self.habits is None:
            return
        now = time.time()
        known = self.habits.known(account.account_id, now)
        last = self._seeded.get(account.account_id, 0.0)
        if now - last < (RESEED_SECONDS if known else 3600):
            return
        since = now - HISTORY_DAYS * 86400
        self.habits.set(
            account.account_id, self.index.arrival_times(account.account_id, since),
            since=since, now=now,
        )
        self._seeded[account.account_id] = now

    async def sync_account(self, account: MailAccount, budget: int = ROUND) -> bool:
        """Bring one mailbox up to date, fetching at most ``budget`` messages."""
        index = self.index
        print_ = fingerprint(account)
        job = jobs.BOARD.job(jobs.INDEX, account.account_id, subject=account.address).start()
        index.begin_account(account.account_id, print_)
        self._seed(account)
        client = self._client_factory(account)
        backlog = unread = read_now = 0
        structures = STRUCTURE_ROUND
        try:
            folders = indexed_folders(await client.list_folders(refresh=True), account)
            index.keep_folders(account.account_id, {folder.raw_name for folder in folders})
            states = await client.folder_states([folder.raw_name for folder in folders])
            for folder in folders:
                key = (account.account_id, print_, folder.raw_name)
                state = states.get(folder.raw_name)
                if (
                    state is not None
                    and index.unchanged.get(key) == state
                    and index.folder_uidvalidity(account.account_id, folder.raw_name) == state[0]
                    and (
                        key in self._checked
                        or not index.waiting(account.account_id, folder.raw_name, folder.role,
                                             files=account.index_attachments)
                    )
                ):
                    self._checked.add(key)
                    continue
                index.unchanged.pop(key, None)
                fetched, left = await self._sync_folder(client, account, folder, budget)
                budget -= fetched
                read_now += fetched
                backlog += left
                read, waiting = (0, 0) if left else await self._structure_folder(
                    client, account, folder, structures
                )
                structures -= read
                unread += waiting
                hosted, unhosted = (0, 0) if left else await self._host_folder(
                    client, account, folder, budget
                )
                budget -= hosted
                unread += unhosted
                counted, uncounted = (0, 0) if left else await self._count_folder(
                    client, account, folder, budget
                )
                budget -= counted
                unread += uncounted
                if (not left and not waiting and not unhosted and not uncounted
                        and state is not None):
                    index.unchanged[key] = state
                    self._checked.add(key)
        except (ImapError, OSError) as e:
            detail = getattr(e, "message", "") or str(e)
            logger.warning("Indexing %s failed: %s", account.address, detail)
            index.finish_account(account.account_id, error=detail)
            job.fail(detail)
            return False
        except asyncio.CancelledError:
            job.stop()
            raise
        except Exception as e:
            job.fail(str(e) or type(e).__name__)
            raise
        finally:
            with contextlib.suppress(Exception):
                await client.close()
        index.finish_account(account.account_id, backlog=backlog)
        job.finish(read=read_now, left=backlog)
        return backlog > 0 or unread > 0

    async def _sync_folder(
        self, client: ImapClient, account: MailAccount, folder: FolderInfo, budget: int
    ) -> tuple[int, int]:
        """``(fetched, still missing)`` for one folder."""
        index = self.index
        account_id, raw = account.account_id, folder.raw_name
        uidvalidity, uids = await client.folder_uids(raw)
        known = index.folder_uidvalidity(account_id, raw)
        if known and uidvalidity and known != uidvalidity:
            logger.info("%s in %s was renumbered: indexing it again.", folder.name, account.address)
            index.drop_folder(account_id, raw)
        index.set_folder(account_id, folder, uidvalidity)
        present = set(uids)
        indexed = index.indexed_uids(account_id, raw)
        index.remove(account_id, raw, indexed - present)
        missing = sorted(present - indexed, reverse=True)  # newest first
        todo = missing[: max(0, budget)]
        files = account.index_attachments and folder.role not in NO_FILES_ROLES
        ocr = files and account.index_ocr
        job = jobs.BOARD.job(jobs.INDEX, account_id)
        job.advance(0, total=len(todo), step=folder.name)
        for start in range(0, len(todo), BATCH):
            batch = todo[start : start + BATCH]
            items = await client.fetch_for_index(raw, batch, FETCH_BYTES)
            structures = (
                None if folder.role in UNCOUNTED_ROLES else await _structures(client, raw, batch)
            )
            if files:
                await self._fetch_files(client, raw, items, ocr, structures)
            documents = await asyncio.to_thread(
                _documents, items, files, self.workers, ocr, is_inbox(raw)
            )
            if structures is not None:
                for document in documents:
                    document.attached = mailstats.files_of(structures.get(document.uid))
            if index.add(account_id, raw, documents) and self.on_added is not None:
                self.on_added()
            if self.habits is not None and folder.role not in NOT_ARRIVALS:
                floor = time.time() - HISTORY_DAYS * 86400
                self.habits.add(
                    account_id, [d.date for d in documents if d.date and d.date >= floor]
                )
            job.advance(start + len(batch))
        return len(todo), len(missing) - len(todo)

    async def _structure_folder(
        self, client: ImapClient, account: MailAccount, folder: FolderInfo, budget: int
    ) -> tuple[int, int]:
        """Count the files of messages indexed before the index kept them:
        ``(read, still waiting)``. Only their BODYSTRUCTURE is fetched."""
        if folder.role in UNCOUNTED_ROLES:
            return 0, 0
        account_id, raw = account.account_id, folder.raw_name
        waiting = self.index.unstructured(account_id, raw)
        read = 0
        for start in range(0, min(len(waiting), max(0, budget)), STRUCTURE_BATCH):
            uids = waiting[start : start + STRUCTURE_BATCH]
            found = await _structures(client, raw, uids)
            if found is None:
                return read, 0  # the server refused: try again at the next round, not now
            self.index.set_attached(
                account_id, raw, {uid: mailstats.files_of(found.get(uid)) for uid in uids}
            )
            read += len(uids)
        return read, len(waiting) - read

    async def _host_folder(
        self, client: ImapClient, account: MailAccount, folder: FolderInfo, budget: int
    ) -> tuple[int, int]:
        """Keep the domains of the messages of the inbox indexed before the
        index kept them: ``(read, still waiting)``. Read once, like a new
        message; the scan of the inbox with the blocklists reads them."""
        if not is_inbox(folder.raw_name):
            return 0, 0
        account_id, raw = account.account_id, folder.raw_name
        waiting = self.index.unhosted(account_id, raw)
        todo = waiting[: max(0, budget)]
        for start in range(0, len(todo), BATCH):
            batch = todo[start : start + BATCH]
            items = await client.fetch_for_index(raw, batch, FETCH_BYTES)
            found = await asyncio.to_thread(digests, items)
            # A message the server did not send has nothing to read: kept
            # empty, rather than asked for at every round.
            for uid in batch:
                found.setdefault(uid, listbook.Digest())
            self.index.set_hosts(account_id, raw, found)
        return len(todo), len(waiting) - len(todo)

    async def _count_folder(
        self, client: ImapClient, account: MailAccount, folder: FolderInfo, budget: int
    ) -> tuple[int, int]:
        """Read again the files of the messages indexed before the index
        counted them: ``(read, still waiting)``. Their text is read again
        too, by the readers of now, so every file is indexed and counted."""
        if not account.index_attachments or folder.role in NO_FILES_ROLES:
            return 0, 0
        account_id, raw = account.account_id, folder.raw_name
        waiting = self.index.uncounted(account_id, raw)
        todo = waiting[: max(0, budget)]
        ocr = account.index_ocr
        job = jobs.BOARD.job(jobs.INDEX, account_id)
        if todo:
            job.advance(0, total=len(todo), step=folder.name)
        for start in range(0, len(todo), BATCH):
            batch = todo[start : start + BATCH]
            items = await client.fetch_for_index(raw, batch, FETCH_BYTES)
            await self._fetch_files(client, raw, items, ocr)
            documents = await asyncio.to_thread(_documents, items, True, self.workers, ocr)
            self.index.set_files(account_id, raw, documents, batch)
            job.advance(start + len(batch))
        return len(todo), len(waiting) - len(todo)

    async def _fetch_files(
        self,
        client: ImapClient,
        raw: str,
        items: list[dict[str, Any]],
        ocr: bool = False,
        structures: dict[int, Any] | None = None,
    ) -> None:
        """Fetch the files worth reading of the messages that were cut short.

        A message that fit in :data:`FETCH_BYTES` is already whole. For the
        others, BODYSTRUCTURE says which parts are files to read: text files
        are read from their start, PDF and office files whole up to
        :data:`DOCUMENT_BYTES`, with ``ocr`` pictures too (from
        :data:`mail_mcp.extract.OCR_MIN_BYTES`), and nothing else is downloaded.
        """
        cut = [item for item in items if int(item.get("size") or 0) > len(item.get("raw") or b"")]
        if not cut:
            return
        if structures is None:
            structures = await client.fetch_structures(raw, [item["uid"] for item in cut])
        for item in cut:
            chosen: list[tuple[str, bodystructure.Part]] = []
            for part in bodystructure.leaf_parts(structures.get(item["uid"])):
                kind = extract.kind_of(
                    part.content_type, part.filename, part.disposition, ocr=ocr
                )
                if kind is None or (kind != "text" and part.size > DOCUMENT_BYTES):
                    continue
                if kind == "image" and _decoded_size(part) < extract.OCR_MIN_BYTES:
                    continue
                chosen.append((kind, part))
                if len(chosen) >= MAX_FILES:
                    break
            item["parts"] = []
            if not chosen:
                continue
            wanted = {
                part.section: TEXT_PART_BYTES if kind == "text" else None
                for kind, part in chosen
            }
            contents = await client.fetch_sections(raw, item["uid"], wanted)
            item["parts"] = [
                (kind, part, contents[part.section])
                for kind, part in chosen
                if part.section in contents
            ]
