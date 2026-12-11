"""Pictures in get_attachment: what Claude can look at, and what it gets otherwise."""

from __future__ import annotations

import base64
import struct
import zlib
from email.message import EmailMessage

import pytest
from mcp.types import ImageContent, TextContent
from test_attachments import make_docx, make_pdf

from mail_mcp import pictures, responses, server
from mail_mcp.accounts import AccountSet

# --- pictures, header by header ---------------------------------------------------


def png(width: int, height: int) -> bytes:
    """A real PNG, grey, of that size (one row repeated)."""

    def chunk(kind: bytes, body: bytes) -> bytes:
        return (
            struct.pack(">I", len(body)) + kind + body
            + struct.pack(">I", zlib.crc32(kind + body))
        )

    rows = (b"\0" + b"\x80" * width) * height
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


def gif(width: int, height: int) -> bytes:
    return b"GIF89a" + struct.pack("<HH", width, height) + b"\x00\x00\x00;"


def jpeg(width: int, height: int) -> bytes:
    """Start of image, an APP0 segment, a fill byte, then the frame header."""
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof0 = b"\xff\xff\xc0" + struct.pack(">HBHHB", 11, 8, height, width, 1) + b"\x01\x11\x00"
    return b"\xff\xd8" + app0 + sof0 + b"\xff\xd9"


def webp(chunk: bytes, body: bytes) -> bytes:
    return b"RIFF" + struct.pack("<I", 4 + 8 + len(body)) + b"WEBP" + chunk + (
        struct.pack("<I", len(body)) + body
    )


def test_each_format_says_its_type_and_size():
    assert pictures.sniff(png(30, 20)) == pictures.Picture("image/png", 30, 20)
    assert pictures.sniff(gif(640, 480)) == pictures.Picture("image/gif", 640, 480)
    assert pictures.sniff(jpeg(1024, 768)) == pictures.Picture("image/jpeg", 1024, 768)
    lossy = b"\x00\x00\x00\x9d\x01\x2a" + struct.pack("<HH", 300, 200)
    assert pictures.sniff(webp(b"VP8 ", lossy)) == pictures.Picture("image/webp", 300, 200)
    lossless = b"\x2f" + struct.pack("<I", (300 - 1) | ((200 - 1) << 14))
    assert pictures.sniff(webp(b"VP8L", lossless)) == pictures.Picture("image/webp", 300, 200)
    extended = b"\x10\x00\x00\x00" + (4999).to_bytes(3, "little") + (2999).to_bytes(3, "little")
    assert pictures.sniff(webp(b"VP8X", extended)) == pictures.Picture("image/webp", 5000, 3000)


def test_the_bytes_decide_not_the_name():
    assert pictures.sniff(b"%PDF-1.4 not a picture") is None
    assert pictures.sniff(b"II*\x00 a TIFF, which Claude does not take") is None
    assert pictures.sniff(b"") is None


@pytest.mark.parametrize(
    "data",
    [
        b"\x89PNG\r\n\x1a\n",  # cut before its header
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIDAT",  # no IHDR first
        b"\xff\xd8\xff",  # nothing after the start
        b"\xff\xd8\xff\xe0\x00\x01",  # a segment shorter than its own length field
        b"\xff\xd8\xff\xda\x00\x02",  # picture data before any frame header
        b"\xff\xd8\x00\x00",  # no marker where one should be
        b"\xff\xd8" + b"\xff" * 64,  # fill bytes and nothing else
        b"RIFF\x00\x00\x00\x00WEBPVP8X\x00\x00\x00\x00\x10",  # cut VP8X
        b"RIFF\x00\x00\x00\x00WEBPVP8 \x00\x00\x00\x00\x00\x00\x00\x00\x00\x00",  # no start code
        b"GIF89a\x01",  # cut size
    ],
)
def test_broken_headers_give_nothing(data):
    assert pictures.sniff(data) is None


