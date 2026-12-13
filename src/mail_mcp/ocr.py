"""Reading the text of pictures and scanned pages, for the full-text index.

Tesseract (Apache 2.0), through its C API with :mod:`ctypes`: the library and
its French and English models come from Debian (``libtesseract5``,
``tesseract-ocr-fra``, ``tesseract-ocr-eng``), without the ``tesseract``
program, whose own dependencies would double the size it adds to the image.
Leptonica, which comes with it, decodes the pictures. Pages of a PDF are drawn
by PDFium (``pypdfium2``, Apache 2.0 and BSD) in shades of grey and handed
over as pixels.

Tesseract picks its fastest instructions when it starts (AVX2, else AVX and
SSE), so it runs on a processor without AVX2; every image build checks it on
an emulated one (``python -m mail_mcp.ocr --check``).

Nothing here is called by the gateway itself: :mod:`mail_mcp.extract` runs it
in a child process with its own limits, one file at a time.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import functools
import os
import sys
import unicodedata
from pathlib import Path

LANGUAGES = "fra+eng"
DPI = 300  # pages of a PDF are drawn at this resolution
MAX_SIDE = 5000  # pixels: a larger page is drawn smaller, a larger picture is not read
PAGES = 5  # pages of a PDF read by OCR, the first ones without text
DATA = Path(__file__).parent / "data"

_TESSERACT = ("libtesseract.so.5", "libtesseract.so")
_LEPTONICA = ("libleptonica.so.6", "liblept.so.5", "libleptonica.so", "liblept.so")


class OcrError(Exception):
    """The OCR engine is missing or could not start."""


def _load(names: tuple[str, ...], short: str) -> ctypes.CDLL:
    try:
        found = ctypes.util.find_library(short) or ""
    except OSError:  # a fenced reader may not make the temporary file it uses
        found = ""
    for name in (*names, found):
        if not name:
            continue
        try:
            return ctypes.CDLL(name)
        except OSError:
            continue
    raise OcrError(f"{names[0]} is not installed")


@functools.cache
def _libraries() -> tuple[ctypes.CDLL, ctypes.CDLL]:
    tess = _load(_TESSERACT, "tesseract")
    lept = _load(_LEPTONICA, "leptonica")
    pointer = ctypes.c_void_p
    lept.pixReadMem.restype = pointer
    lept.pixReadMem.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
    lept.pixGetWidth.argtypes = [pointer]
    lept.pixGetHeight.argtypes = [pointer]
    lept.pixDestroy.argtypes = [ctypes.POINTER(pointer)]
    tess.TessVersion.restype = ctypes.c_char_p
    tess.TessBaseAPICreate.restype = pointer
    tess.TessBaseAPIInit3.argtypes = [pointer, ctypes.c_char_p, ctypes.c_char_p]
    tess.TessBaseAPISetVariable.argtypes = [pointer, ctypes.c_char_p, ctypes.c_char_p]
    tess.TessBaseAPISetImage.argtypes = [
        pointer, ctypes.c_char_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    ]
    tess.TessBaseAPISetImage2.argtypes = [pointer, pointer]
    tess.TessBaseAPISetSourceResolution.argtypes = [pointer, ctypes.c_int]
    tess.TessBaseAPIGetUTF8Text.restype = pointer
    tess.TessBaseAPIGetUTF8Text.argtypes = [pointer]
    tess.TessDeleteText.argtypes = [pointer]
    tess.TessBaseAPIClear.argtypes = [pointer]
    tess.TessBaseAPIEnd.argtypes = [pointer]
    tess.TessBaseAPIDelete.argtypes = [pointer]
    return tess, lept


def version() -> str:
    return _libraries()[0].TessVersion().decode()


class Engine:
    """One Tesseract, started once and used for every picture of a file."""

    def __init__(self, languages: str = LANGUAGES):
        self._tess, self._lept = _libraries()
        self._api = self._tess.TessBaseAPICreate()
        if self._tess.TessBaseAPIInit3(self._api, None, languages.encode()) != 0:
            self._tess.TessBaseAPIDelete(self._api)
            raise OcrError(f"the {languages} models of Tesseract could not be loaded")
        # Messages about the picture go nowhere: stdout carries the text.
        self._tess.TessBaseAPISetVariable(self._api, b"debug_file", os.devnull.encode())

    def close(self) -> None:
        if self._api:
            self._tess.TessBaseAPIEnd(self._api)
            self._tess.TessBaseAPIDelete(self._api)
            self._api = None

    def __enter__(self) -> Engine:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _text(self) -> str:
        found = self._tess.TessBaseAPIGetUTF8Text(self._api)
        if not found:
            return ""
        try:
            return ctypes.string_at(found).decode("utf-8", errors="replace")
        finally:
            self._tess.TessDeleteText(found)
            self._tess.TessBaseAPIClear(self._api)

    def picture(self, data: bytes) -> str:
        """The text of a PNG, JPEG or TIFF (its first page)."""
        pix = ctypes.c_void_p(self._lept.pixReadMem(data, len(data)))
        if not pix.value:
            return ""
        try:
            width, height = self._lept.pixGetWidth(pix), self._lept.pixGetHeight(pix)
            if width <= 0 or height <= 0 or max(width, height) > MAX_SIDE * 2:
                return ""
            self._tess.TessBaseAPISetImage2(self._api, pix)
            return self._text()
        finally:
            self._lept.pixDestroy(ctypes.byref(pix))

    def pixels(self, width: int, height: int, grey: bytes, dpi: int = DPI) -> str:
        """The text of a page drawn in shades of grey, one byte a pixel."""
        self._tess.TessBaseAPISetImage(self._api, grey, width, height, 1, width)
        self._tess.TessBaseAPISetSourceResolution(self._api, dpi)
        return self._text()


def draw_pages(data: bytes, indexes: list[int]) -> list[tuple[int, int, bytes, int]]:
    """``(width, height, grey pixels, dpi)`` of some pages of a PDF, drawn by PDFium."""
    import pypdfium2 as pdfium

    out: list[tuple[int, int, bytes, int]] = []
    document = pdfium.PdfDocument(data)
    try:
        for index in indexes:
            if index >= len(document):
                break
            page = document[index]
            try:
                width, height = page.get_size()  # points
                scale = min(DPI / 72, MAX_SIDE / max(width, height, 1))
                bitmap = page.render(scale=scale, grayscale=True)
                try:
                    w, h, stride = bitmap.width, bitmap.height, bitmap.stride
                    buffer = bytes(bitmap.buffer)
                    grey = (
                        buffer if stride == w
                        else b"".join(buffer[y * stride : y * stride + w] for y in range(h))
                    )
                    out.append((w, h, grey, round(scale * 72)))
                finally:
                    bitmap.close()
            finally:
                page.close()
    finally:
        document.close()
    return out


def read_pages(data: bytes, indexes: list[int]) -> dict[int, str]:
    """The text of some pages of a PDF, by OCR."""
    pages = draw_pages(data, indexes[:PAGES])
    with Engine() as engine:
        return {
            index: engine.pixels(width, height, grey, dpi)
            for index, (width, height, grey, dpi) in zip(indexes, pages, strict=False)
        }


# ---------------------------------------------------------------------------
# The check run by every image build
# ---------------------------------------------------------------------------

EXPECTED = ("facture", "électricité", "décembre", "payer", "parcel", "thursday")


def _words(text: str) -> set[str]:
    return set(unicodedata.normalize("NFC", text.lower()).split())


def check() -> int:
    """Read the bundled picture and scan, in this process and in the sandbox
    the index uses; print what was read; 0 when every expected word is there."""
    from mail_mcp import extract

    try:
        print(f"tesseract {version()}")
        picture = (DATA / "ocr-check.png").read_bytes()
        scan = (DATA / "ocr-check.pdf").read_bytes()
        with Engine() as engine:
            in_process = engine.picture(picture)
        pages = read_pages(scan, [0])
    except OcrError as e:
        print(f"OCR unavailable: {e}")
        return 1
    # The child process the index starts for each file, limits and all (the
    # picture is smaller than the index would bother with).
    sandboxed = extract._sandboxed("image", picture, 10_000, ocr=True)
    results = {
        "picture": in_process,
        "scanned PDF page": pages.get(0, ""),
        "picture, sandboxed": sandboxed.text,
    }
    # What the sandbox says of its OCR feeds the counts of the admin page.
    counted = sandboxed.ocr and sandboxed.ocr_text and not sandboxed.failed
    print(f"sandbox report: {'ok' if counted else 'WRONG'} {sandboxed}"[:300])
    failed = 0 if counted else 1
    for name, text in results.items():
        missing = [word for word in EXPECTED if not any(word in w for w in _words(text))]
        print(f"{name}: {'ok' if not missing else 'MISSING ' + ', '.join(missing)}")
        print("  " + " / ".join(line for line in text.splitlines() if line.strip()))
        failed += bool(missing)
    return 1 if failed else 0


def main() -> None:
    if sys.argv[1:] == ["--check"]:
        sys.exit(check())
    sys.exit("usage: python -m mail_mcp.ocr --check")


if __name__ == "__main__":
    main()

