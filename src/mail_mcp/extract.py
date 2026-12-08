"""The text of attached files, for the full-text index.

Which files: an allow-list. Text files (plain text, CSV, Markdown, HTML,
calendars, contact cards, JSON, XML), PDF, Word, Excel and PowerPoint (OOXML)
and OpenDocument files. With OCR (a mailbox option, :mod:`mail_mcp.ocr`),
PNG, JPEG and TIFF pictures of :data:`OCR_MIN_BYTES` or more too, and the
first :data:`mail_mcp.ocr.PAGES` pages of a PDF that carry no text (a scan);
without it, a scan gives nothing. Nothing else is opened: no other picture, no
archive. Executables, scripts and documents carrying macros are refused by
name, by declared type and by their first bytes, whatever else they claim to
be; encrypted files (PDF with an ``/Encrypt`` dictionary, encrypted OOXML or
OpenDocument, PGP and S/MIME payloads) are skipped rather than opened.

How: text files are decoded here. PDF, office files and pictures are parsed
in a child process (``python -I -m mail_mcp.extract``) started for each file,
which sets its own CPU, memory, file-size and core limits, gives up root, and
is killed after :data:`TIMEOUT` seconds (:data:`OCR_TIMEOUT` with OCR).
:func:`read_many` runs as many of them at once as the administrator allows
(``MAIL_INDEX_WORKERS``, one by default). A file crafted to hang or exhaust a
parser costs that child, never the gateway.
Office XML is read with regular expressions, never with an XML parser, so
entity tricks have nothing to expand, and every archive member is read
through a size cap.
"""

from __future__ import annotations

import html
import io
import logging
import os
import re
import subprocess
import sys
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, fields
from email import message_from_bytes, policy
from email.message import Message

from mail_mcp.message import decode_value, html_to_text

logger = logging.getLogger("mail-mcp.extract")

TIMEOUT = 30  # seconds of wall time for one file
CPU_SECONDS = 20
OCR_TIMEOUT = 120  # the same, when pictures are read by OCR
OCR_CPU_SECONDS = 90
OCR_MIN_BYTES = 20 * 1024  # smaller pictures are logos and icons, not documents
MEMORY_BYTES = 1024 * 1024 * 1024
MAX_PAGES = 200  # PDF pages read
MAX_SLIDES = 300
MEMBER_BYTES = 32 * 1024 * 1024  # decompressed bytes read from one archive member
# What the reader process says on stderr about its OCR: "start" before, then
# "done <pages> <characters>" or "failed".
OCR_REPORT = "mail-mcp-ocr:"