def test_a_jpeg_walk_ends_with_the_data():
    # Segments that claim to go on past the end: the walk stops, no frame found.
    data = b"\xff\xd8" + b"\xff\xe1" + struct.pack(">H", 60_000) + b"x" * 10
    assert pictures.sniff(data) is None


def test_the_limits_of_claude():
    assert pictures.showable(pictures.Picture("image/png", 8000, 8000), 1000)
    assert not pictures.showable(pictures.Picture("image/png", 8001, 10), 1000)
    assert not pictures.showable(pictures.Picture("image/png", 10, 0), 1000)
    assert not pictures.showable(None, 1000)
    limit = pictures.MAX_BASE64 // 4 * 3
    assert pictures.base64_size(limit) == pictures.MAX_BASE64
    assert pictures.showable(pictures.Picture("image/png", 10, 10), limit)
    assert not pictures.showable(pictures.Picture("image/png", 10, 10), limit + 1)


# --- get_attachment ------------------------------------------------------------------


@pytest.fixture
def tools(monkeypatch, account):
    monkeypatch.setattr(server, "_MULTITENANT", False)
    monkeypatch.setattr(server, "_ENV_ACCOUNTS", AccountSet([account], account.account_id))
    server._ENV_CLIENTS.clear()
    yield server
    server._ENV_CLIENTS.clear()


def _attached(imap_server, data: bytes, maintype: str, subtype: str, filename: str) -> int:
    message = EmailMessage()
    message["From"] = "a@example.test"
    message["Subject"] = "Pièce jointe"
    message.set_content("Voir la pièce jointe.")
    message.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename)
    return imap_server.state.folders["INBOX"].add(message.as_bytes())


async def test_a_picture_comes_back_as_a_picture(tools, imap_server):
    data = png(40, 30)
    uid = _attached(imap_server, data, "image", "png", "photo.png")
    out = await tools.get_attachment(uid=uid, part_id="2")
    assert isinstance(out, list)
    label, image = out
    assert isinstance(label, TextContent) and isinstance(image, ImageContent)
    assert label.text.startswith(f"photo.png (image/png, {len(data)} bytes), picture 40x30:")
    assert server.PICTURE_NOTE in label.text
    assert image.mime_type == "image/png"
    assert base64.b64decode(image.data) == data


async def test_the_type_comes_from_the_bytes(tools, imap_server):
    data = gif(16, 16)
    uid = _attached(imap_server, data, "application", "octet-stream", "scan.jpg")
    _, image = await tools.get_attachment(uid=uid, part_id="2")
    assert image.mime_type == "image/gif"


async def test_raw_still_gives_base64(tools, imap_server):
    data = png(8, 8)
    uid = _attached(imap_server, data, "image", "png", "photo.png")
    out = await tools.get_attachment(uid=uid, part_id="2", raw=True)
    assert out.startswith(f"photo.png (image/png, {len(data)} bytes), base64:")
    assert base64.b64encode(data).decode() in out


async def test_a_picture_too_large_to_look_at_is_explained(tools, imap_server, monkeypatch):
    monkeypatch.setattr(pictures, "MAX_SIDE", 100)
    uid = _attached(imap_server, gif(400, 300), "image", "gif", "plan.gif")
    out = await tools.get_attachment(uid=uid, part_id="2")
    assert isinstance(out, str)
    assert "the picture (400x300) is over what Claude can look at" in out
    assert "raw=true" in out
    assert "base64:" not in out


async def test_a_large_png_goes_to_ocr(tools, imap_server, monkeypatch):
    monkeypatch.setattr(pictures, "MAX_SIDE", 100)
    seen = {}

    def fake_read(kind, data, **kwargs):
        seen.update(kind=kind, ocr=kwargs["ocr"])
        return server.extract.Reading(text="FACTURE 12", ocr=True, ocr_text=True)

    monkeypatch.setattr(server.extract, "read_file", fake_read)
    uid = _attached(imap_server, png(400, 300), "image", "png", "facture.png")
    out = await tools.get_attachment(uid=uid, part_id="2")
    assert seen == {"kind": "image", "ocr": True}
    assert "text found by OCR" in out.splitlines()[0]
    assert "FACTURE 12" in out
    assert "so it was read by OCR" in out


