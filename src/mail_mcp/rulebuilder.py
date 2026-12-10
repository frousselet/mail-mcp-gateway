"""Rules as a form: what the Filters page shows in place of a Sieve script.

A person sorts mail with rules such as "when the sender's domain is
example.com and the subject contains invoice, move the message to Bills and
mark it read". This module reads such rules out of a Sieve script (RFC 5228)
and writes them back.

Every command of a script becomes a card: an if command with its elsif and
else branches, or commands that run on every message. A test or an action the
form knows becomes boxes to choose and fill in (a condition can hold several
values, one of them is enough); any other test or command stays as Sieve, as
written, in its place in the card, and the person can still change its text.
Each card is written again and compared with what the script says, test by
test and action by action, and a card that would not read back the same stays
whole as Sieve. So opening a script in the form and saving it never changes
what it does, only its layout: comments are kept (the ones inside a rule move
above it), a rule's name is written as Roundcube writes it
(``# rule:[Name]``), header names are written in lower case, and the
``require`` lines become one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from mail_mcp.i18n import N_
from mail_mcp.rules import _FLAG_RE, RuleError, _Arg, _Node, _Parser
from mail_mcp.sieve import _tokens

# What a condition looks at, and what it can say about it. "sieve" is a test
# the form does not know, kept as Sieve text.
SIEVE = "sieve"
ADDRESS_FIELDS = ("from", "to", "cc", "tocc")
FIELDS = (*ADDRESS_FIELDS, "subject", "list", "header", "size", SIEVE)
_TEXT_OPS = ("contains", "not_contains", "is", "not_is", "starts", "ends",
             "matches", "not_matches")
OPS: dict[str, tuple[str, ...]] = {
    **{name: (*_TEXT_OPS[:4], "domain", "not_domain", *_TEXT_OPS[4:])
       for name in ADDRESS_FIELDS},
    "subject": _TEXT_OPS,
    "list": (*_TEXT_OPS, "exists", "not_exists"),
    "header": (*_TEXT_OPS, "exists", "not_exists"),
    "size": ("over", "under"),
    SIEVE: (),
}
# The headers a field reads.
_HEADERS = {
    "from": ["from"],
    "to": ["to"],
    "cc": ["cc"],
    "tocc": ["to", "cc"],
    "subject": ["subject"],
    "list": ["list-id"],
}
# On an address field, these look at the address alone (address test);
# contains and matches look at the whole header, the name included.
_ON_ADDRESS = ("is", "starts", "ends", "domain")
# How the conditions of a rule add up; "always" is every message.
MATCHES = ("all", "any", "always")
ACTIONS = ("move", "copy", "read", "flag", "tag", "keep", SIEVE)
UNITS = {"": 1, "K": 1024, "M": 1024**2, "G": 1024**3}
# Printable ASCII without a colon or a comma: commas separate the names.
_HEADER_NAME_RE = re.compile(r"^[!-+\--9;-~]{1,128}$")
_NAME_LINE_RE = re.compile(r"^[ \t]*#[ \t]*rule:\[(.*)\][ \t]*$")
_PAD = "    "
MAX_ITEMS = 500
MAX_PARTS = 50  # conditions, actions or branches in one rule
MAX_VALUES = 1000  # values of one condition
MAX_NOTE = 4000


class FormError(ValueError):
    """What is missing or wrong in a rule of the form, for the person."""

    def __init__(self, message: str, **values: Any):
        super().__init__(message)
        self.message = message
        self.values = values


@dataclass
class Condition:
    field: str
    op: str = ""
    values: list[str] = field(default_factory=list)  # one is enough; Sieve text for "sieve"
    header: str = ""  # the header's names, comma separated, when field is "header"


@dataclass
class Action:
    kind: str
    value: str = ""  # the folder, the tag, or the Sieve text


@dataclass
class Branch:
    """An elsif or the else of a rule: it runs when the branches above did not."""

    kind: str = "elsif"  # elsif or else
    match: str = "all"
    conditions: list[Condition] = field(default_factory=list)
    actions: list[Action] = field(default_factory=list)
    stop: bool = False


@dataclass
class Rule:
    name: str = ""
    match: str = "all"  # all, any, or always (every message)
    conditions: list[Condition] = field(default_factory=list)
    actions: list[Action] = field(default_factory=list)
    stop: bool = False
    lead: str = ""  # comments above the rule that are not a note, kept as written
    note: str = ""  # the comment above the rule, without its # signs
    bare: bool = False  # every message, written without an if (with "always" only)
    branches: list[Branch] = field(default_factory=list)


@dataclass
class Raw:
    text: str  # Sieve the form does not show, kept as written
    lead: str = ""


@dataclass
class Sheet:
    items: list[Rule | Raw] = field(default_factory=list)
    requires: list[str] = field(default_factory=list)
    head: str = ""  # comments above the require line
    tail: str = ""  # comments after the last command

    @property
    def raw_parts(self) -> int:
        return sum(isinstance(item, Raw) for item in self.items)


def header_names(text: str) -> list[str]:
    """The names a header box holds, separated by commas or spaces."""
    return [name for name in re.split(r"[\s,]+", text) if name]


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------


def _quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _strings(values: list[str]) -> str:
    """One string, or a list of them: a long list puts one string to a line."""
    if len(values) == 1:
        return _quote(values[0])
    quoted = [_quote(value) for value in values]
    if sum(len(text) + 2 for text in quoted) <= 60:
        return "[" + ", ".join(quoted) + "]"
    return "[\n" + ",\n".join(_PAD + text for text in quoted) + "\n]"


def _wild(value: str) -> str:
    """A text as a :matches pattern that matches it literally."""
    return re.sub(r"([\\*?])", r"\\\1", value)


def size_bytes(value: str) -> int:
    match = re.fullmatch(r"\s*(\d{1,12})\s*([KMG]?)\s*", value.upper())
    if match is None:
        raise FormError("Give the size as a whole number.")  # caught by check()
    return int(match.group(1)) * UNITS[match.group(2)]


def size_text(count: int) -> str:
    """A number of bytes in the largest unit that holds it exactly."""
    for unit in ("G", "M", "K"):
        if count and count % UNITS[unit] == 0:
            return f"{count // UNITS[unit]}{unit}"
    return str(count)


def _long_strings(text: str) -> bool:
    """Whether a string of this Sieve runs over several lines (text: ...)."""
    return any(token.kind == "string" and "\n" in token.text for token in _tokens(text))


def _indent(text: str) -> str:
    """Sieve text put in a block: its lines one step to the right, but for a
    string that runs over several lines, whose lines stay as they are."""
    if "\n" in text and _long_strings(text):
        return _PAD + text
    first, *rest = text.split("\n")
    return "\n".join([_PAD + first, *((_PAD + line) if line.strip() else "" for line in rest)])


def test_text(condition: Condition) -> str:
    """One condition as a Sieve test."""
    values = condition.values or [""]
    if condition.field == SIEVE:
        return values[0].strip()
    op = condition.op
    if condition.field == "size":
        return f"size :{op} {size_text(size_bytes(values[0]))}"
    negative = op.startswith("not_")
    op = op.removeprefix("not_")
    names = _HEADERS.get(condition.field) or header_names(condition.header)
    if op == "exists":
        test = f"exists {_strings(names)}"
    elif op == "domain":
        test = f"address :domain :is {_strings(names)} {_strings(values)}"
    else:
        kind = "address" if condition.field in ADDRESS_FIELDS and op in _ON_ADDRESS else "header"
        if op == "starts":
            match, keys = ":matches", [_wild(value) + "*" for value in values]
        elif op == "ends":
            match, keys = ":matches", ["*" + _wild(value) for value in values]
        else:
            match, keys = ":" + op, values
        test = f"{kind} {match} {_strings(names)} {_strings(keys)}"
    return f"not {test}" if negative else test


def action_text(action: Action) -> str:
    if action.kind == SIEVE:
        return action.value.strip()
    if action.kind == "move":
        return f"fileinto {_quote(action.value)};"
    if action.kind == "copy":
        return f"fileinto :copy {_quote(action.value)};"
    if action.kind == "read":
        return 'addflag "\\\\Seen";'
    if action.kind == "flag":
        return 'addflag "\\\\Flagged";'
    if action.kind == "tag":
        return f"addflag {_quote(action.value)};"
    return "keep;"


def _head(match: str, conditions: list[Condition]) -> str:
    """The test of an if or an elsif."""
    if match == "always":
        return "true"
    tests = [test_text(condition) for condition in conditions]
    if len(tests) == 1:
        return tests[0]
    joined = "".join(f"\n{_indent(test)}," for test in tests)[:-1]
    return f"{'anyof' if match == 'any' else 'allof'} ({joined}\n)"


def _commands(actions: list[Action], stop: bool) -> list[str]:
    return [action_text(action) for action in actions] + (["stop;"] if stop else [])


def _block(actions: list[Action], stop: bool) -> str:
    lines = "".join(_indent(line) + "\n" for line in _commands(actions, stop))
    return f"{{\n{lines}}}"


def rule_text(rule: Rule) -> str:
    """One rule as Sieve, its name and comments left out: an if command with
    its elsif and else, or the commands that run on every message."""
    if rule.match == "always" and rule.bare and not rule.branches:
        return "\n".join(_commands(rule.actions, rule.stop))
    out = f"if {_head(rule.match, rule.conditions)} {_block(rule.actions, rule.stop)}"
    for branch in rule.branches:
        if branch.kind == "else":
            out += f" else {_block(branch.actions, branch.stop)}"
        else:
            out += (f" elsif {_head(branch.match, branch.conditions)} "
                    f"{_block(branch.actions, branch.stop)}")
    return out


def _all_actions(sheet: Sheet) -> list[Action]:
    out: list[Action] = []
    for item in sheet.items:
        if isinstance(item, Rule):
            out += item.actions
            for branch in item.branches:
                out += branch.actions
    return out


def needs(sheet: Sheet) -> list[str]:
    """The extensions the rules of the form use."""
    kinds = {action.kind for action in _all_actions(sheet)}
    out = []
    if kinds & {"move", "copy"}:
        out.append("fileinto")
    if "copy" in kinds:
        out.append("copy")
    if kinds & {"read", "flag", "tag"}:
        out.append("imap4flags")
    return out


def _note_lines(note: str) -> list[str]:
    """A note as Sieve comments, a # at the start of each line."""
    out = []
    for line in note.strip("\n").split("\n"):
        line = line.rstrip()
        out.append("#" + line if not line or line.startswith("#") else "# " + line)
    return out


