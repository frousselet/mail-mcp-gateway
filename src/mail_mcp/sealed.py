"""What the gateway keeps between restarts, sealed on disk.

The counts of the mailboxes, their statistics, the calendar figures and the
calendar index are worked out from the mail and the calendars: they hold
addresses, names and subjects. They used to live in memory only, and every
restart read them all again from the servers. They are now written next to
the store, sealed like the full-text index: AES-256-GCM, under a key derived
with HKDF from the store's key (:meth:`mail_mcp.store.ConnectionStore.derived_keys`),
one key per file. The disk never holds them in clear, not even in a temporary
file.

A file sealed under an older store key still opens (the store keeps its older
keys) and is written again under the current one. A file the key cannot open,
or of another format, is set aside: the figures are read again from the
servers and the file is replaced at the next save.

:func:`to_plain` and :func:`from_plain` turn the dataclasses kept into JSON and
back, guided by their type hints: a field added by a later release takes its
default, a field it removed is left out.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import logging
import os
import types
import typing
import zlib
from collections import Counter
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

logger = logging.getLogger("mail-mcp.sealed")

NONCE_BYTES = 12
MAGIC = b"MAILMCP-SEALED-1\n"


class SealedFile:
    """One file, sealed under the keys of one purpose.

    ``keys``: the current key first, then the older ones. ``purpose`` is
    written in the clear header and authenticated with the content, so a file
    of one purpose never opens as another, even under the same store key.
    """

    def __init__(self, path: str | Path, keys: list[bytes], purpose: bytes):
        self.path = Path(path)
        self._keys = [key for key in keys if key]
        self._header = MAGIC + purpose + b"\n"

    @property
    def usable(self) -> bool:
        return bool(self._keys)

    def seal(self, plaintext: bytes) -> bytes:
        nonce = os.urandom(NONCE_BYTES)
        return self._header + nonce + AESGCM(self._keys[0]).encrypt(
            nonce, plaintext, self._header
        )

    def unseal(self, blob: bytes) -> tuple[bytes | None, int]:
        """``(plaintext, position of the key that opened it)``, or ``(None, -1)``."""
        start = len(self._header)
        if not blob.startswith(self._header) or len(blob) < start + NONCE_BYTES + 16:
            return None, -1
        nonce = blob[start : start + NONCE_BYTES]
        for position, key in enumerate(self._keys):
            try:
                return AESGCM(key).decrypt(nonce, blob[start + NONCE_BYTES :], self._header), (
                    position
                )
            except InvalidTag:
                continue
        return None, -1

    def read(self) -> tuple[bytes | None, bool]:
        """``(content, sealed under an older key)``; None when there is no
        file or it cannot be opened. Blocking: run it in a thread."""
        if not self._keys:
            return None, False
        try:
            blob = self.path.read_bytes()
        except FileNotFoundError:
            return None, False
        except OSError as e:
            logger.warning("Could not read %s: %s", self.path, e)
            return None, False
        data, position = self.unseal(blob)
        if data is None:
            logger.warning(
                "%s cannot be opened with the current key: it is read again from "
                "the servers and replaced at the next save.",
                self.path,
            )
            return None, False
        return data, position > 0

    def write(self, plaintext: bytes) -> None:
        """Seal and write whole, readable by the gateway's user only.
        Blocking: run it in a thread."""
        if not self._keys:
            return
        blob = self.seal(plaintext)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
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
        os.replace(tmp, self.path)

    def remove(self) -> None:
        with contextlib.suppress(OSError):
            self.path.unlink()

    def size(self) -> int:
        try:
            return self.path.stat().st_size
        except OSError:
            return 0

    # --- JSON content ----------------------------------------------------------

    def read_json(self) -> tuple[Any, bool]:
        """The JSON kept, or None; and whether it was sealed under an older key."""
        data, stale = self.read()
        if data is None:
            return None, False
        try:
            return json.loads(zlib.decompress(data)), stale
        except (zlib.error, ValueError) as e:
            logger.warning("Setting %s aside: its content cannot be read (%s).", self.path, e)
            return None, False

    def write_json(self, value: Any) -> None:
        raw = json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode()
        self.write(zlib.compress(raw, 6))


# ---------------------------------------------------------------------------
# Dataclasses to JSON and back
# ---------------------------------------------------------------------------


def to_plain(value: Any) -> Any:
    """JSON-ready: dataclasses become objects, mappings lists of pairs (so
    that whole-number keys stay numbers), tuples lists."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {
            field.name: to_plain(getattr(value, field.name))
            for field in dataclasses.fields(value)
        }
    if isinstance(value, dict):
        return [[to_plain(key), to_plain(item)] for key, item in value.items()]
    if isinstance(value, (list, tuple)):
        return [to_plain(item) for item in value]
    return value


_HINTS: dict[type, dict[str, Any]] = {}


def _hints(cls: type) -> dict[str, Any]:
    if cls not in _HINTS:
        _HINTS[cls] = typing.get_type_hints(cls)
    return _HINTS[cls]


def from_plain(kind: Any, value: Any) -> Any:
    """What :func:`to_plain` made, back as ``kind``; raises ValueError or
    TypeError on content that does not fit."""
    if kind is Any or value is None:
        return value
    origin = typing.get_origin(kind)
    if origin is typing.Union or origin is types.UnionType:
        options = [arg for arg in typing.get_args(kind) if arg is not type(None)]
        return from_plain(options[0], value) if len(options) == 1 else value
    if dataclasses.is_dataclass(kind):
        if not isinstance(value, dict):
            raise TypeError(f"{kind.__name__}: expected an object")
        hints = _hints(kind)
        known = {field.name for field in dataclasses.fields(kind) if field.init}
        return kind(
            **{name: from_plain(hints[name], item) for name, item in value.items() if name in known}
        )
    if kind is Counter or origin is Counter:
        args = typing.get_args(kind)
        key_kind = args[0] if args else Any
        out: Counter = Counter()
        for key, item in value:
            if isinstance(item, bool) or not isinstance(item, (int, float)):
                raise TypeError("expected a number")
            out[from_plain(key_kind, key)] = item  # hours are fractions
        return out
    if kind is dict or origin is dict:
        key_kind, item_kind = typing.get_args(kind) or (Any, Any)
        return {from_plain(key_kind, key): from_plain(item_kind, item) for key, item in value}
    if kind is list or origin is list:
        args = typing.get_args(kind)
        item_kind = args[0] if args else Any
        if not isinstance(value, list):
            raise TypeError("expected a list")
        return [from_plain(item_kind, item) for item in value]
    if kind is tuple or origin is tuple:
        args = typing.get_args(kind)
        if len(args) == 2 and args[1] is Ellipsis:
            return tuple(from_plain(args[0], item) for item in value)
        if args:
            return tuple(from_plain(arg, item) for arg, item in zip(args, value, strict=True))
        return tuple(value)
    if kind is bool:
        return bool(value)
    if kind is int:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError("expected a whole number")
        return int(value)
    if kind is float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError("expected a number")
        return float(value)
    if kind is str:
        if not isinstance(value, str):
            raise TypeError("expected text")
        return value
    return value
