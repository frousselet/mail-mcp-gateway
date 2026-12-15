"""Index of the articles of the FreshRSS accounts, kept by the gateway.

FreshRSS's API has no search: without an index, ``search_articles`` reads the
newest articles and filters them. For the FreshRSS accounts whose owner turns
it on, the gateway keeps its own index of every article FreshRSS holds, and
``search_articles`` answers from it: by words (case and accents folded, as in
the mail index), and by meaning too where the owner turned that on (the model
of :mod:`mail_mcp.semantic`, shared with the mail).

What it holds: for each article, its title, link, feed, author, labels, date,
state (read, starred) and text (:data:`TEXT_CHARS` at most).

Where: in a SQLite FTS5 file encrypted page by page by SQLCipher
(:mod:`mail_mcp.cipherdb`, ``feed_index.db`` next to the store), under a key
derived from the store's key; in memory, a cache of :data:`CACHE_KIB` of pages
and the vectors once a search loaded them. Each change is written as it is
made; when an account leaves the index, its articles are deleted, and when
none is left the file is made again. A file the key cannot open is set aside,
and the articles are read again from FreshRSS.

How it stays current: every ``MAIL_INDEX_INTERVAL`` (15 minutes by default),
right after the agent marks articles through the gateway, and right after a
FreshRSS account is added, changed or removed. The first round reads every
article; the next ones read the articles FreshRSS added or changed since the
last round (``ot``), then compare the ids FreshRSS still holds with those of
the index (an article FreshRSS purged leaves the index), and read the states
again (the ids of the unread and of the starred articles).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mail_mcp import cipherdb, jobs
from mail_mcp.feeds import ITEM_PREFIX, LABEL_PREFIX, READING_LIST, STARRED, Article, FeedAccount
from mail_mcp.freshrss_client import FreshRssClient, FreshRssError
from mail_mcp.fulltext import QueryError, fts_query

logger = logging.getLogger("mail-mcp.feed-index")

DEFAULT_INTERVAL = 900
SCHEMA_VERSION = "1"  # of the file: another one is set aside and read again
KEY_PURPOSE = b"mail-mcp article index v1"
CACHE_KIB = 4 * 1024  # pages of the file kept in memory
STOP_WAIT = 3.0  # seconds a round cut short by a stop gets to end before the file is closed
PAGE = 200  # articles read per request
BATCH = 100  # articles asked by id per request
PUT_RUN = 20  # articles stored between two turns of the event loop
VECTOR_BATCH = 32  # articles handed to the model at a time
TEXT_CHARS = 100_000  # text kept per article
OVERLAP = 600  # seconds before the last round that the next one reads again
STATES = ("unread", "read", "starred")
# bm25 weights, in column order: title, feed, author and labels, text.
WEIGHTS = (5.0, 2.0, 2.0, 1.0)
RRF_K = 60  # reciprocal rank fusion of the meaning and the words
FUSED = 100  # candidates taken from each ranking, at least; twice the results asked for

_SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    account_id TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL,
    synced_at REAL NOT NULL DEFAULT 0,
    since REAL NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS articles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    item TEXT NOT NULL,
    digest TEXT NOT NULL DEFAULT '',
    feed_id TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    labels TEXT NOT NULL DEFAULT '',
    published REAL,
    read INTEGER NOT NULL DEFAULT 0,
    starred INTEGER NOT NULL DEFAULT 0,
    UNIQUE (account_id, item)
);
CREATE INDEX IF NOT EXISTS articles_published ON articles (account_id, published);
CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(
    title, feed, people, text,
    tokenize = 'unicode61 remove_diacritics 2'
);
CREATE TABLE IF NOT EXISTS vectors (item_id INTEGER PRIMARY KEY, vec BLOB NOT NULL);
"""


