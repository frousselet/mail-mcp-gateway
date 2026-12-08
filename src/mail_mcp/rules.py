"""Rules the gateway applies itself to new mail, written in Sieve (RFC 5228).

Many mail services run no filters a client can write (iCloud, Gmail), and the
others each have their own. So the gateway can sort mail itself: it watches
the inbox and, as soon as a message arrives, runs the mailbox's rules on it
and carries out what they decide with IMAP (move, copy, flag).

The language is a subset of Sieve, so a script written here also reads as
Sieve anywhere else:

- ``require``, ``if`` / ``elsif`` / ``else``, ``stop``;
- ``keep`` and ``fileinto``, with ``:copy`` (RFC 3894), ``:create``
  (RFC 5490) and ``:flags`` (RFC 5232);
- ``addflag``, ``setflag``, ``removeflag`` (RFC 5232);
- the tests ``address``, ``header``, ``exists``, ``size``, ``allof``,
  ``anyof``, ``not``, ``true``, ``false`` and ``mailboxexists`` (RFC 5490),
  with ``:is``, ``:contains`` and ``:matches``, and the comparators
  ``i;ascii-casemap`` (the default), ``i;octet`` and ``i;unicode-casemap``.

What needs the mail server's delivery is not there: the gateway sees a message
once it is already in the inbox, so it has no envelope, cannot bounce it and
sends nothing. Rules that forward, answer, bounce or delete for good
(``redirect``, ``vacation``, ``reject``, ``discard``...) are refused with the
reason, as are the extensions this module does not implement.

Running a script decides; it does not touch the mailbox. :func:`evaluate`
returns a :class:`Decision` (where the message goes, with which flags) that
the watcher (:mod:`mail_mcp.watch`) carries out.
"""

from __future__ import annotations

import email
import email.policy
import re
from dataclasses import dataclass, field
from email.header import decode_header, make_header
from email.utils import getaddresses

from mail_mcp.sieve import ACTION_MEANINGS, _Token, _tokens

MAX_RULES_BYTES = 64 * 1024
MAX_VALUE_CHARS = 16 * 1024  # of one header, for matching
MAX_NESTING = 32

SUPPORTED_EXTENSIONS = frozenset(
    {
        "fileinto",
        "imap4flags",
        "copy",
        "mailbox",
        "comparator-i;octet",
        "comparator-i;ascii-casemap",
        "comparator-i;unicode-casemap",
    }
)

# Extensions known to exist but not run here, with the reason.
_NOT_HERE = {
    "envelope": (
        "the gateway sees mail once it is in the inbox, so it has no envelope. "
        'Test the headers instead: address :is "to" ..., header :contains '
        '"delivered-to" ...'
    ),
    "body": "the gateway reads only the headers of new mail, not its body.",
    "regex": "regular expressions are not supported. Use :matches with * and ?.",
    "relational": ":count and :value are not supported.",
    "variables": "variables are not supported.",
    "subaddress": ":user and :detail are not supported. Use :matches \"*+tag@*\".",
    "date": "date tests are not supported.",
    "index": "header indexes are not supported.",
    "editheader": "the gateway does not rewrite messages.",
    "duplicate": "duplicate tracking is not supported.",
    "spamtest": "spam scores are not supported. Test the spam header with header :contains.",
    "spamtestplus": "spam scores are not supported. Test the spam header with header :contains.",
    "virustest": "virus scores are not supported.",
    "include": "scripts cannot include other scripts.",
    "environment": "environment tests are not supported.",
    "ihave": "ihave is not supported.",
    "foreverypart": "MIME parts are not read: the gateway reads only the headers.",
    "mime": "MIME parts are not read: the gateway reads only the headers.",
    "extracttext": "MIME parts are not read: the gateway reads only the headers.",
    "enclose": "the gateway does not rewrite messages.",
    "replace": "the gateway does not rewrite messages.",
    "special-use": "special-use folders are not supported. Name the folder.",
}
_SENDS_OR_DESTROYS = {
    "redirect": "it forwards mail",
    "vacation": "it sends automatic replies",
    "notify": "it sends notifications",
    "report": "it sends reports",
    "reject": "it bounces mail to the sender",
    "ereject": "it bounces mail to the sender",
    "pipe": "it hands mail to a program",
    "filter": "it hands mail to a program",
    "execute": "it runs a program",
    "enotify": "it sends notifications",
}
for _action, _meaning in ACTION_MEANINGS.items():
    if _action != "discard":  # refused with its own advice
        _SENDS_OR_DESTROYS.setdefault(_action, f"it {_meaning}")

