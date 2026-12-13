"""Attached files in the full-text index: which ones, how they are read, and how safely."""

from __future__ import annotations

import io
import os
import platform
import subprocess
import sys
import time
import zipfile
from dataclasses import replace
from email.message import EmailMessage

import pytest

from mail_mcp import bodystructure, extract, fulltext, server
from mail_mcp.accounts import AccountSet
from mail_mcp.fulltext import Indexer, MailIndex

# --- files to attach ------------------------------------------------------------


def make_pdf(text: str | None) -> bytes:
    """A one-page PDF; with ``text=None`` the page has no text layer (a scan)."""
    content = (f"BT /F1 24 Tf 72 700 Td ({text}) Tj ET" if text else "q Q").encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = b"%PDF-1.4\n"
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref,
    )
    return out


def make_zip(members: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def make_docx(text: str) -> bytes:
    return make_zip(
        {
            "[Content_Types].xml": "<Types/>",
            "word/document.xml": (
                '<w:document xmlns:w="w"><w:body><w:p><w:r><w:t>Premier</w:t></w:r></w:p>'
                f'<w:p><w:r><w:t xml:space="preserve">{text} </w:t></w:r>'
                "<w:r><w:t>&amp; fin</w:t></w:r></w:p></w:body></w:document>"
            ),
        }
    )


def make_xlsx(cells: list[str]) -> bytes:
    shared = "".join(f"<si><t>{cell}</t></si>" for cell in cells)
    return make_zip({"xl/sharedStrings.xml": f"<sst>{shared}</sst>", "xl/workbook.xml": "<w/>"})


def make_pptx(slides: list[str]) -> bytes:
    return make_zip(
        {
            f"ppt/slides/slide{number}.xml": f"<p:sld><a:p><a:r><a:t>{text}</a:t></a:r></a:p></p:sld>"
            for number, text in enumerate(slides, start=1)
        }
    )


def make_odt(text: str, *, encrypted: bool = False) -> bytes:
    manifest = "<manifest:manifest>" + (
        "<manifest:encryption-data/>" if encrypted else ""
    ) + "</manifest:manifest>"
    return make_zip(
        {
            "mimetype": "application/vnd.oasis.opendocument.text",
            "META-INF/manifest.xml": manifest,
            "content.xml": f"<office:text><text:p>{text}</text:p></office:text>",
        }
    )


def text_of(kind: str, data: bytes, filename: str = "f", content_type: str = "") -> str:
    return extract.file_text(
        kind, data, charset="", content_type=content_type, filename=filename, max_chars=50_000
    )


# --- which files ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("content_type", "filename", "disposition", "kind"),
    [
        ("application/pdf", "facture.pdf", "attachment", "pdf"),
        ("application/octet-stream", "Rapport.DOCX", "attachment", "docx"),
        ("application/vnd.ms-excel", "export.csv", "attachment", "text"),
        ("application/vnd.oasis.opendocument.text", "", "attachment", "odf"),
        ("text/plain", "notes.txt", "attachment", "text"),
        ("text/plain", "", "", None),  # the message's own text
        ("application/pdf", "Facture 12.2026", "attachment", "pdf"),
        ("application/pdf", "invoice.pdf.exe", "attachment", None),
        ("text/plain", "install.sh", "attachment", None),
        ("text/plain", "payload.js", "attachment", None),
        ("text/x-shellscript", "", "attachment", None),
        ("application/x-msdownload", "", "attachment", None),
        ("application/vnd.ms-word.document.macroEnabled.12", "budget.docm", "attachment", None),
        ("application/vnd.openxmlformats-officedocument.wordprocessingml.document",
         "budget.docm", "attachment", None),
        ("application/pgp-encrypted", "", "attachment", None),
        ("text/plain", "secret.asc", "attachment", None),
        ("application/pkcs7-mime", "smime.p7m", "attachment", None),
        ("application/msword", "ancien.doc", "attachment", None),
        ("image/png", "scan.png", "attachment", None),
        ("application/pdf", "scan.jpg", "attachment", None),
        ("application/zip", "archive.zip", "attachment", None),
    ],
)
def test_only_allowed_files_are_read(content_type, filename, disposition, kind):
    assert extract.kind_of(content_type, filename, disposition) == kind


