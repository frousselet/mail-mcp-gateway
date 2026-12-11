"""A tiny ManageSieve server (RFC 5804), just complete enough for SieveClient.

It listens on 127.0.0.1 with a self-signed certificate made for the run, and
speaks STARTTLS (or implicit TLS), AUTHENTICATE PLAIN, LISTSCRIPTS, GETSCRIPT,
CHECKSCRIPT, PUTSCRIPT, SETACTIVE, DELETESCRIPT and LOGOUT. Every command line
it receives is kept in ``state.commands``, so a test can check what was sent
and, above all, what was not.
"""

from __future__ import annotations

import base64
import datetime
import re
import socket
import socketserver
import ssl
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

_CERT_DIR = Path(tempfile.mkdtemp(prefix="fake-sieve-"))


def _certificate() -> tuple[str, str]:
    cert_path, key_path = _CERT_DIR / "cert.pem", _CERT_DIR / "key.pem"
    if cert_path.exists():
        return str(cert_path), str(key_path)
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return str(cert_path), str(key_path)


@dataclass
class FakeSieveState:
    username: str = "ada@example.test"
    password: str = "s3cret"
    scripts: dict[str, str] = field(default_factory=dict)
    active: str = ""
    starttls: bool = True  # offer STARTTLS
    implicit_tls: bool = False
    version: bool = True  # announce VERSION, and so CHECKSCRIPT (RFC 5804)
    commands: list[str] = field(default_factory=list)
    uploads: list[str] = field(default_factory=list)


def _quoted(value: str) -> bytes:
    return b'"' + value.replace("\\", "\\\\").replace('"', '\\"').encode() + b'"'


def _literal(value: str) -> bytes:
    data = value.encode()
    return b"{%d}\r\n" % len(data) + data


class _Handler(socketserver.StreamRequestHandler):
    # Each reply is written line by line: without TCP_NODELAY, Nagle holds
    # the next line until the client acknowledges the first one.
    disable_nagle_algorithm = True
    state: FakeSieveState
    context: ssl.SSLContext

    def setup(self) -> None:
        self.tls = False
        if self.server.state.implicit_tls:
            self.request = self.server.context.wrap_socket(self.request, server_side=True)
            self.tls = True
        super().setup()

    def send(self, data: bytes) -> None:
        self.wfile.write(data)
        self.wfile.flush()

    def capabilities(self) -> None:
        state = self.server.state
        lines = [
            b'"IMPLEMENTATION" "Fake Pigeonhole"',
            b'"SIEVE" "fileinto imap4flags vacation"',
            b'"SASL" "PLAIN"',
        ]
        if state.version:
            lines.append(b'"VERSION" "1.0"')
        if state.starttls and not self.tls:
            lines.append(b'"STARTTLS"')
        self.send(b"\r\n".join(lines) + b"\r\nOK \"ready\"\r\n")

    def payload(self, line: bytes) -> tuple[bytes, str]:
        """The line without its literal, and the literal's text."""
        match = re.search(rb"\{(\d+)\+?\}$", line)
        if not match:
            return line, ""
        data = self.rfile.read(int(match.group(1)))
        self.rfile.readline()
        return line[: match.start()].strip(), data.decode()

    def handle(self) -> None:
        state = self.server.state
        self.capabilities()
        authenticated = False
        while True:
            raw = self.rfile.readline()
            if not raw:
                return
            line = raw.rstrip(b"\r\n")
            head, body = self.payload(line)
            text = head.decode()
            state.commands.append(text)
            verb = text.split(" ", 1)[0].upper()
            args = re.findall(r'"((?:[^"\\]|\\.)*)"', text)
            if verb == "LOGOUT":
                self.send(b'OK "bye"\r\n')
                return
            if verb == "STARTTLS":
                self.send(b'OK "go"\r\n')
                self.wfile.flush()
                self.request = self.server.context.wrap_socket(self.request, server_side=True)
                self.tls = True
                self.rfile = self.request.makefile("rb")
                self.wfile = self.request.makefile("wb")
                self.capabilities()
                continue
            if verb == "AUTHENTICATE":
                decoded = base64.b64decode(args[1]).split(b"\0")
                if decoded[1:] == [state.username.encode(), state.password.encode()]:
                    authenticated = True
                    self.send(b"OK\r\n")
                else:
                    self.send(b'NO "Authentication failed."\r\n')
                continue
            if not authenticated:
                self.send(b'NO "Log in first."\r\n')
                continue
            if verb == "LISTSCRIPTS":
                out = b""
                for name in state.scripts:
                    out += _quoted(name) + (b" ACTIVE" if name == state.active else b"") + b"\r\n"
                self.send(out + b"OK\r\n")
            elif verb == "GETSCRIPT":
                if args[0] not in state.scripts:
                    self.send(b'NO (NONEXISTENT) "There is no script by that name"\r\n')
                else:
                    self.send(_literal(state.scripts[args[0]]) + b"\r\nOK\r\n")
            elif verb == "CHECKSCRIPT":
                self.send(self.check(body))
            elif verb == "PUTSCRIPT":
                answer = self.check(body)
                if answer.startswith(b"OK"):
                    state.scripts[args[0]] = body
                    state.uploads.append(args[0])
                self.send(answer)
            elif verb == "SETACTIVE":
                if args[0] and args[0] not in state.scripts:
                    self.send(b'NO (NONEXISTENT) "No such script"\r\n')
                else:
                    state.active = args[0]
                    self.send(b"OK\r\n")
            elif verb == "DELETESCRIPT":
                if args[0] == state.active:
                    self.send(b'NO (ACTIVE) "You may not delete an active script"\r\n')
                elif args[0] not in state.scripts:
                    self.send(b'NO (NONEXISTENT) "No such script"\r\n')
                else:
                    del state.scripts[args[0]]
                    self.send(b"OK\r\n")
            else:
                self.send(b'NO "Unknown command"\r\n')

    @staticmethod
    def check(script: str) -> bytes:
        if "BROKEN" in script:
            message = "line 1: error: unknown command 'BROKEN'."
            return b"NO " + _literal(message) + b"\r\n"
        return b"OK\r\n"


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class FakeSieveServer:
    def __init__(self, state: FakeSieveState | None = None):
        self.state = state or FakeSieveState()
        self.server = _Server(("127.0.0.1", 0), _Handler)
        self.server.state = self.state
        cert, key = _certificate()
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        self.server.context = context
        self.host, self.port = self.server.server_address
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.01},  # shutdown() waits up to one interval
            daemon=True,
        )

    def __enter__(self) -> FakeSieveServer:
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.server.shutdown()
        self.server.server_close()


def closed_port() -> int:
    """A port on 127.0.0.1 where nothing listens."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]