COMPARATORS = ("i;ascii-casemap", "i;octet", "i;unicode-casemap")
MATCH_TYPES = (":is", ":contains", ":matches")
ADDRESS_PARTS = (":all", ":localpart", ":domain")
SYSTEM_FLAGS = {
    "\\seen": "\\Seen",
    "\\answered": "\\Answered",
    "\\flagged": "\\Flagged",
    "\\draft": "\\Draft",
}
_FLAG_RE = re.compile(r"^\\?[^\x00-\x20\x7f(){%*\"\\\]]+$")
_FLAG_WORDS = {
    "\\Seen": "marked read",
    "\\Answered": "marked answered",
    "\\Flagged": "flagged",
    "\\Draft": "marked draft",
}
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


class RuleError(ValueError):
    """A script the gateway cannot run, with the line it stopped at."""

    def __init__(self, message: str, line: int = 0):
        super().__init__(f"Line {line}: {message}" if line else message)
        self.message = message
        self.line = line


# ---------------------------------------------------------------------------
# Syntax: commands, arguments and tests (RFC 5228 section 8.2)
# ---------------------------------------------------------------------------


@dataclass
class _Arg:
    kind: str  # tag, strings or number
    value: object
    line: int


@dataclass
class _Node:
    name: str
    args: list[_Arg]
    tests: list[_Node]
    line: int
    block: list[_Node] | None = None


class _Parser:
    def __init__(self, tokens: list[_Token]):
        self.tokens = tokens
        self.at = 0

    def peek(self) -> _Token | None:
        return self.tokens[self.at] if self.at < len(self.tokens) else None

    def take(self) -> _Token:
        token = self.peek()
        if token is None:
            last = self.tokens[-1].line if self.tokens else 0
            raise RuleError("the script ends too early: a ; or a } is missing.", last)
        self.at += 1
        return token

    def is_punct(self, text: str) -> bool:
        token = self.peek()
        return token is not None and token.kind == "punct" and token.text == text

    def commands(self, depth: int = 0) -> list[_Node]:
        out: list[_Node] = []
        while self.peek() is not None and not self.is_punct("}"):
            out.append(self.command(depth))
        return out

    def command(self, depth: int) -> _Node:
        token = self.take()
        if token.kind != "word":
            raise RuleError(f"a command was expected, not {token.text!r}.", token.line)
        args, tests = self.arguments()
        node = _Node(token.text, args, tests, token.line)
        end = self.take()
        if end.kind == "punct" and end.text == ";":
            return node
        if end.kind == "punct" and end.text == "{":
            if depth >= MAX_NESTING:
                raise RuleError("blocks are nested too deep.", end.line)
            node.block = self.commands(depth + 1)
            close = self.take()
            if not (close.kind == "punct" and close.text == "}"):
                raise RuleError("a } is missing.", close.line)
            return node
        raise RuleError(
            f"{token.text} must end with ; (or open a block with {{), not {end.text!r}.",
            end.line,
        )

    def arguments(self) -> tuple[list[_Arg], list[_Node]]:
        args: list[_Arg] = []
        while True:
            token = self.peek()
            if token is None:
                break
            if token.kind == "tag":
                self.at += 1
                args.append(_Arg("tag", token.text, token.line))
            elif token.kind == "number":
                self.at += 1
                args.append(_Arg("number", _number(token), token.line))
            elif token.kind == "string":
                self.at += 1
                args.append(_Arg("strings", [_string(token)], token.line))
            elif self.is_punct("["):
                args.append(_Arg("strings", self.string_list(), token.line))
            else:
                break
        tests: list[_Node] = []
        if self.is_punct("("):
            tests = self.test_list()
        elif self.peek() is not None and self.peek().kind == "word":
            tests = [self.test()]
        return args, tests

    def string_list(self) -> list[str]:
        self.take()  # [
        values: list[str] = []
        while True:
            token = self.take()
            if token.kind != "string":
                raise RuleError(f"a quoted string was expected, not {token.text!r}.", token.line)
            values.append(_string(token))
            separator = self.take()
            if separator.kind == "punct" and separator.text == "]":
                return values
            if not (separator.kind == "punct" and separator.text == ","):
                raise RuleError("strings in a list are separated by commas.", separator.line)

    def test_list(self) -> list[_Node]:
        self.take()  # (
        tests: list[_Node] = []
        while True:
            tests.append(self.test())
            separator = self.take()
            if separator.kind == "punct" and separator.text == ")":
                return tests
            if not (separator.kind == "punct" and separator.text == ","):
                raise RuleError("tests in a list are separated by commas.", separator.line)

    def test(self) -> _Node:
        token = self.take()
        if token.kind != "word":
            raise RuleError(f"a test was expected, not {token.text!r}.", token.line)
        args, tests = self.arguments()
        return _Node(token.text, args, tests, token.line)


