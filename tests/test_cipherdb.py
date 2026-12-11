"""Encrypted SQLite databases on disk (mail_mcp.cipherdb)."""

from __future__ import annotations

import os

import pytest

from mail_mcp import cipherdb

SCHEMA = """
CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT NOT NULL);
CREATE VIRTUAL TABLE fts USING fts5(body, tokenize = 'unicode61 remove_diacritics 2');
"""
SECRET = "facture électricité Déjeuner chez Alice"


def _fill(db, count: int = 200) -> None:
    for number in range(count):
        db.execute("INSERT INTO notes (body) VALUES (?)", (f"{SECRET} {number}",))
        db.execute("INSERT INTO fts (rowid, body) VALUES (?, ?)", (number + 1, SECRET))
    db.commit()


def _on_disk(path) -> bytes:
    return b"".join(
        file.read_bytes() for file in cipherdb.files(path) if file.exists()
    )


@pytest.fixture
def path(tmp_path):
    return tmp_path / "index.db"


def test_a_new_database_is_encrypted_with_its_journal(path):
    key = os.urandom(32)
    db, outcome = cipherdb.open_database(path, [key], schema=SCHEMA, version="1")
    assert outcome == cipherdb.CREATED
    _fill(db)
    # Written, not yet checkpointed: the pages sit in the write-ahead log.
    assert (path.parent / "index.db-wal").exists()
    disk = _on_disk(path)
    assert SECRET.encode() not in disk
    assert "électricité".encode() not in disk
    assert not disk.startswith(b"SQLite format 3")
    found = db.execute("SELECT count(*) FROM fts WHERE fts MATCH 'electricite'").fetchone()[0]
    assert found == 200
    db.close()
    assert oct(path.stat().st_mode & 0o777) == "0o600"


def test_it_opens_again_under_the_same_key(path):
    key = os.urandom(32)
    db, _ = cipherdb.open_database(path, [key], schema=SCHEMA, version="1")
    _fill(db, 3)
    db.close()
    db, outcome = cipherdb.open_database(path, [key], schema=SCHEMA, version="1")
    assert outcome == cipherdb.OPENED
    assert db.execute("SELECT count(*) FROM notes").fetchone()[0] == 3


def test_an_older_key_opens_it_and_it_is_encrypted_again(path):
    old, new = os.urandom(32), os.urandom(32)
    db, _ = cipherdb.open_database(path, [old], schema=SCHEMA, version="1")
    _fill(db, 5)
    db.close()
    db, outcome = cipherdb.open_database(path, [new, old], schema=SCHEMA, version="1")
    assert outcome == cipherdb.REKEYED
    assert db.execute("SELECT count(*) FROM notes").fetchone()[0] == 5
    db.execute("INSERT INTO notes (body) VALUES ('after')")
    db.commit()
    db.close()
    # The old key no longer opens it; the new one alone does.
    db, outcome = cipherdb.open_database(path, [new], schema=SCHEMA, version="1")
    assert outcome == cipherdb.OPENED
    assert db.execute("SELECT count(*) FROM notes").fetchone()[0] == 6
    db.close()


def test_a_database_no_key_opens_is_set_aside(path):
    db, _ = cipherdb.open_database(path, [os.urandom(32)], schema=SCHEMA, version="1")
    _fill(db, 2)
    db.close()
    db, outcome = cipherdb.open_database(path, [os.urandom(32)], schema=SCHEMA, version="1")
    assert outcome == cipherdb.SET_ASIDE
    assert db.execute("SELECT count(*) FROM notes").fetchone()[0] == 0
    assert (path.parent / "index.db.unreadable").exists()


def test_another_schema_version_is_set_aside(path):
    key = os.urandom(32)
    db, _ = cipherdb.open_database(path, [key], schema=SCHEMA, version="1")
    _fill(db, 2)
    db.close()
    db, outcome = cipherdb.open_database(path, [key], schema=SCHEMA, version="2")
    assert outcome == cipherdb.SET_ASIDE
    assert db.execute("SELECT value FROM info WHERE key = 'schema'").fetchone()[0] == "2"
    assert db.execute("SELECT count(*) FROM notes").fetchone()[0] == 0


def test_without_a_key_nothing_is_written(path):
    with pytest.raises(cipherdb.CipherError):
        cipherdb.open_database(path, [], schema=SCHEMA, version="1")
    assert not path.exists()


def test_delete_takes_the_side_files_too(path):
    db, _ = cipherdb.open_database(path, [os.urandom(32)], schema=SCHEMA, version="1")
    _fill(db, 2)
    db.close()
    assert cipherdb.disk_bytes(path) > 0
    cipherdb.delete(path)
    assert not any(file.exists() for file in cipherdb.files(path))
    assert cipherdb.disk_bytes(path) == 0