@pytest.mark.parametrize(
    "data",
    [
        b"MZ\x90\x00 this is a Windows program",
        b"\x7fELF\x02\x01\x01 a Linux program",
        b"#!/bin/sh\nrm -rf /\n",
        b"-----BEGIN PGP MESSAGE-----\nhQEMA...\n",
        b"binary\x00content",
    ],
)
def test_programs_encrypted_and_binary_content_are_refused_whatever_the_name(data):
    assert text_of("text", data, "notes.txt") == ""


def test_text_files_are_decoded_and_html_flattened():
    assert text_of("text", "Prénom;Ville\nÉlise;Versailles".encode("latin-1"), "x.csv")
    assert "Élise" in extract.file_text(
        "text", "Élise".encode("latin-1"), charset="latin-1", content_type="text/csv",
        filename="x.csv", max_chars=100,
    )
    html = text_of("text", b"<html><script>x()</script><p>Bonjour <b>Ada</b></p></html>",
                   "page.html")
    assert html == "Bonjour Ada"


# --- reading PDF and office files ---------------------------------------------------


def test_a_pdf_with_a_text_layer_is_read():
    assert "Zanzibar" in text_of("pdf", make_pdf("Facture Zanzibar 2026"))


def test_a_scanned_pdf_gives_nothing():
    assert text_of("pdf", make_pdf(None)).strip() == ""


def test_an_encrypted_pdf_is_not_opened():
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(make_pdf("Secret Zanzibar"))))
    writer.encrypt("", "owner")  # even with an empty user password
    buffer = io.BytesIO()
    writer.write(buffer)
    assert text_of("pdf", buffer.getvalue()) == ""


def test_something_that_is_not_a_pdf_is_not_parsed():
    assert text_of("pdf", b"MZ pretending to be a PDF") == ""
    assert text_of("pdf", b"just text") == ""


def test_word_excel_powerpoint_and_opendocument_are_read():
    assert "Zanzibar" in text_of("docx", make_docx("Zanzibar"))
    assert "& fin" in text_of("docx", make_docx("Zanzibar"))
    assert "Versailles" in text_of("xlsx", make_xlsx(["Ville", "Versailles"]))
    pptx = text_of("pptx", make_pptx(["Titre", "Zanzibar"]))
    assert pptx.index("Titre") < pptx.index("Zanzibar")
    assert "Zanzibar" in text_of("odf", make_odt("Zanzibar"))


def test_encrypted_and_legacy_office_files_are_skipped():
    assert text_of("odf", make_odt("Zanzibar", encrypted=True)) == ""
    # Encrypted OOXML and .doc/.xls are OLE containers, not zip archives.
    assert text_of("docx", extract.OLE_MAGIC + b"\x00" * 600) == ""


def test_entities_are_not_expanded():
    bomb = (
        '<!DOCTYPE d [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;">]>'
        '<w:document><w:body><w:p><w:t>&b;&b;&b; Zanzibar</w:t></w:p></w:body></w:document>'
    )
    text = text_of("docx", make_zip({"word/document.xml": bomb}))
    assert "Zanzibar" in text
    assert "aaaaaaaaaa" not in text


def test_a_zip_bomb_is_read_through_a_cap():
    huge = "<w:p><w:t>" + "a" * (extract.MEMBER_BYTES + 1_000_000) + "</w:t></w:p>"
    data = make_zip({"word/document.xml": huge})
    assert len(data) < 200_000
    assert len(text_of("docx", data)) <= 50_000


def test_a_reader_that_takes_too_long_is_killed(monkeypatch):
    monkeypatch.setattr(extract, "TIMEOUT", 0.001)
    assert text_of("pdf", make_pdf("Zanzibar")) == ""