def _string(token: _Token) -> str:
    text = token.text
    if text.startswith('"'):
        if len(text) < 2 or not text.endswith('"') or _escaped_end(text):
            raise RuleError("a quoted string is not closed.", token.line)
        return re.sub(r"\\(.)", r"\1", text[1:-1], flags=re.S)
    # text: ... a line holding a single dot (multi-line string).
    match = re.search(r"\r?\n\.\r?\n$", text)
    if match is None:
        raise RuleError("a text: string must end with a line holding a single dot.", token.line)
    first = text.find("\n") + 1
    body = text[first : match.start()] + "\n" if match.start() >= first else ""
    return "\n".join(
        line[1:] if line.startswith("..") else line for line in body.split("\n")
    )


def _escaped_end(text: str) -> bool:
    """Whether the closing quote is itself escaped (an odd run of backslashes)."""
    run = len(text[:-1]) - len(text[:-1].rstrip("\\"))
    return run % 2 == 1


def _number(token: _Token) -> int:
    text = token.text
    unit = {"K": 1024, "M": 1024**2, "G": 1024**3}.get(text[-1:], 1)
    digits = text[:-1] if unit > 1 else text
    return int(digits) * unit


# ---------------------------------------------------------------------------
# Meaning: what each command and test takes
# ---------------------------------------------------------------------------


@dataclass
class _Match:
    comparator: str = "i;ascii-casemap"
    match: str = ":is"


@dataclass
class Test:
    kind: str
    line: int
    match: _Match = field(default_factory=_Match)
    part: str = ":all"
    names: list[str] = field(default_factory=list)
    keys: list[str] = field(default_factory=list)
    over: bool = True
    limit: int = 0
    tests: list[Test] = field(default_factory=list)


@dataclass
class Command:
    kind: str
    line: int
    test: Test | None = None
    branches: list[tuple[Test | None, list[Command]]] = field(default_factory=list)
    folder: str = ""
    flags: list[str] | None = None
    copy: bool = False
    create: bool = False


@dataclass
class Rules:
    """A script, checked and ready to run on any number of messages."""

    commands: list[Command]
    requires: list[str]
    source: str = ""

    @property
    def empty(self) -> bool:
        return not any(command.kind != "require" for command in self.commands)


def compile_rules(script: str) -> Rules:
    """Check a script and prepare it to run; :class:`RuleError` says what is wrong."""
    if len(script.encode("utf-8")) > MAX_RULES_BYTES:
        raise RuleError(f"the rules are longer than {MAX_RULES_BYTES // 1024} KB.")
    parser = _Parser(_tokens(script))
    nodes = parser.commands()
    if parser.peek() is not None:
        raise RuleError("there is a } without a matching {.", parser.peek().line)
    requires: list[str] = []
    commands = _block(nodes, requires, top=True)
    return Rules(commands, requires, script)


def _block(nodes: list[_Node], requires: list[str], *, top: bool = False) -> list[Command]:
    out: list[Command] = []
    for node in nodes:
        name = node.name
        if name in ("elsif", "else"):
            previous = out[-1] if out else None
            if previous is None or previous.kind != "if" or previous.branches[-1][0] is None:
                raise RuleError(f"{name} must follow if or elsif.", node.line)
            test = None
            if name == "elsif":
                test = _one_test(node)
            elif node.tests or node.args:
                raise RuleError("else takes no test.", node.line)
            previous.branches.append((test, _body(node, requires)))
            continue
        out.append(_command(node, requires, top))
    return out


def _body(node: _Node, requires: list[str]) -> list[Command]:
    if node.block is None:
        raise RuleError(f"{node.name} needs a block in braces {{ }}.", node.line)
    return _block(node.block, requires)


