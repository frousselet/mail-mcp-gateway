"""Data loss prevention: the sensitive data in what an agent sends out.

What is looked for, on this server and nowhere else:

- ``iban``: a bank account number whose check digits are right (ISO 13616,
  read by python-stdnum);
- ``card``: a payment card number of a known network whose Luhn digit is
  right;
- ``nir``: a French social security number whose key is right;
- ``private_key``: a private key in PEM or OpenSSH form;
- ``token``: an API token of a well-known service, by its prefix (GitHub,
  GitLab, AWS, Anthropic, OpenAI, Slack, Stripe, Google);
- ``code``: a one-time code next to the words that announce one ("code de
  vérification", "verification code", "OTP"...);
- ``password``: a password given after "password:" or "mot de passe :";
- ``new_recipient``: an address never seen in the mailbox (found by the
  server module, which knows the index and the contacts).

A pattern alone is not enough where a check digit exists: Microsoft Purview
reads the same numbers with a pattern, a checksum and nearby words for the
same reason (false positives). SIREN and SIRET numbers are left out: the
Sirene register is open data.

Each mailbox chooses, for each kind, what happens (:data:`ACTIONS`): nothing,
a line in the activity log, a warning (the user's confirmation form lists
what was found; without a form, the message is kept as a draft), or a
refusal. Where several kinds are found, the strictest action wins. A finding
is never written whole anywhere: :attr:`Finding.sample` is masked.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from email import message_from_bytes, policy
from email.message import Message
from typing import Any
from urllib.parse import urlsplit

from stdnum import iban as iban_number
from stdnum import luhn
from stdnum.fr import nir as nir_number

from mail_mcp import extract
from mail_mcp.i18n import N_
from mail_mcp.message import decode_value, html_to_text

logger = logging.getLogger("mail-mcp.dlp")

CATEGORIES = (
    "iban", "card", "nir", "private_key", "token", "code", "password", "new_recipient",
)
# What each kind is called, in the agent's results and as the key of the UI
# text (mail_mcp.ui translates it).
LABELS = {
    "iban": N_("IBAN"),
    "card": N_("Card number"),
    "nir": N_("NIR"),
    "private_key": N_("Private key"),
    "token": N_("API token"),
    "code": N_("One-time code"),
    "password": N_("Password"),
    "new_recipient": N_("Unknown recipient"),
    "link": N_("Sign-in link"),
}
ACTIONS = ("off", "log", "warn", "block")
ACTION_LABELS = {
    "off": N_("Ignore"), "log": N_("Log"), "warn": N_("Warn"), "block": N_("Block"),
}
# A mailbox saved before this module existed logs only; the form of a new
# mailbox proposes a warning for every kind.
DEFAULT_ACTION = "log"
NEW_MAILBOX_ACTION = "warn"

# The most text read from one message: its own text and its files.
TEXT_CHARS = 2_000_000
FILE_CHARS = 1_000_000
NESTING = 3  # attached messages read inside one another


@dataclass(frozen=True)
class Finding:
    category: str
    sample: str  # masked: never the whole value
    where: str = ""  # "text", "subject", a file name, "forwarded message"

    def describe(self) -> str:
        label = LABELS.get(self.category, self.category)
        return f"{label} {self.sample}".strip()

    def as_dict(self) -> dict[str, str]:
        return {"category": self.category, "sample": self.sample, "where": self.where}


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


def settings(value: Any) -> dict[str, str]:
    """A mailbox's choices, cleaned: a known action for each known kind."""
    out: dict[str, str] = {}
    if isinstance(value, dict):
        for category, action in value.items():
            if category in CATEGORIES and action in ACTIONS:
                out[category] = action
    return out


def action_of(choices: dict[str, str] | None, category: str) -> str:
    return (choices or {}).get(category) or DEFAULT_ACTION


def strictest(actions: list[str]) -> str:
    """The action that wins: block, then warn, then log, then off."""
    ranked = [a for a in actions if a in ACTIONS]
    return max(ranked, key=ACTIONS.index) if ranked else "off"


# ---------------------------------------------------------------------------
# Detectors
# ---------------------------------------------------------------------------