@pytest.mark.skipif(not hasattr(os, "getuid") or os.getuid() != 0, reason="needs root")
def test_the_reader_gives_up_root_and_cannot_write_files(tmp_path):
    target = tmp_path / "written"
    probe = (
        "import os, sys\n"
        "from mail_mcp.extract import _confine\n"
        "_confine()\n"
        "print(os.getuid())\n"
        "try:\n"
        f"    open({str(target)!r}, 'w').write('x')\n"
        "    print('wrote')\n"
        "except OSError:\n"
        "    print('refused')\n"
    )
    done = subprocess.run(
        [sys.executable, "-I", "-c", probe], capture_output=True, timeout=30, check=False
    )
    assert done.stdout.decode().split() == ["65534", "refused"]
    assert not target.exists()


fenced_here = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="Landlock is for Linux"
)


@fenced_here
def test_a_fenced_reader_reads_code_but_no_data_and_writes_nothing(tmp_path):
    data = tmp_path / "data.json"
    data.write_text("secret")
    data.chmod(0o644)  # readable by anyone: the fence alone keeps it out
    probe = (
        "import os, sys\n"
        "from mail_mcp.extract import _fence\n"
        "_fence()\n"
        "def attempt(name, call):\n"
        "    try:\n"
        "        call(); print(name, 'done')\n"
        "    except OSError as e:\n"
        "        print(name, e.errno)\n"
        f"attempt('data', lambda: open({str(data)!r}).read())\n"
        f"attempt('listing', lambda: os.listdir({str(tmp_path)!r}))\n"
        f"attempt('write', lambda: open({str(tmp_path / 'new')!r}, 'w'))\n"
        "attempt('code', lambda: open(os.__file__).read(1))\n"
        "import mail_mcp.ocr\n"
        "print('import done')\n"
    )
    done = subprocess.run(
        [sys.executable, "-I", "-c", probe], capture_output=True, timeout=30, check=False
    )
    assert done.returncode == 0, done.stderr.decode()
    assert done.stdout.decode().splitlines() == [
        "data 13", "listing 13", "write 13", "code done", "import done",
    ]
    assert not (tmp_path / "new").exists()


@fenced_here
def test_a_reader_with_another_thread_is_not_fenced_and_reads_nothing():
    probe = (
        "import threading, time\n"
        "from mail_mcp.extract import _fence\n"
        "threading.Thread(target=time.sleep, args=(5,), daemon=True).start()\n"
        "_fence()\n"
        "print('fenced')\n"
    )
    done = subprocess.run(
        [sys.executable, "-I", "-c", probe], capture_output=True, timeout=30, check=False
    )
    assert done.returncode == extract.NOT_LOCKED_IN
    assert b"threads" in done.stderr
    assert b"fenced" not in done.stdout


def _machine() -> str:
    machine = platform.machine().lower()
    return {"amd64": "x86_64", "arm64": "aarch64"}.get(machine, machine)


locked_in_here = pytest.mark.skipif(
    not sys.platform.startswith("linux") or _machine() not in extract._DENIED_CALLS,
    reason="the seccomp filter is for Linux on x86_64 and aarch64",
)


@locked_in_here
def test_a_reader_shut_in_has_no_network_no_program_and_no_process():
    probe = (
        "import os, socket, subprocess, threading\n"
        "from mail_mcp.extract import _lock_in\n"
        "go = threading.Event()\n"
        "early = []\n"
        "def before():\n"
        "    go.wait()\n"
        "    try:\n"
        "        socket.socket(); early.append('open')\n"
        "    except OSError as e:\n"
        "        early.append(e.errno)\n"
        "started = threading.Thread(target=before)\n"
        "started.start()\n"
        "_lock_in()\n"
        "go.set(); started.join()\n"
        "def attempt(name, call):\n"
        "    try:\n"
        "        call(); print(name, 'done')\n"
        "    except OSError as e:\n"
        "        print(name, e.errno)\n"
        "attempt('inet', lambda: socket.socket(socket.AF_INET, socket.SOCK_STREAM))\n"
        "attempt('inet6', lambda: socket.socket(socket.AF_INET6, socket.SOCK_DGRAM))\n"
        "attempt('unix', lambda: socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))\n"
        "attempt('pair', socket.socketpair)\n"
        "def fork():\n"
        "    if os.fork() == 0:\n"
        "        os._exit(0)\n"
        "attempt('fork', fork)\n"
        "attempt('program', lambda: subprocess.run(['/bin/true'], check=False))\n"
        "ran = []\n"
        "thread = threading.Thread(target=lambda: ran.append(1))\n"
        "thread.start(); thread.join()\n"
        "print('thread', ran)\n"
        "print('early', early)\n"
    )
    done = subprocess.run(
        [sys.executable, "-I", "-c", probe], capture_output=True, timeout=30, check=False
    )
    assert done.returncode == 0, done.stderr.decode()
    lines = done.stdout.decode().splitlines()
    refused = "1"  # EPERM
    assert lines == [
        f"inet {refused}",
        f"inet6 {refused}",
        f"unix {refused}",
        f"pair {refused}",
        f"fork {refused}",
        f"program {refused}",
        "thread [1]",  # threads still start (pdfium, Tesseract)
        f"early [{refused}]",  # a thread already running is shut in too
    ]