def _no_block(node: _Node) -> None:
    if node.block is not None:
        raise RuleError(f"{node.name} takes no block: end it with ;.", node.line)


def _one_test(node: _Node) -> Test:
    if len(node.tests) != 1 or node.args:
        raise RuleError(f"{node.name} takes exactly one test.", node.line)
    return _test(node.tests[0])


def _command(node: _Node, requires: list[str], top: bool) -> Command:
    name, line = node.name, node.line
    if name in _SENDS_OR_DESTROYS:
        raise RuleError(
            f"the gateway does not run {name}: {_SENDS_OR_DESTROYS[name]}. It only "
            "files and flags mail.",
            line,
        )
    if name == "discard":
        raise RuleError(
            'the gateway does not run discard: it deletes mail for good. File the '
            'mail into the trash instead: fileinto "Trash";',
            line,
        )
    if name == "require":
        _no_block(node)
        if not top:
            raise RuleError("require goes at the top of the script, outside any block.", line)
        names = _strings_only(node, 1)[0]
        for extension in names:
            extension = extension.strip().lower()
            if extension in SUPPORTED_EXTENSIONS:
                requires.append(extension)
                continue
            if extension in _SENDS_OR_DESTROYS:
                raise RuleError(
                    f"the gateway does not run {extension}: {_SENDS_OR_DESTROYS[extension]}.",
                    line,
                )
            reason = _NOT_HERE.get(extension)
            if reason:
                raise RuleError(f"the extension {extension} is not available: {reason}", line)
            raise RuleError(f"the gateway does not know the extension {extension!r}.", line)
        return Command("require", line)
    if name == "if":
        test = _one_test(node)
        return Command("if", line, branches=[(test, _body(node, requires))])
    if name == "stop":
        _no_block(node)
        if node.args or node.tests:
            raise RuleError("stop takes no argument.", line)
        return Command("stop", line)
    if name in ("keep", "fileinto"):
        _no_block(node)
        if node.tests:
            raise RuleError(f"{name} takes no test.", line)
        command = Command(name, line)
        positional: list[_Arg] = []
        args = list(node.args)
        while args:
            arg = args.pop(0)
            if arg.kind != "tag":
                positional.append(arg)
                continue
            if arg.value == ":flags":
                if not args or args[0].kind != "strings":
                    raise RuleError(":flags needs a list of flags.", arg.line)
                command.flags = _flags(args.pop(0).value, arg.line)
            elif arg.value == ":copy" and name == "fileinto":
                command.copy = True
            elif arg.value == ":create" and name == "fileinto":
                command.create = True
            else:
                raise RuleError(f"{name} does not take {arg.value}.", arg.line)
        if name == "keep":
            if positional:
                raise RuleError("keep takes no folder.", line)
            return command
        if len(positional) != 1 or positional[0].kind != "strings" or len(positional[0].value) != 1:
            raise RuleError('fileinto takes one folder name: fileinto "Folder";', line)
        folder = positional[0].value[0].strip()
        if not folder:
            raise RuleError("fileinto needs a folder name.", line)
        command.folder = folder
        return command
    if name in ("addflag", "setflag", "removeflag"):
        _no_block(node)
        lists = _strings_only(node, None)
        if len(lists) == 2:
            raise RuleError(
                f"{name} with a variable name needs variables, which the gateway does not "
                "support. Give the flags only.",
                line,
            )
        if len(lists) != 1:
            raise RuleError(f'{name} takes a list of flags: {name} "\\\\Seen";', line)
        return Command(name, line, flags=_flags(lists[0], line))
    if name in ("elsif", "else"):  # pragma: no cover - handled by _block
        raise RuleError(f"{name} must follow if or elsif.", line)
    raise RuleError(f"unknown command {name!r}.", line)


def _strings_only(node: _Node, count: int | None) -> list[list[str]]:
    if node.tests or any(arg.kind != "strings" for arg in node.args):
        raise RuleError(f"{node.name} takes only strings.", node.line)
    if count is not None and len(node.args) != count:
        raise RuleError(f"{node.name} takes {count} string or list of strings.", node.line)
    return [list(arg.value) for arg in node.args]


