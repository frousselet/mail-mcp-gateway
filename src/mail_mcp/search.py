"""Build IMAP SEARCH criteria from the arguments an agent passes.

The IMAP search grammar (RFC 3501, 6.4.4) is positional and quoting-sensitive,
so the tools expose named filters and this module turns them into the byte
tokens ``imaplib`` sends. Values go out as UTF-8 with ``CHARSET UTF-8``, which
every modern server accepts; :mod:`mail_mcp.imap_client` falls back to ASCII
when one does not.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta

_MONTHS = (
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
)
_RELATIVE_RE = re.compile(r"^(\d+)\s*([dwmy])$", re.IGNORECASE)


class SearchError(ValueError):
    """Raised when a search argument cannot be turned into IMAP criteria."""


def parse_day(value: str | date | datetime) -> date:
    """Read a date as the tools accept it: ``2026-09-21``, ``today``, ``7d``..."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value

    text = str(value).strip()
    relative = _RELATIVE_RE.match(text)
    if relative:
        amount, unit = int(relative.group(1)), relative.group(2).lower()
        days = {"d": 1, "w": 7, "m": 30, "y": 365}[unit] * amount
        return date.today() - timedelta(days=days)
    lowered = text.lower()
    if lowered == "today":
        return date.today()
    if lowered == "yesterday":
        return date.today() - timedelta(days=1)
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%b-%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise SearchError(
        f"{value!r} is not a date I understand. Use YYYY-MM-DD, 'today', "
        "'yesterday', or a relative age such as '7d', '2w', '6m'."
    )


def imap_date(value: str | date | datetime) -> str:
    """Format a date the way IMAP wants it: ``01-Jan-2024``."""
    day = parse_day(value)
    return f"{day.day:02d}-{_MONTHS[day.month - 1]}-{day.year}"


def _reject_control_characters(value: str, field: str = "value") -> None:
    """Refuse anything that could end the IMAP command line.

    IMAP commands are CRLF-terminated and ``imaplib`` appends that terminator
    without inspecting what it is sending, so a carriage return inside an
    argument does not stay inside the argument: everything after it is read by
    the server as a new command on the same authenticated connection. Quoting
    cannot help, because the line ends before the closing quote is reached.
    """
    for character in value:
        if character in "\r\n\x00" or (ord(character) < 0x20 and character != "\t"):
            raise SearchError(
                f"The {field} contains a control character, which IMAP does not "
                "allow inside a search term. Remove it and try again."
            )


def _quoted(value: str) -> bytes:
    _reject_control_characters(value, "search term")
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return b'"' + escaped.encode("utf-8") + b'"'


def build_criteria(
    *,
    query: str | None = None,
    sender: str | None = None,
    recipient: str | None = None,
    subject: str | None = None,
    body: str | None = None,
    since: str | None = None,
    before: str | None = None,
    unread: bool | None = None,
    flagged: bool | None = None,
    answered: bool | None = None,
    has_attachment: bool = False,
    larger_than: int | None = None,
    raw: str | None = None,
) -> list[bytes]:
    """Turn named filters into IMAP SEARCH tokens (ANDed together)."""
    criteria: list[bytes] = []

    if sender:
        criteria += [b"FROM", _quoted(sender)]
    if recipient:
        criteria += [b"TO", _quoted(recipient)]
    if subject:
        criteria += [b"SUBJECT", _quoted(subject)]
    if body:
        criteria += [b"BODY", _quoted(body)]
    if query:
        criteria += [b"TEXT", _quoted(query)]
    if since:
        criteria += [b"SINCE", imap_date(since).encode()]
    if before:
        criteria += [b"BEFORE", imap_date(before).encode()]
    if unread is True:
        criteria.append(b"UNSEEN")
    elif unread is False:
        criteria.append(b"SEEN")
    if flagged is True:
        criteria.append(b"FLAGGED")
    elif flagged is False:
        criteria.append(b"UNFLAGGED")
    if answered is True:
        criteria.append(b"ANSWERED")
    elif answered is False:
        criteria.append(b"UNANSWERED")
    if has_attachment:
        # IMAP has no attachment predicate; multipart/mixed is the usual proxy
        # and matches what mail clients do.
        criteria += [b"HEADER", b"Content-Type", _quoted("multipart/mixed")]
    if larger_than:
        criteria += [b"LARGER", str(int(larger_than)).encode()]
    if raw:
        # split() already drops newlines, but be explicit: this is the one
        # argument whose tokens are passed through unquoted.
        _reject_control_characters(raw, "raw query")
        criteria += [token.encode("utf-8") for token in raw.split()]

    return criteria or [b"ALL"]


def describe(criteria: list[bytes]) -> str:
    """Render criteria back as the IMAP command text, for tool output."""
    return " ".join(token.decode("utf-8", errors="replace") for token in criteria)