@locked_in_here
def test_the_reader_reads_files_once_shut_in():
    assert "Zanzibar" in text_of("pdf", make_pdf("Zanzibar"))


@pytest.mark.parametrize("machine", sorted(extract._DENIED_CALLS))
def test_the_filter_checks_the_architecture_then_refuses_each_call(machine):
    arch, denied, clone, clone3, _ = extract._DENIED_CALLS[machine]
    program = extract._seccomp_program(machine)
    load, jeq, ret = 0x20, 0x15, 0x06
    assert program[:3] == [(load, 0, 0, 4), (jeq, 1, 0, arch), (ret, 0, 0, 0x80000000)]
    assert program[-1] == (ret, 0, 0, 0x7FFF0000)
    for index, (code, jt, jf, _k) in enumerate(program):
        if code & 0x07 == 0x05:  # a jump lands inside the program
            assert index + 1 + max(jt, jf) < len(program)
    compared = {k for code, _, _, k in program if code == jeq}
    assert denied | {clone, clone3, arch} <= compared
    assert len(program) < 4096  # BPF_MAXINSNS


def _run_filter(program, *, arch, nr, arg0=0):
    """A small interpreter of the instructions the filter uses."""
    data = {0: nr, 4: arch, 16: arg0 & 0xFFFFFFFF}
    accumulator, pc = 0, 0
    while True:
        code, jt, jf, k = program[pc]
        if code == 0x20:
            accumulator, pc = data[k], pc + 1
        elif code == 0x06:
            return k
        else:
            test = {
                0x15: accumulator == k,
                0x35: accumulator >= k,
                0x45: bool(accumulator & k),
            }[code]
            pc += 1 + (jt if test else jf)


@pytest.mark.parametrize("machine", sorted(extract._DENIED_CALLS))
def test_the_filter_answers_each_kind_of_call(machine):
    arch, denied, clone, clone3, _ = extract._DENIED_CALLS[machine]
    program = extract._seccomp_program(machine)
    allow, eperm, enosys = 0x7FFF0000, 0x00050001, 0x00050026
    for number in denied:
        assert _run_filter(program, arch=arch, nr=number) == eperm
    assert _run_filter(program, arch=arch, nr=0) == allow  # read, io_setup
    assert _run_filter(program, arch=arch, nr=63) == allow  # uname, read
    assert _run_filter(program, arch=arch, nr=clone3) == enosys
    assert _run_filter(program, arch=arch, nr=clone, arg0=0x003D0F00) == allow  # a thread
    assert _run_filter(program, arch=arch, nr=clone, arg0=0x01200011) == eperm  # fork()
    assert _run_filter(program, arch=arch, nr=0x40000000 | 41) == eperm  # x32
    assert _run_filter(program, arch=0x40000003, nr=102) == 0x80000000  # i386: killed


