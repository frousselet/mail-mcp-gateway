"""Index of the events and tasks of the calendar accounts, kept by the gateway.

CalDAV has no full-text search: ``search_events`` reads a window of dates from
the server and filters it. For the calendar accounts whose owner turns it on,
the gateway keeps its own index of every event and task, whatever their dates,
and ``search_calendars`` answers from it: by words (case and accents folded,
as in the mail index), and by meaning too where the owner turned that on (the
model of :mod:`mail_mcp.semantic`, shared with the mail).

What it holds: for each entry of a calendar or task list (an event or a task,
with its changed occurrences), its title, place, categories, organizer and
attendees, notes, dates and state.

Where: in a SQLite FTS5 file encrypted page by page by SQLCipher
(:mod:`mail_mcp.cipherdb`, ``calendar_index.db`` next to the store), under a
key derived from the store's key; in memory, a cache of :data:`CACHE_KIB` of
pages and the vectors once a search loaded them. Each change is written as it
is made; when an account leaves the index, its entries are deleted (deleted
pages are overwritten), and when none is left the file is made again. A file
the key cannot open is set aside, and the index is read again from the CalDAV
servers: one listing per calendar, then the entries by batches of
:data:`BATCH`. The sealed copy that older releases kept
(``calendar_index.enc``) is moved into the file at the first start.

How it stays current: every ``MAIL_INDEX_INTERVAL`` (15 minutes by default),
right after the agent changes an event or a task through the gateway, and
right after a calendar account is added, changed or removed. Each round lists
the entries of every calendar with their ETags and reads only the new and
changed ones.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

from mail_mcp import cipherdb, jobs, sealed
from mail_mcp.caldav_client import CalDavClient, CalDavError
from mail_mcp.calendars import CalendarAccount
from mail_mcp.events import EventError, master_of, parse_events, person, zone
from mail_mcp.fulltext import QueryError, fts_query
from mail_mcp.tasks import master_task, parse_tasks

logger = logging.getLogger("mail-mcp.calendar-index")

DEFAULT_INTERVAL = 900
SCHEMA_VERSION = "1"  # of the file: another one is set aside and read again
KEY_PURPOSE = b"mail-mcp calendar index v1"
CACHE_KIB = 4 * 1024  # pages of the file kept in memory
STOP_WAIT = 3.0  # seconds a round cut short by a stop gets to end before the file is closed
BATCH = 100  # entries read per request
VECTOR_BATCH = 32  # entries handed to the model at a time
NOTES_CHARS = 20_000  # text kept per entry
KINDS = ("event", "task")
# bm25 weights, in column order: title, place and categories, people, notes.
WEIGHTS = (5.0, 2.0, 2.0, 1.0)
RRF_K = 60  # reciprocal rank fusion of the meaning and the words
FUSED = 100  # candidates taken from each ranking, at least; twice the results asked for

_SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    account_id TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL,
    synced_at REAL NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS collections (
    account_id TEXT NOT NULL,
    href TEXT NOT NULL,
    name TEXT NOT NULL,
    PRIMARY KEY (account_id, href)
);
CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    collection TEXT NOT NULL,
    href TEXT NOT NULL,
    etag TEXT NOT NULL,
    kind TEXT NOT NULL,
    uid TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    start REAL,
    finish REAL,
    day TEXT NOT NULL DEFAULT '',
    due REAL,
    due_day TEXT NOT NULL DEFAULT '',
    done INTEGER NOT NULL DEFAULT 0,
    repeats TEXT NOT NULL DEFAULT '',
    at REAL,
    UNIQUE (account_id, href)
);
CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(
    summary, place, people, notes,
    tokenize = 'unicode61 remove_diacritics 2'
);
CREATE TABLE IF NOT EXISTS vectors (item_id INTEGER PRIMARY KEY, vec BLOB NOT NULL);
"""


def _database_paths(path: str | Path | None) -> tuple[Path | None, Path | None]:
    """``(database, sealed copy of an older release)``."""
    if not path:
        return None, None
    given = Path(path)
    if given.suffix == ".enc":
        return given.with_suffix(".db"), given
    return given, given.with_suffix(".enc")


