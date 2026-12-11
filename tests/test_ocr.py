"""OCR of pictures and scanned PDF pages, for the attachments index."""

from __future__ import annotations

import os
from dataclasses import replace

import pytest
from test_attachments import _mail, make_pdf

from mail_mcp import extract, fulltext, ocr
from mail_mcp.fulltext import Indexer, MailIndex

PICTURE = (ocr.DATA / "ocr-check.png").read_bytes()
SCAN = (ocr.DATA / "ocr-check.pdf").read_bytes()
# PNG readers stop at the end marker: what follows only makes the file as
# large as a real scan.
BIG_PICTURE = PICTURE + b"\0" * extract.OCR_MIN_BYTES


def _tesseract() -> bool:
    try:
        ocr._libraries()
    except ocr.OcrError:
        return False
    return True


needs_tesseract = pytest.mark.skipif(not _tesseract(), reason="libtesseract is not installed")


def text_of(kind: str, data: bytes, *, ocr_on: bool, filename: str = "f") -> str:
    return extract.file_text(
        kind, data, charset="", content_type="", filename=filename, max_chars=50_000,
        ocr=ocr_on,
    )


# --- which files -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("content_type", "filename", "disposition", "kind"),
    [
        ("image/png", "scan.png", "attachment", "image"),
        ("image/jpeg", "IMG_1234.JPG", "inline", "image"),
        ("application/octet-stream", "fax.tiff", "attachment", "image"),
        ("image/jpeg", "", "attachment", "image"),
        ("image/gif", "anim.gif", "attachment", None),
        ("image/webp", "photo.webp", "attachment", None),
        ("image/svg+xml", "logo.svg", "attachment", None),
        ("image/png", "scan.png.exe", "attachment", None),
        ("application/pdf", "facture.pdf", "attachment", "pdf"),
    ],
)
def test_pictures_are_files_to_read_with_ocr_only(content_type, filename, disposition, kind):
    assert extract.kind_of(content_type, filename, disposition, ocr=True) == kind
    if kind == "image":
        assert extract.kind_of(content_type, filename, disposition) is None


@needs_tesseract
def test_a_picture_is_read_accents_included():
    text = text_of("image", BIG_PICTURE, ocr_on=True)
    assert "Facture d'électricité de décembre" in text
    assert "Thursday" in text


@needs_tesseract
def test_a_picture_is_read_only_with_ocr_from_its_size_and_by_its_first_bytes():
    assert text_of("image", BIG_PICTURE, ocr_on=False) == ""
    assert text_of("image", PICTURE, ocr_on=True) == ""  # a logo's size
    fake = b"GIF89a" + BIG_PICTURE[6:]
    assert text_of("image", fake, ocr_on=True) == ""
    assert text_of("image", b"MZ\x90\x00" + BIG_PICTURE, ocr_on=True) == ""


@needs_tesseract
def test_a_scanned_pdf_is_read_by_ocr_only_with_the_option():
    assert text_of("pdf", SCAN, ocr_on=False).strip() == ""
    text = text_of("pdf", SCAN, ocr_on=True)
    assert "électricité" in text and "parcel" in text


@needs_tesseract
def test_a_pdf_with_a_text_layer_is_not_read_by_ocr(monkeypatch):
    calls = []
    monkeypatch.setattr(ocr, "read_pages", lambda data, pages: calls.append(pages) or {})
    assert "Zanzibar" in extract._pdf(make_pdf("Facture Zanzibar 2026"), 50_000, ocr=True)
    assert calls == []


def test_only_the_first_pages_without_text_are_drawn(monkeypatch):
    drawn = []

    def fake_draw(data, indexes):
        drawn.append(list(indexes))
        return []

    monkeypatch.setattr(ocr, "draw_pages", fake_draw)
    monkeypatch.setattr(ocr, "Engine", _NoEngine)
    ocr.read_pages(b"%PDF", list(range(12)))
    assert drawn == [list(range(ocr.PAGES))]


class _NoEngine:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None


def test_without_tesseract_a_picture_gives_nothing(monkeypatch):
    # The child process cannot load the library: no text, and the gateway goes on.
    assert extract._sandboxed("image", b"not a picture", 100, ocr=True).text == ""