def test_a_reader_that_cannot_shut_itself_in_reads_nothing(monkeypatch, caplog):
    class Reader:
        pid = 2**22 + 1  # nobody
        returncode = extract.NOT_LOCKED_IN

        def __init__(self, *args, **kwargs):
            pass

        def communicate(self, data=None, timeout=None):
            return b"text", b"mail-mcp-extract: cannot shut the reader in: no filter"

    monkeypatch.setattr(extract.subprocess, "Popen", Reader)
    monkeypatch.setattr(extract, "_warned_not_locked_in", False)
    with caplog.at_level("WARNING", logger=extract.logger.name):
        first = extract._sandboxed("pdf", b"%PDF", 1000)
        second = extract._sandboxed("pdf", b"%PDF", 1000)
    assert first.failed and second.failed
    assert first.text == "" == second.text
    warnings = [r for r in caplog.records if "seccomp" in r.getMessage()]
    assert len(warnings) == 1  # said once, not for every file


def test_what_a_reader_started_dies_with_it():
    started = subprocess.Popen(
        [sys.executable, "-I", "-c",
         "import subprocess, sys\n"
         "child = subprocess.Popen(['sleep', '60'])\n"
         "print(child.pid, flush=True)\n"
         "child.wait()\n"],
        stdout=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        grandchild = int(started.stdout.readline())
        extract._kill_group(started)
        started.wait(timeout=10)
        for _ in range(50):
            try:
                with open(f"/proc/{grandchild}/stat") as stat:
                    state = stat.read().rsplit(")", 1)[1].split()[0]
            except FileNotFoundError:
                state = "gone"
            if state in ("gone", "Z", "X"):
                break
            time.sleep(0.1)
        assert state in ("gone", "Z", "X")
    finally:
        started.kill()
        started.stdout.close()


# --- BODYSTRUCTURE ------------------------------------------------------------------


def test_a_bodystructure_reply_is_parsed_with_its_literals():
    data = [
        (
            b'1 (UID 7 BODYSTRUCTURE ((("TEXT" "PLAIN" ("CHARSET" "utf-8") NIL NIL "7BIT" 3 1 '
            b'NIL NIL NIL NIL)("TEXT" "HTML" ("CHARSET" "utf-8") NIL NIL "7BIT" 9 1 NIL NIL NIL '
            b'NIL) "ALTERNATIVE" ("BOUNDARY" "a") NIL NIL NIL)("APPLICATION" "PDF" ("NAME" {10}',
            "naïve.pdf".encode(),
        ),
        b') NIL NIL "BASE64" 1200 NIL ("ATTACHMENT" NIL) NIL NIL)("TEXT" "CSV" NIL NIL NIL '
        b"\"BASE64\" 80 2 NIL (\"ATTACHMENT\" (\"FILENAME*\" \"utf-8''r%C3%A9sum%C3%A9.csv\")) "
        b'NIL NIL)("MESSAGE" "RFC822" NIL NIL NIL "7BIT" 500 NIL ("TEXT" "PLAIN" NIL NIL NIL '
        b'"7BIT" 3 1 NIL ("ATTACHMENT" ("FILENAME" "inner.txt")) NIL NIL) 5 NIL '
        b'("ATTACHMENT" ("FILENAME" "fwd.eml")) NIL NIL) "MIXED" ("BOUNDARY" "b") NIL NIL NIL))',
    ]
    [entry] = bodystructure.parse_fetch(data)
    assert entry["UID"] == b"7"
    parts = bodystructure.leaf_parts(entry["BODYSTRUCTURE"])
    assert [(p.section, p.content_type, p.filename) for p in parts] == [
        ("1.1", "text/plain", ""),
        ("1.2", "text/html", ""),
        ("2", "application/pdf", "naïve.pdf"),
        ("3", "text/csv", "résumé.csv"),
        ("4", "message/rfc822", "fwd.eml"),  # not looked into
    ]
    assert parts[2].encoding == "base64" and parts[2].size == 1200


def test_a_single_part_message_is_section_1():
    [entry] = bodystructure.parse_fetch(
        [b'1 (UID 3 BODYSTRUCTURE ("TEXT" "PLAIN" NIL NIL NIL "7BIT" 3 1 NIL NIL NIL NIL))']
    )
    assert [p.section for p in bodystructure.leaf_parts(entry["BODYSTRUCTURE"])] == ["1"]


def test_cut_base64_still_decodes():
    import base64

    encoded = base64.encodebytes(b"Bonjour Versailles " * 20)
    assert bodystructure.decode_transfer(encoded[:101], "base64").startswith(b"Bonjour")
    assert bodystructure.decode_transfer(b"=C3=A9t=C3=A9", "quoted-printable") == "été".encode()


# --- in the index -------------------------------------------------------------------


def _mail(attachments: list[tuple[bytes, str, str, str]], body: str = "Voir pièces jointes.") -> bytes:
    message = EmailMessage()
    message["Subject"] = "Documents"
    message["From"] = "Carol <carol@example.test>"
    message["To"] = "ada@example.test"
    message["Date"] = "Wed, 23 Sep 2026 08:00:00 +0000"
    message["Message-ID"] = "<docs@example.test>"
    message.set_content(body)
    for data, maintype, subtype, filename in attachments:
        message.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename)
    return message.as_bytes()