@dataclass
class Entry:
    """What the index keeps of one calendar entry."""

    kind: str  # "event", "task", or "other" (unreadable, or neither)
    uid: str = ""
    summary: str = ""
    place: str = ""
    people: str = ""
    notes: str = ""
    start: float | None = None
    finish: float | None = None
    day: str = ""  # an all-day event's first day
    due: float | None = None
    due_day: str = ""  # a task due on a day, not at a time
    done: bool = False
    repeats: str = ""


@dataclass
class CalendarHit:
    account_id: str
    kind: str
    uid: str
    summary: str
    calendar: str
    start: float | None
    finish: float | None
    day: str
    due: float | None
    due_day: str
    done: bool
    repeats: str
    excerpt: str = ""


def _moment(value: Any, tz) -> tuple[float | None, str]:
    """``(epoch, day)``: a time as seconds, or a whole day as its date."""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=tz)
        return value.timestamp(), ""
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=tz).timestamp(), (
            value.isoformat()
        )
    return None, ""


def _joined(parts: list[str], limit: int = NOTES_CHARS) -> str:
    seen: list[str] = []
    for part in parts:
        text = (part or "").strip()
        if text and text not in seen:
            seen.append(text)
    return "\n".join(seen)[:limit]


def read_entry(raw: bytes, timezone: str) -> Entry:
    """What to index of one calendar resource; times read in ``timezone``."""
    tz = zone(timezone)
    try:
        events = parse_events(raw)
    except EventError:
        return Entry("other")
    if events:
        master = master_of(events) or events[0]
        start, day = _moment(master.start, tz)
        finish, _ = _moment(master.end, tz)
        people = [person(master.organizer_name, master.organizer)] + [
            person(attendee.name, attendee.email) for attendee in master.attendees
        ]
        return Entry(
            "event",
            uid=master.uid,
            summary=master.summary,
            place=_joined([record.location for record in events]),
            people=_joined(people),
            notes=_joined(
                [master.description]
                + [record.summary for record in events if record is not master]
                + [record.description for record in events if record is not master]
            ),
            start=start,
            finish=finish,
            day=day,
            repeats=master.recurrence,
        )
    try:
        tasks = parse_tasks(raw)
    except Exception:
        return Entry("other")
    if not tasks:
        return Entry("other")
    master = master_task(tasks) or tasks[0]
    due, due_day = _moment(master.due, tz)
    start, _ = _moment(master.start, tz)
    return Entry(
        "task",
        uid=master.uid,
        summary=master.summary,
        place=_joined(list(master.categories)),
        notes=_joined([master.description] + [t.summary for t in tasks if t is not master]),
        start=start,
        due=due,
        due_day=due_day,
        done=not master.is_open,
        repeats=master.recurrence,
    )


def fingerprint(account: CalendarAccount) -> str:
    """What makes the index of a calendar account valid: the same server and
    login, and the same timezone (the times without one are read in it)."""
    identity = "|".join(
        [account.address, account.entry_point(), account.username, account.timezone]
    )
    return hashlib.sha256(identity.lower().encode()).hexdigest()


