"""Server-side mail filters: a ManageSieve client (RFC 5804) and its rules.

Sieve scripts (RFC 5228) run on the mail server as mail arrives: they file,
flag and sort it before any client sees it. ManageSieve is how a client reads
and writes them, on port 4190, with the mailbox's own login. Dovecot (and so
most hosted IMAP services built on it) speaks it; iCloud and Gmail do not.

What the agent may write is narrower than Sieve itself. A filter runs on every
message that arrives, without anyone looking, so a script that forwards mail
would leak all future mail to whoever a prompt injection named, and one that
discards mail would hide it for good. Scripts the agent writes may therefore
not use the actions that send or destroy mail: ``redirect``, ``vacation``,
``notify``, ``reject``, ``ereject`` and ``discard``. Those stay with the person,
in their webmail. Filing into Trash is the recoverable way to delete.

One connection per call: connect, STARTTLS (or implicit TLS), authenticate
with PLAIN, run the command, log out. Calls are rare and short, so nothing is
kept open.
"""

from __future__ import annotations

import base64
import bisect
import errno
import re
import socket
import ssl
from collections import Counter
from dataclasses import dataclass

from mail_mcp import netguard
from mail_mcp.accounts import AUTH_PASSWORD, SECURITY_SSL, MailAccount
from mail_mcp.i18n import tr
from mail_mcp.imap_client import ssl_context

DEFAULT_PORT = 4190
# The size of a script is the server's to limit: it answers PUTSCRIPT with
# NO (QUOTA/MAXSIZE) past its own limit (RFC 5804), 1 MiB by default in
# Dovecot. This only bounds what one answer may announce, against a server
# that would send without end.
LITERAL_LIMIT = 64 * 1024 * 1024
# Actions that send mail, hand it to a program or destroy it: never in a rule
# the agent writes. pipe, filter and execute are Dovecot's external programs;
# report is its abuse report extension.
FORBIDDEN_ACTIONS = (
    "redirect",
    "vacation",
    "notify",
    "report",
    "reject",
    "ereject",
    "discard",
    "pipe",
    "filter",
    "execute",
)
ACTION_MEANINGS = {
    "redirect": "forwards mail",
    "vacation": "sends automatic replies",
    "notify": "sends notifications",
    "report": "sends reports",
    "reject": "bounces mail to the sender",
    "ereject": "bounces mail to the sender",
    "discard": "deletes mail for good",
    "pipe": "hands mail to a program",
    "filter": "hands mail to a program",
    "execute": "runs a program",
}
_NAME_RE = re.compile(r"^[^\x00-\x1f\x7f\"\\/]{1,128}$")


class SieveError(RuntimeError):
    """A ManageSieve failure, with a message fit for the person or the agent."""

    def __init__(self, message: str, *, detail: str = ""):
        super().__init__(message)
        self.message = message
        self.detail = detail


@dataclass
class Script:
    name: str
    active: bool


# ---------------------------------------------------------------------------
# What a script may do
# ---------------------------------------------------------------------------


@dataclass
class _Token:
    kind: str  # word, tag, string, number or punct
    text: str
    line: int = 0  # where it starts, counted from 1
    start: int = 0  # where it starts and ends in the script, in characters
    end: int = 0