FILES = [
    (b"Ville;Pays\nVersailles;France\n", "text", "csv", "villes.csv"),
    (make_pdf("Facture Zanzibar 2026"), "application", "pdf", "facture.pdf"),
    (make_docx("Kilimandjaro"), "application",
     "vnd.openxmlformats-officedocument.wordprocessingml.document", "notes.docx"),
    (b"MZ\x90\x00 Tombouctou", "application", "octet-stream", "setup.exe"),
    (b"#!/bin/sh\necho Tombouctou\n", "text", "plain", "run.sh"),
]


@pytest.fixture
def index(tmp_path):
    return MailIndex(tmp_path / "index.enc", [os.urandom(32)])


@pytest.fixture
def box(account):
    return replace(account, index=True, index_attachments=True)


def _found(index, box, word) -> list[int]:
    return sorted(hit.uid for hit in index.search(word, [box.account_id])[0])


async def test_attached_files_are_indexed_when_asked(index, box, imap_server):
    uid = imap_server.state.folders["INBOX"].add(_mail(FILES), set())
    await Indexer(index, lambda: [box]).run_once()
    assert _found(index, box, "versailles") == [uid]
    assert _found(index, box, "zanzibar") == [uid]
    assert _found(index, box, "kilimandjaro") == [uid]
    assert _found(index, box, "tombouctou") == []  # the program and the script
    [hit], _ = index.search("zanzibar", [box.account_id])
    assert hit.excerpt_from == "attachment"
    assert "**Zanzibar**" in hit.excerpt


async def test_files_in_junk_are_never_read(index, box, imap_server):
    from fake_imap import Mailbox

    imap_server.state.folders["Junk"] = Mailbox("Junk", "\\HasNoChildren \\Junk")
    uid = imap_server.state.folders["Junk"].add(_mail(FILES), set())
    await Indexer(index, lambda: [box]).run_once()
    found = [hit.uid for hit in index.search("zanzibar", [box.account_id], scope="junk")[0]]
    assert found == []
    named = [hit.uid for hit in index.search("facture", [box.account_id], scope="junk")[0]]
    assert named == [uid]  # facture.pdf, by name
    specs = [spec for folder, _, spec in imap_server.state.fetches if folder == "Junk"]
    assert specs and not any("BODYSTRUCTURE" in spec for spec in specs)


async def test_without_the_option_only_their_names_are(index, box, imap_server):
    imap_server.state.folders["INBOX"].add(_mail(FILES), set())
    plain = replace(box, index_attachments=False)
    await Indexer(index, lambda: [plain]).run_once()
    assert _found(index, plain, "zanzibar") == []
    assert _found(index, plain, "facture") != []  # facture.pdf, by name


async def test_turning_the_option_on_reads_the_mailbox_again(index, box, imap_server):
    uid = imap_server.state.folders["INBOX"].add(_mail(FILES), set())
    boxes = [replace(box, index_attachments=False)]
    indexer = Indexer(index, lambda: boxes)
    await indexer.run_once()
    assert _found(index, box, "zanzibar") == []
    boxes[0] = box
    await indexer.run_once()
    assert _found(index, box, "zanzibar") == [uid]


