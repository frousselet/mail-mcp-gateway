"""Pictures an attachment can be shown as: format and size, from the first bytes.

Claude sees a picture a tool returns as an image block, in four formats (JPEG,
PNG, GIF, WebP), up to 8000 pixels on a side and 10 MB of base64 on claude.ai
(https://platform.claude.com/docs/en/build-with-claude/vision, "Supported
formats" and the limits above them). A picture over either limit would fail
the whole request, so it is never sent: :func:`showable` says which are.

Only the headers are read, here in the gateway: the format from its magic
bytes (never from the name or the declared type), the width and height from
the header that carries them. Nothing is decoded, so a crafted picture costs
at most a walk through its JPEG markers, bounded by its length.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

# Claude's limits for one picture (see the module's docstring).
MAX_SIDE = 8000
MAX_BASE64 = 10_000_000

_PNG = b"\x89PNG\r\n\x1a\n"
# JPEG frame headers (SOFn) carry the size; C4 (DHT), C8 (JPG) and CC (DAC)
# share the range without being frames.
_SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
# Markers with no length after them.
_STANDALONE = frozenset({0x01, *range(0xD0, 0xDA)})


@dataclass(frozen=True)
class Picture:
    mime_type: str
    width: int
    height: int


def sniff(data: bytes) -> Picture | None:
    """The format and size of a JPEG, PNG, GIF or WebP picture, or None."""
    try:
        if data.startswith(_PNG):
            return _png(data)
        if data[:6] in (b"GIF87a", b"GIF89a"):
            return _gif(data)
        if data.startswith(b"\xff\xd8\xff"):
            return _jpeg(data)
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return _webp(data)
    except (struct.error, IndexError):
        return None
    return None


def base64_size(size: int) -> int:
    """Characters of the base64 text of ``size`` bytes."""
    return (size + 2) // 3 * 4


def showable(picture: Picture | None, size: int) -> bool:
    """A picture Claude accepts as it is: known format, within both limits."""
    return (
        picture is not None
        and 0 < picture.width <= MAX_SIDE
        and 0 < picture.height <= MAX_SIDE
        and base64_size(size) <= MAX_BASE64
    )


def _png(data: bytes) -> Picture | None:
    if data[12:16] != b"IHDR":
        return None
    width, height = struct.unpack(">II", data[16:24])
    return Picture("image/png", width, height)


def _gif(data: bytes) -> Picture:
    width, height = struct.unpack("<HH", data[6:10])
    return Picture("image/gif", width, height)


def _jpeg(data: bytes) -> Picture | None:
    at = 2
    end = len(data)
    while at < end:
        if data[at] != 0xFF:
            return None  # lost: not a marker where one should be
        while at < end and data[at] == 0xFF:
            at += 1  # fill bytes
        if at >= end:
            return None
        marker = data[at]
        at += 1
        if marker == 0xD9 or marker == 0xDA:
            return None  # end of image, or the picture data, before any frame header
        if marker in _STANDALONE:
            continue
        (length,) = struct.unpack(">H", data[at : at + 2])
        if length < 2:
            return None
        if marker in _SOF:
            height, width = struct.unpack(">HH", data[at + 3 : at + 7])
            return Picture("image/jpeg", width, height)
        at += length
    return None


def _webp(data: bytes) -> Picture | None:
    chunk = data[12:16]
    body = data[20:]
    if chunk == b"VP8 ":
        if body[3:6] != b"\x9d\x01\x2a":
            return None
        width, height = struct.unpack("<HH", body[6:10])
        return Picture("image/webp", width & 0x3FFF, height & 0x3FFF)
    if chunk == b"VP8L":
        if body[:1] != b"\x2f":
            return None
        (bits,) = struct.unpack("<I", body[1:5])
        return Picture("image/webp", (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1)
    if chunk == b"VP8X":
        if len(body) < 10:
            return None
        width = int.from_bytes(body[4:7], "little") + 1
        height = int.from_bytes(body[7:10], "little") + 1
        return Picture("image/webp", width, height)
    return None