def write(sheet: Sheet) -> str:
    """The whole script."""
    requires = list(sheet.requires)
    requires += [name for name in needs(sheet) if name not in requires]
    out: list[str] = []
    if sheet.head.strip():
        out.append(sheet.head.strip("\n") + "\n")
    if requires:
        names = ", ".join(_quote(name) for name in requires)
        out.append(f"require {names if len(requires) == 1 else f'[{names}]'};\n")
    for item in sheet.items:
        lines: list[str] = []
        if item.lead.strip():
            lines.append(item.lead.strip("\n"))
        if isinstance(item, Rule):
            if item.note.strip():
                lines += _note_lines(item.note)
            name = " ".join(item.name.split())
            if name:
                lines.append(f"# rule:[{name}]")
            lines.append(rule_text(item))
        else:
            lines.append(item.text.strip("\n"))
        out.append("\n".join(lines) + "\n")
    if sheet.tail.strip():
        out.append(sheet.tail.strip("\n") + "\n")
    return "\n".join(out)


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


class _SpanParser(_Parser):
    """The parser of the rules, noting where each command and test starts and
    ends in the script (``node.span``)."""

    def command(self, depth: int) -> _Node:
        first = self.at
        node = super().command(depth)
        node.span = (self.tokens[first].start, self.tokens[self.at - 1].end)
        return node

    def test(self) -> _Node:
        first = self.at
        node = super().test()
        node.span = (self.tokens[first].start, self.tokens[self.at - 1].end)
        return node


