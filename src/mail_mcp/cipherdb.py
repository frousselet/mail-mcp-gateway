"""SQLite databases kept on disk, encrypted page by page (SQLCipher).

An index that grows with the mail or the files cannot stay in memory. On
disk, it must not hold a word in clear: SQLCipher encrypts every page of the
database with AES-256 and authenticates it with an HMAC, its rollback journal
and write-ahead log too (the ``-shm`` file next to it holds only page
numbers). Temporary tables and sorts stay in memory (``temp_store``), and a
deleted page is wiped (``secure_delete``).

The key: a raw 256-bit key (no passphrase stretching), derived from the
store's key for one purpose
(:meth:`mail_mcp.store.ConnectionStore.derived_keys`), current first, then
the older ones. A database that opens only under an older key is encrypted
again under the current one (``PRAGMA rekey``). A database no key opens, or
of another schema version, is set aside (``<name>.unreadable``, replacing an
older one) and a new one is created: an index is read again from the
servers, never trusted blindly.

Every database made here has a table ``info (key, value)`` holding its
schema version under ``schema``; the caller's script creates the rest.

A connection is used by one thread at a time: callers hold a lock around it.
"""

from __future__ import annotations

import contextlib
import logging
import os
from pathlib import Path
from typing import Any

logger = logging.getLogger("mail-mcp.cipherdb")

CACHE_KIB = 8 * 1024  # page cache of one database, in KiB
EXTRA_FILES = ("-wal", "-shm", "-journal")

# What opening a database did.
CREATED = "created"  # there was none: a new, empty one
OPENED = "opened"  # under the current key
REKEYED = "rekeyed"  # under an older key, then encrypted again under the current one
SET_ASIDE = "set_aside"  # no key opened it, or another schema: set aside, a new one made

_INFO = "CREATE TABLE IF NOT EXISTS info (key TEXT PRIMARY KEY, value TEXT NOT NULL);"


class CipherError(Exception):
    """An encrypted database cannot be opened, and why."""


def module() -> Any:
    """The SQLCipher DB-API module (raises ImportError when it is missing)."""
    import sqlcipher3.dbapi2 as sqlcipher

    return sqlcipher


def problem() -> str:
    """Why encrypted databases cannot be used here, or ""."""
    try:
        module()
    except ImportError as e:
        return f"SQLCipher is missing ({e})"
    return ""


def files(path: str | Path) -> list[Path]:
    """The database and the files SQLite keeps beside it."""
    path = Path(path)
    return [path] + [path.with_name(path.name + tail) for tail in EXTRA_FILES]


def disk_bytes(path: str | Path) -> int:
    total = 0
    for file in files(path):
        with contextlib.suppress(OSError):
            total += file.stat().st_size
    return total


def delete(path: str | Path) -> None:
    """The database and its side files, gone (the connection must be closed)."""
    for file in files(path):
        with contextlib.suppress(OSError):
            file.unlink()


def _key_pragma(key: bytes) -> str:
    if len(key) != 32:
        raise CipherError("an encryption key must be 32 bytes")
    return f"PRAGMA key = \"x'{key.hex()}'\""


def _connect(path: Path, key: bytes) -> Any:
    db = module().connect(str(path), check_same_thread=False)
    db.execute(_key_pragma(key))
    return db


def _version(db: Any) -> str | None:
    """The schema version, or None when the key does not open the database."""
    sqlcipher = module()
    try:
        db.execute("SELECT count(*) FROM sqlite_master").fetchone()
    except sqlcipher.DatabaseError:
        return None
    try:
        row = db.execute("SELECT value FROM info WHERE key = 'schema'").fetchone()
    except sqlcipher.DatabaseError:
        return ""
    return str(row[0]) if row else ""


def _set_aside(path: Path) -> None:
    aside = path.with_name(path.name + ".unreadable")
    with contextlib.suppress(OSError):
        os.replace(path, aside)
    for file in files(path)[1:]:
        with contextlib.suppress(OSError):
            file.unlink()


