"""MIME structure as IMAP reports it.

The full-text index reads the first part of each message only. When a mailbox
also has its attachments indexed, a large message's attachments may lie past
that point: ``BODYSTRUCTURE`` (RFC 3501, 7.4.2) says which parts are files and
where they are, so exactly the files worth reading are fetched, and the photos
next to them stay on the server.

Everything here reads what the server (and so a sender) wrote: the parser only
builds lists, the section numbers it hands back are computed here from the
structure (digits and dots, never the server's text), and decoding never
raises.
"""

from __future__ import annotations

import base64
import binascii
import quopri
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote

from mail_mcp.message import decode_value

_LITERAL_RE = re.compile(rb"\{(\d+)\}\s*$")
_SECTION_KEY_RE = re.compile(r"^BODY\[([0-9.]+)\]")


@dataclass
class Part:
    section: str  # IMAP part number: "2", "1.3"...
    content_type: str
    filename: str
    disposition: str
    encoding: str
    charset: str
    size: int


# ---------------------------------------------------------------------------
# Parsing a FETCH response
# ---------------------------------------------------------------------------

_OPEN, _CLOSE = object(), object()


def _scan(data: bytes, out: list[Any]) -> None:
    """Tokens of one stretch of a response: parentheses, strings, atoms, NIL."""
    i, n = 0, len(data)
    while i < n:
        char = data[i]
        if char in b" \t\r\n":
            i += 1
        elif char == 0x28:  # (
            out.append(_OPEN)
            i += 1
        elif char == 0x29:  # )
            out.append(_CLOSE)
            i += 1
        elif char == 0x22:  # "
            j, buffer = i + 1, bytearray()
            while j < n and data[j] != 0x22:
                if data[j] == 0x5C and j + 1 < n:  # backslash escapes the next byte
                    j += 1
                buffer.append(data[j])
                j += 1
            out.append(bytes(buffer))
            i = j + 1
        else:
            j = i
            while j < n and data[j] not in b' \t\r\n()"':
                j += 1
            atom = data[i:j]
            out.append(None if atom.upper() == b"NIL" else atom)
            i = j


def _tree(tokens: list[Any]) -> list[Any]:
    root: list[Any] = []
    stack = [root]
    for token in tokens:
        if token is _OPEN:
            child: list[Any] = []
            stack[-1].append(child)
            stack.append(child)
        elif token is _CLOSE:
            if len(stack) > 1:
                stack.pop()
        else:
            stack[-1].append(token)
    return root


def parse_fetch(data: list[Any]) -> list[dict[str, Any]]:
    """One ``{ATTRIBUTE: value}`` dict per message of an imaplib FETCH reply.

    imaplib hands each literal over as ``(line up to {n}, literal)`` and the
    rest of the line as a separate bytes item, so a message ends at the first
    plain bytes item after its tuples.
    """
    messages: list[dict[str, Any]] = []
    tokens: list[Any] = []

    def close() -> None:
        tree = _tree(tokens)
        attributes = next((item for item in tree if isinstance(item, list)), None)
        if attributes is not None:
            entry: dict[str, Any] = {}
            for index in range(0, len(attributes) - 1, 2):
                key = attributes[index]
                if isinstance(key, bytes):
                    entry[key.decode("ascii", errors="replace").upper()] = attributes[index + 1]
            messages.append(entry)
        tokens.clear()

    for item in data or []:
        if isinstance(item, tuple) and len(item) > 1:
            head = item[0] or b""
            _scan(_LITERAL_RE.sub(b"", head), tokens)
            tokens.append(item[1] or b"")
        elif isinstance(item, bytes):
            _scan(item, tokens)
            close()
    if tokens:
        close()
    return messages


def sections(entry: dict[str, Any]) -> dict[str, bytes]:
    """``{section: content}`` from the ``BODY[2]<0>`` items of one message."""
    out: dict[str, bytes] = {}
    for key, value in entry.items():
        match = _SECTION_KEY_RE.match(key)
        if match and isinstance(value, bytes):
            out[match.group(1)] = value
    return out


# ---------------------------------------------------------------------------
# Reading a BODYSTRUCTURE
# ---------------------------------------------------------------------------


def _text(value: Any) -> str:
    return value.decode("utf-8", errors="replace") if isinstance(value, bytes) else ""


def _rfc2231(value: str) -> str:
    """``utf-8''r%C3%A9sum%C3%A9.csv`` to ``résumé.csv`` (RFC 2231, 4)."""
    pieces = value.split("'", 2)
    charset, encoded = (pieces[0], pieces[2]) if len(pieces) == 3 else ("utf-8", value)
    try:
        return unquote(encoded, encoding=charset or "utf-8", errors="replace")
    except LookupError:
        return unquote(encoded, encoding="utf-8", errors="replace")


def _params(value: Any) -> dict[str, str]:
    """A parameter list, with RFC 2231 (``name*``) and RFC 2047 values decoded."""
    out: dict[str, str] = {}
    if not isinstance(value, list):
        return out
    for index in range(0, len(value) - 1, 2):
        key, raw = _text(value[index]).lower(), _text(value[index + 1])
        if key.endswith("*"):
            raw = _rfc2231(raw)
            key = key.rstrip("*")
        else:
            raw = decode_value(raw)
        out.setdefault(key, raw)
    return out


def _leaf(body: list[Any], section: str) -> Part | None:
    if len(body) < 7:
        return None
    maintype, subtype = _text(body[0]).lower(), _text(body[1]).lower()
    params = _params(body[2])
    # Where the disposition sits depends on the type (RFC 3501, 7.4.2).
    if maintype == "text":
        position = 9
    elif (maintype, subtype) == ("message", "rfc822"):
        position = 11
    else:
        position = 8
    disposition, disposition_params = "", {}
    if len(body) > position and isinstance(body[position], list) and body[position]:
        disposition = _text(body[position][0]).lower()
        if len(body[position]) > 1:
            disposition_params = _params(body[position][1])
    try:
        size = int(body[6]) if body[6] is not None else 0
    except (TypeError, ValueError):
        size = 0
    return Part(
        section=section,
        content_type=f"{maintype}/{subtype}",
        filename=disposition_params.get("filename") or params.get("name", ""),
        disposition=disposition,
        encoding=_text(body[5]).lower(),
        charset=params.get("charset", ""),
        size=size,
    )


def leaf_parts(structure: Any, prefix: str = "") -> list[Part]:
    """Every single part, numbered as IMAP numbers them.

    An attached message (message/rfc822) is one part: what it carries inside
    is not looked into.
    """
    if not isinstance(structure, list) or not structure:
        return []
    if isinstance(structure[0], list):  # multipart: the children come first
        out: list[Part] = []
        for index, child in enumerate(structure, start=1):
            if not isinstance(child, list):
                break
            out.extend(leaf_parts(child, f"{prefix}.{index}" if prefix else str(index)))
        return out
    part = _leaf(structure, prefix or "1")
    return [part] if part else []


def decode_transfer(payload: bytes, encoding: str) -> bytes:
    """Undo base64 or quoted-printable, on a part that may have been cut short."""
    encoding = (encoding or "").lower()
    try:
        if encoding == "base64":
            compact = re.sub(rb"[^A-Za-z0-9+/]", b"", payload)
            compact = compact[: len(compact) - len(compact) % 4]
            return base64.b64decode(compact)
        if encoding == "quoted-printable":
            return quopri.decodestring(payload)
    except (binascii.Error, ValueError):
        return b""
    return payload