def _flags(values: list[str], line: int) -> list[str]:
    """IMAP flags from Sieve strings: one string may hold several, space-separated."""
    out: list[str] = []
    for value in values:
        for flag in value.split():
            lowered = flag.lower()
            if lowered == "\\deleted":
                raise RuleError(
                    'the gateway does not set \\Deleted: that deletes mail. File it into '
                    'the trash instead: fileinto "Trash";',
                    line,
                )
            if lowered == "\\recent":
                raise RuleError("\\Recent is set by the server only.", line)
            if flag.startswith("\\") and lowered not in SYSTEM_FLAGS:
                raise RuleError(f"{flag} is not an IMAP flag.", line)
            if not _FLAG_RE.match(flag):
                raise RuleError(f"{flag!r} cannot be an IMAP flag.", line)
            flag = SYSTEM_FLAGS.get(lowered, flag)
            if flag.lower() not in (f.lower() for f in out):
                out.append(flag)
    return out


def _test(node: _Node) -> Test:
    name, line = node.name, node.line
    if name in ("true", "false"):
        if node.args or node.tests:
            raise RuleError(f"{name} takes no argument.", line)
        return Test(name, line)
    if name == "not":
        if node.args or len(node.tests) != 1:
            raise RuleError("not takes exactly one test.", line)
        return Test("not", line, tests=[_test(node.tests[0])])
    if name in ("allof", "anyof"):
        if node.args or not node.tests:
            raise RuleError(f"{name} takes a list of tests in parentheses.", line)
        return Test(name, line, tests=[_test(test) for test in node.tests])
    if node.tests:
        raise RuleError(f"{name} takes no test inside it.", line)
    if name == "size":
        over = [arg for arg in node.args if arg.kind == "tag"]
        numbers = [arg for arg in node.args if arg.kind == "number"]
        if (
            len(over) != 1
            or over[0].value not in (":over", ":under")
            or len(numbers) != 1
            or len(node.args) != 2
        ):
            raise RuleError("size takes :over or :under and a size: size :over 1M", line)
        return Test("size", line, over=over[0].value == ":over", limit=int(numbers[0].value))
    if name in ("exists", "mailboxexists"):
        names = _strings_only(node, 1)[0]
        return Test(name, line, names=names)
    if name in ("header", "address"):
        test = Test(name, line)
        positional: list[list[str]] = []
        args = list(node.args)
        chose_match = chose_part = False
        while args:
            arg = args.pop(0)
            if arg.kind == "strings":
                positional.append(list(arg.value))
                continue
            if arg.kind == "number":
                raise RuleError(f"{name} takes no number.", arg.line)
            tag = arg.value
            if tag == ":comparator":
                if not args or args[0].kind != "strings" or len(args[0].value) != 1:
                    raise RuleError(':comparator needs a name: :comparator "i;octet"', arg.line)
                comparator = args.pop(0).value[0].lower()
                if comparator not in COMPARATORS:
                    raise RuleError(
                        f"the comparator {comparator!r} is not supported. Use one of "
                        f"{', '.join(COMPARATORS)}.",
                        arg.line,
                    )
                test.match.comparator = comparator
            elif tag in MATCH_TYPES:
                if chose_match:
                    raise RuleError("only one of :is, :contains and :matches.", arg.line)
                chose_match = True
                test.match.match = tag
            elif tag == ":regex":
                raise RuleError(f"{tag} is not supported: {_NOT_HERE['regex']}", arg.line)
            elif tag in (":count", ":value"):
                raise RuleError(f"{tag} is not supported: {_NOT_HERE['relational']}", arg.line)
            elif name == "address" and tag in ADDRESS_PARTS:
                if chose_part:
                    raise RuleError("only one of :all, :localpart and :domain.", arg.line)
                chose_part = True
                test.part = tag
            elif name == "address" and tag in (":user", ":detail"):
                raise RuleError(f"{tag} is not supported: {_NOT_HERE['subaddress']}", arg.line)
            else:
                raise RuleError(f"{name} does not take {tag}.", arg.line)
        if len(positional) != 2:
            raise RuleError(
                f'{name} takes the header names, then the values: {name} :contains '
                f'"from" "example.com"',
                line,
            )
        test.names = [value.strip() for value in positional[0]]
        test.keys = positional[1]
        if not all(test.names):
            raise RuleError(f"{name} has an empty header name.", line)
        return test
    if name in ("envelope", "body", "date", "currentdate", "duplicate", "spamtest",
                "virustest", "environment", "ihave", "valid_notify_method",
                "notify_method_capability", "hasflag", "string", "metadata",
                "metadataexists", "servermetadata", "servermetadataexists",
                "specialuse_exists", "valid_ext_list"):
        extension = {"currentdate": "date", "valid_notify_method": "enotify",
                     "notify_method_capability": "enotify", "hasflag": "",
                     "string": "variables"}.get(name, name)
        reason = _NOT_HERE.get(extension, "it is not supported.")
        raise RuleError(f"the test {name} is not available: {reason}", line)
    raise RuleError(f"unknown test {name!r}.", line)