def _tune(db: Any, cache_kib: int) -> None:
    db.execute("PRAGMA journal_mode = WAL")
    db.execute("PRAGMA synchronous = NORMAL")
    db.execute("PRAGMA temp_store = MEMORY")
    db.execute("PRAGMA secure_delete = ON")
    db.execute(f"PRAGMA cache_size = -{max(64, int(cache_kib))}")


def open_database(
    path: str | Path,
    keys: list[bytes],
    *,
    schema: str,
    version: str,
    cache_kib: int = CACHE_KIB,
) -> tuple[Any, str]:
    """``(connection, what was done)``: the database at ``path``, opened
    under one of ``keys`` (current first), or created with ``schema`` (a
    script of ``CREATE`` statements) and marked with ``version``.

    Raises :class:`CipherError` without a key, and ImportError without
    SQLCipher.
    """
    path = Path(path)
    keys = [key for key in keys if key]
    if not keys:
        raise CipherError("no key to encrypt the database with")
    module()
    outcome = CREATED
    if path.exists():
        for position, key in enumerate(keys):
            db = _connect(path, key)
            found = _version(db)
            if found is None:
                db.close()
                continue
            if found != version:
                db.close()
                logger.warning(
                    "%s has schema %r, not %r: set aside, made again.", path, found, version
                )
                break
            if position:
                db.execute(_key_pragma(keys[0]).replace("PRAGMA key", "PRAGMA rekey", 1))
                logger.info("%s encrypted again under the current key.", path)
            _tune(db, cache_kib)
            return db, (REKEYED if position else OPENED)
        else:
            logger.warning("No key opens %s: set aside, made again.", path)
        _set_aside(path)
        outcome = SET_ASIDE
    path.parent.mkdir(parents=True, exist_ok=True)
    db = _connect(path, keys[0])
    db.executescript(_INFO + schema)
    db.execute("INSERT OR REPLACE INTO info (key, value) VALUES ('schema', ?)", (version,))
    db.commit()
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)
    _tune(db, cache_kib)
    return db, outcome


def reader(path: str | Path, key: bytes, *, cache_kib: int = CACHE_KIB) -> Any:
    """A second connection to a database :func:`open_database` opened, that
    only reads: for a worker thread, so that a long read leaves the event
    loop free. The write-ahead log lets it read while the other connection
    writes; it sees what was committed when each of its reads began.

    Raises :class:`CipherError` when the key does not open the database.
    """
    db = _connect(Path(path), key)
    if _version(db) is None:
        db.close()
        raise CipherError(f"the key does not open {path}")
    db.execute("PRAGMA query_only = ON")
    db.execute("PRAGMA temp_store = MEMORY")
    db.execute(f"PRAGMA cache_size = -{max(64, int(cache_kib))}")
    return db


def memory(*, schema: str = "", version: str = "", cache_kib: int = CACHE_KIB) -> Any:
    """A database of the same SQLite in memory, never on disk: for an index
    without a store (the tests), with the same ``info`` table."""
    db = module().connect(":memory:", check_same_thread=False)
    db.execute("PRAGMA temp_store = MEMORY")
    db.execute(f"PRAGMA cache_size = -{max(64, int(cache_kib))}")
    db.executescript(_INFO + schema)
    if version:
        db.execute("INSERT OR REPLACE INTO info (key, value) VALUES ('schema', ?)", (version,))
    db.commit()
    return db


def close(db: Any) -> None:
    """Fold the write-ahead log into the database, then close it."""
    checkpoint(db)
    with contextlib.suppress(Exception):
        db.close()


def checkpoint(db: Any) -> None:
    """Fold the write-ahead log into the database and empty it: what was
    deleted is then gone from the log too."""
    with contextlib.suppress(Exception):
        db.commit()
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def quiet() -> None:
    """SQLCipher writes a line to stderr for each page a wrong key cannot
    open; the gateway says it once in its own log instead. Process-wide."""
    with contextlib.suppress(Exception):
        db = module().connect(":memory:")
        try:
            db.execute("PRAGMA cipher_log_level = NONE")
        finally:
            db.close()