TEXT_TYPES = frozenset(
    {
        "text/plain", "text/csv", "text/tab-separated-values", "text/markdown",
        "text/x-markdown", "text/html", "text/calendar", "text/vcard", "text/x-vcard",
        "text/xml", "application/json", "application/xml", "application/csv",
        "application/ics",
    }
)
TEXT_EXTENSIONS = frozenset(
    {
        "txt", "text", "csv", "tsv", "md", "markdown", "log", "json", "xml", "html",
        "htm", "ics", "vcf", "yaml", "yml",
    }
)
DOCUMENT_TYPES = {
    "application/pdf": "pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "application/vnd.oasis.opendocument.text": "odf",
    "application/vnd.oasis.opendocument.spreadsheet": "odf",
    "application/vnd.oasis.opendocument.presentation": "odf",
}
DOCUMENT_EXTENSIONS = {
    "pdf": "pdf", "docx": "docx", "xlsx": "xlsx", "pptx": "pptx",
    "odt": "odf", "ods": "odf", "odp": "odf",
}
# Pictures, read by OCR only (Leptonica decodes them; nothing else is passed).
IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/pjpeg", "image/tiff"})
IMAGE_EXTENSIONS = frozenset({"png", "jpg", "jpeg", "tif", "tiff"})
IMAGE_MAGIC = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"II*\x00", b"MM\x00*")
# Refused whatever the declared type: programs, scripts, documents with
# macros, and encrypted payloads.
DENIED_EXTENSIONS = frozenset(
    {
        "exe", "dll", "msi", "msp", "com", "scr", "cpl", "sys", "bat", "cmd", "ps1",
        "psm1", "vbs", "vbe", "js", "jse", "mjs", "wsf", "wsh", "hta", "jar", "class",
        "sh", "bash", "zsh", "csh", "ksh", "py", "pyc", "pyw", "pl", "rb", "php", "lua",
        "app", "apk", "ipa", "dmg", "pkg", "deb", "rpm", "bin", "elf", "so", "dylib",
        "lnk", "url", "reg", "inf", "iso", "img", "appimage", "run", "command",
        "docm", "dotm", "xlsm", "xltm", "xlam", "pptm", "potm", "ppsm", "ppam",
        "asc", "gpg", "pgp", "p7m", "p7c", "age", "enc", "aes", "kdbx",
    }
)
DENIED_TYPES = frozenset(
    {
        "application/x-msdownload", "application/x-msdos-program", "application/x-executable",
        "application/x-sharedlib", "application/x-mach-binary", "application/x-elf",
        "application/vnd.microsoft.portable-executable", "application/x-dosexec",
        "application/x-sh", "application/x-csh", "application/x-shellscript",
        "text/x-shellscript", "text/x-sh", "application/javascript", "text/javascript",
        "application/x-javascript", "text/x-python", "application/x-python-code",
        "application/java-archive", "application/x-bat", "application/hta",
        "text/vbscript", "application/x-perl", "text/x-perl", "application/x-php",
        "text/x-php", "application/pkcs7-mime", "application/x-pkcs7-mime",
        "application/pgp-encrypted", "application/pgp",
        "application/vnd.ms-word.document.macroenabled.12",
        "application/vnd.ms-word.template.macroenabled.12",
        "application/vnd.ms-excel.sheet.macroenabled.12",
        "application/vnd.ms-excel.template.macroenabled.12",
        "application/vnd.ms-excel.addin.macroenabled.12",
        "application/vnd.ms-powerpoint.presentation.macroenabled.12",
        "application/vnd.ms-powerpoint.slideshow.macroenabled.12",
        "application/vnd.ms-powerpoint.addin.macroenabled.12",
    }
)
# First bytes of programs and scripts: PE (Windows), ELF, Mach-O, shebang.
EXECUTABLE_MAGIC = (
    b"MZ", b"\x7fELF", b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe",
    b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"#!",
)
OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"  # legacy Office, or encrypted OOXML
_ARMOURED = (b"-----BEGIN PGP MESSAGE-----", b"-----BEGIN PKCS7-----", b"-----BEGIN ENCRYPTED")


def _extension(filename: str) -> str:
    """The extension, when the end of the name is one ("Facture 12.2026" has none)."""
    name = (filename or "").lower().strip().rstrip(".")
    tail = name.rsplit(".", 1)[-1] if "." in name else ""
    return tail if re.fullmatch(r"[a-z0-9]{1,10}", tail) and re.search(r"[a-z]", tail) else ""


def kind_of(
    content_type: str, filename: str, disposition: str = "", *, ocr: bool = False
) -> str | None:
    """"text", "pdf", "docx", "xlsx", "pptx", "odf", "image" (with ``ocr``
    only), or None for anything else."""
    if not filename and disposition != "attachment":
        return None  # the message's own text, not a file
    content_type = (content_type or "").lower()
    extension = _extension(filename)
    if extension in DENIED_EXTENSIONS:
        return None
    if content_type in DENIED_TYPES:
        return None
    if extension in DOCUMENT_EXTENSIONS:
        return DOCUMENT_EXTENSIONS[extension]
    if extension in TEXT_EXTENSIONS:
        return "text"
    if extension in IMAGE_EXTENSIONS:
        return "image" if ocr else None
    if extension:
        # A name with another extension (.zip, .gif, .doc...) is not read,
        # whatever type the sender declared.
        return None
    if content_type in DOCUMENT_TYPES:
        return DOCUMENT_TYPES[content_type]
    if content_type in TEXT_TYPES:
        return "text"
    if content_type in IMAGE_TYPES and ocr:
        return "image"
    return None


def refused_content(data: bytes) -> bool:
    """A program or an encrypted payload, whatever its name said."""
    head = data[:16]
    return head.startswith(EXECUTABLE_MAGIC) or any(mark in data[:4096] for mark in _ARMOURED)


@dataclass
class Reading:
    """What reading one attached file gave."""

    text: str = ""
    failed: bool = False  # its reader stopped on an error, or ran out of time
    ocr: bool = False  # OCR ran on it: a picture, or the scanned pages of a PDF
    ocr_text: bool = False  # and found text
    ocr_failed: bool = False  # OCR started (or was due) and did not finish


