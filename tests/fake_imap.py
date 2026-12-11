"""A tiny in-process IMAP server, just complete enough to drive ImapClient.

It speaks the subset the gateway uses (CAPABILITY, LOGIN, LIST, SELECT/EXAMINE,
STATUS, UID SEARCH/FETCH/STORE/MOVE/COPY, CREATE, APPEND, IDLE, LOGOUT) over plain
TCP on localhost, so the IMAP code path is exercised for real rather than mocked.
"""

from __future__ import annotations

import datetime
import email.utils
import re
import select
import socketserver
import threading
from email import message_from_bytes, policy
from email.message import EmailMessage, Message

CAPABILITIES = "IMAP4rev1 LITERAL+ UIDPLUS MOVE IDLE"


def _message(uid: int, subject: str, sender: str, to: str, date: str, body: str) -> bytes:
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = to
    message["Date"] = date
    message["Message-ID"] = f"<msg{uid}@example.test>"
    message.set_content(body)
    return message.as_bytes()


def _atom(value: str | None) -> bytes:
    """A string as IMAP sends it: quoted, or as a literal when it is not ASCII."""
    if value is None:
        return b"NIL"
    data = value.encode("utf-8")
    if data.isascii() and '"' not in value and "\\" not in value:
        return b'"' + data + b'"'
    return b"{%d}\r\n" % len(data) + data


def _payload(part: Message) -> bytes:
    payload = part.get_payload()
    if isinstance(payload, str):
        return payload.encode("utf-8", errors="surrogateescape")
    return b""


def body_structure(part: Message) -> bytes:
    """BODYSTRUCTURE of a parsed message (RFC 3501, 7.4.2), enough for the gateway."""
    if part.get_content_type() == "message/rfc822":
        inner = part.get_payload()[0]
        return (
            b'("MESSAGE" "RFC822" NIL NIL NIL "7BIT" %d NIL ' % len(inner.as_bytes())
            + body_structure(inner)
            + b" 1 NIL NIL NIL NIL)"
        )
    if part.is_multipart():
        children = b"".join(body_structure(child) for child in part.get_payload())
        return (
            b"(" + children + b" " + _atom(part.get_content_subtype().upper())
            + b' ("BOUNDARY" ' + _atom(part.get_boundary()) + b") NIL NIL NIL)"
        )
    params = []
    if part.get_param("charset"):
        params += [b'"CHARSET"', _atom(part.get_param("charset"))]
    filename = part.get_filename()
    if filename:
        params += [b'"NAME"', _atom(filename)]
    param_text = b"(" + b" ".join(params) + b")" if params else b"NIL"
    encoding = (part.get("Content-Transfer-Encoding") or "7BIT").upper()
    disposition = part.get_content_disposition()
    if disposition:
        disposition_text = b"(" + _atom(disposition.upper()) + (
            b' ("FILENAME" ' + _atom(filename) + b"))" if filename else b" NIL)"
        )
    else:
        disposition_text = b"NIL"
    payload = _payload(part)
    head = (
        b"(" + _atom(part.get_content_maintype().upper()) + b" "
        + _atom(part.get_content_subtype().upper()) + b" " + param_text
        + b" NIL NIL " + _atom(encoding) + b" %d" % len(payload)
    )
    if part.get_content_maintype() == "text":
        head += b" %d" % payload.count(b"\n")
    return head + b" NIL " + disposition_text + b" NIL NIL)"


def _address_list(message: Message, header: str) -> bytes:
    values = message.get_all(header) or []
    pairs = email.utils.getaddresses([str(value) for value in values])
    items = []
    for name, address in pairs:
        local, _, host = address.partition("@")
        if not local:
            continue
        items.append(b"(" + _atom(name or None) + b" NIL " + _atom(local) + b" "
                     + _atom(host or None) + b")")
    return b"(" + b"".join(items) + b")" if items else b"NIL"


def envelope(message: Message) -> bytes:
    """ENVELOPE of a parsed message (RFC 3501, 7.4.2)."""
    sender = _address_list(message, "Sender")
    from_ = _address_list(message, "From")
    reply_to = _address_list(message, "Reply-To")
    return b"(" + b" ".join([
        _atom(message.get("Date")), _atom(message.get("Subject")), from_,
        sender if sender != b"NIL" else from_, reply_to if reply_to != b"NIL" else from_,
        _address_list(message, "To"), _address_list(message, "Cc"),
        _address_list(message, "Bcc"), _atom(message.get("In-Reply-To")),
        _atom(message.get("Message-ID")),
    ]) + b")"