async def test_in_a_large_message_only_the_files_to_read_are_fetched(
    index, box, imap_server, monkeypatch
):
    monkeypatch.setattr(fulltext, "FETCH_BYTES", 4096)
    photo = os.urandom(60_000)
    files = [(photo, "image", "jpeg", "photo.jpg"), *FILES]
    uid = imap_server.state.folders["INBOX"].add(_mail(files), set())
    await Indexer(index, lambda: [box]).run_once()

    assert _found(index, box, "zanzibar") == [uid]
    assert _found(index, box, "versailles") == [uid]
    assert _found(index, box, "tombouctou") == []
    specs = [spec for _, _, spec in imap_server.state.fetches]
    assert any("BODYSTRUCTURE" in spec for spec in specs)
    [parts] = [spec for spec in specs if "BODY.PEEK[3]" in spec]
    # Section 2 is the photo, 6 the program, 7 the script: never downloaded.
    for section in ("[2]", "[6]", "[7]"):
        assert f"BODY.PEEK{section}" not in parts
    assert f"BODY.PEEK[3]<0.{fulltext.TEXT_PART_BYTES}>" in parts  # the CSV, from its start
    assert "BODY.PEEK[4]" in parts and "BODY.PEEK[4]<" not in parts  # the PDF, whole


async def test_files_over_the_size_limit_are_not_fetched(index, box, imap_server, monkeypatch):
    monkeypatch.setattr(fulltext, "FETCH_BYTES", 4096)
    monkeypatch.setattr(fulltext, "DOCUMENT_BYTES", 100)
    imap_server.state.folders["INBOX"].add(_mail([(os.urandom(20_000), "image", "png", "a.png"),
                                                   *FILES[:2]]), set())
    await Indexer(index, lambda: [box]).run_once()
    assert _found(index, box, "zanzibar") == []
    assert _found(index, box, "versailles") != []
    parts = next(spec for _, _, spec in imap_server.state.fetches if "BODY.PEEK[3]" in spec)
    assert "BODY.PEEK[4]" not in parts


async def test_the_tool_labels_an_excerpt_from_an_attachment(
    index, box, imap_server, monkeypatch
):
    imap_server.state.folders["INBOX"].add(_mail(FILES), set())
    await Indexer(index, lambda: [box]).run_once()
    monkeypatch.setattr(server, "_MULTITENANT", False)
    monkeypatch.setattr(server, "_ENV_ACCOUNTS", AccountSet([box], box.account_id))
    monkeypatch.setattr(server, "INDEX", index)
    out = await server.search_fulltext(query="zanzibar")
    assert "Excerpt (attachment): <<<untrusted-content>>>" in out
    accounts = await server.list_accounts()
    assert "indexed (search_fulltext, attachments too)" in accounts


# --- reading several files at once ----------------------------------------------------


def _slow_reader(monkeypatch, delay: float = 0.05):
    """Replace the reader process by a sleep, and count the readers running at once."""
    import threading
    import time

    state = {"running": 0, "most": 0, "calls": 0}
    lock = threading.Lock()

    def fake(kind, data, max_chars, *, ocr=False):
        with lock:
            state["running"] += 1
            state["calls"] += 1
            state["most"] = max(state["most"], state["running"])
        time.sleep(delay)
        with lock:
            state["running"] -= 1
        return extract.Reading(data.decode()[8:][:max_chars])

    monkeypatch.setattr(extract, "_sandboxed", fake)
    return state


def _pdf_file(text: str) -> extract.File:
    return ("pdf", f"{text}.pdf", b"%PDF-1.4" + text.encode(), "", "application/pdf")


@pytest.mark.parametrize("workers", [2, 4])
def test_at_most_the_allowed_number_of_files_are_read_at_once(monkeypatch, workers):
    state = _slow_reader(monkeypatch)
    messages = [[_pdf_file(f"m{i}f{j}") for j in range(3)] for i in range(4)]
    texts = extract.read_many(messages, 50_000, workers)
    assert state["most"] == workers
    assert texts[2] == "m2f0\n\nm2f1\n\nm2f2"