@dataclass
class FileCounts:
    """What reading the attached files of one message gave, file by file."""

    files: int = 0  # files that gave text, by any reader
    failed: int = 0  # files whose reader failed or ran out of time
    ocr: int = 0  # pictures and scans in which OCR found text
    ocr_blank: int = 0  # pictures and scans in which OCR found none
    ocr_failed: int = 0  # files whose OCR failed or ran out of time

    def add(self, reading: Reading) -> None:
        self.files += bool(reading.text.strip())
        self.failed += reading.failed
        self.ocr += reading.ocr and reading.ocr_text
        self.ocr_blank += reading.ocr and not reading.ocr_text and not reading.ocr_failed
        self.ocr_failed += reading.ocr_failed

    def values(self) -> tuple[int, ...]:
        return tuple(getattr(self, field.name) for field in fields(self))


def file_text(
    kind: str,
    data: bytes,
    *,
    charset: str,
    content_type: str,
    filename: str,
    max_chars: int,
    ocr: bool = False,
) -> str:
    """The text of one attached file, or "" when it is not to be read.
    ``ocr``: read pictures, and the pages of a PDF without text."""
    return read_file(
        kind, data, charset=charset, content_type=content_type, filename=filename,
        max_chars=max_chars, ocr=ocr,
    ).text


def read_file(
    kind: str,
    data: bytes,
    *,
    charset: str,
    content_type: str,
    filename: str,
    max_chars: int,
    ocr: bool = False,
) -> Reading:
    """:func:`file_text`, with what happened to the file."""
    if not data or max_chars <= 0 or refused_content(data):
        return Reading()
    if kind == "image":
        if not ocr or len(data) < OCR_MIN_BYTES or not data.startswith(IMAGE_MAGIC):
            return Reading()
        return _sandboxed(kind, data, max_chars, ocr=True)
    if kind == "text":
        if b"\x00" in data[:4096]:
            return Reading()  # binary after all
        try:
            text = data.decode(charset or "utf-8", errors="replace")
        except LookupError:
            text = data.decode("utf-8", errors="replace")
        if content_type.lower() == "text/html" or filename.lower().endswith((".html", ".htm")):
            text = html_to_text(text)
        return Reading(text[:max_chars])
    if kind == "pdf":
        if b"%PDF-" not in data[:1024] or b"/Encrypt" in data:
            return Reading()
    elif kind in ("docx", "xlsx", "pptx", "odf"):
        if not data.startswith(b"PK\x03\x04"):
            return Reading()  # legacy binary Office, an encrypted OOXML container, or junk
    else:
        return Reading()
    return _sandboxed(kind, data, max_chars, ocr=ocr and kind == "pdf")


def _ocr_report(stderr: bytes | str | None, kind: str, finished: bool) -> dict[str, bool]:
    """What the reader process said about its OCR: see :data:`OCR_REPORT`."""
    if isinstance(stderr, bytes):
        stderr = stderr.decode("utf-8", errors="replace")
    started = done = failed = False
    chars = 0
    for line in (stderr or "").splitlines():
        if not line.startswith(OCR_REPORT):
            continue
        words = line[len(OCR_REPORT):].split()
        if words[:1] == ["start"]:
            started = True
        elif words[:1] == ["done"]:
            done = True
            chars += int(words[2]) if len(words) > 2 and words[2].isdigit() else 0
        elif words[:1] == ["failed"]:
            failed = True
    # A picture is OCR alone: a reader that stopped early failed its OCR.
    failed = failed or (started and not done) or (kind == "image" and not finished)
    return {"ocr": done or failed, "ocr_text": done and chars > 0, "ocr_failed": failed}


def _sandboxed(kind: str, data: bytes, max_chars: int, *, ocr: bool = False) -> Reading:
    timeout = OCR_TIMEOUT if ocr else TIMEOUT
    command = [sys.executable, "-I", "-m", "mail_mcp.extract", kind, str(int(max_chars))]
    try:
        done = subprocess.run(
            [*command, "ocr"] if ocr else command,
            input=data,
            capture_output=True,
            timeout=timeout,
            # One thread for Tesseract: the workers already run side by side.
            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "OMP_THREAD_LIMIT": "1"},
            check=False,
        )
    except subprocess.TimeoutExpired as e:
        logger.info("Gave up reading a %s attachment after %d s.", kind, timeout)
        return Reading(failed=True, **_ocr_report(e.stderr, kind, False))
    except OSError as e:
        logger.warning("Could not start the attachment reader: %s", e)
        return Reading(failed=True)
    if done.returncode != 0:
        logger.debug("The %s reader failed: %s", kind, done.stderr[-300:])
        return Reading(failed=True, **_ocr_report(done.stderr, kind, False))
    text = done.stdout.decode("utf-8", errors="replace")[:max_chars]
    return Reading(text, **_ocr_report(done.stderr, kind, True))


File = tuple[str, str, bytes, str, str]  # kind, filename, content, charset, content type