@dataclass
class ArticleHit:
    account_id: str
    item: str  # the short id: 16 hexadecimal digits
    title: str
    url: str
    feed_id: str
    feed_title: str
    author: str
    labels: list[str]
    published: float | None
    read: bool
    starred: bool
    excerpt: str = ""

    def article(self) -> Article:
        """As the API's articles are shown: the excerpt in place of the text."""
        article = Article(
            id=self.item, title=self.title, url=self.url,
            published=(
                datetime.fromtimestamp(self.published, tz=UTC)
                if self.published is not None else None
            ),
            feed_id=self.feed_id, feed_title=self.feed_title, author=self.author,
            labels=list(self.labels), read=self.read, starred=self.starred,
        )
        article._text = self.excerpt
        return article


def fingerprint(account: FeedAccount) -> str:
    """What makes the index of a FreshRSS account valid: the same server and user."""
    identity = "|".join([account.url, account.username])
    return hashlib.sha256(identity.lower().encode()).hexdigest()


def _item(article: Article) -> str:
    return article.id.lower().rjust(16, "0")


class ArticleIndex:
    """The SQLite FTS5 database, in a file encrypted page by page.

    The file is a SQLCipher database (:mod:`mail_mcp.cipherdb`) under the
    keys of :data:`KEY_PURPOSE`, current first; without ``path`` or keys, the
    database is in memory. Every method that touches it runs on the event
    loop and commits what it changed.
    """

    def __init__(self, path: str | Path | None = None, keys: list[bytes] | None = None) -> None:
        self.available = True
        self.problem = ""
        self._vectors_version = 0
        self._matrix: tuple[int, Any, Any] | None = None
        self._keys = [key for key in keys or [] if key]
        self.path = Path(path) if path else None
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
            logger.error("Article index disabled: %s", self.problem)
            return cipherdb.module().connect(":memory:", check_same_thread=False)
        # The file holds articles of an earlier run: when no account is left,
        # it is made again (see :meth:`save`).
        self._held = self.found in (cipherdb.OPENED, cipherdb.REKEYED)
        return db

    # --- the file ---------------------------------------------------------------

    @property
    def dirty(self) -> bool:
        """Something changed since the last :meth:`save`."""
        return self.db.total_changes != self._saved_changes

    async def load(self) -> str:
        """What the last run left: "none", "loaded" or "unreadable"."""
        self.loaded = True
        if not self.available or self.path is None or not self._keys:
            return "none"
        with contextlib.suppress(OSError):
            self.saved_at = self.path.stat().st_mtime
        if self.found == cipherdb.SET_ASIDE:
            return "unreadable"
        count = self.db.execute("SELECT count(*) FROM articles").fetchone()[0]
        if self.found == cipherdb.CREATED or not count:
            return "none"
        logger.info("Opened the article index %s: %d articles.", self.path, count)
        return "loaded"

    async def save(self, *, force: bool = False) -> bool:
        """The articles are written as they change: fold the log into the file
        when ``force`` (an account left, the gateway stops), and make the file
        again when no account is left. True when something changed since the
        last call."""
        if not self.available or self.path is None or not self._keys:
            return False
        changed = self.dirty
        if self.db.execute("SELECT count(*) FROM accounts").fetchone()[0] == 0:
            if not (changed or self._held):
                return False
            # Nothing indexed: a new file, so that nothing of the articles stays
            # in the free pages or the full-text segments of the old one.
            cipherdb.close(self.db)
            cipherdb.delete(self.path)
            self.db = self._open()
            self._vectors_changed()
        elif force:
            cipherdb.checkpoint(self.db)
        self._saved_changes, self.saved_at = self.db.total_changes, time.time()
        return changed

    def close(self) -> None:
        cipherdb.close(self.db)

    async def reading(self, read: Any, /, *args: Any) -> Any:
        """``read(db, *args)`` in a worker thread, on a second connection that
        only reads (the write-ahead log lets it read beside the indexer), so a
        long read leaves the event loop free. ``read`` must only read. Without
        a file (the tests), it runs here, on the database itself."""
        if not self.available or self.path is None or not self._keys:
            return read(self.db, *args)
        path, key = self.path, self._keys[0]

        def run() -> Any:
            db = cipherdb.reader(path, key)
            try:
                return read(db, *args)
            finally:
                db.close()

        return await asyncio.to_thread(run)

    def disk_bytes(self) -> int:
        if self.path is None or not self._keys:
            return 0
        return cipherdb.disk_bytes(self.path)

    # --- accounts ---------------------------------------------------------------

    def begin_account(self, account_id: str, print_: str) -> None:
        """Start a round; another server or user empties the account."""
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

    def since(self, account_id: str) -> float:
        """When the last round that went to the end began; 0 before the first."""
        row = self.db.execute(
            "SELECT since FROM accounts WHERE account_id = ?", (account_id,)
        ).fetchone()
        return float(row[0]) if row else 0.0

    def finish_account(self, account_id: str, *, error: str = "", began: float = 0.0) -> None:
        if error:
            self.db.execute(
                "UPDATE accounts SET error = ? WHERE account_id = ?", (error, account_id)
            )
        else:
            self.db.execute(
                "UPDATE accounts SET error = '', synced_at = ?, since = ? WHERE account_id = ?",
                (time.time(), began, account_id),
            )
        self.db.commit()

    def drop_account(self, account_id: str) -> int:
        removed = self._delete("account_id = ?", (account_id,))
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

    # --- articles ---------------------------------------------------------------

    def items(self, account_id: str) -> set[str]:
        """The short ids of the account's articles."""
        return {
            row[0]
            for row in self.db.execute(
                "SELECT item FROM articles WHERE account_id = ?", (account_id,)
            )
        }

    def put(self, account_id: str, article: Article, *, commit: bool = True) -> bool:
        """Store an article, in place of what its id held. An article read
        again unchanged keeps its row and its vector: only its state is
        written. True when its text was (re)written. ``commit=False`` leaves
        the commit to the caller (:meth:`commit`), once for many articles."""
        item = _item(article)
        people = "\n".join(part for part in [article.author, *article.labels] if part)
        text = article.text[:TEXT_CHARS]
        digest = hashlib.sha256(
            "\0".join([article.title, article.feed_title, article.feed_id, article.url,
                       people, text]).encode()
        ).hexdigest()
        row = self.db.execute(
            "SELECT id, digest FROM articles WHERE account_id = ? AND item = ?",
            (account_id, item),
        ).fetchone()
        if row is not None and row[1] == digest:
            self.db.execute(
                "UPDATE articles SET read = ?, starred = ? WHERE id = ?",
                (int(article.read), int(article.starred), row[0]),
            )
            if commit:
                self.db.commit()
            return False
        if row is not None:
            self._delete("id = ?", (row[0],))
        published = article.published.timestamp() if article.published else None
        cursor = self.db.execute(
            "INSERT INTO articles (account_id, item, digest, feed_id, url, labels, published, "
            "read, starred) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                account_id, item, digest, article.feed_id, article.url,
                "\n".join(article.labels), published, int(article.read), int(article.starred),
            ),
        )
        self.db.execute(
            "INSERT INTO fts (rowid, title, feed, people, text) VALUES (?, ?, ?, ?, ?)",
            (cursor.lastrowid, article.title, article.feed_title, people, text),
        )
        if commit:
            self.db.commit()
        return True

    def commit(self) -> None:
        self.db.commit()

    def remove(self, account_id: str, items: set[str]) -> int:
        removed = 0
        for item in items:
            removed += self._delete("account_id = ? AND item = ?", (account_id, item))
        self.db.commit()
        return removed

    def set_states(self, account_id: str, unread: set[str], starred: set[str]) -> int:
        """Every article of the account read but the ``unread`` ones, starred
        only if among ``starred``. Returns how many changed."""
        changed = 0
        rows = self.db.execute(
            "SELECT id, item, read, starred FROM articles WHERE account_id = ?", (account_id,)
        ).fetchall()
        for item_id, item, read, star in rows:
            now_read, now_starred = int(item not in unread), int(item in starred)
            if (now_read, now_starred) != (read, star):
                self.db.execute(
                    "UPDATE articles SET read = ?, starred = ? WHERE id = ?",
                    (now_read, now_starred, item_id),
                )
                changed += 1
        self.db.commit()
        return changed

    def _delete(self, where: str, params: tuple[Any, ...]) -> int:
        ids = [row[0] for row in self.db.execute(f"SELECT id FROM articles WHERE {where}", params)]
        for item_id in ids:
            self.db.execute("DELETE FROM fts WHERE rowid = ?", (item_id,))
            self.db.execute("DELETE FROM articles WHERE id = ?", (item_id,))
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
        total, unread = self.db.execute(
            "SELECT count(*), coalesce(sum(read = 0), 0) FROM articles WHERE account_id = ?",
            (account_id,),
        ).fetchone()
        return {
            "synced_at": row[0],
            "error": row[1],
            "articles": int(total or 0),
            "unread": int(unread or 0),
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
        """``(item id, title, text)`` of articles without a vector, newest first."""
        if not account_ids:
            return []
        marks = ",".join("?" * len(account_ids))
        return [
            (int(item_id), title or "", text or "")
            for item_id, title, text in self.db.execute(
                "SELECT a.id, fts.title, fts.text FROM articles a "
                "JOIN fts ON fts.rowid = a.id "
                f"WHERE a.account_id IN ({marks}) "
                "AND NOT EXISTS (SELECT 1 FROM vectors v WHERE v.item_id = a.id) "
                "ORDER BY a.published IS NULL, a.published DESC, a.id DESC LIMIT ?",
                [*account_ids, max(0, limit)],
            )
        ]

    def add_vectors(self, rows: list[tuple[int, bytes]]) -> int:
        """Store ``(item id, vector)``; an article gone meanwhile is skipped (ids
        are never used twice)."""
        added = 0
        for item_id, vector in rows:
            added += self.db.execute(
                "INSERT OR REPLACE INTO vectors (item_id, vec) SELECT ?, ? "
                "WHERE EXISTS (SELECT 1 FROM articles WHERE id = ?)",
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
            f"DELETE FROM vectors WHERE item_id IN (SELECT id FROM articles {outside})",
            sorted(account_ids),
        ).rowcount
        self.db.commit()
        if removed:
            self._vectors_changed()
        return removed

    def vector_status(self, account_id: str) -> tuple[int, int]:
        """``(articles with a vector, articles of the account)``."""
        row = self.db.execute(
            "SELECT count(*), count(v.item_id) FROM articles a "
            "LEFT JOIN vectors v ON v.item_id = a.id WHERE a.account_id = ?",
            (account_id,),
        ).fetchone()
        return int(row[1] or 0), int(row[0] or 0)

    def _nearest(self, vector: Any, clause: str, params: list[Any], limit: int) -> list[int]:
        from mail_mcp.semantic import closest, stack

        if self._matrix is None or self._matrix[0] != self._vectors_version:
            rows = self.db.execute("SELECT item_id, vec FROM vectors ORDER BY item_id")
            ids, matrix = stack(rows)
            self._matrix = (self._vectors_version, ids, matrix)
        _, ids, matrix = self._matrix
        if not len(ids):
            return []
        rows = self.db.execute(f"SELECT a.id FROM articles a WHERE {clause}", params)
        return [
            item_id
            for item_id, _ in closest(ids, matrix, (row[0] for row in rows), vector, limit)
        ]

    # --- searching ------------------------------------------------------------

    @staticmethod
    def _filters(
        account_ids: list[str], feed_id: str, label: str, state: str, since: float | None
    ) -> tuple[str, list[Any]]:
        where = [f"a.account_id IN ({','.join('?' * len(account_ids))})"]
        params: list[Any] = [*account_ids]
        if feed_id:
            where.append("a.feed_id = ?")
            params.append(feed_id)
        if label:
            where.append("instr(char(10) || a.labels || char(10), char(10) || ? || char(10)) > 0")
            params.append(label)
        if state == "unread":
            where.append("a.read = 0")
        elif state == "read":
            where.append("a.read = 1")
        elif state == "starred":
            where.append("a.starred = 1")
        if since is not None:
            where.append("a.published >= ?")
            params.append(since)
        return " AND ".join(where), params

    def search(
        self,
        query: str,
        account_ids: list[str],
        *,
        feed_id: str = "",
        label: str = "",
        state: str = "",
        since: float | None = None,
        limit: int = 20,
    ) -> tuple[list[ArticleHit], int]:
        """``(hits, total)``: the articles holding the words, best first."""
        if not account_ids or limit <= 0:
            return [], 0
        expression = fts_query(query)
        clause, params = self._filters(account_ids, feed_id, label, state, since)
        weights = ", ".join(str(weight) for weight in WEIGHTS)
        try:
            total = self.db.execute(
                "SELECT count(*) FROM fts CROSS JOIN articles a ON a.id = fts.rowid "
                f"WHERE fts MATCH ? AND {clause}",
                [expression, *params],
            ).fetchone()[0]
            rows = self.db.execute(
                "SELECT a.id, snippet(fts, 3, '**', '**', '…', 24) "
                "FROM fts CROSS JOIN articles a ON a.id = fts.rowid "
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
        feed_id: str = "",
        label: str = "",
        state: str = "",
        since: float | None = None,
        limit: int = 20,
    ) -> list[ArticleHit]:
        """The articles closest in meaning, fused with those holding the words
        (reciprocal rank fusion): an article both close and holding them comes first."""
        if not account_ids or limit <= 0:
            return []
        clause, params = self._filters(account_ids, feed_id, label, state, since)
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
                    "SELECT a.id, snippet(fts, 3, '**', '**', '…', 24) "
                    "FROM fts CROSS JOIN articles a ON a.id = fts.rowid "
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

    def _hits(self, item_ids: list[int], snippets: dict[int, str]) -> list[ArticleHit]:
        """Hits for these articles, in this order: the text where the words
        matched, else its start."""
        hits = []
        for item_id in item_ids:
            row = self.db.execute(
                "SELECT a.account_id, a.item, fts.title, a.url, a.feed_id, fts.feed, fts.people, "
                "a.labels, a.published, a.read, a.starred, fts.text "
                "FROM articles a JOIN fts ON fts.rowid = a.id WHERE a.id = ?",
                (item_id,),
            ).fetchone()
            if row is None:
                continue
            excerpt = snippets.get(item_id, "")
            if "**" not in excerpt:
                excerpt = " ".join((row[11] or "").split())[:200]
            labels = [label for label in (row[7] or "").split("\n") if label]
            people = [part for part in (row[6] or "").split("\n") if part]
            author = people[0] if people and people[0] not in labels else ""
            hits.append(
                ArticleHit(
                    account_id=row[0], item=row[1], title=row[2] or "", url=row[3],
                    feed_id=row[4], feed_title=row[5] or "", author=author, labels=labels,
                    published=row[8], read=bool(row[9]), starred=bool(row[10]),
                    excerpt=excerpt,
                )
            )
        return hits


class ArticleIndexer:
    """Keeps the article index current, and computes its vectors."""

    def __init__(
        self,
        index: ArticleIndex,
        accounts: Callable[[], list[FeedAccount]],
        *,
        interval: float = DEFAULT_INTERVAL,
        embedder: Any = None,
        client_factory: Callable[[FeedAccount], FreshRssClient] | None = None,
    ):
        self.index = index
        self._accounts = accounts
        self.interval = max(1.0, float(interval))
        self.embedder = embedder
        self._factory = client_factory or FreshRssClient
        self._clients: dict[str, tuple[str, FreshRssClient]] = {}
        self._due: dict[str, float] = {}
        self._kept: set[str] | None = None
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None

    def wanted(self) -> dict[str, FeedAccount]:
        return {account.account_id: account for account in self._accounts() if account.index}

    def wake(self) -> None:
        """A FreshRSS account changed: every account gets a round now."""
        self._due.clear()
        self._kept = None
        self._wake.set()

    def poke(self, account_id: str) -> None:
        """The agent marked articles of this account: read the states again now."""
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
                logger.warning("Article index: %s", e)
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
            # An account left the index: its articles must not stay on disk.
            await self.index.save(force=True)
        jobs.BOARD.keep_only(jobs.FEED_INDEX, wanted)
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
            jobs.BOARD.job(jobs.FEED_INDEX, account.account_id, subject=account.address).queue()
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

    async def _client(self, account: FeedAccount) -> FreshRssClient:
        key = hashlib.sha256(
            "|".join(
                [account.url, account.username, account.secret, str(account.verify_ssl),
                 str(account.timeout)]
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

    async def sync_account(self, account: FeedAccount) -> None:
        """Read the articles FreshRSS added or changed, drop those it purged,
        and read the states again."""
        account_id = account.account_id
        began = time.time()
        self._due[account_id] = began + self.interval
        job = jobs.BOARD.job(jobs.FEED_INDEX, account_id, subject=account.address).start()
        self.index.begin_account(account_id, fingerprint(account))
        since = self.index.since(account_id)
        read = 0
        try:
            client = await self._client(account)
            # Every id FreshRSS holds first: the first round knows how many to read.
            held = await client.item_ids(READING_LIST)
            if not since:
                job.advance(0, total=len(held))
            continuation = ""
            while True:
                page, continuation = await client.articles(
                    READING_LIST, count=PAGE, continuation=continuation,
                    since=int(since - OVERLAP) if since else 0,
                )
                read += await self._put(account_id, page)
                job.advance(read)
                if not page or not continuation:
                    break
            known = self.index.items(account_id)
            current = set(held)
            gone = known - current
            if gone:
                self.index.remove(account_id, gone)
            # Added while the pages were read, or missed by the dates.
            missing = [item for item in held if item not in known]
            for first in range(0, len(missing), BATCH):
                found = await client.by_ids(
                    [ITEM_PREFIX + item for item in missing[first : first + BATCH]]
                )
                read += await self._put(account_id, found)
                job.advance(read)
            unread = set(await client.item_ids(READING_LIST, state="unread"))
            starred = set(await client.item_ids(STARRED))
            self.index.set_states(account_id, unread, starred)
        except FreshRssError as e:
            logger.info("Article index of %s: %s %s", account.address, e.message, e.detail)
            # The hint of a refused login (the API password) is the gateway's own.
            said = f"{e.message} {e.detail}" if e.status in (401, 403) and e.detail else e.message
            self.index.finish_account(account_id, error=said)
            job.fail(said, next_at=self._due[account_id])
            return
        except asyncio.CancelledError:
            job.stop()
            raise
        except Exception as e:
            logger.exception("Article index of %s failed", account.address)
            self.index.finish_account(account_id, error=f"unexpected error ({type(e).__name__})")
            job.fail(f"unexpected error ({type(e).__name__})", next_at=self._due[account_id])
            return
        self.index.finish_account(account_id, began=began)
        status = self.index.status(account_id) or {}
        job.finish(next_at=self._due[account_id], read=read, articles=status.get("articles", 0))

    async def _put(self, account_id: str, articles: list[Article]) -> int:
        """Store a page of articles, committed :data:`PUT_RUN` at a time, the
        event loop served in between (the pages and the tools wait less)."""
        written = 0
        for first in range(0, len(articles), PUT_RUN):
            for article in articles[first : first + PUT_RUN]:
                written += self.index.put(account_id, article, commit=False)
            self.index.commit()
            await asyncio.sleep(0)
        return written

    async def compute_vectors(self) -> bool:
        """One batch of vectors; True while articles are still waiting."""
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
        texts = [passage_text(title, text) for _, title, text in batch]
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


def label_of(stream: str) -> str:
    """The label a ``user/-/label/...`` stream names; "" for another stream."""
    return stream.removeprefix(LABEL_PREFIX) if stream.startswith(LABEL_PREFIX) else ""