class CalendarIndex:
    """The SQLite FTS5 database, in a file encrypted page by page.

    The file is a SQLCipher database (:mod:`mail_mcp.cipherdb`) under the
    keys of :data:`KEY_PURPOSE`, current first; without ``path`` or keys, the
    database is in memory. Every method that touches it runs on the event
    loop and commits what it changed. ``path`` may name the sealed copy of an
    older release (``calendar_index.enc``): the database is then the same
    name ending in ``.db``, and the copy is moved into it once.
    """

    def __init__(self, path: str | Path | None = None, keys: list[bytes] | None = None) -> None:
        self.available = True
        self.problem = ""
        self._vectors_version = 0
        self._matrix: tuple[int, Any, Any] | None = None
        self._keys = [key for key in keys or [] if key]
        self.path, self.legacy = _database_paths(path)
        self.loaded = False
        self.saved_at = 0.0
        self.found = cipherdb.CREATED
        self.db = self._open()
        self._saved_changes = self.db.total_changes

    def _open(self) -> Any:
        try:
            if self.path is None or not self._keys:
                db = cipherdb.memory(schema=_SCHEMA, version=SCHEMA_VERSION)
                self.found = cipherdb.CREATED
            else:
                db, self.found = cipherdb.open_database(
                    self.path, self._keys, schema=_SCHEMA, version=SCHEMA_VERSION,
                    cache_kib=CACHE_KIB,
                )
        except cipherdb.module().OperationalError as e:
            self.available = False
            self.problem = f"this SQLite build cannot create the index ({e}); it needs FTS5"
            logger.error("Calendar index disabled: %s", self.problem)
            return cipherdb.module().connect(":memory:", check_same_thread=False)
        # The file holds entries of an earlier run: when no account is left,
        # it is made again (see :meth:`save`).
        self._held = self.found in (cipherdb.OPENED, cipherdb.REKEYED)
        return db

    # --- the file ---------------------------------------------------------------

    @property
    def dirty(self) -> bool:
        """Something changed since the last :meth:`save`."""
        return self.db.total_changes != self._saved_changes

    async def load(self) -> str:
        """What the last run left: "none", "loaded" or "unreadable"; the
        sealed copy of an older release is moved into the file first."""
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
        count = self.db.execute("SELECT count(*) FROM items").fetchone()[0]
        if self.found == cipherdb.CREATED or not count:
            return "none"
        logger.info("Opened the calendar index %s: %d entries.", self.path, count)
        return "loaded"

    async def _move_legacy(self) -> str:
        legacy = self.legacy
        assert legacy is not None and self.path is not None
        file = sealed.SealedFile(legacy, self._keys, KEY_PURPOSE)
        data, _stale = await asyncio.to_thread(file.read)
        if data is None:
            logger.warning(
                "The calendar index copy %s cannot be opened: deleted, the calendars "
                "are read again.", legacy,
            )
            await asyncio.to_thread(legacy.unlink, missing_ok=True)
            return "unreadable"
        try:
            await asyncio.to_thread(self._copy_snapshot, data)
        except (sqlite3.DatabaseError, cipherdb.module().DatabaseError) as e:
            logger.warning("Discarding a calendar index copy of another format (%s).", e)
            await asyncio.to_thread(legacy.unlink, missing_ok=True)
            return "unreadable"
        cipherdb.close(self.db)
        cipherdb.delete(self.path)
        moving = self.path.with_name(self.path.name + ".new")
        for tail in ("", *cipherdb.EXTRA_FILES):
            with contextlib.suppress(FileNotFoundError):
                os.replace(f"{moving}{tail}", f"{self.path}{tail}")
        self.db = self._open()
        self._saved_changes = self.db.total_changes
        self._vectors_changed()
        await asyncio.to_thread(legacy.unlink, missing_ok=True)
        count = self.db.execute("SELECT count(*) FROM items").fetchone()[0]
        logger.info("Moved the calendar index copy %s into %s: %d entries.",
                    legacy, self.path, count)
        return "loaded"

    def _copy_snapshot(self, data: bytes) -> None:
        """In a worker thread: the copy, checked, into a new file."""
        assert self.path is not None
        moving = self.path.with_name(self.path.name + ".new")
        plain = cipherdb.plain_from_snapshot(data)
        try:
            row = plain.execute("SELECT value FROM info WHERE key = 'schema'").fetchone()
            if not row or row[0] != SCHEMA_VERSION:
                raise sqlite3.DatabaseError(f"schema {row[0] if row else '?'}")
            cipherdb.delete(moving)
            target, _ = cipherdb.open_database(
                moving, self._keys[:1], schema=_SCHEMA, version=SCHEMA_VERSION,
                cache_kib=CACHE_KIB,
            )
            try:
                cipherdb.copy_tables(plain, target)
            finally:
                cipherdb.close(target)
        except BaseException:
            cipherdb.delete(moving)
            raise
        finally:
            plain.close()

    async def save(self, *, force: bool = False) -> bool:
        """The entries are written as they change: fold the log into the file
        when ``force`` (an account left, the gateway stops), and make the file
        again when no account is left. True when something changed since the
        last call."""
        if not self.available or self.path is None or not self._keys:
            return False
        changed = self.dirty
        if self.db.execute("SELECT count(*) FROM accounts").fetchone()[0] == 0:
            if not (changed or self._held):
                return False
            # Nothing indexed: a new file, so that nothing of the entries stays
            # in the free pages or the full-text segments of the old one.
            cipherdb.close(self.db)
            cipherdb.delete(self.path)
            self.db = self._open()
            self._vectors_changed()
        elif force:
            cipherdb.checkpoint(self.db)
        self._saved_changes, self.saved_at = self.db.total_changes, time.time()
        return changed

    def disk_bytes(self) -> int:
        if self.path is None or not self._keys:
            return 0
        return cipherdb.disk_bytes(self.path)

    # --- accounts and collections -------------------------------------------

    def begin_account(self, account_id: str, print_: str) -> None:
        """Start a round; a changed server, login or timezone empties the account."""
        row = self.db.execute(
            "SELECT fingerprint FROM accounts WHERE account_id = ?", (account_id,)
        ).fetchone()
        if row is not None and row[0] != print_:
            self.drop_account(account_id)
            row = None
        if row is None:
            self.db.execute(
                "INSERT INTO accounts (account_id, fingerprint) VALUES (?, ?)",
                (account_id, print_),
            )
            self.db.commit()

    def finish_account(self, account_id: str, *, error: str = "") -> None:
        if error:
            self.db.execute(
                "UPDATE accounts SET error = ? WHERE account_id = ?", (error, account_id)
            )
        else:
            self.db.execute(
                "UPDATE accounts SET error = '', synced_at = ? WHERE account_id = ?",
                (time.time(), account_id),
            )
        self.db.commit()

    def drop_account(self, account_id: str) -> int:
        removed = self._delete_items("account_id = ?", (account_id,))
        self.db.execute("DELETE FROM collections WHERE account_id = ?", (account_id,))
        self.db.execute("DELETE FROM accounts WHERE account_id = ?", (account_id,))
        self.db.commit()
        return removed

    def forget_except(self, keep: set[str]) -> int:
        """Drop every account not in ``keep``: no longer indexed, or gone.
        Returns how many accounts were dropped."""
        known = {row[0] for row in self.db.execute("SELECT account_id FROM accounts")}
        gone = known - keep
        for account_id in gone:
            self.drop_account(account_id)
        return len(gone)

    def set_collections(self, account_id: str, found: list[tuple[str, str]]) -> int:
        """The account's calendars and task lists now; the entries of the
        others are dropped."""
        self.db.execute("DELETE FROM collections WHERE account_id = ?", (account_id,))
        self.db.executemany(
            "INSERT OR REPLACE INTO collections (account_id, href, name) VALUES (?, ?, ?)",
            [(account_id, href, name) for href, name in found],
        )
        hrefs = [href for href, _ in found]
        marks = ",".join("?" * len(hrefs))
        outside = f" AND collection NOT IN ({marks})" if hrefs else ""
        removed = self._delete_items(f"account_id = ?{outside}", (account_id, *hrefs))
        self.db.commit()
        return removed

    # --- entries --------------------------------------------------------------

    def etags(self, account_id: str, collection: str) -> dict[str, str]:
        return dict(
            self.db.execute(
                "SELECT href, etag FROM items WHERE account_id = ? AND collection = ?",
                (account_id, collection),
            )
        )

    def remove(self, account_id: str, hrefs: set[str]) -> int:
        removed = 0
        for href in hrefs:
            removed += self._delete_items("account_id = ? AND href = ?", (account_id, href))
        self.db.commit()
        return removed

    def put(self, account_id: str, collection: str, href: str, etag: str, entry: Entry) -> None:
        """Store an entry, in place of what that href held."""
        self._delete_items("account_id = ? AND href = ?", (account_id, href))
        at = entry.start if entry.kind == "event" else entry.due
        cursor = self.db.execute(
            "INSERT INTO items (account_id, collection, href, etag, kind, uid, summary, "
            "start, finish, day, due, due_day, done, repeats, at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                account_id, collection, href, etag, entry.kind, entry.uid, entry.summary,
                entry.start, entry.finish, entry.day, entry.due, entry.due_day,
                int(entry.done), entry.repeats, at,
            ),
        )
        self.db.execute(
            "INSERT INTO fts (rowid, summary, place, people, notes) VALUES (?, ?, ?, ?, ?)",
            (cursor.lastrowid, entry.summary, entry.place, entry.people, entry.notes),
        )
        self.db.commit()

    def _delete_items(self, where: str, params: tuple[Any, ...]) -> int:
        ids = [row[0] for row in self.db.execute(f"SELECT id FROM items WHERE {where}", params)]
        for item_id in ids:
            self.db.execute("DELETE FROM fts WHERE rowid = ?", (item_id,))
            self.db.execute("DELETE FROM items WHERE id = ?", (item_id,))
            if self.db.execute("DELETE FROM vectors WHERE item_id = ?", (item_id,)).rowcount:
                self._vectors_changed()
        return len(ids)

    # --- where an account stands ----------------------------------------------

    def status(self, account_id: str) -> dict[str, Any] | None:
        row = self.db.execute(
            "SELECT synced_at, error FROM accounts WHERE account_id = ?", (account_id,)
        ).fetchone()
        if row is None:
            return None
        counts = dict(
            self.db.execute(
                "SELECT kind, count(*) FROM items WHERE account_id = ? GROUP BY kind",
                (account_id,),
            )
        )
        return {
            "synced_at": row[0],
            "error": row[1],
            "events": int(counts.get("event", 0)),
            "tasks": int(counts.get("task", 0)),
        }

    # --- vectors --------------------------------------------------------------

    def _vectors_changed(self) -> None:
        self._vectors_version += 1
        self._matrix = None

    def set_vector_model(self, model_id: str) -> None:
        """The model the vectors come from; another one's vectors are dropped."""
        row = self.db.execute("SELECT value FROM info WHERE key = 'vectors_model'").fetchone()
        if row is not None and row[0] == model_id:
            return
        self.db.execute("DELETE FROM vectors")
        self.db.execute(
            "INSERT OR REPLACE INTO info (key, value) VALUES ('vectors_model', ?)", (model_id,)
        )
        self.db.commit()
        self._vectors_changed()

    def pending_vectors(self, account_ids: list[str], limit: int) -> list[tuple[int, str, str]]:
        """``(item id, title, text)`` of entries without a vector, latest first."""
        if not account_ids:
            return []
        marks = ",".join("?" * len(account_ids))
        return [
            (int(item_id), summary or "", "\n".join(part for part in (place, notes) if part))
            for item_id, summary, place, notes in self.db.execute(
                "SELECT i.id, i.summary, fts.place, fts.notes FROM items i "
                "JOIN fts ON fts.rowid = i.id "
                f"WHERE i.account_id IN ({marks}) AND i.kind IN ('event', 'task') "
                "AND NOT EXISTS (SELECT 1 FROM vectors v WHERE v.item_id = i.id) "
                "ORDER BY i.at IS NULL, i.at DESC, i.id DESC LIMIT ?",
                [*account_ids, max(0, limit)],
            )
        ]

    def add_vectors(self, rows: list[tuple[int, bytes]]) -> int:
        """Store ``(item id, vector)``; an entry gone meanwhile is skipped (ids
        are never used twice)."""
        added = 0
        for item_id, vector in rows:
            added += self.db.execute(
                "INSERT OR REPLACE INTO vectors (item_id, vec) SELECT ?, ? "
                "WHERE EXISTS (SELECT 1 FROM items WHERE id = ?)",
                (item_id, vector, item_id),
            ).rowcount
        self.db.commit()
        if added:
            self._vectors_changed()
        return added

    def keep_vectors(self, account_ids: set[str]) -> int:
        """Drop the vectors of every account not in ``account_ids``."""
        marks = ",".join("?" * len(account_ids))
        outside = f"WHERE account_id NOT IN ({marks})" if account_ids else ""
        removed = self.db.execute(
            f"DELETE FROM vectors WHERE item_id IN (SELECT id FROM items {outside})",
            sorted(account_ids),
        ).rowcount
        self.db.commit()
        if removed:
            self._vectors_changed()
        return removed

    def vector_status(self, account_id: str) -> tuple[int, int]:
        """``(entries with a vector, entries the search by meaning covers)``."""
        row = self.db.execute(
            "SELECT count(*), count(v.item_id) FROM items i "
            "LEFT JOIN vectors v ON v.item_id = i.id "
            "WHERE i.account_id = ? AND i.kind IN ('event', 'task')",
            (account_id,),
        ).fetchone()
        return int(row[1] or 0), int(row[0] or 0)

    def _nearest(
        self, vector: Any, clause: str, params: list[Any], limit: int
    ) -> list[int]:
        from mail_mcp.semantic import closest, stack

        if self._matrix is None or self._matrix[0] != self._vectors_version:
            rows = self.db.execute("SELECT item_id, vec FROM vectors ORDER BY item_id")
            ids, matrix = stack(rows)
            self._matrix = (self._vectors_version, ids, matrix)
        _, ids, matrix = self._matrix
        if not len(ids):
            return []
        rows = self.db.execute(f"SELECT i.id FROM items i WHERE {clause}", params)
        return [
            item_id
            for item_id, _ in closest(ids, matrix, (row[0] for row in rows), vector, limit)
        ]

    # --- searching ------------------------------------------------------------

    @staticmethod
    def _filters(
        account_ids: list[str], kind: str, since: float | None, before: float | None
    ) -> tuple[str, list[Any]]:
        where = [f"i.account_id IN ({','.join('?' * len(account_ids))})"]
        params: list[Any] = [*account_ids]
        if kind in KINDS:
            where.append("i.kind = ?")
            params.append(kind)
        else:
            where.append("i.kind IN ('event', 'task')")
        if since is not None:
            # An event that ends after the start of the window is in it.
            where.append("coalesce(i.finish, i.at) >= ?")
            params.append(since)
        if before is not None:
            where.append("i.at < ?")
            params.append(before)
        return " AND ".join(where), params

    def search(
        self,
        query: str,
        account_ids: list[str],
        *,
        kind: str = "all",
        since: float | None = None,
        before: float | None = None,
        limit: int = 10,
    ) -> tuple[list[CalendarHit], int]:
        """``(hits, total)``: the entries holding the words, best first."""
        if not account_ids or limit <= 0:
            return [], 0
        expression = fts_query(query)
        clause, params = self._filters(account_ids, kind, since, before)
        weights = ", ".join(str(weight) for weight in WEIGHTS)
        try:
            total = self.db.execute(
                "SELECT count(*) FROM fts CROSS JOIN items i ON i.id = fts.rowid "
                f"WHERE fts MATCH ? AND {clause}",
                [expression, *params],
            ).fetchone()[0]
            rows = self.db.execute(
                "SELECT i.id, snippet(fts, 3, '**', '**', '…', 24) "
                "FROM fts CROSS JOIN items i ON i.id = fts.rowid "
                f"WHERE fts MATCH ? AND {clause} ORDER BY bm25(fts, {weights}) LIMIT ?",
                [expression, *params, limit],
            ).fetchall()
        except cipherdb.module().OperationalError as e:
            raise QueryError(f"That query cannot be run: {e}.") from e
        return self._hits([row[0] for row in rows], {row[0]: row[1] for row in rows}), int(total)

    def search_meaning(
        self,
        query: str,
        vector: Any,
        account_ids: list[str],
        *,
        kind: str = "all",
        since: float | None = None,
        before: float | None = None,
        limit: int = 10,
    ) -> list[CalendarHit]:
        """The entries closest in meaning, fused with those holding the words
        (reciprocal rank fusion): an entry both close and holding them comes first."""
        if not account_ids or limit <= 0:
            return []
        clause, params = self._filters(account_ids, kind, since, before)
        candidates = max(FUSED, 2 * limit)
        by_meaning = self._nearest(vector, clause, params, candidates)
        by_words: list[int] = []
        snippets: dict[int, str] = {}
        try:
            expression = fts_query(query)
        except QueryError:
            expression = ""
        if expression:
            weights = ", ".join(str(weight) for weight in WEIGHTS)
            try:
                for item_id, text in self.db.execute(
                    "SELECT i.id, snippet(fts, 3, '**', '**', '…', 24) "
                    "FROM fts CROSS JOIN items i ON i.id = fts.rowid "
                    f"WHERE fts MATCH ? AND {clause} ORDER BY bm25(fts, {weights}) LIMIT ?",
                    [expression, *params, candidates],
                ):
                    by_words.append(int(item_id))
                    snippets[int(item_id)] = text or ""
            except cipherdb.module().OperationalError:
                by_words = []
        fused: dict[int, float] = {}
        for ranking in (by_meaning, by_words):
            for rank, item_id in enumerate(ranking):
                fused[item_id] = fused.get(item_id, 0.0) + 1.0 / (RRF_K + rank + 1)
        chosen = sorted(fused, key=lambda item_id: -fused[item_id])[:limit]
        return self._hits(chosen, snippets)

    def _hits(self, item_ids: list[int], snippets: dict[int, str]) -> list[CalendarHit]:
        """Hits for these entries, in this order: the notes where the words
        matched, else their start."""
        hits = []
        for item_id in item_ids:
            row = self.db.execute(
                "SELECT i.account_id, i.kind, i.uid, i.summary, coalesce(c.name, i.collection), "
                "i.start, i.finish, i.day, i.due, i.due_day, i.done, i.repeats, fts.notes "
                "FROM items i JOIN fts ON fts.rowid = i.id "
                "LEFT JOIN collections c ON c.account_id = i.account_id AND c.href = i.collection "
                "WHERE i.id = ?",
                (item_id,),
            ).fetchone()
            if row is None:
                continue
            excerpt = snippets.get(item_id, "")
            if "**" not in excerpt:
                excerpt = " ".join((row[12] or "").split())[:200]
            hits.append(
                CalendarHit(
                    account_id=row[0], kind=row[1], uid=row[2], summary=row[3],
                    calendar=row[4], start=row[5], finish=row[6], day=row[7], due=row[8],
                    due_day=row[9], done=bool(row[10]), repeats=row[11], excerpt=excerpt,
                )
            )
        return hits


