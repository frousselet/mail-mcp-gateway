"""What a connector holds decides the tools, prompts and resources it shows.

A connector with only a mailbox shows the mail tools; one with a calendar
account and an address book shows those tools and not the mail ones. The MCP
specification lets the list vary with the authorization presented on the
request (2026-07-28, server/tools), and a token of the gateway names one
connector.

Each tool belongs to one kind. A new tool, or a new kind of account, is added
here: a test fails while a registered tool has no kind.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

ACCOUNTS = "accounts"  # list_accounts: shown by every connector
MAIL = "mail"
FILTERS = "filters"  # Sieve on the mail server, for the mailboxes with the option
CALENDARS = "calendars"  # events and tasks
CONTACTS = "contacts"
SHARES = "shares"  # file shares (SMB)
FEEDS = "feeds"  # news feeds (FreshRSS)

TOOLS: dict[str, str] = {
    "list_accounts": ACCOUNTS,
    # Mail
    "check_account": MAIL,
    "list_folders": MAIL,
    "folder_status": MAIL,
    "list_messages": MAIL,
    "search_messages": MAIL,
    "search_fulltext": MAIL,
    "search_semantic": MAIL,
    "search_spam": MAIL,
    "search_trash": MAIL,
    "get_message": MAIL,
    "get_thread": MAIL,
    "get_attachment": MAIL,
    "get_raw_message": MAIL,
    "send_message": MAIL,
    "reply_message": MAIL,
    "forward_message": MAIL,
    "save_draft": MAIL,
    "edit_message": MAIL,
    "update_draft": MAIL,
    "send_draft": MAIL,
    "mark_messages": MAIL,
    "move_messages": MAIL,
    "delete_messages": MAIL,
    "create_folder": MAIL,
    "delete_folder": MAIL,
    "list_subscriptions": MAIL,
    "unsubscribe": MAIL,
    "get_rules": MAIL,
    "set_rules": MAIL,
    # Filters on the mail server
    "list_filters": FILTERS,
    "get_filter": FILTERS,
    "set_filter": FILTERS,
    "delete_filter": FILTERS,
    # Calendars: events, then tasks
    "list_calendars": CALENDARS,
    "list_events": CALENDARS,
    "search_events": CALENDARS,
    "search_calendars": CALENDARS,
    "get_event": CALENDARS,
    "create_event": CALENDARS,
    "update_event": CALENDARS,
    "delete_event": CALENDARS,
    "respond_to_event": CALENDARS,
    "find_free_time": CALENDARS,
    "list_tasks": CALENDARS,
    "get_task": CALENDARS,
    "create_task": CALENDARS,
    "update_task": CALENDARS,
    "complete_task": CALENDARS,
    "delete_task": CALENDARS,
    # Contacts
    "search_contacts": CONTACTS,
    "get_contact": CONTACTS,
    # File shares. save_attachment needs a mailbox too; it says so when called
    # without one.
    "list_files": SHARES,
    "find_files": SHARES,
    "search_files": SHARES,
    "get_file": SHARES,
    "save_attachment": SHARES,
    "put_file": SHARES,
    "make_folder": SHARES,
    "move_file": SHARES,
    "delete_file": SHARES,
    # News feeds
    "list_feeds": FEEDS,
    "list_articles": FEEDS,
    "search_articles": FEEDS,
    "get_article": FEEDS,
    "mark_articles": FEEDS,
    "mark_all_read": FEEDS,
    "subscribe_feed": FEEDS,
}

# A prompt is shown when the connector holds one of its kinds.
PROMPTS: dict[str, frozenset[str]] = {
    "triage": frozenset({MAIL}),
    "unread": frozenset({MAIL}),
    "today": frozenset({MAIL, CALENDARS}),
    "reply": frozenset({MAIL}),
}

RESOURCE_TEMPLATES: dict[str, str] = {
    "folder": MAIL,
    "message": MAIL,
}

# What a connector lacks, as a call to a tool it does not show says it.
MISSING: dict[str, str] = {
    MAIL: "mailbox",
    FILTERS: "mailbox with filters (Sieve)",
    CALENDARS: "calendar account",
    CONTACTS: "address book",
    SHARES: "file share",
    FEEDS: "FreshRSS account",
}


def kinds(
    mailboxes: Iterable[Any], calendars: Iterable[Any], address_books: Iterable[Any],
    shares: Iterable[Any] = (), feeds: Iterable[Any] = (),
) -> frozenset[str]:
    """The kinds of a connector, from its accounts (objects or stored records)."""
    boxes = list(mailboxes)
    held = {ACCOUNTS}
    if boxes:
        held.add(MAIL)
    if any(_flag(box, "sieve") for box in boxes):
        held.add(FILTERS)
    if any(True for _ in calendars):
        held.add(CALENDARS)
    if any(True for _ in address_books):
        held.add(CONTACTS)
    if any(True for _ in shares):
        held.add(SHARES)
    if any(True for _ in feeds):
        held.add(FEEDS)
    return frozenset(held)


def record_kinds(record: dict[str, Any]) -> frozenset[str]:
    """The kinds of a stored connector, read without decrypting anything."""
    return kinds(
        record.get("accounts", {}).values(),
        record.get("calendars", {}).values(),
        record.get("contacts", {}).values(),
        record.get("shares", {}).values(),
        record.get("feeds", {}).values(),
    )


def _flag(account: Any, name: str) -> bool:
    if isinstance(account, dict):
        return bool(account.get(name))
    return bool(getattr(account, name, False))


# ``held`` is None outside a request (no caller): everything is shown.


def shows_tool(name: str, held: frozenset[str] | None) -> bool:
    return held is None or TOOLS.get(name, ACCOUNTS) in held


def missing_for_tool(name: str, held: frozenset[str] | None) -> str:
    """What the connector lacks for this tool, or "" when it shows it."""
    if shows_tool(name, held):
        return ""
    return MISSING[TOOLS[name]]


def shows_prompt(name: str, held: frozenset[str] | None) -> bool:
    needed = PROMPTS.get(name)
    return held is None or needed is None or bool(needed & held)


def shows_template(name: str, held: frozenset[str] | None) -> bool:
    return held is None or RESOURCE_TEMPLATES.get(name, ACCOUNTS) in held