def _same(a: _Node, b: _Node) -> bool:
    """Whether two commands or tests mean the same, layout aside."""
    if a.name != b.name or len(a.args) != len(b.args) or len(a.tests) != len(b.tests):
        return False
    if any(x.kind != y.kind or x.value != y.value for x, y in zip(a.args, b.args, strict=True)):
        return False
    if any(not _same(x, y) for x, y in zip(a.tests, b.tests, strict=True)):
        return False
    if (a.block is None) != (b.block is None):
        return False
    if a.block is not None and b.block is not None:
        return _same_all(a.block, b.block)
    return True


def _same_all(a: list[_Node], b: list[_Node]) -> bool:
    return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b, strict=True))


def _canon(node: _Node) -> _Node:
    """A command or test with what does not change its meaning made alike:
    header names in lower case (RFC 5228 section 2.4.2.2) and the tags of a
    test in one order (section 2.6.2), when no comparator is named."""
    args = node.args
    if node.name in ("header", "address", "exists", "envelope"):
        tags = [arg for arg in args if arg.kind == "tag"]
        if not any(arg.value == ":comparator" for arg in tags):
            rest = [arg for arg in args if arg.kind != "tag"]
            if rest and rest[0].kind == "strings":
                names = [str(value).lower() for value in rest[0].value]
                rest = [_Arg("strings", names, rest[0].line), *rest[1:]]
            args = sorted(tags, key=lambda arg: str(arg.value)) + rest
    block = None if node.block is None else [_canon(command) for command in node.block]
    return _Node(node.name, args, [_canon(test) for test in node.tests], node.line, block)


