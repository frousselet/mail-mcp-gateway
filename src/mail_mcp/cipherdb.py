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
