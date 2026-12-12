"""Index of the files of the shares, kept by the gateway on disk.

``find_files`` walks the folders of a share on every call and matches names
only. For the shares whose owner turns it on, the gateway keeps its own index
of every file: its name, its folders and its text (text, PDF, Word, Excel,
PowerPoint and OpenDocument files, read by :mod:`mail_mcp.extract` in its
confined reader; pictures and scanned PDF pages by OCR when the owner turns
that on too), and ``search_files`` answers from it, by words (case and
accents folded, as in the mail index), and by meaning too where the owner
turned that on (the model of :mod:`mail_mcp.semantic`).

Where: on disk, not in memory. A share holds far more than a mailbox, so the
index is a SQLite database in a file next to the store (``file_index.db``),
encrypted page by page by SQLCipher (AES-256, an HMAC per page), its journal
and temporary files too. The key is derived from the store's key
(:meth:`mail_mcp.store.ConnectionStore.derived_keys`), like the sealed
files: the disk never holds a word of the files in clear. Memory holds a page
cache of :data:`CACHE_KIB` and the database's own bookkeeping, whatever the
size of the shares; a search by meaning reads the vectors by chunks.

A database opened with an older store key is encrypted again under the
current one. A database no key opens, or of another schema, is set aside
(``file_index.db.unreadable``) and the shares are read again. When no share
is indexed any more, the file is deleted.

How it stays current: every :data:`DEFAULT_INTERVAL` seconds (an hour), right
after the agent writes a file through the gateway, and right after a share
is added, changed or removed. A file the agent moves or deletes through the
gateway is followed in the index at once, without a round; a file
``search_files`` finds gone from the share leaves the index too. An SMB
share is also watched (:class:`mail_mcp.smb_client.SmbWatch`): the changes its
server tells are applied a few seconds later, without a round. Each round
lists every folder of the share (links are never entered, hidden and system
folders are left out) and compares each file's size and date with the index:
a new file with the name, size and date of exactly one file already read
(moved or copied there) takes its text and vector; only the other new and
changed files are read, newest first, a few at a time, so that the other
shares and the search by meaning get their turn. A file larger than the
ceiling of the attachments (``MAIL_ATTACHMENT_MAX_BYTES``), or of a kind the
reader does not open, is indexed by its name and folders only.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import heapq
import logging
import mimetypes
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mail_mcp import cipherdb, extract, jobs
from mail_mcp.fulltext import QueryError, fts_query
from mail_mcp.shares import MARKER, WEBDAV, ShareAccount, clean_path, join
from mail_mcp.smb_client import (
    ADDED,
    Excluded,
    FileInfo,
    SmbClient,
    SmbError,
    SmbWatch,
    missing,
)

logger = logging.getLogger("mail-mcp.file-index")

DEFAULT_INTERVAL = 3600.0  # a round of every share an hour
SCHEMA_VERSION = "1"  # another one is set aside and read again
KEY_PURPOSE = b"mail-mcp file index v1"
CACHE_KIB = 8 * 1024  # SQLite's page cache
STOP_WAIT = 3.0  # seconds a round cut short by a stop gets to end
READ_BATCH = 8  # files read per turn, before the other shares get theirs
VECTOR_BATCH = 32  # files handed to the model at a time
VECTOR_CHUNK = 4096  # vectors scored at a time by a search by meaning
FILE_CHARS = 100_000  # text kept per file
DEFAULT_MAX_BYTES = 10_000_000  # largest file read for its text
# bm25 weights, in column order: name, folders, text.
WEIGHTS = (6.0, 2.0, 1.0)
RRF_K = 60  # reciprocal rank fusion of the meaning and the words
FUSED = 100  # candidates taken from each ranking, at least

# Watching an SMB share (its server's change notifications).
SETTLE = 2.0  # seconds without a change before the changes are applied
WATCH_REFRESH = 600.0  # seconds without a change before the watch is opened again
WATCH_STEP = 5.0  # seconds a worker thread waits at a time (a stop never waits longer)
WATCH_RETRY = (5.0, 600.0)  # first and longest wait before a lost watch is opened again
MAX_CHANGES = 2000  # more at once: the share is listed again instead

# Where a file stands.
PENDING = "pending"  # new or changed: to be read
READ = "read"  # read: its text, if it had any, is in the index
NAMES = "names"  # indexed by its name and folders only (too large, or not a document)
FAILED = "failed"  # its reader failed or ran out of time: by its name only
STATES = (PENDING, READ, NAMES, FAILED)

# Folders a round never enters: recycle bins, snapshots, thumbnails, the
# bookkeeping of NAS and operating systems.
SKIPPED_FOLDERS = frozenset(
    name.casefold()
    for name in (
        "$RECYCLE.BIN", "System Volume Information", "#recycle", "@Recycle", "@eaDir",
        "#snapshot", "@Recently-Snapshot", ".snapshot", "~snapshot", "lost+found",
        "RECYCLER", "$Recycle.Bin", ".Trash", ".Trashes", ".DS_Store",
    )
)

_SCHEMA = """
CREATE TABLE shares (
    account_id TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL,
    round INTEGER NOT NULL DEFAULT 0,
    synced_at REAL NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '',
    folders INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    path TEXT NOT NULL,
    size INTEGER NOT NULL DEFAULT 0,
    modified REAL,
    state TEXT NOT NULL,
    round INTEGER NOT NULL DEFAULT 0,
    UNIQUE (account_id, path)
);
CREATE INDEX files_state ON files (account_id, state, modified);
CREATE VIRTUAL TABLE fts USING fts5(
    name, folders, body,
    tokenize = 'unicode61 remove_diacritics 2'
);
CREATE TABLE vectors (file_id INTEGER PRIMARY KEY, vec BLOB NOT NULL);
"""


class FileIndexError(Exception):
    """The file index cannot be used, and why."""


@dataclass
class FileHit:
    account_id: str
    path: str
    size: int
    modified: float | None
    state: str
    excerpt: str = ""


def fingerprint(account: ShareAccount) -> str:
    """What makes the index of a share valid: the same place, the same login,
    and the same reading (OCR on or off)."""
    identity = "|".join(
        [account.protocol, account.address, account.username, str(bool(account.index_ocr))]
    )
    return hashlib.sha256(identity.lower().encode()).hexdigest()


def _folders(path: str) -> str:
    """The folders of a path, as words: ``Invoices/2026/a.pdf`` -> ``Invoices 2026``."""
    return " ".join(path.split("/")[:-1])


def _skipped(entry: FileInfo) -> bool:
    name = entry.name
    if not name or name.startswith(".") or entry.hidden or entry.link:
        return True
    return entry.is_dir and name.casefold() in SKIPPED_FOLDERS


def _skipped_path(path: str) -> bool:
    """A path under a hidden or system folder, or a hidden name."""
    names = path.split("/")
    return any(
        not name or name.startswith(".") or name.casefold() in SKIPPED_FOLDERS
        for name in names
    )


def _kind(name: str, *, ocr: bool) -> str | None:
    content_type = mimetypes.guess_type(name)[0] or ""
    return extract.kind_of(content_type, name, "attachment", ocr=ocr)


class FileIndex:
    """The SQLCipher database on disk.

    Every method takes the lock: the indexer writes from worker threads, the
    pages read the figures from the event loop. ``path`` and ``keys``: the
    file and the keys of its purpose (:data:`KEY_PURPOSE`), current first.
    Nothing is created on disk before a share asks for its index.
    """

    def __init__(self, path: str | Path, keys: list[bytes]) -> None:
        self.path = Path(path)
        self._keys = [key for key in keys if key]
        self._lock = threading.RLock()
        self._db: Any = None
        self.problem = cipherdb.problem() or (
            "" if self._keys else "no key to encrypt the index with"
        )
        self.available = not self.problem
        if not self.available:
            logger.error("File index disabled: %s", self.problem)

    # --- the database ---------------------------------------------------------

    def _open(self):
        """The database, opened or created (see :func:`mail_mcp.cipherdb.open_database`)."""
        if self._db is not None:
            return self._db
        if not self.available:
            raise FileIndexError(self.problem)
        db, outcome = cipherdb.open_database(
            self.path, self._keys, schema=_SCHEMA, version=SCHEMA_VERSION, cache_kib=CACHE_KIB
        )
        if outcome == cipherdb.SET_ASIDE:
            logger.warning("File index set aside: the shares are read again.")
        # Finds the file a new one was moved or copied from (see _twin).
        db.execute(
            "CREATE INDEX IF NOT EXISTS files_twin ON files (account_id, size, modified)"
        )
        db.commit()
        self._db = db
        return db

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                with contextlib.suppress(Exception):
                    self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                with contextlib.suppress(Exception):
                    self._db.close()
                self._db = None

    def delete(self) -> None:
        """No share is indexed any more: the file goes."""
        with self._lock:
            self.close()
            cipherdb.delete(self.path)

    def disk_bytes(self) -> int:
        return cipherdb.disk_bytes(self.path)

    @property
    def exists(self) -> bool:
        return self._db is not None or self.path.exists()

    # --- shares ---------------------------------------------------------------

    def shares(self) -> set[str]:
        with self._lock:
            if not self.exists:
                return set()
            db = self._open()
            return {row[0] for row in db.execute("SELECT account_id FROM shares")}

    def begin(self, account_id: str, print_: str) -> int:
        """Start a round of a share: its number. A changed place, login or
        reading empties the share first."""
        with self._lock:
            db = self._open()
            row = db.execute(
                "SELECT fingerprint, round FROM shares WHERE account_id = ?", (account_id,)
            ).fetchone()
            if row is not None and row[0] != print_:
                self._drop(db, account_id)
                row = None
            if row is None:
                db.execute(
                    "INSERT INTO shares (account_id, fingerprint) VALUES (?, ?)",
                    (account_id, print_),
                )
                number = 1
            else:
                number = int(row[1]) + 1
            db.execute("UPDATE shares SET round = ? WHERE account_id = ?", (number, account_id))
            db.commit()
            return number

    def current_round(self, account_id: str) -> int | None:
        """The number of the share's last round; None before its first."""
        with self._lock:
            if not self.exists:
                return None
            db = self._open()
            row = db.execute(
                "SELECT round FROM shares WHERE account_id = ?", (account_id,)
            ).fetchone()
            return int(row[0]) if row is not None else None

    def drop(self, account_id: str) -> int:
        with self._lock:
            if not self.exists:
                return 0
            db = self._open()
            removed = self._drop(db, account_id)
            db.commit()
            return removed

    def _drop(self, db, account_id: str) -> int:
        removed = self._delete_files(db, "account_id = ?", (account_id,))
        db.execute("DELETE FROM shares WHERE account_id = ?", (account_id,))
        return removed

    def forget_except(self, keep: set[str]) -> int:
        """Drop every share not in ``keep``; the file goes when none is left.
        Returns how many shares were dropped."""
        with self._lock:
            if not self.exists:
                return 0
            known = self.shares()
            gone = known - keep
            if not keep:
                self.delete()
                return len(gone)
            for account_id in gone:
                self.drop(account_id)
            if gone:
                db = self._open()
                db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            return len(gone)

    # --- the walk -------------------------------------------------------------

    def seen(self, account_id: str, number: int, entries: list[FileInfo]) -> int:
        """The files of one folder listed in round ``number``: the unchanged
        are marked, the new and changed wait to be read. A new file with the
        name, size and date of exactly one file already read (moved or copied
        there) takes its text and vector instead. Returns how many wait."""
        changed = 0
        with self._lock:
            db = self._open()
            for entry in entries:
                modified = entry.modified.timestamp() if entry.modified else None
                row = db.execute(
                    "SELECT id, size, modified FROM files WHERE account_id = ? AND path = ?",
                    (account_id, entry.path),
                ).fetchone()
                if row is not None and row[1] == entry.size and row[2] == modified:
                    db.execute("UPDATE files SET round = ? WHERE id = ?", (number, row[0]))
                    continue
                if row is not None:
                    self._delete_files(db, "id = ?", (row[0],))
                twin = self._twin(db, account_id, entry, modified)
                if twin is not None:
                    self._copy(db, twin, entry.path, number)
                    continue
                cursor = db.execute(
                    "INSERT INTO files (account_id, path, size, modified, state, round) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (account_id, entry.path, entry.size, modified, PENDING, number),
                )
                db.execute(
                    "INSERT INTO fts (rowid, name, folders, body) VALUES (?, ?, ?, '')",
                    (cursor.lastrowid, entry.name, _folders(entry.path)),
                )
                changed += 1
            db.commit()
        return changed

    @staticmethod
    def _twin(db, account_id: str, entry: FileInfo, modified: float | None) -> int | None:
        """The id of the one file already read with this name, size and date;
        None when there is none, or more than one (then the file is read)."""
        if modified is None:
            return None
        found = [
            file_id
            for file_id, path in db.execute(
                "SELECT id, path FROM files WHERE account_id = ? AND size = ? "
                "AND modified = ? AND state != ?",
                (account_id, entry.size, modified, PENDING),
            )
            if path != entry.path and path.rsplit("/", 1)[-1] == entry.name
        ]
        return found[0] if len(found) == 1 else None

    @staticmethod
    def _copy(db, twin: int, path: str, number: int) -> int:
        """A new entry at ``path`` with the text and vector of ``twin``."""
        file_id = db.execute(
            "INSERT INTO files (account_id, path, size, modified, state, round) "
            "SELECT account_id, ?, size, modified, state, ? FROM files WHERE id = ?",
            (path, number, twin),
        ).lastrowid
        db.execute(
            "INSERT INTO fts (rowid, name, folders, body) "
            "SELECT ?, name, ?, body FROM fts WHERE rowid = ?",
            (file_id, _folders(path), twin),
        )
        db.execute(
            "INSERT INTO vectors (file_id, vec) SELECT ?, vec FROM vectors WHERE file_id = ?",
            (file_id, twin),
        )
        return file_id

    # --- what the agent changed through the gateway -----------------------------

    def moved(self, account_id: str, old: str, new: str) -> int:
        """The agent moved a file or a folder: its entries follow it, with
        their text and vectors, and nothing is read again. Returns how many
        entries moved."""
        if not old or not new or old == new:
            return 0
        prefix = f"{old}/"
        with self._lock:
            if not self.exists:
                return 0
            db = self._open()
            share = db.execute(
                "SELECT round FROM shares WHERE account_id = ?", (account_id,)
            ).fetchone()
            if share is None:
                return 0
            rows = db.execute(
                "SELECT id, path FROM files WHERE account_id = ? "
                "AND (path = ? OR substr(path, 1, ?) = ?)",
                (account_id, old, len(prefix), prefix),
            ).fetchall()
            for file_id, path in rows:
                target = new + path[len(old):]
                # What the index still holds there is gone: the move replaces nothing.
                self._delete_files(
                    db, "account_id = ? AND path = ? AND id != ?", (account_id, target, file_id)
                )
                # Seen in the round under way, if one is: its sweep keeps it.
                db.execute(
                    "UPDATE files SET path = ?, round = ? WHERE id = ?",
                    (target, int(share[0]), file_id),
                )
                db.execute(
                    "UPDATE fts SET name = ?, folders = ? WHERE rowid = ?",
                    (target.rsplit("/", 1)[-1], _folders(target), file_id),
                )
            db.commit()
            return len(rows)

    def removed(self, account_id: str, path: str) -> int:
        """A file or a folder is not in the share any more: its entries go.
        Returns how many."""
        if not path:
            return 0
        prefix = f"{path}/"
        with self._lock:
            if not self.exists:
                return 0
            db = self._open()
            removed = self._delete_files(
                db, "account_id = ? AND (path = ? OR substr(path, 1, ?) = ?)",
                (account_id, path, len(prefix), prefix),
            )
            db.commit()
            return removed

    def keep_folder(self, account_id: str, number: int, folder: str) -> None:
        """A folder that could not be listed: what the index holds of it stays."""
        prefix = f"{folder}/" if folder else ""
        with self._lock:
            db = self._open()
            db.execute(
                "UPDATE files SET round = ? WHERE account_id = ? "
                "AND substr(path, 1, ?) = ?",
                (number, account_id, len(prefix), prefix),
            )
            db.commit()

    def sweep(self, account_id: str, number: int, folders: int) -> int:
        """The walk went through: the files not seen are gone."""
        with self._lock:
            db = self._open()
            removed = self._delete_files(
                db, "account_id = ? AND round < ?", (account_id, number)
            )
            db.execute(
                "UPDATE shares SET folders = ? WHERE account_id = ?", (folders, account_id)
            )
            db.commit()
            return removed

    def finish(self, account_id: str, *, error: str = "") -> None:
        with self._lock:
            db = self._open()
            if error:
                db.execute(
                    "UPDATE shares SET error = ? WHERE account_id = ?", (error, account_id)
                )
            else:
                db.execute(
                    "UPDATE shares SET error = '', synced_at = ? WHERE account_id = ?",
                    (time.time(), account_id),
                )
            db.commit()

    # --- reading --------------------------------------------------------------

    def pending(self, account_id: str, limit: int) -> list[tuple[int, str, int]]:
        """``(id, path, size)`` of files waiting to be read, newest first."""
        with self._lock:
            if not self.exists:
                return []
            db = self._open()
            return [
                (int(row[0]), row[1], int(row[2]))
                for row in db.execute(
                    "SELECT id, path, size FROM files WHERE account_id = ? AND state = ? "
                    "ORDER BY modified IS NULL, modified DESC, id LIMIT ?",
                    (account_id, PENDING, max(0, limit)),
                )
            ]

    def waiting(self, account_id: str) -> int:
        with self._lock:
            if not self.exists:
                return 0
            db = self._open()
            return int(db.execute(
                "SELECT count(*) FROM files WHERE account_id = ? AND state = ?",
                (account_id, PENDING),
            ).fetchone()[0])

    def store_text(self, file_id: int, state: str, text: str = "") -> None:
        """What reading a file gave; a file gone meanwhile is skipped."""
        with self._lock:
            db = self._open()
            if db.execute(
                "UPDATE files SET state = ? WHERE id = ?", (state, file_id)
            ).rowcount and text:
                db.execute(
                    "UPDATE fts SET body = ? WHERE rowid = ?", (text[:FILE_CHARS], file_id)
                )
            db.commit()

    def _delete_files(self, db, where: str, params: tuple[Any, ...]) -> int:
        ids = [row[0] for row in db.execute(f"SELECT id FROM files WHERE {where}", params)]
        for file_id in ids:
            db.execute("DELETE FROM fts WHERE rowid = ?", (file_id,))
            db.execute("DELETE FROM vectors WHERE file_id = ?", (file_id,))
            db.execute("DELETE FROM files WHERE id = ?", (file_id,))
        return len(ids)

    # --- where a share stands ---------------------------------------------------

    def status(self, account_id: str) -> dict[str, Any] | None:
        with self._lock:
            if not self.exists:
                return None
            db = self._open()
            row = db.execute(
                "SELECT synced_at, error, folders FROM shares WHERE account_id = ?",
                (account_id,),
            ).fetchone()
            if row is None:
                return None
            counts = dict(
                db.execute(
                    "SELECT state, count(*) FROM files WHERE account_id = ? GROUP BY state",
                    (account_id,),
                )
            )
        figures = {state: int(counts.get(state, 0)) for state in STATES}
        return {
            "synced_at": row[0],
            "error": row[1],
            "folders": int(row[2]),
            "files": sum(figures.values()),
            **figures,
        }

    # --- vectors --------------------------------------------------------------

    def set_vector_model(self, model_id: str) -> None:
        """The model the vectors come from; another one's vectors are dropped."""
        with self._lock:
            db = self._open()
            row = db.execute("SELECT value FROM info WHERE key = 'vectors_model'").fetchone()
            if row is not None and row[0] == model_id:
                return
            db.execute("DELETE FROM vectors")
            db.execute(
                "INSERT OR REPLACE INTO info (key, value) VALUES ('vectors_model', ?)",
                (model_id,),
            )
            db.commit()

    def pending_vectors(self, account_ids: list[str], limit: int) -> list[tuple[int, str, str]]:
        """``(file id, name, text)`` of read files without a vector, newest first."""
        if not account_ids:
            return []
        marks = ",".join("?" * len(account_ids))
        with self._lock:
            if not self.exists:
                return []
            db = self._open()
            return [
                (int(file_id), name or "", " ".join(part for part in (folders, body) if part))
                for file_id, name, folders, body in db.execute(
                    "SELECT f.id, fts.name, fts.folders, substr(fts.body, 1, 4000) "
                    "FROM files f JOIN fts ON fts.rowid = f.id "
                    f"WHERE f.account_id IN ({marks}) AND f.state != ? "
                    "AND NOT EXISTS (SELECT 1 FROM vectors v WHERE v.file_id = f.id) "
                    "ORDER BY f.modified IS NULL, f.modified DESC, f.id DESC LIMIT ?",
                    [*account_ids, PENDING, max(0, limit)],
                )
            ]

    def add_vectors(self, rows: list[tuple[int, bytes]]) -> int:
        """Store ``(file id, vector)``; a file gone meanwhile is skipped (ids
        are never used twice)."""
        added = 0
        with self._lock:
            db = self._open()
            for file_id, vector in rows:
                added += db.execute(
                    "INSERT OR REPLACE INTO vectors (file_id, vec) SELECT ?, ? "
                    "WHERE EXISTS (SELECT 1 FROM files WHERE id = ?)",
                    (file_id, vector, file_id),
                ).rowcount
            db.commit()
        return added

    def keep_vectors(self, account_ids: set[str]) -> int:
        """Drop the vectors of every share not in ``account_ids``."""
        marks = ",".join("?" * len(account_ids))
        outside = f"WHERE account_id NOT IN ({marks})" if account_ids else ""
        with self._lock:
            if not self.exists:
                return 0
            db = self._open()
            removed = db.execute(
                f"DELETE FROM vectors WHERE file_id IN (SELECT id FROM files {outside})",
                sorted(account_ids),
            ).rowcount
            db.commit()
            return removed

    def vector_status(self, account_id: str) -> tuple[int, int]:
        """``(files with a vector, files read)``."""
        with self._lock:
            if not self.exists:
                return 0, 0
            db = self._open()
            row = db.execute(
                "SELECT count(*), count(v.file_id) FROM files f "
                "LEFT JOIN vectors v ON v.file_id = f.id "
                "WHERE f.account_id = ? AND f.state != ?",
                (account_id, PENDING),
            ).fetchone()
        return int(row[1] or 0), int(row[0] or 0)

    # --- searching ------------------------------------------------------------

    @staticmethod
    def _filters(account_ids: list[str], under: str) -> tuple[str, list[Any]]:
        where = [f"f.account_id IN ({','.join('?' * len(account_ids))})"]
        params: list[Any] = [*account_ids]
        if under:
            prefix = f"{under}/"
            where.append("substr(f.path, 1, ?) = ?")
            params += [len(prefix), prefix]
        return " AND ".join(where), params

    def search(
        self, query: str, account_ids: list[str], *, under: str = "", limit: int = 10
    ) -> tuple[list[FileHit], int]:
        """``(hits, total)``: the files holding the words, best first."""
        if not account_ids or limit <= 0:
            return [], 0
        expression = fts_query(query)
        clause, params = self._filters(account_ids, under)
        weights = ", ".join(str(weight) for weight in WEIGHTS)
        sqlcipher = cipherdb.module()
        with self._lock:
            if not self.exists:
                return [], 0
            db = self._open()
            try:
                total = db.execute(
                    "SELECT count(*) FROM fts CROSS JOIN files f ON f.id = fts.rowid "
                    f"WHERE fts MATCH ? AND {clause}",
                    [expression, *params],
                ).fetchone()[0]
                rows = db.execute(
                    "SELECT f.id, snippet(fts, 2, '**', '**', '…', 24) "
                    "FROM fts CROSS JOIN files f ON f.id = fts.rowid "
                    f"WHERE fts MATCH ? AND {clause} ORDER BY bm25(fts, {weights}) LIMIT ?",
                    [expression, *params, limit],
                ).fetchall()
            except sqlcipher.OperationalError as e:
                raise QueryError(f"That query cannot be run: {e}.") from e
            return self._hits(db, [row[0] for row in rows], {row[0]: row[1] for row in rows}), (
                int(total)
            )

    def search_meaning(
        self, query: str, vector: Any, account_ids: list[str], *, under: str = "",
        limit: int = 10,
    ) -> list[FileHit]:
        """The files closest in meaning, fused with those holding the words
        (reciprocal rank fusion): a file both close and holding them comes first."""
        if not account_ids or limit <= 0:
            return []
        clause, params = self._filters(account_ids, under)
        candidates = max(FUSED, 2 * limit)
        try:
            expression = fts_query(query)
        except QueryError:
            expression = ""
        weights = ", ".join(str(weight) for weight in WEIGHTS)
        sqlcipher = cipherdb.module()
        with self._lock:
            if not self.exists:
                return []
            db = self._open()
            by_meaning = self._nearest(db, vector, clause, params, candidates)
            by_words: list[int] = []
            snippets: dict[int, str] = {}
            if expression:
                try:
                    for file_id, text in db.execute(
                        "SELECT f.id, snippet(fts, 2, '**', '**', '…', 24) "
                        "FROM fts CROSS JOIN files f ON f.id = fts.rowid "
                        f"WHERE fts MATCH ? AND {clause} ORDER BY bm25(fts, {weights}) "
                        "LIMIT ?",
                        [expression, *params, candidates],
                    ):
                        by_words.append(int(file_id))
                        snippets[int(file_id)] = text or ""
                except sqlcipher.OperationalError:
                    by_words = []
            fused: dict[int, float] = {}
            for ranking in (by_meaning, by_words):
                for rank, file_id in enumerate(ranking):
                    fused[file_id] = fused.get(file_id, 0.0) + 1.0 / (RRF_K + rank + 1)
            chosen = sorted(fused, key=lambda file_id: -fused[file_id])[:limit]
            return self._hits(db, chosen, snippets)

    @staticmethod
    def _nearest(db, vector: Any, clause: str, params: list[Any], limit: int) -> list[int]:
        """The ids of the closest vectors, read by chunks: never all in memory."""
        import numpy as np

        from mail_mcp.semantic import stack

        query = np.asarray(vector, dtype=np.float32)
        best: list[tuple[float, int]] = []
        cursor = db.execute(
            f"SELECT v.file_id, v.vec FROM vectors v JOIN files f ON f.id = v.file_id "
            f"WHERE {clause}",
            params,
        )
        while True:
            rows = cursor.fetchmany(VECTOR_CHUNK)
            if not rows:
                break
            ids, matrix = stack(rows)
            if not len(ids) or matrix.shape[1] != len(query):
                continue
            scores = matrix.astype(np.float32) @ query / 127.0
            for file_id, score in zip(ids.tolist(), scores.tolist(), strict=True):
                if len(best) < limit:
                    heapq.heappush(best, (score, file_id))
                elif score > best[0][0]:
                    heapq.heapreplace(best, (score, file_id))
        return [file_id for _, file_id in sorted(best, key=lambda pair: -pair[0])]

    @staticmethod
    def _hits(db, file_ids: list[int], snippets: dict[int, str]) -> list[FileHit]:
        hits = []
        for file_id in file_ids:
            row = db.execute(
                "SELECT f.account_id, f.path, f.size, f.modified, f.state, "
                "substr(fts.body, 1, 400) FROM files f JOIN fts ON fts.rowid = f.id "
                "WHERE f.id = ?",
                (file_id,),
            ).fetchone()
            if row is None:
                continue
            excerpt = snippets.get(file_id, "")
            if "**" not in excerpt:
                excerpt = " ".join((row[5] or "").split())[:200]
            hits.append(
                FileHit(
                    account_id=row[0], path=row[1], size=int(row[2]), modified=row[3],
                    state=row[4], excerpt=excerpt,
                )
            )
        return hits