def _alike(a: _Node, b: _Node) -> bool:
    return _same(_canon(a), _canon(b))


def _parsed_test(text: str) -> _Node:
    return _Parser(_tokens(text)).test()


def _parsed_all(text: str) -> list[_Node]:
    return _Parser(_tokens(text)).commands()


def _field_names(names: list[str]) -> list[tuple[str, str]]:
    """The fields a list of header names can be, best first."""
    lower = [name.lower() for name in names]
    out = [(name, "") for name, headers in _HEADERS.items() if headers == lower]
    if names and len(names) <= MAX_PARTS and all(_HEADER_NAME_RE.match(name) for name in names):
        out.append(("header", ", ".join(names)))
    return out


def _literal(pattern: str) -> str:
    """The text a :matches pattern without wildcards matches."""
    return re.sub(r"\\(.)", r"\1", pattern)


def _starts(value: str) -> bool:
    return len(value) > 1 and value.endswith("*") and value[:-1] == _wild(_literal(value[:-1]))


def _ends(value: str) -> bool:
    return len(value) > 1 and value.startswith("*") and value[1:] == _wild(_literal(value[1:]))


def _conditions(test: _Node) -> list[Condition]:
    """What a test could be in the form; the caller keeps the one that
    writes back the same test."""
    negative = test.name == "not"
    if negative:
        if test.args or len(test.tests) != 1:
            return []
        test = test.tests[0]
    if test.tests:
        return []
    tags = [str(arg.value) for arg in test.args if arg.kind == "tag"]
    rest: list[_Arg] = [arg for arg in test.args if arg.kind != "tag"]
    prefix = "not_" if negative else ""
    if test.name == "size":
        if negative or len(tags) != 1 or tags[0] not in (":over", ":under"):
            return []
        if len(rest) != 1 or rest[0].kind != "number":
            return []
        return [Condition("size", tags[0][1:], [size_text(int(rest[0].value))])]
    if test.name == "exists":
        if tags or len(rest) != 1 or rest[0].kind != "strings":
            return []
        return [Condition(name, prefix + "exists", [], header)
                for name, header in _field_names([str(v) for v in rest[0].value])
                if "exists" in OPS[name]]
    if test.name not in ("header", "address"):
        return []
    if len(rest) != 2 or any(arg.kind != "strings" for arg in rest) or not rest[1].value:
        return []
    if len(rest[1].value) > MAX_VALUES:
        return []
    match = next((tag for tag in tags if tag in (":is", ":contains", ":matches")), ":is")
    values = [str(value) for value in rest[1].value]
    if ":domain" in tags:
        ops = ["domain"]
    elif match == ":matches":
        ops = ["matches"]
        if not negative and all(_starts(value) for value in values):
            ops.insert(0, "starts")
        if not negative and all(_ends(value) for value in values):
            ops.insert(0, "ends")
    else:
        ops = [match[1:]]
    out = []
    for name, header in _field_names([str(v) for v in rest[0].value]):
        for op in ops:
            if prefix + op not in OPS[name]:
                continue
            if op == "starts":
                texts = [_literal(value[:-1]) for value in values]
            elif op == "ends":
                texts = [_literal(value[1:]) for value in values]
            else:
                texts = values
            out.append(Condition(name, prefix + op, texts, header))
    return out