def test_message_files_lists_pictures_with_ocr_only():
    raw = _mail([(BIG_PICTURE, "image", "png", "scan.png"), (SCAN, "application", "pdf", "s.pdf")])
    assert [kind for kind, *_ in extract.message_files(raw)] == ["pdf"]
    assert [kind for kind, *_ in extract.message_files(raw, ocr=True)] == ["image", "pdf"]


# --- in the index ------------------------------------------------------------------


@pytest.fixture
def index(tmp_path):
    return MailIndex(tmp_path / "index.enc", [os.urandom(32)])


@pytest.fixture
def box(account):
    return replace(account, index=True, index_attachments=True, index_ocr=True)


def _found(index, box, word) -> list[int]:
    return sorted(hit.uid for hit in index.search(word, [box.account_id])[0])


@needs_tesseract
async def test_scans_and_pictures_are_found_by_their_words(index, box, imap_server):
    scan = imap_server.state.folders["INBOX"].add(
        _mail([(SCAN, "application", "pdf", "scan.pdf")]), set()
    )
    photo = imap_server.state.folders["INBOX"].add(
        _mail([(BIG_PICTURE, "image", "png", "photo.png")]), set()
    )
    await Indexer(index, lambda: [box]).run_once()
    assert _found(index, box, "électricité") == sorted([scan, photo])
    [hit, _], _ = index.search("thursday", [box.account_id])
    assert hit.excerpt_from == "attachment"


@needs_tesseract
async def test_without_ocr_scans_and_pictures_are_not_read(index, box, imap_server):
    imap_server.state.folders["INBOX"].add(
        _mail([(SCAN, "application", "pdf", "scan.pdf"), (BIG_PICTURE, "image", "png", "p.png")]),
        set(),
    )
    plain = replace(box, index_ocr=False)
    await Indexer(index, lambda: [plain]).run_once()
    assert _found(index, plain, "électricité") == []


async def test_in_a_large_message_pictures_are_fetched_with_ocr_only_from_their_size(
    index, box, imap_server, monkeypatch
):
    monkeypatch.setattr(fulltext, "FETCH_BYTES", 4096)
    files = [
        (os.urandom(60_000), "image", "jpeg", "photo.jpg"),
        (os.urandom(5_000), "image", "png", "logo.png"),
    ]
    imap_server.state.folders["INBOX"].add(_mail(files), set())
    await Indexer(index, lambda: [box]).run_once()
    specs = [spec for _, _, spec in imap_server.state.fetches]
    [parts] = [spec for spec in specs if "BODY.PEEK[2]" in spec]
    assert "BODY.PEEK[3]" not in parts  # the logo, too small to be a document

    imap_server.state.fetches.clear()
    plain = replace(box, account_id="acc_plain", index_ocr=False)
    await Indexer(MailIndex(None, []), lambda: [plain]).run_once()
    assert not any("BODY.PEEK[2]" in spec for _, _, spec in imap_server.state.fetches)


async def test_turning_ocr_on_reads_the_mailbox_again_and_keeps_the_vectors(
    index, box, imap_server, monkeypatch
):
    uid = imap_server.state.folders["INBOX"].add(_mail([(SCAN, "application", "pdf", "s.pdf")]), set())
    boxes = [replace(box, index_ocr=False)]
    indexer = Indexer(index, lambda: boxes)
    await indexer.run_once()
    pending = index.pending_vectors([box.account_id], 100)
    index.add_vectors([(doc_id, subject, bytes([n % 100]) * 384)
                       for n, (doc_id, subject, _) in enumerate(pending)])
    before = {u: v for u, v in _vectors(index, box)}
    assert len(before) == len(pending) > 0

    read = []
    monkeypatch.setattr(extract, "_sandboxed", lambda kind, data, chars, ocr=False: (
        read.append((kind, ocr)) or extract.Reading("Facture d'électricité lue")))
    boxes[0] = box  # OCR on
    await indexer.run_once()
    assert ("pdf", True) in read  # the files were read again, with OCR
    assert _found(index, box, "électricité") == [uid]
    assert dict(_vectors(index, box)) == before  # kept, nothing to compute again
    assert index.pending_vectors([box.account_id], 100) == []

    boxes[0] = replace(box, imap_username="someone-else")  # another mailbox: all again
    await indexer.run_once()
    assert _vectors(index, box) == []