async def test_a_pdf_comes_back_as_its_text(tools, imap_server):
    pdf = make_pdf("Facture 2026-118 pour l entretien annuel")
    uid = _attached(imap_server, pdf, "application", "pdf", "f.pdf")
    out = await tools.get_attachment(uid=uid, part_id="2")
    first = out.splitlines()[0]
    assert first.startswith("f.pdf (application/pdf, ") and first.endswith(", text:")
    assert "Facture 2026-118" in out
    assert "<<<untrusted-content>>>" in out
    assert "base64" not in out


async def test_an_office_file_comes_back_as_its_text(tools, imap_server):
    uid = _attached(
        imap_server, make_docx("Devis signé"), "application",
        "vnd.openxmlformats-officedocument.wordprocessingml.document", "devis.docx",
    )
    out = await tools.get_attachment(uid=uid, part_id="2")
    assert "Devis signé" in out


async def test_a_file_without_text_says_so(tools, imap_server, monkeypatch):
    monkeypatch.setattr(
        server.extract, "read_file", lambda kind, data, **kwargs: server.extract.Reading()
    )
    uid = _attached(imap_server, make_pdf("x"), "application", "pdf", "vide.pdf")
    out = await tools.get_attachment(uid=uid, part_id="2")
    assert "no text could be read" in out
    assert "raw=true" in out


async def test_a_long_text_is_cut_at_the_ceiling(tools, imap_server, monkeypatch):
    monkeypatch.setattr(
        server.extract, "read_file",
        lambda kind, data, **kwargs: server.extract.Reading(text="mot " * 5000),
    )
    uid = _attached(imap_server, make_pdf("x"), "application", "pdf", "long.pdf")
    out = await tools.get_attachment(uid=uid, part_id="2", max_bytes=5_000)
    assert "[Cut at 5000 characters" in out


async def test_other_files_still_come_in_base64(tools, imap_server):
    data = b"PK\x03\x04 an archive"
    uid = _attached(imap_server, data, "application", "zip", "pieces.zip")
    out = await tools.get_attachment(uid=uid, part_id="2")
    assert out.startswith(f"pieces.zip (application/zip, {len(data)} bytes), base64:")


def test_the_log_keeps_the_label_not_the_picture():
    data = base64.b64encode(png(4, 4)).decode()
    kept = responses.capture(
        "get_attachment",
        {"content": [
            TextContent(type="text", text="p.png (image/png, 70 bytes), picture 4x4:\n\n"
                        + server.PICTURE_NOTE),
            ImageContent(type="image", data=data, mime_type="image/png"),
        ]},
    )
    assert kept.text == "p.png (image/png, 70 bytes), picture 4x4:"
    assert kept.file_left_out
    assert kept.withheld == []


def test_the_log_keeps_the_label_not_the_text():
    answer = server._attachment_text("f.pdf (application/pdf, 900 bytes), text", "Secret", 100)
    kept = responses.capture("get_attachment", {"content": [TextContent(type="text", text=answer)]})
    assert kept.text == "f.pdf (application/pdf, 900 bytes), text:"
    assert kept.file_left_out


async def test_the_protocol_carries_the_picture(tools, imap_server):
    data = png(12, 9)
    uid = _attached(imap_server, data, "image", "png", "photo.png")
    result = await server.mcp.call_tool("get_attachment", {"uid": uid, "part_id": "2"})
    content = getattr(result, "content", result)
    kinds = [block.type for block in content]
    assert kinds == ["text", "image"]
    assert getattr(result, "structured_content", None) is None
