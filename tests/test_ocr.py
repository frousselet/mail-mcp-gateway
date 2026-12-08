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
    # The child process cannot load the library: no text, no failure.
    assert extract._sandboxed("image", b"not a picture", 100, ocr=True) == ""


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
        read.append((kind, ocr)) or "Facture d'électricité lue"))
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