class FileIndexer:
    """Keeps the file index current, and computes its vectors."""

    def __init__(
        self,
        index: FileIndex,
        shares: Callable[[], list[ShareAccount]],
        *,
        interval: float = DEFAULT_INTERVAL,
        max_bytes: int | Callable[[], int] = DEFAULT_MAX_BYTES,
        embedder: Any = None,
        client_factory: Callable[[ShareAccount], SmbClient] | None = None,
        watch_factory: Callable[[ShareAccount], Any] | None = SmbWatch,
    ):
        self.index = index
        self._shares = shares
        self.interval = max(1.0, float(interval))
        self._max_bytes = max_bytes
        self.embedder = embedder
        self._factory = client_factory or SmbClient
        self._clients: dict[str, tuple[str, SmbClient]] = {}
        self._due: dict[str, float] = {}
        self._turn = 0
        self._kept: set[str] | None = None
        self._read: dict[str, int] = {}  # files read in the round under way
        # Watching the SMB shares: a task per share, the changes it heard and
        # when they are applied.
        self._watch_factory = watch_factory
        self._watches: dict[str, tuple[str, asyncio.Task]] = {}
        self._changes: dict[str, dict[str, str] | None] = {}
        self._settle: dict[str, float] = {}
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None

    @property
    def max_bytes(self) -> int:
        """The largest file read for its text (``MAIL_ATTACHMENT_MAX_BYTES``)."""
        value = self._max_bytes() if callable(self._max_bytes) else self._max_bytes
        return max(1, int(value))

    def wanted(self) -> dict[str, ShareAccount]:
        return {share.account_id: share for share in self._shares() if share.index}

    def wake(self) -> None:
        """A share changed: every share gets a round now."""
        self._due.clear()
        self._kept = None
        self._wake.set()

    def poke(self, account_id: str) -> None:
        """The agent changed a file of this share: list it again now."""
        self._due[account_id] = 0.0
        self._wake.set()

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        if self._task is not None or not self.index.available:
            return
        self._wake = asyncio.Event()
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.wait([task], timeout=STOP_WAIT)
        await self._unwatch(set(self._watches))
        await asyncio.to_thread(self.index.close)
        clients = [client for _, client in self._clients.values()]
        self._clients.clear()
        if clients:
            closing = [asyncio.ensure_future(client.close()) for client in clients]
            await asyncio.wait(closing, timeout=STOP_WAIT)

    async def _run(self) -> None:
        while True:
            more = False
            try:
                more = await self.step()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.warning("File index: %s", e)
            if more:
                await asyncio.sleep(0)
                continue
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout=self._until_next())
            self._wake.clear()

    def _until_next(self) -> float:
        now = time.time()
        dues = [self._due.get(account_id, 0.0) for account_id in self.wanted()]
        dues += [
            self._settle[account_id] for account_id in self._changes
            if account_id in self._settle
        ]
        return max(0.2, min(dues, default=now + self.interval) - now)

    async def step(self) -> bool:
        """A share's walk when one is due, else a few files read, else a batch
        of vectors. True while work remains."""
        wanted = self.wanted()
        await asyncio.to_thread(self.index.forget_except, set(wanted))
        jobs.BOARD.keep_only(jobs.FILE_INDEX, wanted)
        for account_id in set(self._clients) - set(wanted):
            _, client = self._clients.pop(account_id)
            with contextlib.suppress(Exception):
                await client.close()
        await self._watch_shares(wanted)
        now = time.time()
        settled = [
            account_id for account_id in list(self._changes)
            if account_id in wanted and self._settle.get(account_id, 0.0) <= now
        ]
        if settled:
            account_id = settled[0]
            changes = self._changes.pop(account_id)
            self._settle.pop(account_id, None)
            await self.apply_changes(wanted[account_id], changes)
            return True
        due = [
            share for account_id, share in wanted.items()
            if self._due.get(account_id, 0.0) <= now
        ]
        for share in due[1:]:  # one walk at a time: the others wait their turn
            jobs.BOARD.job(jobs.FILE_INDEX, share.account_id, subject=share.address).queue()
        if due:
            await self.walk(due[0])
            return True
        if await self.read_some(list(wanted.values())):
            return True
        return await self.compute_vectors()

    async def run_once(self) -> None:
        """Every indexed share walked and read now (for the tests)."""
        wanted = self.wanted()
        await asyncio.to_thread(self.index.forget_except, set(wanted))
        for share in wanted.values():
            await self.walk(share)
            while await self.read_some([share]):
                pass

    async def _client(self, share: ShareAccount) -> SmbClient:
        key = hashlib.sha256(
            "|".join(
                [share.protocol, share.address, share.username, share.secret,
                 str(share.port), str(share.timeout), "\n".join(share.exclude)]
            ).encode()
        ).hexdigest()
        known = self._clients.get(share.account_id)
        if known is not None and known[0] == key:
            return known[1]
        if known is not None:
            with contextlib.suppress(Exception):
                await known[1].close()
        client = self._factory(share)
        self._clients[share.account_id] = (key, client)
        return client

    async def walk(self, share: ShareAccount) -> None:
        """List every folder of the share; the files not seen are dropped."""
        account_id = share.account_id
        self._due[account_id] = time.time() + self.interval
        job = jobs.BOARD.job(jobs.FILE_INDEX, account_id, subject=share.address)
        job.start(phase="walk")
        self._read[account_id] = 0
        try:
            number = await asyncio.to_thread(self.index.begin, account_id, fingerprint(share))
            client = await self._client(share)
            queue: list[list[str]] = [[]]
            folders = 0
            while queue:
                names = queue.pop(0)
                folder = join(names)
                job.advance(folders, step=folder or "/")
                try:
                    entries = await client.list_dir(folder)
                except Excluded:
                    if not names:
                        # The whole folder of the share holds the marker.
                        await asyncio.to_thread(self.index.sweep, account_id, number, 0)
                        raise
                    continue  # what the index holds of it goes with the sweep
                except SmbError as e:
                    if not names:
                        raise
                    logger.info("File index of %s: skipping %s (%s)", share.address, folder, e)
                    await asyncio.to_thread(self.index.keep_folder, account_id, number, folder)
                    continue
                folders += 1
                files = []
                for entry in entries:
                    if _skipped(entry):
                        continue
                    if entry.is_dir:
                        queue.append(clean_path(entry.path))
                    else:
                        files.append(entry)
                await asyncio.to_thread(self.index.seen, account_id, number, files)
            await asyncio.to_thread(self.index.sweep, account_id, number, folders)
        except SmbError as e:
            logger.info("File index of %s: %s", share.address, e)
            await asyncio.to_thread(self.index.finish, account_id, error=str(e))
            job.fail(str(e), next_at=self._due[account_id])
            return
        except asyncio.CancelledError:
            job.stop()
            raise
        except Exception as e:
            logger.exception("File index of %s failed", share.address)
            error = f"unexpected error ({type(e).__name__})"
            with contextlib.suppress(Exception):
                await asyncio.to_thread(self.index.finish, account_id, error=error)
            job.fail(error, next_at=self._due[account_id])
            return
        waiting = await asyncio.to_thread(self.index.waiting, account_id)
        if waiting:
            job.advance(0, total=waiting, step="", phase="read")
        else:
            await self._finished(share, job)

    # --- the changes an SMB server tells -------------------------------------------

    def _watch_key(self, share: ShareAccount) -> str:
        return hashlib.sha256(
            "|".join(
                [share.address, share.username, share.secret, str(share.port),
                 str(share.timeout)]
            ).encode()
        ).hexdigest()

    async def _watch_shares(self, wanted: dict[str, ShareAccount]) -> None:
        """A watch for every indexed SMB share, none for the others (WebDAV
        has no change notifications: its shares wait for their round)."""
        if self._watch_factory is None:
            return
        watched = {
            account_id: share for account_id, share in wanted.items()
            if share.protocol != WEBDAV
        }
        stale = {
            account_id for account_id, (key, task) in self._watches.items()
            if account_id not in watched or key != self._watch_key(watched[account_id])
            or task.done()
        }
        await self._unwatch(stale)
        for account_id, share in watched.items():
            if account_id not in self._watches:
                task = asyncio.create_task(self._watch(share))
                self._watches[account_id] = (self._watch_key(share), task)

    async def _unwatch(self, account_ids: set[str]) -> None:
        tasks = []
        for account_id in account_ids:
            _, task = self._watches.pop(account_id, ("", None))
            self._changes.pop(account_id, None)
            self._settle.pop(account_id, None)
            if task is not None:
                task.cancel()
                tasks.append(task)
        if tasks:
            await asyncio.wait(tasks, timeout=STOP_WAIT)

    async def _watch(self, share: ShareAccount) -> None:
        """Listen to the server of one share, as long as it is indexed. A
        watch lost and opened again lists the share again: changes may have
        been missed meanwhile."""
        retry = WATCH_RETRY[0]
        lost = False
        while True:
            watch = self._watch_factory(share)
            try:
                await asyncio.to_thread(watch.open)
                if lost:
                    self.poke(share.account_id)
                retry, lost = WATCH_RETRY[0], False
                quiet = 0.0
                while quiet < WATCH_REFRESH:
                    changes = await asyncio.to_thread(watch.wait, WATCH_STEP)
                    if changes is False:
                        quiet += WATCH_STEP
                        continue
                    quiet = 0.0
                    self._heard(share.account_id, changes)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.info("File index of %s: watch lost (%s)", share.address, e)
                lost = True
            finally:
                await asyncio.shield(asyncio.to_thread(watch.close))
            if lost:
                await asyncio.sleep(retry)
                retry = min(WATCH_RETRY[1], retry * 2)

    def _heard(self, account_id: str, changes: list[tuple[str, str]] | None) -> None:
        """Changes told by the server, kept until it has been quiet for
        :data:`SETTLE` seconds; ``None``: too many, the share is listed again."""
        known = self._changes.get(account_id, {})
        if changes is None or known is None or len(known) + len(changes) > MAX_CHANGES:
            self._changes[account_id] = None
        else:
            for action, path in changes:
                # A path added keeps its "added": its folder may need listing.
                if known.get(path) != ADDED:
                    known[path] = action
            self._changes[account_id] = known
        self._settle[account_id] = time.time() + SETTLE
        self._wake.set()

    async def apply_changes(
        self, share: ShareAccount, changes: dict[str, str] | None
    ) -> None:
        """Bring the index up to date with the paths the server named: each
        is looked up; a file there is seen (read if new or changed, or taken
        from its twin), a folder added is listed, a path not there any more
        leaves the index. The files go before the deletions, so that a file
        moved finds its twin."""
        account_id = share.account_id
        number = await asyncio.to_thread(self.index.current_round, account_id)
        if changes is None or number is None:
            self.poke(account_id)
            return
        try:
            client = await self._client(share)
            changes = dict(changes)
            for path in [p for p in changes if p.rsplit("/", 1)[-1].casefold() == MARKER]:
                # A marker added or removed: its folder leaves the index, or
                # comes back, whole.
                client.forget_markers()
                folder = path.rpartition("/")[0]
                if not folder:
                    self.poke(account_id)
                    return
                changes[folder] = ADDED
            files: list[FileInfo] = []
            gone: list[str] = []
            for path, action in sorted(changes.items()):
                if _skipped_path(path):
                    continue
                try:
                    info = await client.stat(path)
                except SmbError as e:
                    if not missing(e):
                        raise
                    gone.append(path)
                    continue
                if _skipped(info):
                    continue
                if not info.is_dir:
                    files.append(info)
                elif action == ADDED:
                    files += await self._files_under(client, info.path)
            await asyncio.to_thread(self.index.seen, account_id, number, files)
            for path in gone:
                await asyncio.to_thread(self.index.removed, account_id, path)
        except SmbError as e:
            logger.info("File index of %s: changes not applied (%s)", share.address, e)
            self.poke(account_id)
            return
        self._wake.set()

    @staticmethod
    async def _files_under(client: SmbClient, folder: str) -> list[FileInfo]:
        """Every file under a folder, as a round would list them."""
        files: list[FileInfo] = []
        queue = [folder]
        while queue:
            try:
                entries = await client.list_dir(queue.pop(0))
            except Excluded:
                continue
            for entry in entries:
                if _skipped(entry):
                    continue
                if entry.is_dir:
                    queue.append(entry.path)
                else:
                    files.append(entry)
        return files

    async def _finished(self, share: ShareAccount, job: jobs.Job) -> None:
        await asyncio.to_thread(self.index.finish, share.account_id)
        status = await asyncio.to_thread(self.index.status, share.account_id) or {}
        job.finish(
            next_at=self._due.get(share.account_id, time.time() + self.interval),
            read=self._read.pop(share.account_id, 0),
            files=int(status.get("files", 0)),
        )

    async def read_some(self, shares: list[ShareAccount]) -> bool:
        """A few files of one share read, the shares in turn. True while
        files are still waiting."""
        waiting = []
        for share in shares:
            if await asyncio.to_thread(self.index.waiting, share.account_id):
                waiting.append(share)
        if not waiting:
            return False
        self._turn = (self._turn + 1) % len(waiting)
        share = waiting[self._turn]
        job = jobs.BOARD.job(jobs.FILE_INDEX, share.account_id, subject=share.address)
        if job.state != jobs.RUNNING:
            job.start(total=await asyncio.to_thread(self.index.waiting, share.account_id),
                      phase="read")
        batch = await asyncio.to_thread(self.index.pending, share.account_id, READ_BATCH)
        try:
            client = await self._client(share)
            for file_id, path, size in batch:
                job.advance(step=path)
                state, text = await self._read_file(client, share, path, size)
                await asyncio.to_thread(self.index.store_text, file_id, state, text)
                self._read[share.account_id] = self._read.get(share.account_id, 0) + 1
                job.advance(add=1)
        except asyncio.CancelledError:
            job.stop()
            raise
        if not await asyncio.to_thread(self.index.waiting, share.account_id):
            await self._finished(share, job)
        return True

    async def _read_file(
        self, client: SmbClient, share: ShareAccount, path: str, size: int
    ) -> tuple[str, str]:
        """``(state, text)`` of one file."""
        name = path.rsplit("/", 1)[-1]
        kind = _kind(name, ocr=share.index_ocr)
        if kind is None or size > self.max_bytes:
            return NAMES, ""
        try:
            _, data = await client.read(path, self.max_bytes)
        except SmbError as e:
            logger.info("File index of %s: cannot read %s (%s)", share.address, path, e)
            return FAILED, ""
        reading = await asyncio.to_thread(
            extract.read_file, kind, data, charset="utf-8",
            content_type=mimetypes.guess_type(name)[0] or "", filename=name,
            max_chars=FILE_CHARS, ocr=share.index_ocr,
        )
        if reading.failed:
            return FAILED, ""
        return READ, reading.text

    async def compute_vectors(self) -> bool:
        """One batch of vectors; True while files are still waiting."""
        from mail_mcp.semantic import passage_text

        embedder = self.embedder
        if embedder is None:
            return False
        wanted = {
            account_id for account_id, share in self.wanted().items() if share.index_semantic
        }
        if wanted != self._kept:
            await asyncio.to_thread(self.index.keep_vectors, wanted)
            self._kept = wanted
        if not wanted or not embedder.available or embedder.info is None:
            return False
        await asyncio.to_thread(self.index.set_vector_model, embedder.info.model_id)
        batch = await asyncio.to_thread(self.index.pending_vectors, sorted(wanted), VECTOR_BATCH)
        if not batch:
            return False
        texts = [passage_text(name, text) for _, name, text in batch]
        readable = [text for text in texts if text]
        vectors = iter(await embedder.passages(readable) if readable else [])
        empty = bytes(embedder.info.dimensions)
        await asyncio.to_thread(
            self.index.add_vectors,
            [
                (file_id, next(vectors) if text else empty)
                for (file_id, _, _), text in zip(batch, texts, strict=True)
            ],
        )
        return len(batch) == VECTOR_BATCH