class CalendarIndexer:
    """Keeps the calendar index current, and computes its vectors."""

    def __init__(
        self,
        index: CalendarIndex,
        accounts: Callable[[], list[CalendarAccount]],
        *,
        interval: float = DEFAULT_INTERVAL,
        embedder: Any = None,
        client_factory: Callable[[CalendarAccount], CalDavClient] | None = None,
    ):
        self.index = index
        self._accounts = accounts
        self.interval = max(1.0, float(interval))
        self.embedder = embedder
        self._factory = client_factory or CalDavClient
        self._clients: dict[str, tuple[str, CalDavClient]] = {}
        self._due: dict[str, float] = {}
        self._kept: set[str] | None = None
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None

    def wanted(self) -> dict[str, CalendarAccount]:
        return {account.account_id: account for account in self._accounts() if account.index}

    def wake(self) -> None:
        """A calendar account changed: every account gets a round now."""
        self._due.clear()
        self._kept = None
        self._wake.set()

    def poke(self, account_id: str) -> None:
        """The agent changed an entry of this account: read it again now."""
        self._due[account_id] = 0.0
        self._wake.set()

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        if self._task is not None or not self.index.available:
            return
        if not self.index.loaded:
            await self.index.load()
        self._wake = asyncio.Event()
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        """Stop the rounds and fold the log into the file, before the clients
        sign out."""
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            # A round cut short may wait on a server: not for long.
            await asyncio.wait([task], timeout=STOP_WAIT)
        await self.index.save(force=True)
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
                await self.index.save()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.warning("Calendar index: %s", e)
            if more:
                await asyncio.sleep(0)
                continue
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout=self._until_next())
            self._wake.clear()

    def _until_next(self) -> float:
        now = time.time()
        dues = [self._due.get(account_id, 0.0) for account_id in self.wanted()]
        return max(1.0, min(dues, default=now + self.interval) - now)

    async def step(self) -> bool:
        """One account's round when one is due, else one batch of vectors.
        True while work remains."""
        wanted = self.wanted()
        if self.index.forget_except(set(wanted)):
            # An account left the index: its entries must not stay on disk.
            await self.index.save(force=True)
        jobs.BOARD.keep_only(jobs.CALENDAR_INDEX, wanted)
        for account_id in set(self._clients) - set(wanted):
            _, client = self._clients.pop(account_id)
            with contextlib.suppress(Exception):
                await client.close()
        now = time.time()
        due = [
            account for account_id, account in wanted.items()
            if self._due.get(account_id, 0.0) <= now
        ]
        for account in due[1:]:  # one account at a time: the others wait their turn
            jobs.BOARD.job(jobs.CALENDAR_INDEX, account.account_id, subject=account.address).queue()
        if due:
            await self.sync_account(due[0])
            return True
        return await self.compute_vectors()

    async def run_once(self) -> None:
        """Every indexed account read now (for the tests)."""
        wanted = self.wanted()
        self.index.forget_except(set(wanted))
        for account in wanted.values():
            await self.sync_account(account)

    async def _client(self, account: CalendarAccount) -> CalDavClient:
        key = hashlib.sha256(
            "|".join(
                [account.entry_point(), account.username, account.secret,
                 str(account.verify_ssl), str(account.timeout)]
            ).encode()
        ).hexdigest()
        known = self._clients.get(account.account_id)
        if known is not None and known[0] == key:
            return known[1]
        if known is not None:
            with contextlib.suppress(Exception):
                await known[1].close()
        client = self._factory(account)
        self._clients[account.account_id] = (key, client)
        return client

    async def sync_account(self, account: CalendarAccount) -> None:
        """Read what changed in every calendar and task list of the account."""
        account_id = account.account_id
        self._due[account_id] = time.time() + self.interval
        job = jobs.BOARD.job(jobs.CALENDAR_INDEX, account_id, subject=account.address).start()
        self.index.begin_account(account_id, fingerprint(account))
        read = 0
        try:
            client = await self._client(account)
            collections = await client.collections(refresh=True)
            self.index.set_collections(account_id, [(c.href, c.name) for c in collections])
            job.advance(0, total=len(collections))
            for number, collection in enumerate(collections):
                job.advance(number, step=collection.name)
                members = await client.members(collection)
                known = self.index.etags(account_id, collection.href)
                gone = set(known) - set(members)
                if gone:
                    self.index.remove(account_id, gone)
                changed = [
                    path for path, etag in members.items() if not etag or known.get(path) != etag
                ]
                for first in range(0, len(changed), BATCH):
                    for path, etag, raw in await client.fetch_many(
                        collection, changed[first : first + BATCH]
                    ):
                        # The listing's ETag, not the read's: the next listing
                        # is compared with it, and a server may tell them apart.
                        self.index.put(
                            account_id, collection.href, path, members.get(path) or etag,
                            read_entry(raw, account.timezone),
                        )
                        read += 1
                    await asyncio.sleep(0)
        except CalDavError as e:
            logger.info("Calendar index of %s: %s", account.address, e)
            self.index.finish_account(account_id, error=e.message)
            job.fail(e.message, next_at=self._due[account_id])
            return
        except asyncio.CancelledError:
            job.stop()
            raise
        except Exception as e:
            logger.exception("Calendar index of %s failed", account.address)
            self.index.finish_account(account_id, error=f"unexpected error ({type(e).__name__})")
            job.fail(f"unexpected error ({type(e).__name__})", next_at=self._due[account_id])
            return
        self.index.finish_account(account_id)
        job.finish(next_at=self._due[account_id], read=read)

    async def compute_vectors(self) -> bool:
        """One batch of vectors; True while entries are still waiting."""
        from mail_mcp.semantic import passage_text

        embedder = self.embedder
        if embedder is None:
            return False
        wanted = {
            account_id
            for account_id, account in self.wanted().items()
            if account.index_semantic
        }
        if wanted != self._kept:
            self.index.keep_vectors(wanted)
            self._kept = wanted
        if not wanted or not embedder.available or embedder.info is None:
            return False
        self.index.set_vector_model(embedder.info.model_id)
        batch = self.index.pending_vectors(sorted(wanted), VECTOR_BATCH)
        if not batch:
            return False
        texts = [passage_text(summary, text) for _, summary, text in batch]
        readable = [text for text in texts if text]
        vectors = iter(await embedder.passages(readable) if readable else [])
        empty = bytes(embedder.info.dimensions)
        self.index.add_vectors(
            [
                (item_id, next(vectors) if text else empty)
                for (item_id, _, _), text in zip(batch, texts, strict=True)
            ]
        )
        return len(batch) == VECTOR_BATCH