def _action(command: _Node) -> Action | None:
    if command.tests or command.block is not None:
        return None
    args = command.args
    if command.name == "keep" and not args:
        return Action("keep")
    if command.name == "fileinto":
        copy = bool(args) and args[0].kind == "tag" and args[0].value == ":copy"
        rest = args[1:] if copy else args
        if len(rest) == 1 and rest[0].kind == "strings" and len(rest[0].value) == 1:
            return Action("copy" if copy else "move", str(rest[0].value[0]))
        return None
    if command.name == "addflag" and len(args) == 1 and args[0].kind == "strings":
        if len(args[0].value) != 1:
            return None
        flag = str(args[0].value[0])
        if flag == "\\Seen":
            return Action("read")
        if flag == "\\Flagged":
            return Action("flag")
        if not flag.startswith("\\") and _FLAG_RE.match(flag):
            return Action("tag", flag)
    return None


class _Reader:
    """Reads the commands of one top-level part of a script into a rule,
    noting what it keeps as Sieve text (where the comments inside it stay)."""

    def __init__(self, script: str):
        self.script = script
        self.spans: list[tuple[int, int]] = []

    def text(self, start: int, end: int) -> str:
        """Sieve text as written, its lines moved left as far as the line it
        starts on, so that it reads well on its own."""
        script = self.script
        text = script[start:end]
        if "\n" not in text or _long_strings(text):
            return text
        line = script[script.rfind("\n", 0, start) + 1 : start]
        pad = line if not line.strip() else line[: len(line) - len(line.lstrip())]
        first, *rest = text.split("\n")
        if pad and all(not part.strip() or part.startswith(pad) for part in rest):
            rest = [part[len(pad):] for part in rest]
        return "\n".join([first, *rest])

    def kept(self, start: int, end: int) -> str:
        self.spans.append((start, end))
        return self.text(start, end)

    def condition(self, test: _Node) -> Condition:
        found = next((c for c in _conditions(test) if _alike(_parsed_test(test_text(c)), test)),
                     None)
        return found or Condition(SIEVE, "", [self.kept(*test.span)])

    def parts(self, test: _Node) -> tuple[str, list[Condition]]:
        if test.name == "true" and not test.args and not test.tests:
            return "always", []
        if test.name in ("allof", "anyof") and not test.args \
                and 2 <= len(test.tests) <= MAX_PARTS:
            match = "all" if test.name == "allof" else "any"
            return match, [self.condition(part) for part in test.tests]
        return "all", [self.condition(test)]

    def actions(self, block: list[_Node]) -> tuple[list[Action], bool]:
        actions: list[Action] = []
        spans: list[tuple[int, int] | None] = []
        stop = False
        previous = ""
        for at, command in enumerate(block):
            span = command.span
            if (command.name == "stop" and not command.args and not command.tests
                    and command.block is None and at == len(block) - 1):
                stop = True
                continue
            if command.name in ("elsif", "else") and previous in ("if", "elsif") and spans[-1]:
                # An if inside the block: its elsif and else stay with it.
                spans[-1] = (spans[-1][0], span[1])
                actions[-1] = Action(SIEVE, self.text(*spans[-1]))
            else:
                action = _action(command)
                if action is None:
                    action = Action(SIEVE, self.text(*span))
                    spans.append(span)
                else:
                    spans.append(None)
                actions.append(action)
            previous = command.name
        self.spans += [span for span in spans if span]
        return actions, stop

    def branch(self, node: _Node, *, tested: bool) -> Branch | None:
        if node.args or not node.block or len(node.tests) != (1 if tested else 0):
            return None
        match, conditions = self.parts(node.tests[0]) if tested else ("all", [])
        if len(conditions) > MAX_PARTS:
            return None
        actions, stop = self.actions(node.block)
        if len(actions) > MAX_PARTS:
            return None
        kind = "else" if not tested else "elsif"
        return Branch(kind, match, conditions, actions, stop)

    def rule(self, nodes: list[_Node], name: str) -> Rule | None:
        first = nodes[0]
        if first.name == "if":
            top = self.branch(first, tested=True)
            if top is None or len(nodes) > MAX_PARTS:
                return None
            rule = Rule(name, top.match, top.conditions, top.actions, top.stop)
            for at, node in enumerate(nodes[1:], start=1):
                if node.name == "elsif":
                    branch = self.branch(node, tested=True)
                elif node.name == "else" and at == len(nodes) - 1:
                    branch = self.branch(node, tested=False)
                else:
                    return None
                if branch is None:
                    return None
                rule.branches.append(branch)
        else:
            actions, stop = self.actions(nodes)
            if (not actions and not stop) or len(actions) > MAX_PARTS:
                return None
            rule = Rule(name, "always", [], actions, stop, bare=True)
        try:
            written = _parsed_all(rule_text(rule))
        except RuleError:
            return None
        if not _same_all([_canon(n) for n in written], [_canon(n) for n in nodes]):
            return None
        return rule


