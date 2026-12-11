"""What the gateway answered each tool call, kept for the activity log.

The answer an agent got explains what it did next, so the log keeps it, with
three limits:

- the text is cut at :data:`RESPONSE_CHARS` characters;
- a file is never kept: for ``get_attachment``, ``get_file`` (a file of a
  share), and ``get_raw_message`` (a whole message, attachments included),
  only the first line of the answer (name, type and size) is;
- pictures, sounds and embedded files an answer carries are named with their
  type and size, never copied.

Each answer is compressed, then sealed (AES-GCM) with a key derived from the
store's key, in an SQLite file next to the log. A sealed answer names its call
and its owner in the authenticated data, so it cannot be moved to another
call or another user. Answers follow the log's retention and go with it.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import zlib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from threading import Lock
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

logger = logging.getLogger("mail-mcp.responses")

RESPONSE_CHARS = 4000
NONCE_BYTES = 12
# Tools whose answer is a file: only its first line (name, type, size) is kept.
FILE_TOOLS = frozenset({"get_attachment", "get_raw_message", "get_file"})

_SCHEMA = """
CREATE TABLE IF NOT EXISTS responses (
    id TEXT PRIMARY KEY,
    ts REAL NOT NULL,
    owner_id TEXT NOT NULL,
    sealed BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS responses_ts ON responses (ts);
CREATE INDEX IF NOT EXISTS responses_owner ON responses (owner_id);
"""


@dataclass
class Response:
    """One answer, as the log keeps it."""

    text: str = ""
    total: int = 0  # characters in the whole answer; more than len(text) when cut
    file_left_out: bool = False  # get_attachment: the file itself was not kept
    withheld: list[str] = field(default_factory=list)  # "image/png, 12345 bytes"

    @property
    def cut(self) -> bool:
        return self.total > len(self.text)

    @classmethod
    def from_dict(cls, payload: Any) -> Response | None:
        if not isinstance(payload, dict):
            return None
        return cls(
            text=str(payload.get("text") or ""),
            total=int(payload.get("total") or 0),
            file_left_out=bool(payload.get("file_left_out")),
            withheld=[str(item) for item in payload.get("withheld") or []],
        )


def _field(item: Any, *names: str) -> Any:
    """A field of a result or content block, a model or a plain dict alike."""
    for name in names:
        if isinstance(item, dict):
            if name in item:
                return item[name]
        elif hasattr(item, name):
            return getattr(item, name)
    return None


def _decoded_size(data: Any) -> int:
    """Bytes behind a base64 string, without decoding it."""
    if not isinstance(data, str):
        return 0
    padding = data.count("=", max(0, len(data) - 2))
    return max(0, len(data) * 3 // 4 - padding)


def _withheld(item: Any, kind: str) -> str:
    if kind in ("image", "audio"):
        mime = _field(item, "mime_type", "mimeType") or kind
        return f"{mime}, {_decoded_size(_field(item, 'data'))} bytes"
    if kind == "resource":
        resource = _field(item, "resource") or {}
        mime = _field(resource, "mime_type", "mimeType") or "file"
        text = _field(resource, "text")
        size = len(text.encode()) if isinstance(text, str) else _decoded_size(
            _field(resource, "blob")
        )
        return f"{mime}, {size} bytes"
    if kind == "resource_link":
        return str(_field(item, "uri") or _field(item, "name") or kind)
    return kind


def capture(tool: str, result: Any, *, limit: int = RESPONSE_CHARS) -> Response | None:
    """The part of a tool's answer the log keeps, or None when there is none."""
    if result is None:
        return None
    content = _field(result, "content")
    texts: list[str] = []
    withheld: list[str] = []
    for item in content if isinstance(content, list) else []:
        kind = str(_field(item, "type") or "")
        if kind == "text":
            texts.append(str(_field(item, "text") or ""))
        else:
            withheld.append(_withheld(item, kind))
    # A resource read (read_resource): its contents, text kept, files named.
    contents = _field(result, "contents")
    for item in contents if isinstance(contents, list) else []:
        text = _field(item, "text")
        if isinstance(text, str):
            texts.append(text)
        else:
            withheld.append(_withheld({"resource": item}, "resource"))
    text = "\n\n".join(texts)
    if not texts and not withheld:
        structured = _field(result, "structured_content", "structuredContent")
        if structured is None:
            return None
        text = json.dumps(structured, ensure_ascii=False, indent=2, default=str)
    file_left_out = False
    if tool in FILE_TOOLS and not text.startswith("Error"):
        first, _, rest = text.partition("\n")
        file_left_out = bool(rest.strip()) or bool(withheld)
        text = first
        withheld = []
    total = len(text)
    return Response(
        text=text[:limit], total=total, file_left_out=file_left_out, withheld=withheld
    )


def _aad(call_id: str, owner_id: str) -> bytes:
    return f"mail-mcp response v1\0{call_id}\0{owner_id}".encode()


class ResponseStore:
    """The sealed answers, one row per call, keyed by the call's id.

    The file is created with the first answer. Every method holds one lock and
    never raises: a broken store must not break a tool call or a page.
    """

    def __init__(self, path: str | Path, keys: list[bytes]):
        self._path = Path(path)
        self._sealers = [AESGCM(key) for key in keys]
        self._lock = Lock()
        self._db: sqlite3.Connection | None = None

    @property
    def path(self) -> Path:
        return self._path

    def _connect(self, *, create: bool) -> sqlite3.Connection | None:
        if self._db is not None:
            return self._db
        if not create and not self._path.exists():
            return None
        self._path.parent.mkdir(parents=True, exist_ok=True)
        new = not self._path.exists()
        db = sqlite3.connect(self._path, check_same_thread=False)
        if new:
            # Deleted answers give their space back to the disk.
            db.execute("PRAGMA auto_vacuum = FULL")
        db.executescript(_SCHEMA)
        db.commit()
        if new:
            try:
                self._path.chmod(0o600)
            except OSError:
                pass
        self._db = db
        return db

    def _seal(self, call_id: str, owner_id: str, response: Response) -> bytes:
        plain = zlib.compress(json.dumps(asdict(response), ensure_ascii=False).encode())
        nonce = os.urandom(NONCE_BYTES)
        return nonce + self._sealers[0].encrypt(nonce, plain, _aad(call_id, owner_id))

    def _open(self, call_id: str, owner_id: str, sealed: bytes) -> Response | None:
        nonce, body = sealed[:NONCE_BYTES], sealed[NONCE_BYTES:]
        for sealer in self._sealers:
            try:
                plain = sealer.decrypt(nonce, body, _aad(call_id, owner_id))
            except InvalidTag:
                continue
            try:
                return Response.from_dict(json.loads(zlib.decompress(plain)))
            except (zlib.error, ValueError):
                return None
        return None

    def put(self, call_id: str, ts: float, owner_id: str, response: Response) -> bool:
        if not self._sealers or not call_id:
            return False
        try:
            sealed = self._seal(call_id, owner_id, response)
            with self._lock:
                db = self._connect(create=True)
                assert db is not None
                db.execute(
                    "INSERT OR REPLACE INTO responses (id, ts, owner_id, sealed) "
                    "VALUES (?, ?, ?, ?)",
                    (call_id, ts, owner_id, sealed),
                )
                db.commit()
            return True
        except (OSError, sqlite3.Error) as e:
            logger.warning("Could not keep the response of a call: %s", e)
            return False

    def get(self, call_id: str, owner_id: str, *, since: float = 0.0) -> Response | None:
        """The answer of one call, only for the user who owns it, if made at
        ``since`` or later."""
        if not self._sealers or not call_id or not owner_id:
            return None
        try:
            with self._lock:
                db = self._connect(create=False)
                if db is None:
                    return None
                row = db.execute(
                    "SELECT sealed FROM responses WHERE id = ? AND owner_id = ? AND ts >= ?",
                    (call_id, owner_id, since),
                ).fetchone()
        except (OSError, sqlite3.Error) as e:
            logger.warning("Could not read a kept response: %s", e)
            return None
        return self._open(call_id, owner_id, row[0]) if row else None

    def _delete(self, where: str, args: tuple) -> int:
        try:
            with self._lock:
                db = self._connect(create=False)
                if db is None:
                    return 0
                removed = db.execute(f"DELETE FROM responses WHERE {where}", args).rowcount
                db.commit()
                return max(0, removed)
        except (OSError, sqlite3.Error) as e:
            logger.warning("Could not delete kept responses: %s", e)
            return 0

    def prune(self, cutoff: float) -> int:
        """Delete the answers of calls made before ``cutoff``."""
        return self._delete("ts < ?", (cutoff,)) if cutoff else 0

    def forget_owner(self, owner_id: str) -> int:
        return self._delete("owner_id = ?", (owner_id,)) if owner_id else 0

    def clear(self) -> None:
        """Delete the file (the log was turned off)."""
        with self._lock:
            if self._db is not None:
                try:
                    self._db.close()
                except sqlite3.Error:
                    pass
                self._db = None
            for suffix in ("", "-journal", "-wal", "-shm"):
                try:
                    Path(str(self._path) + suffix).unlink()
                except FileNotFoundError:
                    pass
                except OSError as e:
                    logger.warning("Could not delete %s: %s", self._path, e)

    def disk_bytes(self) -> int:
        try:
            return self._path.stat().st_size
        except OSError:
            return 0