_PRIVATE_KEY = re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----")
_TOKENS = re.compile(
    r"(?<![A-Za-z0-9_-])(?:"
    r"(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36}"
    r"|github_pat_[A-Za-z0-9_]{80,}"
    r"|glpat-[A-Za-z0-9_-]{20,}"
    r"|(?:AKIA|ASIA)[A-Z0-9]{16}"
    r"|sk-ant-[A-Za-z0-9_-]{20,}"
    r"|sk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_-]{32,}"
    r"|xox[abprs]-[A-Za-z0-9-]{10,}"
    r"|(?:sk|rk)_live_[A-Za-z0-9]{20,}"
    r"|AIza[0-9A-Za-z_-]{35}"
    r")(?![A-Za-z0-9_-])"
)
_IBAN = re.compile(
    r"(?<![A-Za-z0-9])[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){2,7}(?:[ ]?[A-Z0-9]{1,3})?(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_NIR = re.compile(
    r"(?<![\dA-Za-z])[12](?:[ .]?\d){4}[ .]?(?:\d{2}|2[AB])(?:[ .]?\d){6}[ .]?\d{2}(?![\dA-Za-z])",
    re.IGNORECASE,
)
_CARD = re.compile(r"(?<![\d.,-])\d(?:[ -]?\d){12,18}(?![\d,-]|\.\d)")
_CODE_WORDS = (
    r"code de v[ée]rification|code de validation|code de confirmation|code de s[ée]curit[ée]"
    r"|code d['\u2019]acc[èe]s|code de connexion|code [àa] usage unique"
    r"|code temporaire|code (?:secret|sms)|votre code|ton code"
    r"|verification code|confirmation code|security code|sign-in code|login code"
    r"|one-time code|one time code|one-time password|one time password|passcode"
    r"|your code|\bOTP\b|\b2FA\b|\bTOTP\b"
)
_CODE = re.compile(
    rf"(?i)(?:{_CODE_WORDS})([^\d\n]{{0,40}}?)(?<![\d.,-])(\d{{4,8}}|\d{{3}}[ -]\d{{3}})"
    r"(?![\d,]|\.\d)"
)
# Codes that are not secrets: "votre code postal : 75011", "code promo 2026".
_NOT_A_SECRET_CODE = re.compile(
    r"(?i)postal|promo|zip|client|produit|article|r[ée]duction|discount|coupon|r[ée]f[ée]rence"
)
_PASSWORD = re.compile(
    r"(?i)\b(?:mot de passe|password|passwd|mdp|pwd)\b(?:\s*\([^)\n]{0,30}\))?"
    r"\s*(?::|=|est\s*:|is\s*:)\s*(\S{4,})"
)
_HIDDEN_VALUE = re.compile(r"^[*•.xX_-]+$|^<[^>]*>$|^\[[^\]]*\]$|^\{\{.*\}\}$")

# The networks a card number may come from, by its first digits (IIN).
_CARD_PREFIXES = re.compile(
    r"^(?:4|5[1-5]|2(?:2[2-9][1-9]|2[3-9]\d|[3-6]\d\d|7[01]\d|720)|3[47]|3(?:0[0-5]|[68])"
    r"|35(?:2[89]|[3-8]\d)|6(?:011|5|4[4-9]|2))"
)


def _digits(text: str) -> str:
    return re.sub(r"\D", "", text)


def _mask_middle(value: str, head: int, tail: int) -> str:
    compact = re.sub(r"\s", "", value)
    if len(compact) <= head + tail:
        return "••••"
    return f"{compact[:head]} •••• {compact[-tail:]}".strip()


def _token_sample(value: str) -> str:
    match = re.match(r"^(github_pat_|sk-ant-|sk-proj-|sk-svcacct-|sk-admin-|sk-|"
                     r"[a-z]{2,4}_live_|xox[a-z]-|glpat-|gh[a-z]_|AKIA|ASIA|AIza)", value)
    return (match.group(1) if match else value[:3]) + "••••"


class _Spans:
    """The parts of a text already claimed by a finding, so that a number is
    counted once (the digits of an IBAN are not also a card number)."""

    def __init__(self) -> None:
        self._taken: list[tuple[int, int]] = []

    def free(self, start: int, end: int) -> bool:
        return all(end <= s or start >= e for s, e in self._taken)

    def take(self, start: int, end: int) -> None:
        self._taken.append((start, end))