def _chunks(tokens: list[Any]) -> list[tuple[int, int]]:
    """The top-level commands of a checked script, as ranges of its tokens.
    An if command runs to the end of its last elsif or else."""
    out: list[tuple[int, int]] = []
    depth, first = 0, 0
    for at, token in enumerate(tokens):
        if token.kind != "punct":
            continue
        if token.text == "{":
            depth += 1
        elif token.text == "}":
            depth -= 1
            following = tokens[at + 1] if at + 1 < len(tokens) else None
            if depth == 0 and not (
                following is not None and following.kind == "word"
                and following.text in ("elsif", "else")
            ):
                out.append((first, at + 1))
                first = at + 1
        elif token.text == ";" and depth == 0:
            out.append((first, at + 1))
            first = at + 1
    return out


def _comments(gap: str) -> str:
    """The comments between two commands, as written."""
    return gap.strip(" \t\r\n")


def _inside(script: str, tokens: list[Any], first: int, last: int,
            kept: list[tuple[int, int]]) -> list[str]:
    """The comments between the tokens of a command, but for those inside
    Sieve text the card keeps as written."""
    out = []
    for at in range(first, last - 1):
        where = tokens[at].end
        gap = script[where : tokens[at + 1].start]
        if gap.strip() and not any(start <= where < end for start, end in kept):
            out.append("\n".join(line.strip() for line in gap.strip().split("\n")))
    return out


def _note(lead: str) -> tuple[str, str]:
    """The comment above a rule as a note, when it is only # lines: the note
    and what stays as written."""
    lines = lead.split("\n")
    if not lead or not all(re.match(r"^\s*#", line) or not line.strip() for line in lines):
        return "", lead
    note = []
    for line in lines:
        text = line.strip()[1:] if line.strip() else ""
        note.append(text[1:] if text.startswith(" ") else text)
    return "\n".join(note).strip("\n"), ""