def _vectors(index, box) -> list[tuple[int, bytes]]:
    return sorted(
        (int(uid), bytes(vec))
        for uid, vec in index.db.execute(
            "SELECT d.uid, v.vec FROM docs d JOIN vectors v ON v.doc_id = d.id "
            "WHERE d.account_id = ?",
            (box.account_id,),
        )
    )


def test_the_ocr_option_only_marks_the_fingerprint(account):
    files = replace(account, index=True, index_attachments=True)
    plain = fulltext.fingerprint(files)
    assert fulltext.fingerprint(replace(files, index_ocr=True)) == plain + fulltext.OCR_MARK
    # Without attachments, OCR changes nothing: there is nothing to read.
    bare = replace(account, index=True)
    assert fulltext.fingerprint(replace(bare, index_ocr=True)) == fulltext.fingerprint(bare)


# --- what reading gave, counted -----------------------------------------------------


def _white_png(width: int = 300, height: int = 120) -> bytes:
    """A white picture, without a word on it, as large as a scan."""
    import struct
    import zlib

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    rows = b"".join(b"\x00" + b"\xff" * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")
            + b"\0" * extract.OCR_MIN_BYTES)


def test_the_reader_process_says_what_its_ocr_gave():
    report = extract._ocr_report
    nothing = {"ocr": False, "ocr_text": False, "ocr_failed": False}
    assert report(b"", "pdf", True) == nothing  # a PDF with its text: no OCR
    assert report(b"some warning\n", "pdf", False) == nothing  # failed before any OCR
    assert report(b"mail-mcp-ocr: start\nmail-mcp-ocr: done 2 140\n", "pdf", True) == {
        "ocr": True, "ocr_text": True, "ocr_failed": False}
    assert report("mail-mcp-ocr: start\nmail-mcp-ocr: done 1 0\n", "image", True) == {
        "ocr": True, "ocr_text": False, "ocr_failed": False}
    killed = report(b"mail-mcp-ocr: start\n", "pdf", False)  # out of time during OCR
    assert killed == {"ocr": True, "ocr_text": False, "ocr_failed": True}
    assert report(None, "image", False)["ocr_failed"]  # a picture is OCR alone
    unavailable = b"OCR unavailable: no model\nmail-mcp-ocr: failed\n"
    assert report(unavailable, "pdf", True)["ocr_failed"]


def test_a_reader_out_of_time_during_ocr_is_an_ocr_failure(monkeypatch):
    import subprocess

    killed = []

    class Slow:
        pid = 2**22 + 1  # nobody
        returncode = -9

        def __init__(self, command, **kw):
            self.command = command

        def communicate(self, data=None, timeout=None):
            if data is not None:  # still reading when the time is up
                raise subprocess.TimeoutExpired(self.command, timeout)
            return b"", b"mail-mcp-ocr: start\n"

    monkeypatch.setattr(extract.subprocess, "Popen", Slow)
    monkeypatch.setattr(extract, "_kill_group", killed.append)
    reading = extract._sandboxed("pdf", b"%PDF-", 100, ocr=True)
    assert reading == extract.Reading(failed=True, ocr=True, ocr_failed=True)
    assert killed  # the reader's whole group
    [(text, counts)] = extract.read_counted([[("pdf", "s.pdf", SCAN, "", "")]], 100, ocr=True)
    assert text == "" and counts == extract.FileCounts(failed=1, ocr_failed=1)


@needs_tesseract
def test_reading_counts_the_files_and_what_ocr_found():
    files = [
        ("image", "scan.png", BIG_PICTURE, "", "image/png"),
        ("pdf", "scan.pdf", SCAN, "", "application/pdf"),
        ("image", "blank.png", _white_png(), "", "image/png"),
        ("text", "notes.txt", b"Versailles", "", "text/plain"),
    ]
    [(text, counts)] = extract.read_counted([files], 50_000, ocr=True)
    assert "Thursday" in text and "Versailles" in text
    assert counts == extract.FileCounts(files=3, failed=0, ocr=2, ocr_blank=1, ocr_failed=0)
    [(_, without)] = extract.read_counted([files], 50_000)
    assert without == extract.FileCounts(files=1)  # the text file; pictures and scan give nothing