def internal_date(mailbox: Mailbox, uid: int, raw: bytes) -> datetime.datetime:
    """When the server received a message: set by the test, else its Date header."""
    if uid in mailbox.received:
        return mailbox.received[uid]
    parsed = message_from_bytes(raw, policy=policy.default)
    try:
        return email.utils.parsedate_to_datetime(str(parsed.get("Date")))
    except (TypeError, ValueError):
        return datetime.datetime(2026, 9, 22, 10, 0, tzinfo=datetime.UTC)


def section_of(message: Message, section: str) -> Message | None:
    """The part an IMAP section number names."""
    part = message
    for number in section.split("."):
        if not part.is_multipart():
            return part if number == "1" else None
        children = part.get_payload()
        index = int(number) - 1
        if not 0 <= index < len(children):
            return None
        part = children[index]
    return part


class Mailbox:
    def __init__(self, name: str, flags: str = "\\HasNoChildren"):
        self.name = name
        self.flags = flags
        self.messages: dict[int, tuple[bytes, set[str]]] = {}
        self.received: dict[int, datetime.datetime] = {}  # INTERNALDATE, when set
        self.next_uid = 1
        # A server renumbers a folder by changing this (RFC 3501, 2.3.1.1).
        self.uidvalidity = 1

    def add(
        self, raw: bytes, flags: set[str] | None = None,
        received: datetime.datetime | None = None,
    ) -> int:
        uid = self.next_uid
        self.next_uid += 1
        self.messages[uid] = (raw, flags or set())
        if received is not None:
            self.received[uid] = received
        return uid


class FakeIMAPState:
    """Server-side state, shared by every connection (one test mailbox set)."""

    def __init__(self) -> None:
        self.password = "s3cret"
        self.username = "ada@example.test"
        self.folders: dict[str, Mailbox] = {
            "INBOX": Mailbox("INBOX"),
            "Sent": Mailbox("Sent", "\\HasNoChildren \\Sent"),
            "Trash": Mailbox("Trash", "\\HasNoChildren \\Trash"),
            "Drafts": Mailbox("Drafts", "\\HasNoChildren \\Drafts"),
            # A non-ASCII folder, stored as modified UTF-7 like a real server.
            "Archives/&AMk-t&AOk- 2024": Mailbox("Archives/&AMk-t&AOk- 2024"),
        }
        self.appended: list[tuple[str, bytes]] = []
        # Every UID FETCH, as (folder, uid set, items), for tests that count them.
        self.fetches: list[tuple[str, str, str]] = []
        # Some servers send UID after the message literal rather than before.
        self.uid_after_literal = False
        # Tests downgrade this to exercise the fallbacks of older servers.
        self.capabilities = CAPABILITIES
        # Every command received, by name, for tests that count them.
        self.commands: list[str] = []
        # IDLE sessions under way, and how many were started in all.
        self.idling = 0
        self.idles = 0
        inbox = self.folders["INBOX"]
        inbox.add(
            _message(1, "Invoice #42", "Billing <billing@acme.test>",
                     "ada@example.test", "Mon, 21 Sep 2026 09:15:00 +0000",
                     "Please find invoice 42 attached."),
            {"\\Seen"},
        )
        inbox.add(
            _message(2, "Déjeuner jeudi ?", "Bob <bob@example.test>",
                     "ada@example.test", "Tue, 22 Sep 2026 11:30:00 +0000",
                     "On se voit jeudi midi ?"),
            set(),
        )
        inbox.add(
            _message(3, "Re: Invoice #42", "Billing <billing@acme.test>",
                     "ada@example.test", "Tue, 22 Sep 2026 14:00:00 +0000",
                     "Reminder about invoice 42."),
            set(),
        )