def message_files(raw: bytes, *, ocr: bool = False) -> list[File]:
    """``(kind, filename, content, charset, content type)`` of a whole message's files.

    An attached message (message/rfc822) is not looked into. Pictures are
    listed with ``ocr`` only.
    """
    out: list[File] = []
    try:
        root = message_from_bytes(raw, policy=policy.default)
    except Exception:
        return out

    def walk(part: Message) -> None:
        content_type = part.get_content_type()
        if content_type == "message/rfc822":
            return
        if part.is_multipart():
            for child in part.get_payload():
                if isinstance(child, Message):
                    walk(child)
            return
        filename = decode_value(part.get_filename() or "")
        kind = kind_of(
            content_type, filename, (part.get_content_disposition() or "").lower(), ocr=ocr
        )
        if kind is None:
            return
        try:
            payload = part.get_payload(decode=True) or b""
        except Exception:
            return
        out.append((kind, filename, payload, part.get_content_charset() or "", content_type))

    walk(root)
    return out


def _gather(texts: list[str | None], max_chars: int) -> tuple[list[str], int]:
    """The pieces kept from the files read so far, and the characters left."""
    pieces: list[str] = []
    left = max_chars
    for text in texts:
        if left <= 0 or text is None:
            break
        text = text[:left].strip()
        if text:
            pieces.append(text)
            left -= len(text) + 2
    return pieces, left


def files_text(files: list[File], max_chars: int, *, ocr: bool = False) -> str:
    """The text of several files, in order, within ``max_chars`` in all."""
    return read_many([files], max_chars, ocr=ocr)[0]


def read_many(
    messages: list[list[File]], max_chars: int, workers: int = 1, *, ocr: bool = False
) -> list[str]:
    """:func:`files_text` for each message: see :func:`read_counted`."""
    return [text for text, _ in read_counted(messages, max_chars, workers, ocr=ocr)]


def read_counted(
    messages: list[list[File]], max_chars: int, workers: int = 1, *, ocr: bool = False
) -> list[tuple[str, FileCounts]]:
    """:func:`files_text` for each message, with what reading its files gave,
    reading up to ``workers`` files at a time.

    Files are started in order, message after message, so at most ``workers``
    reader processes run at once. A file is skipped when the files before it
    in its message are all read and already fill ``max_chars``: with a single
    worker that is always known, and nothing is read in vain.
    """
    texts: list[list[str | None]] = [[None] * len(files) for files in messages]
    counts = [FileCounts() for _ in messages]
    lock = threading.Lock()

    def read(i: int, j: int) -> None:
        with lock:
            before = texts[i][:j]
            known = None not in before
            left = _gather(before, max_chars)[1] if known else max_chars
        reading = Reading()
        if left > 0:
            kind, filename, data, charset, content_type = messages[i][j]
            try:
                reading = read_file(
                    kind, data, charset=charset, content_type=content_type,
                    filename=filename, max_chars=left, ocr=ocr,
                )
            except Exception as e:
                logger.debug("Could not read the attached file %r: %s", filename, e)
                reading = Reading(failed=True)
        with lock:
            texts[i][j] = reading.text
            counts[i].add(reading)

    jobs = [(i, j) for i, files in enumerate(messages) for j in range(len(files))]
    if workers <= 1 or len(jobs) <= 1:
        for i, j in jobs:
            read(i, j)
    else:
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="attachment") as pool:
            for future in [pool.submit(read, i, j) for i, j in jobs]:
                future.result()
    return [
        ("\n\n".join(_gather(found, max_chars)[0])[:max_chars], count)
        for found, count in zip(texts, counts, strict=True)
    ]


# ---------------------------------------------------------------------------
# The child process
# ---------------------------------------------------------------------------


def _member(archive: zipfile.ZipFile, name: str) -> str:
    try:
        with archive.open(name) as handle:
            return handle.read(MEMBER_BYTES).decode("utf-8", errors="replace")
    except KeyError:
        return ""


def _xml_text(xml: str, breaks: tuple[str, ...], tabs: tuple[str, ...] = ()) -> str:
    """Text of an office XML part, by pattern: no parser, no entities expanded."""
    for tag in breaks:
        xml = xml.replace(tag, "\n")
    for tag in tabs:
        xml = xml.replace(tag, "\t")
    text = html.unescape(re.sub(r"<[^>]*>", "", xml))
    return re.sub(r"\n{3,}", "\n\n", text)


SCANNED_CHARS = 20  # a page with less text than this is read by OCR