# ---------------------------------------------------------------------------
# Running a script on one message
# ---------------------------------------------------------------------------


class Message:
    """What the rules see of a message: its header and its size."""

    def __init__(self, header: bytes, size: int = 0):
        self.size = int(size or 0)
        self._header = email.message_from_bytes(header or b"", policy=email.policy.compat32)

    def values(self, name: str) -> list[str]:
        """Every value of a header field, unfolded, encoded words decoded."""
        out: list[str] = []
        for raw in self._header.get_all(name, []) or []:
            text = _decoded(str(raw))
            out.append(re.sub(r"\r?\n[ \t]", " ", text).strip()[:MAX_VALUE_CHARS])
        return out

    def addresses(self, name: str) -> list[str]:
        found: list[str] = []
        for value in self._header.get_all(name, []) or []:
            for _, address in getaddresses([_decoded(str(value))]):
                if address:
                    found.append(address.strip()[:MAX_VALUE_CHARS])
        return found

    def has(self, name: str) -> bool:
        return self._header.get(name) is not None

    def first(self, name: str) -> str:
        values = self.values(name)
        return values[0] if values else ""


def _decoded(value: str) -> str:
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return value


@dataclass(frozen=True)
class Filing:
    folder: str
    flags: tuple[str, ...] = ()
    copy: bool = False
    create: bool = False


@dataclass(frozen=True)
class Decision:
    """What the rules decided for one message."""

    keep: bool = True
    keep_flags: tuple[str, ...] = ()
    filings: tuple[Filing, ...] = ()

    @property
    def acts(self) -> bool:
        """Whether anything happens to the message."""
        return bool(self.filings or self.keep_flags or not self.keep)

    def describe(self) -> str:
        if not self.acts:
            return "left in the inbox"
        parts: list[str] = []
        moved = self.filings[-1] if self.filings and not self.keep else None
        for filing in self.filings:
            if filing is moved:
                continue
            parts.append(f"copied to {filing.folder}{flag_note(filing.flags)}")
        if moved is not None:
            parts.append(f"moved to {moved.folder}{flag_note(moved.flags)}")
        elif self.keep:
            parts.append(f"kept in the inbox{flag_note(self.keep_flags)}")
        return "; ".join(parts)


def flag_note(flags: tuple[str, ...]) -> str:
    if not flags:
        return ""
    return " (" + ", ".join(_FLAG_WORDS.get(flag, f"tagged {flag}") for flag in flags) + ")"


class _Stop(Exception):
    pass


@dataclass
class _State:
    flags: list[str] = field(default_factory=list)
    implicit_keep: bool = True
    keeps: list[tuple[str, ...]] = field(default_factory=list)
    filings: list[Filing] = field(default_factory=list)


def evaluate(rules: Rules, message: Message, folders: set[str] | None = None) -> Decision:
    """Run the rules on one message; nothing is touched.

    ``folders`` are the names of the folders that exist, for
    ``mailboxexists``; None counts every folder as there.
    """
    state = _State()
    try:
        _run(rules.commands, message, folders, state)
    except _Stop:
        pass
    keep = bool(state.keeps) or state.implicit_keep
    keep_flags: list[str] = []
    for flags in state.keeps or ([tuple(state.flags)] if state.implicit_keep else []):
        _merge(keep_flags, flags)
    filings: dict[str, Filing] = {}
    for filing in state.filings:
        if filing.folder.upper() == "INBOX":
            keep = True
            _merge(keep_flags, filing.flags)
            continue
        earlier = filings.get(filing.folder)
        if earlier is not None:
            # One copy per folder (RFC 5228, 4.1), with the flags of both.
            merged = list(earlier.flags)
            _merge(merged, filing.flags)
            filing = Filing(
                filing.folder,
                tuple(merged),
                earlier.copy and filing.copy,
                earlier.create or filing.create,
            )
        filings[filing.folder] = filing
    return Decision(keep, tuple(keep_flags), tuple(filings.values()))