def _tokens(script: str) -> list[_Token]:
    """The tokens of a Sieve script (RFC 5228 section 8.1), comments left out.

    Strings keep their source text, quotes included, so two scripts compare
    equal only when their strings are the same byte for byte.
    """
    tokens: list[_Token] = []
    starts = [0] + [match.end() for match in re.finditer("\n", script)]
    i, n = 0, len(script)

    def add(kind: str, text: str, start: int, end: int | None = None) -> None:
        stop = start + len(text) if end is None else end
        tokens.append(_Token(kind, text, bisect.bisect_right(starts, start), start, stop))

    while i < n:
        c = script[i]
        if c.isspace():
            i += 1
        elif c == "#":
            end = script.find("\n", i)
            i = n if end < 0 else end + 1
        elif script.startswith("/*", i):
            end = script.find("*/", i + 2)
            i = n if end < 0 else end + 2
        elif c == '"':
            start = i
            i += 1
            while i < n and script[i] != '"':
                i += 2 if script[i] == "\\" else 1
            i += 1
            add("string", script[start:i], start)
        elif c == ":" and i + 1 < n and (script[i + 1].isalpha() or script[i + 1] == "_"):
            start = i
            i += 1
            while i < n and (script[i].isalnum() or script[i] == "_"):
                i += 1
            add("tag", script[start:i].lower(), start, i)
        elif c.isalpha() or c == "_":
            start = i
            while i < n and (script[i].isalnum() or script[i] == "_"):
                i += 1
            word = script[start:i].lower()
            if word == "text" and script[i : i + 1] == ":":
                # A multi-line string runs to a line holding a single dot.
                match = _TEXT_END.search(script, i)
                stop = n if match is None else match.end()
                add("string", script[start:stop], start)
                i = stop
                continue
            add("word", word, start, i)
        elif c.isdigit():
            start = i
            while i < n and script[i].isdigit():
                i += 1
            if i < n and script[i] in "KMGkmg":
                i += 1
            add("number", script[start:i].upper(), start, i)
        else:
            add("punct", c, i)
            i += 1
    return tokens


_TEXT_END = re.compile(r"\r?\n\.\r?\n")


def identifiers(script: str) -> list[str]:
    """The bare words of a Sieve script: commands and tests, never text.

    Comments, quoted strings and multi-line ``text:`` strings are skipped, so
    a word inside a string ("redirect" in a subject test) is not mistaken for
    a command, and tagged arguments (``:contains``) are left out.
    """
    return [token.text for token in _tokens(script) if token.kind == "word"]


def commands(script: str) -> list[str]:
    """The top-level commands of a script, each as one normalised line.

    An ``if`` with its ``elsif`` and ``else`` branches is one command, so a
    rule compares equal only with its conditions. Comments and line breaks do
    not count; strings do, exactly.
    """
    out: list[str] = []
    current: list[str] = []
    depth = 0
    tokens = _tokens(script)
    for index, token in enumerate(tokens):
        current.append(token.text)
        if token.kind != "punct":
            continue
        if token.text == "{":
            depth += 1
        elif token.text == "}":
            depth = max(0, depth - 1)
            following = tokens[index + 1] if index + 1 < len(tokens) else None
            if depth == 0 and not (
                following and following.kind == "word" and following.text in ("elsif", "else")
            ):
                out.append(" ".join(current))
                current = []
        elif token.text == ";" and depth == 0:
            out.append(" ".join(current))
            current = []
    if current:
        out.append(" ".join(current))
    return out


def _forbidden_in(command: str) -> list[str]:
    used = set(identifiers(command))
    return [action for action in FORBIDDEN_ACTIONS if action in used]


def refused_actions(script: str, previous: str = "") -> list[str]:
    """The actions a script uses that the agent may not set up.

    A rule that sends or destroys mail may stay only when ``previous`` (the
    version on the server) holds it unchanged, conditions included, so the
    agent can add its own rules next to the person's automatic reply without
    being able to touch it. A kept rule may not use variables (``${...}``):
    another command could then change where it sends.
    """
    kept = Counter(
        command for command in commands(previous) if _forbidden_in(command)
    )
    refused: set[str] = set()
    for command in commands(script):
        found = _forbidden_in(command)
        if not found:
            continue
        if kept[command] > 0 and "${" not in command:
            kept[command] -= 1
            continue
        refused.update(found)
    return [action for action in FORBIDDEN_ACTIONS if action in refused]


def check_name(name: str) -> str:
    name = (name or "").strip()
    if not _NAME_RE.match(name):
        raise SieveError(
            "A filter script needs a name of 1 to 128 characters, without quotes, "
            "slashes or control characters."
        )
    return name


# ---------------------------------------------------------------------------
# The protocol
# ---------------------------------------------------------------------------


def _quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _literal(value: str) -> bytes:
    data = value.encode("utf-8")
    return b"{%d+}\r\n" % len(data) + data