class _Handler(socketserver.StreamRequestHandler):
    # Each reply is written line by line: without TCP_NODELAY, Nagle holds
    # the next line until the client acknowledges the first one.
    disable_nagle_algorithm = True
    state: FakeIMAPState

    def handle(self) -> None:
        self.selected: Mailbox | None = None
        self.authenticated = False
        self._send(f"* OK [CAPABILITY {self.state.capabilities}] fake IMAP ready")
        while True:
            line = self.rfile.readline()
            if not line:
                return
            try:
                if not self._dispatch(line.decode("utf-8", errors="replace").strip()):
                    return
            except Exception as e:
                self._send(f"* BAD internal error: {e}")
                return

    # --- plumbing ---

    def _send(self, line: str) -> None:
        self.wfile.write(line.encode("utf-8") + b"\r\n")
        self.wfile.flush()

    def _send_bytes(self, payload: bytes) -> None:
        self.wfile.write(payload)
        self.wfile.flush()

    def _read_literal(self, size: int) -> bytes:
        data = self.rfile.read(size)
        self.rfile.readline()  # trailing CRLF
        return data

    @staticmethod
    def _unquote(value: str) -> str:
        value = value.strip()
        if value.startswith('"') and value.endswith('"'):
            return value[1:-1].replace('\\"', '"').replace("\\\\", "\\")
        return value

    def _folder(self, name: str) -> Mailbox | None:
        return self.state.folders.get(self._unquote(name))

    # --- command dispatch ---

    def _dispatch(self, line: str) -> bool:
        tag, _, rest = line.partition(" ")
        command, _, args = rest.partition(" ")
        command = command.upper()
        self.state.commands.append(command)

        if command == "CAPABILITY":
            self._send(f"* CAPABILITY {self.state.capabilities}")
            self._send(f"{tag} OK CAPABILITY completed")
        elif command == "LOGIN":
            user, _, password = args.partition(" ")
            if (
                self._unquote(user) == self.state.username
                and self._unquote(password) == self.state.password
            ):
                self.authenticated = True
                self._send(f"{tag} OK LOGIN completed")
            else:
                self._send(f"{tag} NO [AUTHENTICATIONFAILED] Invalid credentials")
        elif command == "LOGOUT":
            self._send("* BYE logging out")
            self._send(f"{tag} OK LOGOUT completed")
            return False
        elif command == "NOOP":
            self._send(f"{tag} OK NOOP completed")
        elif not self.authenticated:
            self._send(f"{tag} NO not authenticated")
        elif command == "LIST":
            for mailbox in self.state.folders.values():
                self._send(f'* LIST ({mailbox.flags}) "/" "{mailbox.name}"')
            self._send(f"{tag} OK LIST completed")
        elif command in ("SELECT", "EXAMINE"):
            mailbox = self._folder(args)
            if mailbox is None:
                self._send(f"{tag} NO no such mailbox")
            else:
                self.selected = mailbox
                self._send(f"* {len(mailbox.messages)} EXISTS")
                self._send("* 0 RECENT")
                self._send(f"* OK [UIDVALIDITY {mailbox.uidvalidity}] UIDs valid")
                self._send(f"* OK [UIDNEXT {mailbox.next_uid}] Predicted next UID")
                mode = "READ-ONLY" if command == "EXAMINE" else "READ-WRITE"
                self._send(f"{tag} OK [{mode}] {command} completed")
        elif command == "STATUS":
            name, _, _items = args.partition(" (")
            mailbox = self._folder(name)
            if mailbox is None:
                self._send(f"{tag} NO no such mailbox")
            else:
                unseen = sum(
                    1 for _, flags in mailbox.messages.values() if "\\Seen" not in flags
                )
                self._send(
                    f'* STATUS "{mailbox.name}" (MESSAGES {len(mailbox.messages)} '
                    f"UNSEEN {unseen} RECENT 0 UIDNEXT {mailbox.next_uid} "
                    f"UIDVALIDITY {mailbox.uidvalidity})"
                )
                self._send(f"{tag} OK STATUS completed")
        elif command == "CREATE":
            name = self._unquote(args)
            self.state.folders.setdefault(name, Mailbox(name))
            self._send(f"{tag} OK CREATE completed")
        elif command == "DELETE":
            name = self._unquote(args)
            mailbox = self.state.folders.get(name)
            if mailbox is None:
                self._send(f"{tag} NO [NONEXISTENT] no such mailbox")
            elif mailbox is self.selected:
                self._send(f"{tag} NO can't delete the selected mailbox")
            else:
                # Like a real server: whatever it holds goes with it.
                self.state.folders.pop(name, None)
                self._send(f"{tag} OK DELETE completed")
        elif command == "CLOSE":
            self.selected = None
            self._send(f"{tag} OK CLOSE completed")
        elif command == "EXPUNGE":
            # The folder-wide form: every \\Deleted message goes, whoever flagged it.
            mailbox = self.selected
            if mailbox is None:
                self._send(f"{tag} BAD no mailbox selected")
            else:
                for uid, (_, flags) in list(mailbox.messages.items()):
                    if "\\Deleted" in flags:
                        mailbox.messages.pop(uid, None)
                self._send(f"{tag} OK EXPUNGE completed")
        elif command == "APPEND":
            self._append(tag, args)
        elif command == "IDLE" and "IDLE" in self.state.capabilities.split():
            self._idle(tag)
        elif command == "UID":
            self._uid(tag, args)
        else:
            self._send(f"{tag} BAD unsupported command {command}")
        return True

    def _idle(self, tag: str) -> None:
        """Wait for DONE, telling the client when the selected folder grows."""
        mailbox = self.selected
        seen = len(mailbox.messages) if mailbox is not None else 0
        self._send("+ idling")
        self.state.idling += 1
        self.state.idles += 1
        try:
            while True:
                ready, _, _ = select.select([self.connection], [], [], 0.02)
                if ready:
                    line = self.rfile.readline()
                    if not line:
                        return
                    if line.strip().upper() == b"DONE":
                        self._send(f"{tag} OK IDLE terminated")
                        return
                    self._send(f"{tag} BAD expected DONE")
                    return
                if mailbox is not None and len(mailbox.messages) != seen:
                    seen = len(mailbox.messages)
                    self._send(f"* {seen} EXISTS")
        finally:
            self.state.idling -= 1

    def _append(self, tag: str, args: str) -> None:
        match = re.search(r"\{(\d+)\}$", args)
        if not match:
            self._send(f"{tag} BAD APPEND needs a literal")
            return
        name = self._unquote(args.split(" ")[0])
        self._send("+ Ready for literal data")
        payload = self._read_literal(int(match.group(1)))
        mailbox = self.state.folders.get(name)
        if mailbox is None:
            self._send(f"{tag} NO [TRYCREATE] no such mailbox")
            return
        flags = re.search(r"\(([^)]*)\)", args.split("{")[0])
        uid = mailbox.add(payload, set(flags.group(1).split()) if flags else set())
        self.state.appended.append((name, payload))
        self._send(f"{tag} OK [APPENDUID 1 {uid}] APPEND completed")

    def _uid(self, tag: str, args: str) -> None:
        sub, _, rest = args.partition(" ")
        sub = sub.upper()
        mailbox = self.selected
        if mailbox is None:
            self._send(f"{tag} BAD no mailbox selected")
            return

        if sub == "SEARCH":
            self._search(tag, rest, mailbox)
        elif sub == "FETCH":
            self._fetch(tag, rest, mailbox)
        elif sub == "STORE":
            uid_set, _, flag_args = rest.partition(" ")
            operation, _, flags = flag_args.partition(" ")
            wanted = set(flags.strip("()").split())
            for uid in self._uids(uid_set, mailbox):
                raw, current = mailbox.messages[uid]
                if operation.startswith("+"):
                    current |= wanted
                else:
                    current -= wanted
                mailbox.messages[uid] = (raw, current)
            self._send(f"{tag} OK STORE completed")
        elif sub == "MOVE":
            uid_set, _, destination = rest.partition(" ")
            target = self._folder(destination)
            if target is None:
                self._send(f"{tag} NO [TRYCREATE] no such mailbox")
                return
            for uid in self._uids(uid_set, mailbox):
                raw, flags = mailbox.messages.pop(uid)
                target.add(raw, flags)
            self._send(f"{tag} OK MOVE completed")
        elif sub == "COPY":
            uid_set, _, destination = rest.partition(" ")
            target = self._folder(destination)
            if target is None:
                self._send(f"{tag} NO [TRYCREATE] no such mailbox")
                return
            for uid in self._uids(uid_set, mailbox):
                raw, flags = mailbox.messages[uid]
                target.add(raw, set(flags))
            self._send(f"{tag} OK COPY completed")
        elif sub == "EXPUNGE" and "UIDPLUS" not in self.state.capabilities:
            self._send(f"{tag} BAD UID EXPUNGE needs UIDPLUS")
        elif sub == "EXPUNGE":
            for uid in self._uids(rest, mailbox):
                _, flags = mailbox.messages.get(uid, (b"", set()))
                if "\\Deleted" in flags:
                    mailbox.messages.pop(uid, None)
            self._send(f"{tag} OK EXPUNGE completed")
        else:
            self._send(f"{tag} BAD unsupported UID command {sub}")

    @staticmethod
    def _uids(uid_set: str, mailbox: Mailbox) -> list[int]:
        out: list[int] = []
        for part in uid_set.strip().split(","):
            if ":" in part:
                start, _, end = part.partition(":")
                last = mailbox.next_uid if end == "*" else int(end)
                out += [u for u in mailbox.messages if int(start) <= u <= last]
            elif part.isdigit() and int(part) in mailbox.messages:
                out.append(int(part))
        return out

    def _search(self, tag: str, rest: str, mailbox: Mailbox) -> None:
        tokens = rest
        if tokens.upper().startswith("CHARSET "):
            tokens = tokens.partition(" ")[2].partition(" ")[2]
        matches: list[int] = []
        by_uid = re.match(r"UID (\S+)", tokens)
        allowed = set(self._uids(by_uid.group(1), mailbox)) if by_uid else None
        for uid, (raw, flags) in mailbox.messages.items():
            if allowed is not None and uid not in allowed:
                continue
            text = raw.decode("utf-8", errors="replace")
            keep = True
            upper = tokens.upper()
            if "UNSEEN" in upper and "\\Seen" in flags:
                keep = False
            if "SEEN" in upper and "UNSEEN" not in upper and "\\Seen" not in flags:
                keep = False
            subject = re.search(r'SUBJECT "([^"]*)"', tokens)
            if subject and subject.group(1).lower() not in text.lower():
                keep = False
            sender = re.search(r'FROM "([^"]*)"', tokens)
            if sender and sender.group(1).lower() not in text.lower():
                keep = False
            since = re.search(r"SINCE (\d{1,2}-[A-Za-z]{3}-\d{4})", tokens)
            if since:
                day = datetime.datetime.strptime(since.group(1), "%d-%b-%Y").date()
                if internal_date(mailbox, uid, raw).date() < day:
                    keep = False
            if keep:
                matches.append(uid)
        self._send("* SEARCH " + " ".join(str(uid) for uid in sorted(matches)))
        self._send(f"{tag} OK SEARCH completed")

    def _fetch(self, tag: str, rest: str, mailbox: Mailbox) -> None:
        uid_set, _, spec = rest.partition(" ")
        spec_upper = spec.upper()
        self.state.fetches.append((mailbox.name, uid_set, spec))
        partial = re.search(r"BODY\.PEEK\[\]<0\.(\d+)>", spec, re.IGNORECASE)
        sections = re.findall(r"BODY\.PEEK\[([0-9.]+)\](?:<0\.(\d+)>)?", spec, re.IGNORECASE)
        for sequence, uid in enumerate(self._uids(uid_set, mailbox), start=1):
            raw, flags = mailbox.messages[uid]
            flag_text = " ".join(sorted(flags))
            if "ENVELOPE" in spec_upper:
                parsed = message_from_bytes(raw, policy=policy.default)
                stamp = internal_date(mailbox, uid, raw).strftime("%d-%b-%Y %H:%M:%S %z")
                self._send_bytes(
                    b"* %d FETCH (UID %d FLAGS (%s) INTERNALDATE \"%s\" RFC822.SIZE %d "
                    % (sequence, uid, flag_text.encode(), stamp.encode(), len(raw))
                    + b"ENVELOPE " + envelope(parsed)
                    + b" BODYSTRUCTURE " + body_structure(parsed) + b")\r\n"
                )
            elif "BODYSTRUCTURE" in spec_upper:
                parsed = message_from_bytes(raw, policy=policy.default)
                self._send_bytes(
                    b"* %d FETCH (UID %d BODYSTRUCTURE " % (sequence, uid)
                    + body_structure(parsed) + b")\r\n"
                )
            elif sections:
                parsed = message_from_bytes(raw, policy=policy.default)
                out = b"* %d FETCH (UID %d" % (sequence, uid)
                for section, limit in sections:
                    part = section_of(parsed, section)
                    content = _payload(part) if part is not None else b""
                    if limit:
                        content = content[: int(limit)]
                        out += b" BODY[%s]<0> {%d}\r\n" % (section.encode(), len(content))
                    else:
                        out += b" BODY[%s] {%d}\r\n" % (section.encode(), len(content))
                    out += content
                self._send_bytes(out + b")\r\n")
            elif partial:
                body = raw[: int(partial.group(1))]
                head = (
                    f"* {sequence} FETCH (RFC822.SIZE {len(raw)} FLAGS ({flag_text}) "
                    f'INTERNALDATE "22-Sep-2026 10:00:00 +0000" '
                )
                if self.state.uid_after_literal:
                    preamble = head + f"BODY[]<0> {{{len(body)}}}\r\n"
                    tail = f" UID {uid})\r\n"
                else:
                    preamble = head + f"UID {uid} BODY[]<0> {{{len(body)}}}\r\n"
                    tail = ")\r\n"
                self._send_bytes(preamble.encode() + body + tail.encode())
            elif "HEADER.FIELDS (DATE)" in spec_upper:
                # The dates the growth curve is drawn from: the Date line only.
                value = message_from_bytes(raw, policy=policy.compat32).get("Date")
                header = (f"Date: {value}\r\n\r\n" if value else "\r\n").encode()
                stamp = internal_date(mailbox, uid, raw).strftime("%d-%b-%Y %H:%M:%S %z")
                head = f'* {sequence} FETCH (INTERNALDATE "{stamp}" '
                literal = f"BODY[HEADER.FIELDS (DATE)] {{{len(header)}}}\r\n"
                if self.state.uid_after_literal:
                    self._send_bytes((head + literal).encode() + header + f" UID {uid})\r\n".encode())
                else:
                    self._send_bytes(
                        (head + f"UID {uid} " + literal).encode() + header + b")\r\n"
                    )
            elif "BODY.PEEK[HEADER]" in spec_upper:
                header_block = raw.split(b"\r\n\r\n")[0].split(b"\n\n")[0] + b"\r\n\r\n"
                preamble = (
                    f"* {sequence} FETCH (UID {uid} FLAGS ({flag_text}) "
                    f"RFC822.SIZE {len(raw)} BODY[HEADER] {{{len(header_block)}}}\r\n"
                )
                self._send_bytes(preamble.encode() + header_block + b")\r\n")
            elif "HEADER.FIELDS" in spec_upper:
                header_block = raw.split(b"\r\n\r\n")[0].split(b"\n\n")[0] + b"\r\n\r\n"
                preamble = (
                    f"* {sequence} FETCH (UID {uid} FLAGS ({flag_text}) "
                    f'INTERNALDATE "22-Sep-2026 10:00:00 +0000" '
                    f"RFC822.SIZE {len(raw)} "
                    f"BODY[HEADER.FIELDS (FROM TO CC SUBJECT DATE MESSAGE-ID "
                    f"IN-REPLY-TO REFERENCES LIST-UNSUBSCRIBE)] "
                    f"{{{len(header_block)}}}\r\n"
                )
                self._send_bytes(preamble.encode() + header_block + b")\r\n")
            else:
                preamble = f"* {sequence} FETCH (UID {uid} BODY[] {{{len(raw)}}}\r\n"
                self._send_bytes(preamble.encode() + raw + b")\r\n")
        self._send(f"{tag} OK FETCH completed")


class FakeIMAPServer:
    """Runs the fake server on a background thread; use as a context manager."""

    def __init__(self) -> None:
        self.state = FakeIMAPState()
        handler = type("BoundHandler", (_Handler,), {"state": self.state})
        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler)
        self.server.daemon_threads = True
        self.host, self.port = self.server.server_address[:2]
        self._thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.01},  # shutdown() waits up to one interval
            daemon=True,
        )

    def __enter__(self) -> FakeIMAPServer:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()