def parse(script: str) -> Sheet:
    """A script as rules of the form, and Sieve kept as written.

    :class:`~mail_mcp.rules.RuleError` when it is not Sieve at all (a brace
    or a semicolon missing...): the form cannot show it then."""
    script = script.replace("\r\n", "\n")
    tokens = _tokens(script)
    parser = _Parser(tokens)
    parser.commands()
    if parser.peek() is not None:
        raise RuleError("there is a } without a matching {.", parser.peek().line)
    sheet = Sheet()
    heads: list[str] = []
    end = 0
    for first, last in _chunks(tokens):
        start = tokens[first].start
        gap = _comments(script[end:start])
        end = tokens[last - 1].end
        text = script[start:end]
        nodes = _SpanParser(tokens[first:last]).commands()
        node = nodes[0]
        if (len(nodes) == 1 and node.name == "require" and not node.tests
                and node.block is None and len(node.args) == 1
                and node.args[0].kind == "strings"):
            if gap:
                heads.append(gap)
            for extension in node.args[0].value:
                if extension not in sheet.requires:
                    sheet.requires.append(str(extension))
            continue
        name = ""
        lead = gap
        lines = gap.split("\n") if gap else []
        if lines:
            found = _NAME_LINE_RE.match(lines[-1])
            if found:
                name = found.group(1).strip()
                lead = "\n".join(lines[:-1]).strip()
        reader = _Reader(script)
        rule = reader.rule(nodes, name)
        if rule is None:
            sheet.items.append(Raw(text, gap))
            continue
        inner = _inside(script, tokens, first, last, reader.spans)
        rule.lead = "\n".join(part for part in [lead, *inner] if part)
        rule.note, rule.lead = _note(rule.lead)
        previous = sheet.items[-1] if sheet.items else None
        if (rule.bare and not gap and not inner and isinstance(previous, Rule)
                and previous.bare and not previous.stop
                and len(previous.actions) + len(rule.actions) <= MAX_PARTS):
            # Commands one after the other, for every message: one card.
            previous.actions += rule.actions
            previous.stop = rule.stop
            continue
        sheet.items.append(rule)
    sheet.head = "\n".join(heads)
    sheet.tail = _comments(script[end:])
    return sheet


# ---------------------------------------------------------------------------
# The form
# ---------------------------------------------------------------------------

_ID_RE = re.compile(r"^[a-z0-9]{1,24}$")


def _ids(form: Any, name: str, limit: int) -> list[str]:
    out: list[str] = []
    for value in form.getlist(name):
        value = str(value)
        if _ID_RE.match(value) and value not in out:
            out.append(value)
        if len(out) >= limit:
            break
    return out


def _text(form: Any, name: str) -> str:
    return str(form.get(name, "") or "").replace("\r\n", "\n")


def _branch_form(form: Any, key: str) -> Branch:
    """The conditions and actions of one branch of a rule, under ``key``."""
    match = _text(form, f"{key}.match")
    branch = Branch(match=match if match in MATCHES else "all",
                    stop=bool(form.get(f"{key}.stop")))
    if branch.match != "always":
        for cond in _ids(form, f"{key}.cond", MAX_PARTS):
            part = f"{key}.{cond}"
            kind = _text(form, f"{part}.field")
            if kind == SIEVE:
                text = _text(form, f"{part}.sieve").strip()
                branch.conditions.append(Condition(SIEVE, "", [text]))
                continue
            op = _text(form, f"{part}.op")
            values = [str(value).replace("\r\n", "\n").strip()
                      for value in form.getlist(f"{part}.value")]
            values = [value for value in values if value][:MAX_VALUES]
            unit = _text(form, f"{part}.unit").strip().upper()
            if kind == "size" and unit in ("K", "M", "G"):
                values = [value + unit for value in values]
            if op.endswith("exists"):
                values = []
            branch.conditions.append(Condition(kind, op, values,
                                               _text(form, f"{part}.header").strip()))
    for act in _ids(form, f"{key}.act", MAX_PARTS):
        part = f"{key}.{act}"
        kind = _text(form, f"{part}.kind")
        value = _text(form, f"{part}.sieve" if kind == SIEVE else f"{part}.value").strip()
        branch.actions.append(Action(kind, value))
    return branch


