"""Rules as a form: what the Filters page shows in place of a Sieve script.

A person sorts mail with rules such as "when the sender's domain is
example.com and the subject contains invoice, move the message to Bills and
mark it read". This module reads such rules out of a Sieve script (RFC 5228)
and writes them back.

Only what reads back the same becomes a rule of the form: each rule found in
a script is written again and compared with what the script says, test by
test and action by action. Everything else (elsif and else branches, lists of
values, nested blocks, redirect, vacation...) stays as Sieve, as written, in
its place among the rules, and the person can still change its text. So
opening a script in the form and saving it never changes what it does, only
its layout: comments are kept, a rule's name is written as Roundcube writes
it (``# rule:[Name]``), and the ``require`` lines become one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from mail_mcp.i18n import N_
from mail_mcp.rules import _FLAG_RE, RuleError, _Arg, _Node, _Parser
from mail_mcp.sieve import _tokens

# What a condition looks at, and what it can say about it.
ADDRESS_FIELDS = ("from", "to", "cc", "tocc")
FIELDS = (*ADDRESS_FIELDS, "subject", "list", "header", "size")
_TEXT_OPS = ("contains", "not_contains", "is", "not_is", "starts", "ends",
             "matches", "not_matches")
OPS: dict[str, tuple[str, ...]] = {
    **{name: (*_TEXT_OPS[:4], "domain", "not_domain", *_TEXT_OPS[4:])
       for name in ADDRESS_FIELDS},
    "subject": _TEXT_OPS,
    "list": (*_TEXT_OPS, "exists", "not_exists"),
    "header": (*_TEXT_OPS, "exists", "not_exists"),
    "size": ("over", "under"),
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
ACTIONS = ("move", "copy", "read", "flag", "tag", "keep")
UNITS = {"": 1, "K": 1024, "M": 1024**2, "G": 1024**3}
_HEADER_NAME_RE = re.compile(r"^[!-9;-~]{1,128}$")  # printable ASCII, no colon
_NAME_LINE_RE = re.compile(r"^[ \t]*#[ \t]*rule:\[(.*)\][ \t]*$")
MAX_ITEMS = 500
MAX_PARTS = 50  # conditions or actions in one rule


class FormError(ValueError):
    """What is missing or wrong in a rule of the form, for the person."""

    def __init__(self, message: str, **values: Any):
        super().__init__(message)
        self.message = message
        self.values = values


@dataclass
class Condition:
    field: str
    op: str
    value: str = ""
    header: str = ""  # the header's name, when field is "header"


@dataclass
class Action:
    kind: str
    value: str = ""  # the folder, or the tag


@dataclass
class Rule:
    name: str = ""
    match: str = "all"  # all or any
    conditions: list[Condition] = field(default_factory=list)
    actions: list[Action] = field(default_factory=list)
    stop: bool = False
    lead: str = ""  # comments above the rule, kept as written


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


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------


def _quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _strings(values: list[str]) -> str:
    if len(values) == 1:
        return _quote(values[0])
    return "[" + ", ".join(_quote(value) for value in values) + "]"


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


def test_text(condition: Condition) -> str:
    """One condition as a Sieve test."""
    op = condition.op
    if condition.field == "size":
        return f"size :{op} {size_text(size_bytes(condition.value))}"
    negative = op.startswith("not_")
    op = op.removeprefix("not_")
    names = _HEADERS.get(condition.field) or [condition.header]
    if op == "exists":
        test = f"exists {_strings(names)}"
    elif op == "domain":
        test = f"address :domain :is {_strings(names)} {_quote(condition.value)}"
    else:
        kind = "address" if condition.field in ADDRESS_FIELDS and op in _ON_ADDRESS else "header"
        if op == "starts":
            match, key = ":matches", _wild(condition.value) + "*"
        elif op == "ends":
            match, key = ":matches", "*" + _wild(condition.value)
        else:
            match, key = ":" + op, condition.value
        test = f"{kind} {match} {_strings(names)} {_quote(key)}"
    return f"not {test}" if negative else test


def action_text(action: Action) -> str:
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


def rule_text(rule: Rule) -> str:
    """One rule as a Sieve if command, its name left out."""
    tests = [test_text(condition) for condition in rule.conditions]
    if len(tests) == 1:
        head = tests[0]
    else:
        joined = "".join(f"\n    {test}," for test in tests)[:-1]
        head = f"{'anyof' if rule.match == 'any' else 'allof'} ({joined}\n)"
    body = [action_text(action) for action in rule.actions]
    if rule.stop:
        body.append("stop;")
    lines = "".join(f"    {line}\n" for line in body)
    return f"if {head} {{\n{lines}}}"


def needs(sheet: Sheet) -> list[str]:
    """The extensions the rules of the form use."""
    kinds = {action.kind for item in sheet.items if isinstance(item, Rule)
             for action in item.actions}
    out = []
    if kinds & {"move", "copy"}:
        out.append("fileinto")
    if "copy" in kinds:
        out.append("copy")
    if kinds & {"read", "flag", "tag"}:
        out.append("imap4flags")
    return out


def write(sheet: Sheet) -> str:
    """The whole script."""
    requires = list(sheet.requires)
    requires += [name for name in needs(sheet) if name not in requires]
    out: list[str] = []
    if sheet.head.strip():
        out.append(sheet.head.strip("\n") + "\n")
    if requires:
        out.append(f"require {_strings(requires)};\n")
    for item in sheet.items:
        lines: list[str] = []
        if item.lead.strip():
            lines.append(item.lead.strip("\n"))
        if isinstance(item, Rule):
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
        return len(a.block) == len(b.block) and all(
            _same(x, y) for x, y in zip(a.block, b.block, strict=True)
        )
    return True


def _parsed(text: str) -> _Node:
    return _Parser(_tokens(text)).commands()[0]


def _parsed_test(text: str) -> _Node:
    return _Parser(_tokens(text)).test()


def _field_names(names: list[str]) -> list[tuple[str, str]]:
    """The fields a list of header names can be, best first."""
    out = [(name, "") for name, headers in _HEADERS.items() if headers == names]
    if len(names) == 1 and _HEADER_NAME_RE.match(names[0]):
        out.append(("header", names[0]))
    return out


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
        return [Condition("size", tags[0][1:], size_text(int(rest[0].value)))]
    if test.name == "exists":
        if tags or len(rest) != 1 or rest[0].kind != "strings":
            return []
        return [Condition(name, prefix + "exists", "", header)
                for name, header in _field_names(list(rest[0].value))
                if "exists" in OPS[name]]
    if test.name not in ("header", "address"):
        return []
    if len(rest) != 2 or any(arg.kind != "strings" for arg in rest) or len(rest[1].value) != 1:
        return []
    match = next((tag for tag in tags if tag in (":is", ":contains", ":matches")), ":is")
    value = str(rest[1].value[0])
    if ":domain" in tags:
        ops = ["domain"]
    elif match == ":matches":
        ops = ["matches"]
        if not negative and value.endswith("*") and value[:-1] == _wild(_literal(value[:-1])):
            ops.insert(0, "starts")
        if not negative and value.startswith("*") and value[1:] == _wild(_literal(value[1:])):
            ops.insert(0, "ends")
    else:
        ops = [match[1:]]
    out = []
    for name, header in _field_names(list(rest[0].value)):
        for op in ops:
            if prefix + op not in OPS[name]:
                continue
            if op == "starts":
                text = _literal(value[:-1])
            elif op == "ends":
                text = _literal(value[1:])
            else:
                text = value
            out.append(Condition(name, prefix + op, text, header))
    return out


def _literal(pattern: str) -> str:
    """The text a :matches pattern without wildcards matches."""
    return re.sub(r"\\(.)", r"\1", pattern)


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


def _rule(node: _Node, name: str, lead: str) -> Rule | None:
    """The rule of the form an if command is, when it writes back the same."""
    if node.name != "if" or node.args or len(node.tests) != 1 or not node.block:
        return None
    test = node.tests[0]
    if test.name in ("allof", "anyof"):
        if test.args or not 2 <= len(test.tests) <= MAX_PARTS:
            return None
        match, parts = ("all" if test.name == "allof" else "any"), test.tests
    else:
        match, parts = "all", [test]
    conditions = []
    for part in parts:
        found = next(
            (c for c in _conditions(part) if _same(_parsed_test(test_text(c)), part)), None
        )
        if found is None:
            return None
        conditions.append(found)
    actions: list[Action] = []
    stop = False
    for at, command in enumerate(node.block):
        if command.name == "stop" and at == len(node.block) - 1:
            stop = True
            continue
        action = _action(command)
        if action is None:
            return None
        actions.append(action)
    if len(actions) > MAX_PARTS:
        return None
    rule = Rule(name, match, conditions, actions, stop, lead)
    return rule if _same(_parsed(rule_text(rule)), node) else None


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
        nodes = _Parser(tokens[first:last]).commands()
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
        rule = _rule(node, name, lead) if len(nodes) == 1 else None
        sheet.items.append(rule if rule is not None else Raw(text, gap))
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
        rule = Rule(
            name=" ".join(_text(form, f"{item}.name").split())[:200],
            match="any" if _text(form, f"{item}.match") == "any" else "all",
            stop=bool(form.get(f"{item}.stop")),
            lead=lead,
        )
        for cond in _ids(form, f"{item}.cond", MAX_PARTS):
            key = f"{item}.{cond}"
            value = _text(form, f"{key}.value").strip()
            unit = _text(form, f"{key}.unit").strip().upper()
            if _text(form, f"{key}.field") == "size" and unit in ("K", "M", "G"):
                value += unit
            rule.conditions.append(Condition(
                _text(form, f"{key}.field"), _text(form, f"{key}.op"), value,
                _text(form, f"{key}.header").strip(),
            ))
        for act in _ids(form, f"{item}.act", MAX_PARTS):
            key = f"{item}.{act}"
            rule.actions.append(Action(_text(form, f"{key}.kind"),
                                       _text(form, f"{key}.value").strip()))
        sheet.items.append(rule)
    return sheet


def check(sheet: Sheet) -> None:
    """:class:`FormError` for the first rule that cannot be written."""
    for number, item in enumerate(sheet.items, start=1):
        if isinstance(item, Rule):
            _check_rule(item, number)


def _check_rule(rule: Rule, number: int) -> None:
    if not rule.conditions:
        raise FormError(N_("Rule {number} has no condition."), number=number)
    if not rule.actions and not rule.stop:
        raise FormError(N_("Rule {number} does nothing: add an action."), number=number)
    for condition in rule.conditions:
        if condition.field not in OPS or condition.op not in OPS[condition.field]:
            raise FormError(N_("Rule {number} has a condition this form does not know."),
                            number=number)
        if condition.field == "header" and not _HEADER_NAME_RE.match(condition.header):
            raise FormError(N_("Rule {number}: give the name of the header, without a colon "
                               "(List-Id, X-Spam-Flag...)."), number=number)
        if condition.field == "size":
            try:
                size = size_bytes(condition.value)
            except FormError:
                size = 0
            if size <= 0:
                raise FormError(N_("Rule {number}: give the size as a whole number above 0."),
                                number=number)
        elif not condition.op.endswith("exists") and not condition.value:
            raise FormError(N_("Rule {number} has a condition without a value."),
                            number=number)
    for action in rule.actions:
        if action.kind not in ACTIONS:
            raise FormError(N_("Rule {number} has an action this form does not know."),
                            number=number)
        if action.kind in ("move", "copy") and not action.value:
            raise FormError(N_("Rule {number}: choose the folder."), number=number)
        if action.kind == "tag" and (
            not _FLAG_RE.match(action.value) or action.value.startswith("\\")
        ):
            raise FormError(N_("Rule {number}: a tag is one word, without spaces, brackets, "
                               "quotes or backslashes."), number=number)