def _merge(into: list[str], flags: tuple[str, ...] | list[str]) -> None:
    for flag in flags:
        if flag.lower() not in (f.lower() for f in into):
            into.append(flag)


def _run(commands: list[Command], message: Message, folders, state: _State) -> None:
    for command in commands:
        kind = command.kind
        if kind == "require":
            continue
        if kind == "stop":
            raise _Stop
        if kind == "if":
            for test, block in command.branches:
                if test is None or _holds(test, message, folders):
                    _run(block, message, folders, state)
                    break
        elif kind == "keep":
            state.keeps.append(tuple(command.flags if command.flags is not None else state.flags))
        elif kind == "fileinto":
            flags = command.flags if command.flags is not None else state.flags
            state.filings.append(
                Filing(command.folder, tuple(flags), command.copy, command.create)
            )
            if not command.copy:
                state.implicit_keep = False
        elif kind == "addflag":
            _merge(state.flags, command.flags or [])
        elif kind == "setflag":
            state.flags = list(command.flags or [])
        elif kind == "removeflag":
            gone = {flag.lower() for flag in command.flags or []}
            state.flags = [flag for flag in state.flags if flag.lower() not in gone]


def _holds(test: Test, message: Message, folders) -> bool:
    kind = test.kind
    if kind == "true":
        return True
    if kind == "false":
        return False
    if kind == "not":
        return not _holds(test.tests[0], message, folders)
    if kind == "allof":
        return all(_holds(inner, message, folders) for inner in test.tests)
    if kind == "anyof":
        return any(_holds(inner, message, folders) for inner in test.tests)
    if kind == "size":
        return message.size > test.limit if test.over else message.size < test.limit
    if kind == "exists":
        return all(message.has(name) for name in test.names)
    if kind == "mailboxexists":
        if folders is None:
            return True
        return all(name in folders or name.upper() == "INBOX" for name in test.names)
    if kind == "header":
        values = [value for name in test.names for value in message.values(name)]
    else:
        values = [
            _address_part(address, test.part)
            for name in test.names
            for address in message.addresses(name)
        ]
    return any(_matches(value, key, test.match) for value in values for key in test.keys)


def _address_part(address: str, part: str) -> str:
    if part == ":all":
        return address
    local, at, domain = address.rpartition("@")
    if not at:
        return address if part == ":localpart" else ""
    return local if part == ":localpart" else domain


def _fold(text: str, comparator: str) -> str:
    if comparator == "i;octet":
        return text
    if comparator == "i;unicode-casemap":
        return text.casefold()
    return text.translate(_ASCII_LOWER)


def _matches(value: str, key: str, how: _Match) -> bool:
    value, key = _fold(value, how.comparator), _fold(key, how.comparator)
    if how.match == ":is":
        return value == key
    if how.match == ":contains":
        return key in value
    return _glob(value, key)


def _glob(text: str, pattern: str) -> bool:
    """Sieve's ``:matches``: ``*`` any run, ``?`` one character, ``\\`` escapes.

    Greedy with a single backtrack point, so the time stays proportional to
    the lengths multiplied, whatever the pattern.
    """
    parts: list[tuple[str, str]] = []  # ("*", ""), ("?", ""), ("=", char)
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if c == "\\" and i + 1 < len(pattern):
            parts.append(("=", pattern[i + 1]))
            i += 2
            continue
        if c == "*":
            if not parts or parts[-1][0] != "*":
                parts.append(("*", ""))
        elif c == "?":
            parts.append(("?", ""))
        else:
            parts.append(("=", c))
        i += 1
    t = p = 0
    star = -1
    resume = 0
    while t < len(text):
        kind, char = parts[p] if p < len(parts) else ("", "")
        if kind == "?" or (kind == "=" and char == text[t]):
            t += 1
            p += 1
        elif kind == "*":
            star, resume = p, t
            p += 1
        elif star >= 0:
            p = star + 1
            resume += 1
            t = resume
        else:
            return False
    while p < len(parts) and parts[p][0] == "*":
        p += 1
    return p == len(parts)


def summary(message: Message) -> dict[str, str]:
    """Who sent a message and what it is about, for the list of what the rules did."""
    sender = message.addresses("from")
    return {
        "from": sender[0] if sender else message.first("from"),
        "subject": message.first("subject"),
    }