def find(text: str, where: str = "") -> list[Finding]:
    """The sensitive data in ``text``, masked, one finding per distinct value."""
    found: list[Finding] = []
    seen: set[tuple[str, str]] = set()
    for finding, _, _, key in _scan(text[:TEXT_CHARS] if text else "", where):
        if (finding.category, key) not in seen:
            seen.add((finding.category, key))
            found.append(finding)
    return found


def _scan(
    text: str, where: str = "", *, links: bool = False
) -> list[tuple[Finding, int, int, str]]:
    """Every finding in ``text`` with where it stands: ``(finding, start, end, key)``.

    ``links``: also the links that sign someone in or reset a password, which
    are masked in what the agent reads but not looked for in what it sends.
    """
    if not text:
        return []
    spans = _Spans()
    found: list[tuple[Finding, int, int, str]] = []

    def add(category: str, sample: str, start: int, end: int, key: str = "") -> None:
        spans.take(start, end)
        found.append((Finding(category, sample, where), start, end, key or sample))

    if links:
        for match in _URL.finditer(text):
            url = match.group(0).rstrip(".,;:!?)]}'\"")
            parts = urlsplit(url)
            if _ACCESS_LINK.search(f"{parts.path}?{parts.query}#{parts.fragment}"):
                add("link", f"{parts.scheme}://{parts.netloc}/••••",
                    match.start(), match.start() + len(url), url)

    for match in _PRIVATE_KEY.finditer(text):
        add("private_key", "", match.start(), match.end(), str(match.start()))
    for match in _TOKENS.finditer(text):
        value = match.group(0)
        add("token", _token_sample(value), match.start(), match.end(), value)
    for match in _IBAN.finditer(text):
        candidate = match.group(0).upper()
        # The pattern may take a word that follows: shorten until it checks.
        parts = candidate.split(" ")
        while parts:
            joined = " ".join(parts)
            if iban_number.is_valid(joined):
                end = match.start() + len(joined)
                if spans.free(match.start(), end):
                    compact = iban_number.compact(joined)
                    add("iban", _mask_middle(compact, 4, 4), match.start(), end, compact)
                break
            if len(parts) == 1:
                break
            parts.pop()
    for match in _NIR.finditer(text):
        compact = re.sub(r"[ .]", "", match.group(0)).upper()
        if spans.free(match.start(), match.end()) and nir_number.is_valid(compact):
            add("nir", f"{compact[0]} •••• {compact[-2:]}", match.start(), match.end(), compact)
    for match in _CARD.finditer(text):
        digits = _digits(match.group(0))
        if not 13 <= len(digits) <= 19 or len(set(digits)) == 1:
            continue
        if not _CARD_PREFIXES.match(digits) or not luhn.is_valid(digits):
            continue
        if spans.free(match.start(), match.end()):
            add("card", f"•••• {digits[-4:]}", match.start(), match.end(), digits)
    for match in _CODE.finditer(text):
        start, end = match.span(2)
        if spans.free(start, end) and not _NOT_A_SECRET_CODE.search(match.group(1)):
            digits = _digits(match.group(2))
            add("code", "•" * len(digits), start, end, digits)
    for match in _PASSWORD.finditer(text):
        value = match.group(1).rstrip(".,;)")
        start, end = match.span(1)
        if len(value) < 4 or _HIDDEN_VALUE.match(value) or not spans.free(start, end):
            continue
        if value.lower().startswith(("http://", "https://", "www.")):
            continue  # "mot de passe : https://..." is a link, not the password
        add("password", "••••", start, end, value)
    return found


# What the agent never reads where its connector masks: the data a message
# carries to let someone in, or to pay.
MASKED = ("code", "link", "card", "iban")
_URL = re.compile(r"https?://[^\s<>\"'`]+", re.IGNORECASE)
_ACCESS_LINK = re.compile(
    r"(?i)reset|password|passwd|mot-?de-?passe|motdepasse|recover|forgot|oubli"
    r"|magic|one-?time|otp|verify|verification|v[ée]rif|confirm|activat|login|log-in"
    r"|signin|sign-in|sign_in|connexion|auth|token|invite|invitation"
)


def mask(text: str) -> tuple[str, int]:
    """``text`` with its one-time codes, sign-in links, card numbers and IBAN
    replaced by their masked sample; and how many were."""
    if not text:
        return text, 0
    hits = [
        (start, end, finding.sample)
        for finding, start, end, _ in _scan(text, links=True)
        if finding.category in MASKED
    ]
    for start, end, sample in sorted(hits, reverse=True):
        text = text[:start] + sample + text[end:]
    return text, len(hits)