def test_the_index_keeps_each_message_s_counts_and_sums_them(tmp_path):
    index = MailIndex(tmp_path / "index.enc", [os.urandom(32)])
    index.begin_account("box", "print")
    index.set_folder("box", fulltext.FolderInfo("INBOX", "INBOX"), 1)
    index.set_folder("box", fulltext.FolderInfo("Spam", "Spam", role="junk"), 1)

    def document(uid, counts=None):
        return fulltext.Document(uid=uid, date=1.0, subject="s", sender="", recipients="",
                                 body="", attachments="", message_id="", size=1, counts=counts)

    index.add("box", "INBOX", [
        document(1, extract.FileCounts(files=2, ocr=1)),
        document(2, extract.FileCounts(files=1, failed=1, ocr_blank=1, ocr_failed=1)),
        document(3),  # read before the counts began
    ])
    index.add("box", "Spam", [document(1)])  # files never read in Junk
    assert index.file_figures("box") == {
        "counted": 2, "readable": 3, "files": 3, "failed": 1, "ocr": 1, "ocr_blank": 1,
        "ocr_failed": 1,
    }
    index.remove("box", "INBOX", {1})
    figures = index.file_figures("box")
    assert (figures["counted"], figures["files"], figures["ocr"]) == (1, 1, 0)
    assert index.db.execute("SELECT count(*) FROM file_counts").fetchone()[0] == 1
    assert index.file_figures("nobody")["counted"] == 0


async def test_an_index_written_before_the_counts_loads_and_counts(tmp_path):
    key = os.urandom(32)
    path = tmp_path / "index.enc"
    index = MailIndex(path, [key])
    index.begin_account("box", "print")
    index.db.execute("DROP TABLE file_counts")  # as a snapshot of the last release
    await index.save(force=True)
    again = MailIndex(path, [key])
    assert await again.load() == "loaded"
    assert again.file_figures("box")["counted"] == 0


async def test_files_read_before_the_counts_are_read_again_and_counted(
    index, box, imap_server
):
    """A message indexed before the index counted its files is read again:
    its files are counted, and their text indexed by the readers of now."""
    plain = replace(box, index_ocr=False)
    uid = imap_server.state.folders["INBOX"].add(
        _mail([(b"Contrat de Versailles", "text", "plain", "notes.txt")]), set()
    )
    await Indexer(index, lambda: [plain]).run_once()
    before = index.file_figures(plain.account_id)
    assert before["counted"] == before["readable"] and before["files"] >= 1
    # As an index of an earlier release: no counts, the file's text missing.
    index.db.execute("DELETE FROM file_counts")
    index.db.execute("UPDATE fts SET files = ''")
    index.db.commit()
    assert uid in index.uncounted(plain.account_id, "INBOX")
    assert index.file_figures(plain.account_id)["counted"] == 0
    assert _found(index, plain, "versailles") == []

    await Indexer(index, lambda: [plain]).run_once()  # the gateway started again
    assert index.file_figures(plain.account_id) == before
    assert _found(index, plain, "versailles") == [uid]
    assert index.uncounted(plain.account_id, "INBOX") == []


def test_a_message_gone_from_the_server_is_counted_with_no_file(index):
    index.begin_account("box", "print")
    index.set_folder("box", fulltext.FolderInfo("INBOX", "INBOX"), 1)
    index.add("box", "INBOX", [fulltext.Document(
        uid=7, date=1.0, subject="s", sender="", recipients="", body="", attachments="",
        message_id="", size=1)])
    assert index.uncounted("box", "INBOX") == [7]
    assert index.set_files("box", "INBOX", [], [7]) == 1  # asked, not sent back
    assert index.uncounted("box", "INBOX") == []
    assert index.file_figures("box")["files"] == 0