def test_one_worker_reads_one_file_at_a_time(monkeypatch):
    state = _slow_reader(monkeypatch, delay=0.01)
    extract.read_many([[_pdf_file(f"f{j}") for j in range(3)] for _ in range(2)], 50_000)
    assert state["most"] == 1


def test_reading_in_parallel_gives_the_same_text(monkeypatch):
    messages = [
        [(kind, f"f{n}", data, "", "") for n, (kind, data) in enumerate(files)]
        for files in (
            [("text", b"Versailles " * 10), ("docx", make_docx("Kilimandjaro"))],
            [("pdf", make_pdf("Zanzibar")), ("text", b"MZ\x90\x00 programme")],
            [("text", b"a" * 30), ("text", b"b" * 30), ("text", b"c" * 30)],
        )
    ]
    alone = extract.read_many(messages, 40)
    assert extract.read_many(messages, 40, workers=4) == alone
    assert alone == [extract.files_text(files, 40) for files in messages]
    assert alone[2] == "a" * 30 + "\n\n" + "b" * 8


def test_files_past_the_budget_are_not_read_by_a_single_worker(monkeypatch):
    state = _slow_reader(monkeypatch, delay=0)
    texts = extract.read_many([[_pdf_file("x" * 40), _pdf_file("y" * 40)]], 30)
    assert texts == ["x" * 30]
    assert state["calls"] == 1


def test_a_file_that_fails_does_not_lose_the_others(monkeypatch):
    real = extract.read_file

    def flaky(kind, data, **kw):
        if b"boom" in data:
            raise RuntimeError("parser crash")
        return real(kind, data, **kw)

    monkeypatch.setattr(extract, "read_file", flaky)
    files = [("text", "a.txt", b"boom", "", ""), ("text", "b.txt", b"Versailles", "", "")]
    assert extract.read_many([files], 1000, workers=2) == ["Versailles"]
    assert extract.files_text(files, 1000) == "Versailles"
    [(text, counts)] = extract.read_counted([files], 1000)
    assert (text, counts.files, counts.failed) == ("Versailles", 1, 1)


async def test_the_indexer_reads_files_with_its_workers(index, box, imap_server, monkeypatch):
    seen: list[int] = []
    real = extract.read_counted

    def spy(messages, max_chars, workers=1, *, ocr=False):
        seen.append(workers)
        return real(messages, max_chars, workers, ocr=ocr)

    monkeypatch.setattr(extract, "read_counted", spy)
    uid = imap_server.state.folders["INBOX"].add(_mail(FILES), set())
    await Indexer(index, lambda: [box], workers=3).run_once()
    assert seen == [3]
    assert _found(index, box, "zanzibar") == [uid]
    assert _found(index, box, "tombouctou") == []


@pytest.mark.parametrize(
    ("value", "expected"),
    [("", 1), ("4", 4), ("0", 1), ("-2", 1), ("99", 16), ("deux", 1), (" 2 ", 2)],
)
def test_mail_index_workers(monkeypatch, value, expected):
    monkeypatch.setenv("MAIL_INDEX_WORKERS", value)
    assert server._index_workers(fulltext.DEFAULT_WORKERS, fulltext.MAX_WORKERS) == expected


def test_the_indexer_keeps_its_workers_in_range(index):
    assert Indexer(index, list, workers=0).workers == 1
    assert Indexer(index, list, workers=64).workers == fulltext.MAX_WORKERS


def test_a_reader_that_cannot_be_stopped_is_reported_once(monkeypatch, caplog):
    class Running:
        pid = 2**22 + 1

        def poll(self):
            return None

    def refused(pid, sig):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(extract.os, "killpg", refused)
    monkeypatch.setattr(extract, "_warned_not_killed", False)
    with caplog.at_level("WARNING", logger=extract.logger.name):
        extract._kill_group(Running())
        extract._kill_group(Running())
    assert [r.getMessage() for r in caplog.records if "KILL" in r.getMessage()] == [
        "Could not stop an attachment reader out of time: a gateway run as root "
        "needs the KILL capability (cap_add: KILL). Its CPU limit ends it."
    ]