# ---------------------------------------------------------------------------
# A whole message on its way out
# ---------------------------------------------------------------------------


def _decoded(part: Message) -> str:
    try:
        payload = part.get_payload(decode=True) or b""
    except Exception:
        return ""
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except LookupError:
        return payload.decode("utf-8", errors="replace")


def _pieces(
    message: Message, *, ocr: bool, label: str, depth: int, texts: list, files: list
) -> None:
    """Gather the texts (``(where, text)``) and files of a message, attached
    messages included."""
    subject = decode_value(message.get("Subject") or "")
    if subject:
        texts.append((label or "subject", subject))
    _part_pieces(message, ocr=ocr, label=label, depth=depth, texts=texts, files=files)


def _part_pieces(
    part: Message, *, ocr: bool, label: str, depth: int, texts: list, files: list
) -> None:
    content_type = part.get_content_type()
    if content_type == "message/rfc822":
        if depth >= NESTING:
            return
        for inner in part.get_payload() or []:
            if isinstance(inner, Message):
                _pieces(inner, ocr=ocr, label="forwarded message", depth=depth + 1,
                        texts=texts, files=files)
        return
    if part.is_multipart():
        for child in part.iter_parts():
            _part_pieces(child, ocr=ocr, label=label, depth=depth, texts=texts, files=files)
        return
    filename = decode_value(part.get_filename() or "")
    disposition = (part.get_content_disposition() or "").lower()
    if not filename and disposition != "attachment" and content_type in ("text/plain", "text/html"):
        text = _decoded(part)
        if content_type == "text/html":
            text = html_to_text(text)
        texts.append((label or "text", text))
        return
    kind = extract.kind_of(content_type, filename, disposition or "attachment", ocr=ocr)
    if kind is None:
        return
    try:
        payload = part.get_payload(decode=True) or b""
    except Exception:
        return
    files.append((kind, filename or content_type, payload, part.get_content_charset() or "",
                  content_type))


def _read_files(files: list[extract.File], ocr: bool) -> list[tuple[str, str]]:
    """The text of each file, read as the index reads them (sandboxed)."""
    out = []
    left = FILE_CHARS
    for kind, filename, data, charset, content_type in files:
        if left <= 0:
            break
        try:
            reading = extract.read_file(
                kind, data, charset=charset, content_type=content_type,
                filename=filename, max_chars=left, ocr=ocr,
            )
        except Exception as e:
            logger.debug("Could not read %r for DLP: %s", filename, e)
            continue
        if reading.text:
            out.append((filename, reading.text))
            left -= len(reading.text)
    return out


async def scan_message(raw: bytes, *, ocr: bool = False) -> list[Finding]:
    """The sensitive data in a message about to go out: subject, text, the
    messages it forwards and the files it carries."""
    try:
        message = message_from_bytes(raw, policy=policy.default)
    except Exception:
        return []
    texts: list[tuple[str, str]] = []
    files: list[extract.File] = []
    _pieces(message, ocr=ocr, label="", depth=0, texts=texts, files=files)
    if files:
        texts += await asyncio.to_thread(_read_files, files, ocr)
    return scan_texts(texts)


async def masked_in_message(raw: bytes) -> int:
    """How many values :func:`mask` would hide in a whole message: its
    subject, text, the messages it forwards and the text of its files."""
    try:
        message = message_from_bytes(raw, policy=policy.default)
    except Exception:
        return 0
    texts: list[tuple[str, str]] = []
    files: list[extract.File] = []
    _pieces(message, ocr=False, label="", depth=0, texts=texts, files=files)
    if files:
        texts += await asyncio.to_thread(_read_files, files, False)
    return sum(mask(text)[1] for _, text in texts)


def scan_texts(pieces: list[tuple[str, str]]) -> list[Finding]:
    """:func:`find` over several labelled texts, one finding per value."""
    found: list[Finding] = []
    seen: set[tuple[str, str]] = set()
    for where, text in pieces:
        for finding in find(text, where):
            if (finding.category, finding.sample) not in seen:
                seen.add((finding.category, finding.sample))
                found.append(finding)
    return found