class _Reader:
    """Reads ManageSieve responses: lines, quoted strings and literals."""

    def __init__(self, sock: socket.socket):
        self.file = sock.makefile("rb")

    def line(self) -> bytes:
        raw = self.file.readline(64 * 1024 + 2)
        if not raw:
            raise SieveError(tr("The ManageSieve server closed the connection."))
        return raw.rstrip(b"\r\n")

    def response(self) -> tuple[str, str, list[str]]:
        """``(status, text, data lines)`` up to OK, NO or BYE.

        Data lines are kept decoded; a literal ``{n}`` is read whole and its
        text stands for the line that announced it.
        """
        data: list[str] = []
        while True:
            line = self.line()
            literal = re.search(rb"\{(\d+)\+?\}$", line)
            if literal:
                size = int(literal.group(1))
                if size > LITERAL_LIMIT:
                    raise SieveError(tr("The ManageSieve server sent more than a script can hold."))
                body = self.file.read(size)
                head = line[: literal.start()].strip()
                status = head.split(b" ", 1)[0].upper()
                if status in (b"OK", b"NO", b"BYE"):
                    self.line()  # the end of the response line
                    return status.decode(), body.decode("utf-8", "replace"), data
                data.append(body.decode("utf-8", "replace"))
                self.line()  # the CRLF that ends the literal's line
                continue
            word = line.split(b" ", 1)[0].upper()
            if word in (b"OK", b"NO", b"BYE"):
                return word.decode(), _text_of(line.decode("utf-8", "replace")), data
            data.append(line.decode("utf-8", "replace"))


def _text_of(line: str) -> str:
    """The human text of an OK/NO/BYE line: its quoted string, if any."""
    match = re.search(r'"((?:[^"\\]|\\.)*)"\s*$', line)
    if match:
        return re.sub(r"\\(.)", r"\1", match.group(1))
    return line.partition(" ")[2]


def _unquote(token: str) -> str:
    token = token.strip()
    if token.startswith('"') and token.endswith('"') and len(token) >= 2:
        return re.sub(r"\\(.)", r"\1", token[1:-1])
    return token


def _reason(error: OSError, timeout: float) -> str:
    """Why a connection failed, in a few words."""
    if isinstance(error, TimeoutError):
        return f"no answer within {timeout:.0f} s"
    if isinstance(error, ConnectionRefusedError):
        return "connection refused"
    if error.errno == errno.ENETUNREACH:
        return "network unreachable"
    if isinstance(error, socket.gaierror):
        return "the name does not resolve"
    return error.strerror or str(error) or type(error).__name__