quiet()


# --- the sealed snapshots of the releases that held an index in memory -------

COPY_ROWS = 1000  # rows copied at a time


def plain_from_snapshot(data: bytes) -> Any:
    """A sealed snapshot, once opened (a serialized SQLite database), in memory."""
    import sqlite3

    db = sqlite3.connect(":memory:", check_same_thread=False)
    db.execute("PRAGMA temp_store = MEMORY")
    db.deserialize(data)
    return db


def copy_tables(source: Any, target: Any) -> int:
    """Copy every table of ``source`` into the same tables of ``target``,
    which already has them; returns how many rows were copied.

    An FTS5 table is copied by its columns and rowid: FTS5 builds its own
    tables again as the rows go in. A row of ``target`` with the same key is
    replaced.
    """
    entries = source.execute(
        "SELECT name, sql FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    virtual = [name for name, sql in entries if (sql or "").upper().startswith("CREATE VIRTUAL")]
    copied = 0
    for name, _sql in entries:
        if any(name.startswith(f"{table}_") for table in virtual):
            continue  # one of the tables of an FTS5 table
        columns = [f'"{row[1]}"' for row in source.execute(f'PRAGMA table_info("{name}")')]
        if not columns:
            continue
        if name in virtual:
            columns.insert(0, "rowid")
            target.execute(f'DELETE FROM "{name}"')
        listed = ", ".join(columns)
        insert = (
            f'INSERT OR REPLACE INTO "{name}" ({listed}) '
            f"VALUES ({', '.join('?' * len(columns))})"
        )
        cursor = source.execute(f'SELECT {listed} FROM "{name}"')
        while rows := cursor.fetchmany(COPY_ROWS):
            target.executemany(insert, rows)
            copied += len(rows)
        target.commit()
    return copied


# --- the check of the image ---------------------------------------------------


def _check() -> int:
    """Encrypt, search, read the files back: 0 when everything holds.

    ``python -m mail_mcp.cipherdb --check``: run by the image's workflow,
    natively and on an emulated processor without AVX2.
    """
    import tempfile

    secret = "Rendez-vous chez Élise mercredi, code portail 4521"
    schema = (
        "CREATE VIRTUAL TABLE IF NOT EXISTS t USING fts5("
        "body, tokenize = 'unicode61 remove_diacritics 2');"
    )
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "check.db"
        first, second = os.urandom(32), os.urandom(32)
        db, made = open_database(path, [first], schema=schema, version="1")
        version = db.execute("PRAGMA cipher_version").fetchone()[0]
        provider = db.execute("PRAGMA cipher_provider_version").fetchone()[0]
        db.execute("INSERT INTO t (body) VALUES (?)", (secret,))
        db.commit()
        hits = db.execute("SELECT body FROM t WHERE t MATCH 'elise portail'").fetchall()
        close(db)
        raw = b"".join(file.read_bytes() for file in files(path) if file.exists())
        clear = [word for word in ("portail", "Élise", "SQLite format") if word.encode() in raw]
        db, rekeyed = open_database(path, [second, first], schema=schema, version="1")
        again = db.execute("SELECT count(*) FROM t").fetchone()[0]
        close(db)
        db, refused = open_database(path, [os.urandom(32)], schema=schema, version="1")
        close(db)
    print(f"SQLCipher {version}, {provider}")
    print(f"made: {made}; found: {len(hits)}; in clear in the files: {clear or 'nothing'}")
    print(f"older key: {rekeyed}, {again} row; another key: {refused}")
    good = (
        made == CREATED and len(hits) == 1 and not clear
        and rekeyed == REKEYED and again == 1 and refused == SET_ASIDE
    )
    print("ok" if good else "FAILED")
    return 0 if good else 1


if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--check"]:
        logging.basicConfig(level=logging.ERROR)
        raise SystemExit(_check())
    print("usage: python -m mail_mcp.cipherdb --check", file=sys.stderr)
    raise SystemExit(2)