def from_form(form: Any) -> Sheet:
    """The sheet a submitted form describes, as the person left it: checked
    with :func:`check` before it is written."""
    sheet = Sheet(
        requires=[name for name in _text(form, "requires").split() if name][:64],
        head=_text(form, "head"),
        tail=_text(form, "tail"),
    )
    for item in _ids(form, "item", MAX_ITEMS):
        lead = _text(form, f"{item}.lead")
        if _text(form, f"{item}.kind") == "raw":
            text = _text(form, f"{item}.raw")
            if text.strip():
                sheet.items.append(Raw(text, lead))
            continue
        top = _branch_form(form, item)
        rule = Rule(
            name=" ".join(_text(form, f"{item}.name").split())[:200],
            match=top.match, conditions=top.conditions, actions=top.actions, stop=top.stop,
            lead=lead,
            note="\n".join(line.rstrip() for line in
                           _text(form, f"{item}.note")[:MAX_NOTE].split("\n")).strip("\n"),
            bare=bool(form.get(f"{item}.bare")),
        )
        last = None
        for name in _ids(form, f"{item}.branch", MAX_PARTS):
            key = f"{item}.{name}"
            branch = _branch_form(form, key)
            if _text(form, f"{key}.kind") == "else":
                branch.kind, branch.match, branch.conditions = "else", "all", []
                last = last or branch  # one else, and it comes last
            else:
                rule.branches.append(branch)
        if last is not None:
            rule.branches.append(last)
        sheet.items.append(rule)
    return sheet


def _reads_as_test(text: str) -> bool:
    try:
        parser = _Parser(_tokens(text))
        parser.test()
    except RuleError:
        return False
    return parser.peek() is None


def _reads_as_commands(text: str) -> bool:
    try:
        parser = _Parser(_tokens(text))
        commands = parser.commands()
    except RuleError:
        return False
    return bool(commands) and parser.peek() is None


def check(sheet: Sheet) -> None:
    """:class:`FormError` for the first rule that cannot be written."""
    for number, item in enumerate(sheet.items, start=1):
        if isinstance(item, Rule):
            _check_branch(item.match, item.conditions, item.actions, item.stop, number)
            for branch in item.branches:
                match = "always" if branch.kind == "else" else branch.match
                _check_branch(match, branch.conditions, branch.actions, branch.stop, number)


def _check_branch(match: str, conditions: list[Condition], actions: list[Action], stop: bool,
                  number: int) -> None:
    if not conditions and match != "always":
        raise FormError(N_("Rule {number} has no condition."), number=number)
    if not actions and not stop:
        raise FormError(N_("Rule {number} does nothing: add an action."), number=number)
    for condition in conditions if match != "always" else []:
        _check_condition(condition, number)
    for action in actions:
        if action.kind not in ACTIONS:
            raise FormError(N_("Rule {number} has an action this form does not know."),
                            number=number)
        if action.kind == SIEVE and not _reads_as_commands(action.value):
            raise FormError(N_("Rule {number}: this Sieve command cannot be read."),
                            number=number)
        if action.kind in ("move", "copy") and not action.value:
            raise FormError(N_("Rule {number}: choose the folder."), number=number)
        if action.kind == "tag" and (
            not _FLAG_RE.match(action.value) or action.value.startswith("\\")
        ):
            raise FormError(N_("Rule {number}: a tag is one word, without spaces, brackets, "
                               "quotes or backslashes."), number=number)


def _check_condition(condition: Condition, number: int) -> None:
    if condition.field == SIEVE:
        if not condition.values or not _reads_as_test(condition.values[0]):
            raise FormError(N_("Rule {number}: this Sieve test cannot be read."), number=number)
        return
    if condition.field not in OPS or condition.op not in OPS[condition.field]:
        raise FormError(N_("Rule {number} has a condition this form does not know."),
                        number=number)
    if condition.field == "header":
        names = header_names(condition.header)
        if not names or len(names) > MAX_PARTS or not all(
            _HEADER_NAME_RE.match(name) for name in names
        ):
            raise FormError(N_("Rule {number}: give the name of the header, without a colon "
                               "(List-Id, X-Spam-Flag...)."), number=number)
    if condition.field == "size":
        if len(condition.values) > 1:
            raise FormError(N_("Rule {number}: give one size."), number=number)
        try:
            size = size_bytes(condition.values[0]) if condition.values else 0
        except FormError:
            size = 0
        if size <= 0:
            raise FormError(N_("Rule {number}: give the size as a whole number above 0."),
                            number=number)
    elif not condition.op.endswith("exists") and not condition.values:
        raise FormError(N_("Rule {number} has a condition without a value."),
                        number=number)