class SieveClient:
    """One ManageSieve session for one mailbox, opened per call."""

    def __init__(self, account: MailAccount):
        self.account = account
        self.host = account.sieve_host or account.imap_host
        self.port = int(account.sieve_port or DEFAULT_PORT)
        self.sock: socket.socket | None = None
        self.reader: _Reader | None = None
        self.capabilities: dict[str, str] = {}

    # --- session ------------------------------------------------------------

    def __enter__(self) -> SieveClient:
        self.open()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def open(self) -> None:
        account = self.account
        if account.auth != AUTH_PASSWORD:
            raise SieveError(
                tr("Filters need a mailbox that signs in with a password; this one uses OAuth.")
            )
        try:
            sock = netguard.connect(self.host, self.port, timeout=account.timeout)
        except netguard.TargetError as e:
            raise SieveError(str(e)) from e
        except OSError as e:
            raise SieveError(
                tr(
                    "Cannot reach the ManageSieve server at {host}:{port} ({timeout}). This "
                    "mail service may not offer server-side filters (iCloud and Gmail do "
                    "not).",
                    host=self.host, port=self.port, timeout=_reason(e, account.timeout),
                ),
                detail=str(e),
            ) from e
        context = ssl_context(account.verify_ssl)
        try:
            if account.sieve_security == SECURITY_SSL:
                sock = context.wrap_socket(sock, server_hostname=self.host)
            self._attach(sock)
            self.capabilities = self._read_capabilities()
            if account.sieve_security != SECURITY_SSL:
                if "STARTTLS" not in self.capabilities:
                    raise SieveError(
                        tr(
                            "{host}:{port} offers no STARTTLS, so the password would travel "
                            "in clear. Nothing was sent.",
                            host=self.host, port=self.port
                        )
                    )
                self._command(b"STARTTLS")
                sock = context.wrap_socket(sock, server_hostname=self.host)
                self._attach(sock)
                self.capabilities = self._read_capabilities()
            self._authenticate()
        except (OSError, ssl.SSLError) as e:
            self.close()
            raise SieveError(
                tr(
                    "The ManageSieve connection to {host}:{port} failed.",
                    host=self.host, port=self.port
                ), detail=str(e)
            ) from e
        except SieveError:
            self.close()
            raise

    def close(self) -> None:
        if self.sock is not None:
            try:
                self.sock.sendall(b"LOGOUT\r\n")
            except OSError:
                pass
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None
        self.reader = None

    def _attach(self, sock: socket.socket) -> None:
        self.sock = sock
        self.reader = _Reader(sock)

    def _read_capabilities(self) -> dict[str, str]:
        status, text, lines = self.reader.response()
        if status != "OK":
            raise SieveError(tr("The ManageSieve server did not greet: {answer}", answer=text))
        capabilities: dict[str, str] = {}
        for line in lines:
            match = re.match(r'^\s*"([^"]+)"\s*(?:"((?:[^"\\]|\\.)*)")?', line)
            if match:
                capabilities[match.group(1).upper()] = match.group(2) or ""
        return capabilities

    def _send(self, data: bytes) -> None:
        assert self.sock is not None
        self.sock.sendall(data)

    def _command(self, line: bytes, *, payload: bytes = b"") -> tuple[str, str, list[str]]:
        self._send(line + payload + b"\r\n")
        status, text, data = self.reader.response()
        if status == "BYE":
            raise SieveError(tr("The ManageSieve server ended the session: {answer}", answer=text))
        return status, text, data

    def _authenticate(self) -> None:
        mechanisms = self.capabilities.get("SASL", "").upper().split()
        if "PLAIN" not in mechanisms:
            raise SieveError(tr("The ManageSieve server does not accept a password login (PLAIN)."))
        username = self.account.imap_username or self.account.address
        token = base64.b64encode(
            b"\0" + username.encode() + b"\0" + self.account.secret.encode()
        ).decode()
        status, text, _ = self._command(f'AUTHENTICATE "PLAIN" "{token}"'.encode())
        if status != "OK":
            raise SieveError(
                tr("ManageSieve login rejected for {username}.", username=username),
                detail=text,
            )

    # --- commands -----------------------------------------------------------

    def list_scripts(self) -> list[Script]:
        status, text, lines = self._command(b"LISTSCRIPTS")
        if status != "OK":
            raise SieveError(f"The server would not list the filters: {text}")
        scripts = []
        for line in lines:
            match = re.match(r'^\s*("(?:[^"\\]|\\.)*")(\s+ACTIVE)?\s*$', line, re.IGNORECASE)
            if match:
                scripts.append(Script(_unquote(match.group(1)), bool(match.group(2))))
            elif line.strip():
                # A name sent as a literal arrives as its own data line.
                scripts.append(Script(line.strip(), False))
        return scripts

    def get_script(self, name: str) -> str:
        status, text, data = self._command(b"GETSCRIPT " + _quote(name).encode())
        if status != "OK":
            raise SieveError(f"No filter script named {name!r}: {text}")
        return data[0] if data else ""

    def check_script(self, script: str) -> str | None:
        """"" when the server accepts the script, else its complaint.

        None when the server cannot check a script without saving it: only
        servers that announce VERSION (RFC 5804) know CHECKSCRIPT. PUTSCRIPT
        checks the script anyway, and saves nothing when it fails.
        """
        if not self.capabilities.get("VERSION"):
            return None
        status, text, _ = self._command(b"CHECKSCRIPT ", payload=_literal(script))
        return "" if status == "OK" else (text or "The server refused the script.")

    def put_script(self, name: str, script: str) -> None:
        status, text, _ = self._command(
            b"PUTSCRIPT " + _quote(name).encode() + b" ", payload=_literal(script)
        )
        if status != "OK":
            raise SieveError(f"The server refused the script: {text}")

    def set_active(self, name: str) -> None:
        status, text, _ = self._command(b"SETACTIVE " + _quote(name).encode())
        if status != "OK":
            raise SieveError(f"The server would not turn {name!r} on: {text}")

    def delete_script(self, name: str) -> None:
        status, text, _ = self._command(b"DELETESCRIPT " + _quote(name).encode())
        if status != "OK":
            raise SieveError(f"The server would not delete {name!r}: {text}")
