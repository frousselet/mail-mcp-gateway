"""The text of attached files, for the full-text index.

Which files: an allow-list. Text files (plain text, CSV, Markdown, HTML,
calendars, contact cards, JSON, XML), PDF with a text layer, Word, Excel and
PowerPoint (OOXML) and OpenDocument files. Nothing else is opened: no image,
no scan (there is no OCR), no archive. Executables, scripts and documents
carrying macros are refused by name, by declared type and by their first
bytes, whatever else they claim to be; encrypted files (PDF with an
``/Encrypt`` dictionary, encrypted OOXML or OpenDocument, PGP and S/MIME
payloads) are skipped rather than opened.

How: text files are decoded here. PDF and office files are parsed in a child
process (``python -I -m mail_mcp.extract``) started for each file, which sets
its own CPU, memory, file-size and core limits, gives up root, and is killed
after :data:`TIMEOUT` seconds. :func:`read_many` runs as many of them at once
as the administrator allows (``MAIL_INDEX_WORKERS``, one by default). A file
crafted to hang or exhaust a parser costs that child, never the gateway.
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
from email import message_from_bytes, policy
from email.message import Message

from mail_mcp.message import decode_value, html_to_text

logger = logging.getLogger("mail-mcp.extract")

TIMEOUT = 30  # seconds of wall time for one file
CPU_SECONDS = 20
MEMORY_BYTES = 1024 * 1024 * 1024
MAX_PAGES = 200  # PDF pages read
MAX_SLIDES = 300
MEMBER_BYTES = 32 * 1024 * 1024  # decompressed bytes read from one archive member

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


def kind_of(content_type: str, filename: str, disposition: str = "") -> str | None:
    """"text", "pdf", "docx", "xlsx", "pptx", "odf", or None for anything else."""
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
    if extension:
        # A name with another extension (.zip, .jpg, .doc...) is not read,
        # whatever type the sender declared.
        return None
    if content_type in DOCUMENT_TYPES:
        return DOCUMENT_TYPES[content_type]
    if content_type in TEXT_TYPES:
        return "text"
    return None


def refused_content(data: bytes) -> bool:
    """A program or an encrypted payload, whatever its name said."""
    head = data[:16]
    return head.startswith(EXECUTABLE_MAGIC) or any(mark in data[:4096] for mark in _ARMOURED)


def file_text(
    kind: str, data: bytes, *, charset: str, content_type: str, filename: str, max_chars: int
) -> str:
    """The text of one attached file, or "" when it is not to be read."""
    if not data or max_chars <= 0 or refused_content(data):
        return ""
    if kind == "text":
        if b"\x00" in data[:4096]:
            return ""  # binary after all
        try:
            text = data.decode(charset or "utf-8", errors="replace")
        except LookupError:
            text = data.decode("utf-8", errors="replace")
        if content_type.lower() == "text/html" or filename.lower().endswith((".html", ".htm")):
            text = html_to_text(text)
        return text[:max_chars]
    if kind == "pdf":
        if b"%PDF-" not in data[:1024] or b"/Encrypt" in data:
            return ""
    elif kind in ("docx", "xlsx", "pptx", "odf"):
        if not data.startswith(b"PK\x03\x04"):
            return ""  # legacy binary Office, an encrypted OOXML container, or junk
    else:
        return ""
    return _sandboxed(kind, data, max_chars)


def _sandboxed(kind: str, data: bytes, max_chars: int) -> str:
    try:
        done = subprocess.run(
            [sys.executable, "-I", "-m", "mail_mcp.extract", kind, str(int(max_chars))],
            input=data,
            capture_output=True,
            timeout=TIMEOUT,
            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
            check=False,
        )
    except subprocess.TimeoutExpired:
        logger.info("Gave up reading a %s attachment after %d s.", kind, TIMEOUT)
        return ""
    except OSError as e:
        logger.warning("Could not start the attachment reader: %s", e)
        return ""
    if done.returncode != 0:
        logger.debug("The %s reader failed: %s", kind, done.stderr[-300:])
        return ""
    return done.stdout.decode("utf-8", errors="replace")[:max_chars]


File = tuple[str, str, bytes, str, str]  # kind, filename, content, charset, content type


def message_files(raw: bytes) -> list[File]:
    """``(kind, filename, content, charset, content type)`` of a whole message's files.

    An attached message (message/rfc822) is not looked into.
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
        kind = kind_of(content_type, filename, (part.get_content_disposition() or "").lower())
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


def files_text(files: list[File], max_chars: int) -> str:
    """The text of several files, in order, within ``max_chars`` in all."""
    return read_many([files], max_chars)[0]


def read_many(messages: list[list[File]], max_chars: int, workers: int = 1) -> list[str]:
    """:func:`files_text` for each message, reading up to ``workers`` files at a time.

    Files are started in order, message after message, so at most ``workers``
    reader processes run at once. A file is skipped when the files before it
    in its message are all read and already fill ``max_chars``: with a single
    worker that is always known, and nothing is read in vain.
    """
    texts: list[list[str | None]] = [[None] * len(files) for files in messages]
    lock = threading.Lock()

    def read(i: int, j: int) -> None:
        with lock:
            before = texts[i][:j]
            known = None not in before
            left = _gather(before, max_chars)[1] if known else max_chars
        text = ""
        if left > 0:
            kind, filename, data, charset, content_type = messages[i][j]
            try:
                text = file_text(
                    kind, data, charset=charset, content_type=content_type,
                    filename=filename, max_chars=left,
                )
            except Exception as e:
                logger.debug("Could not read the attached file %r: %s", filename, e)
        with lock:
            texts[i][j] = text

    jobs = [(i, j) for i, files in enumerate(messages) for j in range(len(files))]
    if workers <= 1 or len(jobs) <= 1:
        for i, j in jobs:
            read(i, j)
    else:
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="attachment") as pool:
            for future in [pool.submit(read, i, j) for i, j in jobs]:
                future.result()
    return ["\n\n".join(_gather(found, max_chars)[0])[:max_chars] for found in texts]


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


def _pdf(data: bytes, max_chars: int) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        return ""
    pieces: list[str] = []
    total = 0
    for index, page in enumerate(reader.pages):
        if index >= MAX_PAGES or total >= max_chars:
            break
        text = page.extract_text() or ""
        pieces.append(text)
        total += len(text)
    return "\n".join(pieces)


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


def _confine() -> None:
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

    limit(resource.RLIMIT_CPU, CPU_SECONDS)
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
    if kind == "pdf":
        import pypdf  # noqa: F401  (loaded while the package files are still readable)
    _confine()
    data = sys.stdin.buffer.read()
    if kind == "pdf":
        text = _pdf(data, max_chars)
    elif kind in ("docx", "xlsx", "pptx", "odf"):
        text = _office(kind, data)
    else:
        sys.exit(2)
    sys.stdout.buffer.write(text[:max_chars].encode("utf-8", errors="replace"))


if __name__ == "__main__":
    main()