def _pdf(data: bytes, max_chars: int, ocr: bool = False) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        return ""
    pieces: list[str] = []
    scanned: list[int] = []
    total = 0
    for index, page in enumerate(reader.pages):
        if index >= MAX_PAGES or total >= max_chars:
            break
        text = page.extract_text() or ""
        pieces.append(text)
        total += len(text)
        if ocr and len(text.strip()) < SCANNED_CHARS:
            scanned.append(index)
    if scanned:
        from mail_mcp import ocr as engine

        _say_ocr("start")
        try:
            found = engine.read_pages(data, scanned)
        except engine.OcrError as e:
            print(f"OCR unavailable: {e}", file=sys.stderr)
            _say_ocr("failed")
        else:
            for index, text in found.items():
                pieces[index] = text
            _say_ocr(f"done {len(found)} {sum(len(t.strip()) for t in found.values())}")
    return "\n".join(pieces)


def _say_ocr(words: str) -> None:
    """Tell the gateway how the OCR goes (:data:`OCR_REPORT`), at once: the
    process may be killed before it ends."""
    print(f"{OCR_REPORT} {words}", file=sys.stderr, flush=True)


def _image(data: bytes) -> str:
    from mail_mcp import ocr as engine

    _say_ocr("start")
    with engine.Engine() as reader:
        text = reader.picture(data)
    _say_ocr(f"done 1 {len(text.strip())}")
    return text


def _office(kind: str, data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = archive.namelist()
        if kind == "docx":
            return _xml_text(
                _member(archive, "word/document.xml"),
                ("</w:p>", "<w:br/>", "<w:cr/>"),
                ("<w:tab/>",),
            )
        if kind == "xlsx":
            return _xml_text(_member(archive, "xl/sharedStrings.xml"), ("</si>",))
        if kind == "pptx":
            slides = sorted(
                (name for name in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", name)),
                key=lambda name: int(re.sub(r"\D", "", name)),
            )[:MAX_SLIDES]
            return "\n\n".join(
                _xml_text(_member(archive, name), ("</a:p>", "<a:br/>")) for name in slides
            )
        if kind == "odf":
            manifest = _member(archive, "META-INF/manifest.xml")
            if "encryption-data" in manifest:
                return ""  # password-protected
            return _xml_text(
                _member(archive, "content.xml"),
                ("</text:p>", "</text:h>", "<text:line-break/>"),
                ("<text:tab/>", "</table:table-cell>"),
            )
    return ""


def _confine(cpu_seconds: int = CPU_SECONDS) -> None:
    """Limits for this process, then no more root: set before reading the file."""
    import resource

    def limit(which: int, value: int) -> None:
        try:
            _, hard = resource.getrlimit(which)
            if hard != resource.RLIM_INFINITY:
                value = min(value, hard)
            resource.setrlimit(which, (value, value))
        except (ValueError, OSError):
            pass

    limit(resource.RLIMIT_CPU, cpu_seconds)
    limit(resource.RLIMIT_AS, MEMORY_BYTES)
    limit(resource.RLIMIT_FSIZE, 0)  # no file written, whatever happens
    limit(resource.RLIMIT_CORE, 0)
    if hasattr(os, "getuid") and os.getuid() == 0:
        try:
            os.setgroups([])
            os.setgid(65534)
            os.setuid(65534)  # nobody: the gateway's data and key are out of reach
        except OSError:
            pass


def main() -> None:
    kind = sys.argv[1] if len(sys.argv) > 1 else ""
    max_chars = int(sys.argv[2]) if len(sys.argv) > 2 else 50_000
    ocr = sys.argv[3:] == ["ocr"] or kind == "image"
    if kind == "pdf":
        import pypdf  # noqa: F401  (loaded while the package files are still readable)
    if ocr:
        # Loaded as root too; the models are read once the limits are set.
        import pypdfium2  # noqa: F401

        from mail_mcp import ocr as engine

        try:
            engine._libraries()
        except engine.OcrError as e:
            print(f"OCR unavailable: {e}", file=sys.stderr)
            if kind == "image":
                sys.exit(3)
    _confine(OCR_CPU_SECONDS if ocr else CPU_SECONDS)
    data = sys.stdin.buffer.read()
    if kind == "pdf":
        text = _pdf(data, max_chars, ocr)
    elif kind == "image":
        text = _image(data)
    elif kind in ("docx", "xlsx", "pptx", "odf"):
        text = _office(kind, data)
    else:
        sys.exit(2)
    sys.stdout.buffer.write(text[:max_chars].encode("utf-8", errors="replace"))


if __name__ == "__main__":
    main()
