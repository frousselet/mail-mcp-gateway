"""The pages, rendered server-side.

Every page is a function returning a string. The stylesheet and the script live
in :mod:`mail_mcp.assets` and are linked, never inlined, so the HTML carries no
``style`` or ``on*`` attribute and a strict Content-Security-Policy can forbid
both. Behaviour is attached by ``data-action`` hooks that the script binds on a
delegated listener.

Two rules hold throughout:

- every interpolated value goes through :func:`esc`, and no value is ever
  placed in a JavaScript context, because HTML escaping is not JavaScript
  escaping and an attribute is decoded before its script is parsed;
- anything destructive is confirmed by a server-rendered page, not by a
  ``confirm()`` dialog, so the guard survives scripting being off.
"""

from __future__ import annotations

import contextvars
import html
import re
from typing import Any

from mail_mcp import charts
from mail_mcp.assets import CSS_VERSION, JS_VERSION

PRODUCT = "Mail MCP Gateway"

# The anti-forgery token of the request being rendered, set by the web app.
CSRF_TOKEN: contextvars.ContextVar[str] = contextvars.ContextVar("csrf_token", default="")
# Whether the signed-in user owns the gateway, set by the web app: the
# masthead links to the admin pages for them only.
IS_ADMIN: contextvars.ContextVar[bool] = contextvars.ContextVar("is_admin", default=False)
_POST_FORM_RE = re.compile(r'(<form\b[^>]*\bmethod="post"[^>]*>)', re.IGNORECASE)


def _with_csrf(markup: str) -> str:
    """Give every POST form on the page the session's anti-forgery token.

    Done once, here, so no form can be written without it. The pattern only
    ever meets markup this module wrote: interpolated values are escaped, so
    they cannot contain a literal ``<form``.
    """
    token = CSRF_TOKEN.get()
    if not token:
        return markup
    field = f'<input type="hidden" name="csrf" value="{esc(token)}">'
    return _POST_FORM_RE.sub(lambda match: match.group(1) + field, markup)


def esc(value: Any) -> str:
    """HTML-escape a value for either element or attribute position."""
    return html.escape(str(value if value is not None else ""), quote=True)


# ---------------------------------------------------------------------------
# Shell
# ---------------------------------------------------------------------------


def page(
    body: str,
    *,
    title: str,
    nav: str = "",
    after: str = "",
    wide: bool = False,
    email: str = "",
    current: str = "",
) -> str:
    """Wrap a body in the document shell.

    ``title`` names the page: seven tabs called "Mail MCP Gateway" are no help
    to anyone halfway through setup. ``email`` is the signed-in user: with it
    the masthead carries the navigation, without it the page is drawn as the
    outside of the envelope (sign-in, sign-up, a refused request).
    """
    outside = not email
    return f"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)} - {PRODUCT}</title>
<link rel="stylesheet" href="/assets/app.css?v={CSS_VERSION}">
<script src="/assets/app.js?v={JS_VERSION}" defer></script>
</head>
<body class="{'outside' if outside else 'inside'}"{f' data-after="{esc(after)}"' if after else ""}>
<a class="skip" href="#main">Skip to content</a>
{_with_csrf(_masthead(email, current))}
<div class="shell{' shell-wide' if wide else ''}">
{_with_csrf(nav)}
<main id="main">
{_with_csrf(body)}
</main>
</div>
</body></html>"""


def _mark() -> str:
    """The product mark: a postmark ring and its cancellation lines."""
    return (
        '<svg class="mark" viewBox="0 0 48 28" aria-hidden="true" focusable="false">'
        '<circle cx="14" cy="14" r="12.5" fill="none" stroke="currentColor" stroke-width="2.2"/>'
        '<circle cx="14" cy="14" r="6.5" fill="none" stroke="currentColor" stroke-width="1.6"/>'
        '<path d="M23 8.5q4-3 8 0t8 0t8 0M23 14q4-3 8 0t8 0t8 0M23 19.5q4-3 8 0t8 0t8 0" '
        'fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/>'
        "</svg>"
    )


def _masthead(email: str = "", current: str = "") -> str:
    """The product name, and the navigation once someone is signed in."""
    brand = f'<a class="brand" href="/">{_mark()}<span>{PRODUCT}</span></a>'
    if not email:
        return f'<header class="masthead"><div class="masthead-in">{brand}</div></header>'

    def link(href: str, text: str, key: str) -> str:
        mark = ' aria-current="page"' if key == current else ""
        return f'<a href="{esc(href)}"{mark}>{esc(text)}</a>'

    return f"""<header class="masthead"><div class="masthead-in">
  {brand}
  <nav class="main" aria-label="Main">
    {link("/", "Dashboard", "home")}
    {link("/connectors", "Connectors", "connectors")}
    {link("/logs", "Activity", "logs")}
    {link("/account", "Passkeys", "account")}
    {link("/admin", "Admin", "admin") if IS_ADMIN.get() else ""}
  </nav>
  <div class="who">
    <span class="who-email">{esc(email)}</span>
    <form method="post" action="/logout" class="inline">
      <button type="submit" class="linklike">Sign out</button>
    </form>
  </div>
</div></header>"""


def _header(title: str, aside: str = "", *, trail: list[tuple[str, str]] | None = None) -> str:
    """The page heading, with an optional action beside it.

    ``trail`` is the way back up, ``(label, href)`` from the top: it is drawn
    above the heading, ending with the page itself.
    """
    crumbs = _crumbs(trail, title) if trail else ""
    return f'{crumbs}<div class="page-head"><h1>{esc(title)}</h1>{aside}</div>'


def _crumbs(trail: list[tuple[str, str]], here: str) -> str:
    steps = "".join(f'<li><a href="{esc(href)}">{esc(label)}</a></li>' for label, href in trail)
    return (
        f'<nav class="crumbs" aria-label="Breadcrumb"><ol>{steps}'
        f'<li aria-current="page">{esc(here)}</li></ol></nav>'
    )


def _to_connector(connection_id: str, label: str) -> list[tuple[str, str]]:
    """Connectors, then the card of one connector."""
    return [("Connectors", "/connectors"),
            (label or "Connector", f"/connectors#c-{connection_id}")]


def _jump(links: list[tuple[str, str]]) -> str:
    """The index of a long page: ``(label, id of the section)``."""
    items = "".join(f'<a href="#{esc(target)}">{esc(label)}</a>' for label, target in links)
    return f'<nav class="jump" aria-label="On this page">{items}</nav>'


def _postmark(now: float) -> str:
    """The dashboard's stamp: the day, the month and the time it was drawn.

    Printed in the server's clock, then rewritten in the reader's own by the
    script (``data-ts-part``), the same way the activity log localises times.
    """
    import time as _time

    moment = _time.localtime(now)
    stamp = esc(f"{now:.0f}")
    return f"""<svg class="postmark" viewBox="0 0 140 140" aria-hidden="true" focusable="false">
  <defs>
    <path id="pm-top" d="M 23 70 A 47 47 0 0 1 117 70"/>
    <path id="pm-bottom" d="M 13 70 A 57 57 0 0 0 127 70"/>
  </defs>
  <circle cx="70" cy="70" r="66" fill="none" stroke="currentColor" stroke-width="3.2"/>
  <circle cx="70" cy="70" r="40" fill="none" stroke="currentColor" stroke-width="1.6"/>
  <text class="pm-ring" text-anchor="middle"><textPath href="#pm-top" startOffset="50%">{PRODUCT}</textPath></text>
  <text class="pm-ring" text-anchor="middle"><textPath href="#pm-bottom" startOffset="50%" data-ts="{stamp}" data-ts-part="time">{_time.strftime("%H:%M", moment)}</textPath></text>
  <text class="pm-day" x="70" y="76" text-anchor="middle" data-ts="{stamp}" data-ts-part="day">{_time.strftime("%d", moment)}</text>
  <text class="pm-month" x="70" y="95" text-anchor="middle" data-ts="{stamp}" data-ts-part="month">{_time.strftime("%b %Y", moment)}</text>
</svg>"""


def _notice(message: str, kind: str = "info") -> str:
    if not message:
        return ""
    role = ' role="alert"' if kind == "error" else ' role="status"'
    return f'<p class="notice notice-{esc(kind)}"{role}>{esc(message)}</p>'


def _badge(text: str, kind: str) -> str:
    return f'<span class="badge badge-{esc(kind)}">{esc(text)}</span>'


def access_badge(read_only: bool, drafts_only: bool = False) -> str:
    """Say in words what the agent may do; never colour alone."""
    if read_only:
        return _badge("Read only", "read")
    if drafts_only:
        return _badge("Drafts only", "read")
    return _badge("Can send and delete", "write")


def calendar_badge(read_only: bool) -> str:
    """What the agent may do with a calendar account, in words."""
    return _badge("Read only", "read") if read_only else _badge("Can change events and tasks", "write")


def _option_list(options: list[tuple[str, str]], selected: str) -> str:
    return "".join(
        f'<option value="{esc(value)}"{" selected" if value == selected else ""}>'
        f"{esc(text)}</option>"
        for value, text in options
    )


def _hidden(fields: dict[str, str]) -> str:
    return "".join(
        f'<input type="hidden" name="{esc(name)}" value="{esc(value)}">'
        for name, value in fields.items()
    )


SECURITY_CHOICES = [("ssl", "SSL/TLS"), ("starttls", "STARTTLS"), ("none", "None (plain)")]


# ---------------------------------------------------------------------------
# Accounts
# ---------------------------------------------------------------------------


def register_page(
    *,
    invite_required: bool = False,
    signed_in: bool = False,
    invited_email: str = "",
    invite: str = "",
) -> str:
    """Create the first account, add a passkey to the one you have, or give
    an account an administrator created its first passkey (``invite``)."""
    code_field = (
        '<label class="field" for="code">Invite code<span class="hint">This gateway asks for one '
        'before it will create an account.</span>'
        '<input id="code" name="code" autocomplete="off" required></label>'
        if invite_required and not invite
        else ""
    )
    if invite:
        intro = (
            "<p>An administrator created an account for you on this gateway. Create "
            "the passkey that signs in to it: Touch ID, Windows Hello, a security key, "
            "or your phone. There is no password.</p>"
        )
        button = "Create my passkey"
        email_field = (
            '<label class="field" for="email">Email<span class="hint">Set by the '
            "administrator.</span>"
            f'<input id="email" name="email" type="email" value="{esc(invited_email)}" '
            'readonly autocomplete="username webauthn"></label>'
            f'<input type="hidden" id="invite" value="{esc(invite)}">'
        )
    elif signed_in:
        intro = (
            "<p>Add a second passkey so losing one device does not lock you out of "
            "your own gateway.</p>"
        )
        button = "Add a passkey"
        email_field = (
            '<label class="field" for="email">Email<span class="hint">The account this passkey '
            "signs in to.</span>"
            '<input id="email" name="email" type="email" autocomplete="username webauthn" '
            'required></label>'
        )
    else:
        intro = (
            "<p>Your account is secured by a passkey: Touch ID, Windows Hello, a "
            "security key, or your phone. There is no password to choose or lose.</p>"
        )
        button = "Create my passkey"
        email_field = (
            '<label class="field" for="email">Email<span class="hint">Only used to tell your '
            "accounts apart. It is never contacted.</span>"
            '<input id="email" type="email" name="email" required '
            'autocomplete="username webauthn" placeholder="you@example.com"></label>'
        )

    body = f"""
{_header("Add a passkey" if signed_in else "Create your account")}
{intro}
<div class="sheet">
  {email_field}
  {code_field}
  <p id="err" class="status" role="alert"></p>
  <div class="form-foot"><button type="button" data-action="register">{esc(button)}</button></div>
</div>
{"" if signed_in else '<p class="muted">Already set up? <a href="/login">Sign in</a>.</p>'}
"""
    return page(
        body,
        title="Add a passkey" if signed_in else "Create your account",
        after="/account" if signed_in and not invite else "/",
    )


def invite_gone_page(reason: str) -> str:
    body = f"""
{_header("This link no longer works")}
<p>{esc(reason)}</p>
<div class="form-foot"><a class="btn" href="/login">Sign in</a></div>
"""
    return page(body, title="This link no longer works")


def login_page(*, signup_open: bool = True) -> str:
    signup = (
        '<p class="muted">No account yet? <a href="/register">Create one</a>.</p>'
        if signup_open
        else ""
    )
    body = f"""
{_header("Sign in")}
<p class="muted">Use the passkey you created when you set this gateway up.</p>
<div class="sheet">
  <p id="err" class="status" role="alert"></p>
  <div class="form-foot"><button type="button" data-action="login">Sign in with a passkey</button></div>
</div>
{signup}
"""
    return page(body, title="Sign in")


def signup_closed_page() -> str:
    """What a stranger sees at /register once the gateway has its owner."""
    body = f"""
{_header("Sign-up is closed")}
<p>This gateway does not take new accounts.</p>
<p class="muted">Ask its administrator to add you: you will get a link to create your passkey.</p>
<div class="form-foot"><a class="btn" href="/login">Sign in</a></div>
"""
    return page(body, title="Sign-up is closed")


def account_page(
    email: str, credentials: list[dict[str, Any]], *, open_registration: bool = False
) -> str:
    """Passkeys: the page that keeps a lost device from being a lost gateway."""
    if credentials:
        rows = "".join(
            f"<tr>"
            f'<td><span class="label">Added</span>'
            f'<span data-ts="{esc(credential["created_at"])}">{esc(credential["added"])}</span></td>'
            f'<td><span class="label">Identifier</span><span class="mono">{esc(credential["short_id"])}</span></td>'
            f'<td><span class="label">Last used</span>{esc(credential["last_used"] or "Never")}</td>'
            f"<td>"
            + (
                '<span class="muted small-text">Your only passkey</span>'
                if len(credentials) == 1
                else (
                    '<div class="actions"><form method="post" action="/account/passkeys/delete">'
                    f'<input type="hidden" name="credential_id" value="{esc(credential["credential_id"])}">'
                    '<button class="small danger" data-busy="Removing">Remove</button>'
                    "</form></div>"
                )
            )
            + "</td></tr>"
            for credential in credentials
        )
        table = (
            '<div class="table-wrap"><table class="stack">'
            '<caption class="sr-only">Passkeys that can sign in to this account</caption>'
            "<thead><tr><th scope=\"col\">Added</th><th scope=\"col\">Identifier</th>"
            '<th scope="col">Last used</th><th scope="col"><span class="sr-only">Actions</span></th>'
            f"</tr></thead><tbody>{rows}</tbody></table></div>"
        )
    else:
        table = '<p class="muted">No passkey on this account yet.</p>'

    warning = (
        _notice(
            "This is your only passkey. If you lose that device you lose access to "
            "this gateway, and the only way back is deleting its data. Add a second "
            "one now, on another device.",
            "warn",
        )
        if len(credentials) == 1
        else ""
    )
    registration = (
        _notice(
            "Anyone who can reach this address can create their own account here "
            "(MAIL_OPEN_REGISTRATION is on). Set MAIL_ONBOARD_CODE to require an "
            "invite code, or turn MAIL_OPEN_REGISTRATION off.",
            "warn",
        )
        if open_registration
        else ""
    )

    body = f"""
{_header("Passkeys", '<a class="btn" href="/register">Add a passkey</a>')}
{warning}
<section class="sheet" aria-labelledby="keys">
  <div class="sheet-head"><h2 id="keys">Your passkeys</h2></div>
  {table}
</section>
<div class="section-head"><h2>This account</h2></div>
<div class="sheet">
  <dl class="kv">
    <dt>Email</dt><dd>{esc(email)}</dd>
  </dl>
  {registration}
  <p class="muted">Signing out does not cut off your agents: each connector has its
  own credentials.</p>
</div>
"""
    return page(body, title="Passkeys", email=email, current="account")


# ---------------------------------------------------------------------------
# Connectors
# ---------------------------------------------------------------------------


def _meta(pairs: list[tuple[str, str]]) -> str:
    """Short facts about one row, each with its name, instead of a dotted string."""
    items = "".join(
        f'<div><dt>{esc(name)}</dt><dd class="mono">{esc(value)}</dd></div>'
        for name, value in pairs
        if value
    )
    return f'<dl class="meta">{items}</dl>' if items else ""


def _mailbox_rows(connection: dict[str, Any]) -> str:
    rows = []
    for box in connection["accounts"]:
        sends_as = box.get("sends_as") or [box["address"]]
        identity = (
            f'<p class="note">Sends as {esc(", ".join(sends_as))}</p>'
            if len(sends_as) > 1 or sends_as[0] != box["address"]
            else ""
        )
        default = (
            _badge("Default", "default")
            if box["is_default"]
            else (
                '<form method="post" action="/mailboxes/default">'
                f'{_hidden({"connection_id": connection["connection_id"], "account_id": box["account_id"]})}'
                '<button class="small secondary quiet" data-busy="Setting">Set as default</button></form>'
            )
        )
        stats = (f'/mailboxes/stats?connection_id={esc(connection["connection_id"])}'
                 f'&amp;account_id={esc(box["account_id"])}')
        rows.append(
            "<tr>"
            f'<td><span class="label">Mailbox</span><strong><a href="{stats}">'
            f'{esc(box["address"])}</a></strong>'
            f"{identity}"
            + _meta([
                ("IMAP", box["imap"]),
                ("SMTP", box["smtp"]),
                ("Filters", box.get("sieve", "")),
                ("Rules", "In the gateway" if box.get("rules") else ""),
                ("Sign-in", box["auth"]),
            ])
            + (f'<p class="note">{esc(box["index"])}</p>' if box.get("index") else "")
            + "</td>"
            f'<td><span class="label">Access</span>'
            f'{access_badge(box["read_only"], box.get("drafts_only", False))}</td>'
            f'<td><span class="label">Default</span>{default}</td>'
            '<td><div class="actions">'
            f'<a class="btn small secondary" href="/mailboxes/stats?connection_id='
            f'{esc(connection["connection_id"])}&amp;account_id={esc(box["account_id"])}">'
            "Statistics</a>"
            + (
                f'<a class="btn small secondary" href="/mailboxes/filters?connection_id='
                f'{esc(connection["connection_id"])}&amp;account_id={esc(box["account_id"])}">'
                "Filters</a>"
                if box.get("sieve") or box.get("rules")
                else ""
            )
            + f'<a class="btn small secondary" href="/mailboxes/edit?connection_id='
            f'{esc(connection["connection_id"])}&amp;account_id={esc(box["account_id"])}">'
            "Edit</a>"
            f'<form method="get" action="/mailboxes/remove">'
            f'{_hidden({"connection_id": connection["connection_id"], "account_id": box["account_id"]})}'
            '<button class="small danger quiet">Remove</button></form></div></td>'
            "</tr>"
        )
    if not rows:
        # With nothing attached at all, the card's warning already says so.
        return '<p class="muted">No mailbox yet.</p>' if connection.get("calendars") else ""

    return (
        '<div class="table-wrap"><table class="stack">'
        '<caption class="sr-only">Mailboxes this connector serves</caption>'
        '<thead><tr><th scope="col">Mailbox</th><th scope="col">Access</th>'
        '<th scope="col">Default</th><th scope="col"><span class="sr-only">Actions</span></th>'
        f"</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
    )


def _calendar_rows(connection: dict[str, Any]) -> str:
    calendars = connection.get("calendars", [])
    if not calendars:
        return ""
    rows = "".join(
        "<tr>"
        f'<td><span class="label">Calendar account</span><strong><a href="/calendars/stats?'
        f'connection_id={esc(connection["connection_id"])}&amp;calendar_id='
        f'{esc(calendar["account_id"])}">{esc(calendar["address"])}</a></strong>'
        + _meta([("CalDAV", calendar["url"]), ("Timezone", calendar["timezone"])])
        + (f'<p class="note">{esc(calendar["index"])}</p>' if calendar.get("index") else "")
        + "</td>"
        f'<td><span class="label">Access</span>{calendar_badge(calendar["read_only"])}</td>'
        '<td><div class="actions">'
        f'<a class="btn small secondary" href="/calendars/stats?connection_id='
        f'{esc(connection["connection_id"])}&amp;calendar_id={esc(calendar["account_id"])}">'
        "Statistics</a>"
        f'<a class="btn small secondary" href="/calendars/edit?connection_id='
        f'{esc(connection["connection_id"])}&amp;calendar_id={esc(calendar["account_id"])}">'
        "Edit</a>"
        f'<form method="get" action="/calendars/remove">'
        f'{_hidden({"connection_id": connection["connection_id"], "calendar_id": calendar["account_id"]})}'
        '<button class="small danger quiet">Remove</button></form></div></td>'
        "</tr>"
        for calendar in calendars
    )
    return (
        '<div class="table-wrap"><table class="stack">'
        '<caption class="sr-only">Calendar accounts this connector serves</caption>'
        '<thead><tr><th scope="col">Calendar account</th><th scope="col">Access</th>'
        '<th scope="col"><span class="sr-only">Actions</span></th>'
        f"</tr></thead><tbody>{rows}</tbody></table></div>"
    )


def _contacts_rows(connection: dict[str, Any]) -> str:
    books = connection.get("contacts", [])
    if not books:
        return ""
    rows = "".join(
        "<tr>"
        f'<td><span class="label">Address book account</span><strong>{esc(book["address"])}'
        "</strong>"
        + _meta([("CardDAV", book["url"])])
        + "</td>"
        f'<td><span class="label">Access</span>{_badge("Read only", "read")}</td>'
        '<td><div class="actions">'
        f'<a class="btn small secondary" href="/contacts/edit?connection_id='
        f'{esc(connection["connection_id"])}&amp;contacts_id={esc(book["account_id"])}">'
        "Edit</a>"
        f'<form method="get" action="/contacts/remove">'
        f'{_hidden({"connection_id": connection["connection_id"], "contacts_id": book["account_id"]})}'
        '<button class="small danger quiet">Remove</button></form></div></td>'
        "</tr>"
        for book in books
    )
    return (
        '<div class="table-wrap"><table class="stack">'
        '<caption class="sr-only">Address books this connector serves</caption>'
        '<thead><tr><th scope="col">Address book account</th><th scope="col">Access</th>'
        '<th scope="col"><span class="sr-only">Actions</span></th>'
        f"</tr></thead><tbody>{rows}</tbody></table></div>"
    )


def _connector_card(connection: dict[str, Any]) -> str:
    activity = connection.get("activity") or {}
    if activity.get("last_used"):
        used = f'<span>Last used {esc(activity["last_used"])}</span>'
    else:
        used = _badge("Never used", "idle")
    series = activity.get("series") or []
    spark = charts.sparkline(
        series,
        label=(
            f"{sum(series)} calls over the last {len(series)} days, "
            f"{activity.get('errors_7d', 0)} of them failed or refused this week"
        ),
    )

    counts = []
    mailboxes = len(connection["accounts"])
    calendars = len(connection.get("calendars", []))
    books = len(connection.get("contacts", []))
    if mailboxes:
        counts.append(f"{mailboxes} mailbox" + ("es" if mailboxes > 1 else ""))
    if calendars:
        counts.append(f"{calendars} calendar" + ("s" if calendars > 1 else ""))
    if books:
        counts.append(f"{books} address book" + ("s" if books > 1 else ""))
    summary = ", ".join(counts) or "Nothing attached yet"

    unfinished = (
        _notice(
            "Nothing is attached yet: an agent connected to it can do nothing. "
            "Add a mailbox, a calendar or an address book below.",
            "warn",
        )
        if not connection["accounts"] and not connection.get("calendars")
        and not connection.get("contacts")
        else ""
    )
    connection_id = esc(connection["connection_id"])
    can_send = connection.get("can_send", True)
    sending = (
        _badge("Can send mail", "write") if can_send else _badge("Sending off", "read")
    )
    sending_toggle = (
        f'<form method="post" action="/connections/{connection_id}/sending">'
        f'{_hidden({"allow": "0" if can_send else "1"})}'
        f'<button class="small secondary quiet" data-busy="Saving">'
        f'{"Stop sending" if can_send else "Allow sending"}</button></form>'
    )

    return f"""
<section class="sheet connector" aria-labelledby="c-{connection_id}">
  <div class="sheet-head">
    <h2 id="c-{connection_id}">{esc(connection['label'] or 'Connector')}</h2>
    <div class="vitals">{spark}<span>{esc(summary)}</span>{used}{sending}</div>
  </div>
  <div class="connector-body">
    {unfinished}
    {_mailbox_rows(connection)}
    {_calendar_rows(connection)}
    {_contacts_rows(connection)}
  </div>
  <div class="connector-foot">
    <div class="actions">
      <a class="btn small" href="/connections/{connection_id}">Add a mailbox</a>
      <a class="btn small secondary" href="/connections/{connection_id}/calendar">Add a calendar</a>
      <a class="btn small secondary" href="/connections/{connection_id}/contacts">Add an address book</a>
    </div>
    <div class="actions manage">
      <a class="btn small secondary quiet" href="/connections/{connection_id}/credentials">Connection details</a>
      <a class="btn small secondary quiet" href="/connections/{connection_id}/rename">Rename</a>
      {sending_toggle}
      <form method="get" action="/connections/remove">
        {_hidden({"connection_id": connection["connection_id"]})}
        <button class="small danger quiet">Delete connector</button>
      </form>
    </div>
  </div>
</section>"""


def rename_connector_page(connection: dict[str, Any], error: str = "") -> str:
    """Give a connector a new name; nothing else about it changes."""
    current = connection["label"] or "Connector"
    body = f"""
{_header("Rename a connector", trail=_to_connector(connection["connection_id"], current))}
<p class="lead">Current name: <strong>{esc(current)}</strong></p>
{_notice(error, "error")}
<form method="post" action="/connections/{esc(connection['connection_id'])}/rename">
  <div class="sheet">
    <label class="field" for="label">New name<span class="hint">The agent keeps its
      credentials and its access. Entries already in the activity log keep the old name.</span>
      <input id="label" name="label" required autocomplete="off"
        value="{esc(connection['label'])}"></label>
  </div>
  <div class="form-foot">
    <div class="actions">
      <button type="submit" data-busy="Renaming">Rename connector</button>
      <a class="btn secondary" href="/connectors">Cancel</a>
    </div>
  </div>
</form>
"""
    return page(
        body, title="Rename a connector", email=connection.get("email", ""), current="connectors"
    )


def _new_connector_form() -> str:
    return """
  <form method="post" action="/connections/new">
    <div class="row">
      <label class="field" for="label">Name<input id="label" name="label" required
        autocomplete="off" placeholder="Claude on my laptop"></label>
      <button type="submit" data-busy="Creating">Create connector</button>
    </div>
  </form>"""


def connectors_page(
    email: str,
    connections: list[dict[str, Any]],
    error: str = "",
    notice: str = "",
    *,
    open_registration: bool = False,
) -> str:
    cards = (
        "".join(_connector_card(connection) for connection in connections)
        if connections
        else """
<div class="sheet">
  <p><strong>No connector yet.</strong></p>
  <p class="muted">A connector is the access of one agent: its own credentials,
  and the mailboxes and calendars it may use. Create one below, then add a
  mailbox to it.</p>
</div>"""
    )

    body = f"""
{_header("Connectors", '<a class="btn secondary" href="#new">New connector</a>' if connections else "")}
{_notice(error, "error")}{_notice(notice, "ok")}
{cards}

<section class="part" aria-labelledby="new">
<div class="part-head"><h2 id="new">New connector</h2></div>
<div class="sheet">
  <p class="muted">One connector per agent: you can then cut off one agent without
  touching the others.</p>
  {_new_connector_form()}
</div>
</section>
"""
    return page(body, title="Connectors", email=email, current="connectors")


# ---------------------------------------------------------------------------
# Home: the dashboard
# ---------------------------------------------------------------------------


def connector_health(connection: dict[str, Any]) -> tuple[str, str, str]:
    """``(label, badge kind, what to do)`` for one connector, in words."""
    activity = connection.get("activity") or {}
    attached = (
        connection.get("accounts") or connection.get("calendars") or connection.get("contacts")
    )
    if not attached:
        return "Not finished", "attn", "Attach a mailbox, a calendar or an address book to it."
    if not activity.get("last_used"):
        return (
            "Waiting for the agent",
            "idle",
            "Paste its connection details into Claude.",
        )
    if activity.get("errors_7d"):
        count = activity["errors_7d"]
        return (
            "Some calls failed",
            "attn",
            f"{count} call{'s' if count > 1 else ''} failed or refused this week.",
        )
    if not activity.get("calls_7d"):
        return "Quiet this week", "idle", "No call in the last 7 days."
    return "Working", "good", ""


def _kpi(label: str, value: str, note: str = "", *, alert: bool = False) -> str:
    """One figure: its caption, the figure, and what it compares to.

    ``alert`` turns its rule red, for a figure that says something failed.
    """
    note_html = f'<dd class="figure-note">{esc(note)}</dd>' if note else ""
    return (
        f'<div class="figure{" figure-alert" if alert else ""}"><dt>{esc(label)}</dt>'
        f'<dd class="figure-value">{esc(value)}</dd>'
        f"{note_html}</div>"
    )


def _plural(count: int, word: str, many: str = "") -> str:
    return f"{count} {word if count == 1 else (many or word + 's')}"


def _outcome_badge(status: str) -> str:
    text, kind = {
        "ok": ("Succeeded", "good"),
        "denied": ("Refused", "attn"),
    }.get(status, ("Failed", "bad"))
    return _badge(text, kind)


def home_page(
    email: str,
    *,
    connections: list[dict[str, Any]],
    overview: Any,
    now: float,
    open_registration: bool = False,
    notice: str = "",
    figures: dict[str, Any] | None = None,
    zone: str = "the server's time zone",
    view: str = "",
) -> str:
    """The answer to "is everything fine, and what have the agents been doing?".

    ``figures`` adds up the user's mailboxes and calendars: four figures each
    under the overview, everything in the Mail and Calendars views (``view``).
    """
    from mail_mcp.activity import humanise_age

    if not connections:
        steps = """
<ol class="steps">
  <li><strong>Create a connector.</strong> One per agent: it has its own
  credentials, so you can revoke it on its own.</li>
  <li><strong>Attach a mailbox or a calendar.</strong> Read only, or allowed to
  send and change things: you decide for each one.</li>
  <li><strong>Paste its details into Claude</strong> (Settings, Connectors, Add
  custom connector). Every call it makes then shows up here.</li>
</ol>"""
        body = f"""
{_header("Get started")}
{_notice(notice, "ok")}
<p class="lead">This gateway gives an AI agent access to email and calendars,
within the limits you set, and keeps a record of everything it does.</p>
<section class="sheet" aria-labelledby="start">
  <h2 id="start">Three steps</h2>
  {steps}
  <h3>Your first connector</h3>
  {_new_connector_form()}
</section>"""
        return page(body, title="Dashboard", wide=True, email=email, current="home")

    o = overview
    healths = [(c, *connector_health(c)) for c in connections]
    troubled = [item for item in healths if item[2] in ("attn", "bad")]

    tabs = ""
    if figures and (figures["mailboxes"] or figures["calendars"]):
        def tab(key: str, label: str, href: str) -> str:
            mark = ' aria-current="page"' if key == view else ""
            return f'<a href="{href}"{mark}>{esc(label)}</a>'

        tabs = (
            '<nav class="tabs" aria-label="Dashboard">'
            + tab("", "Overview", "/")
            + (tab("mail", "Mail", "/?view=mail") if figures["mailboxes"] else "")
            + (tab("calendars", "Calendars", "/?view=calendars") if figures["calendars"] else "")
            + "</nav>"
        )
    poll = (
        '<p class="status status-busy" role="status" data-poll="/stats/pending">'
        "Reading your mailboxes and calendars on their servers. This page reloads when "
        "they are in.</p>"
        if figures and figures["pending"]
        else ""
    )
    if figures and view == "mail" and figures["mailboxes"]:
        body = f"{tabs}{poll}{_mail_view(figures, now=now, zone=zone)}"
        return page(body, title="Your mail", wide=True, email=email, current="home")
    if figures and view == "calendars" and figures["calendars"]:
        body = f"{tabs}{poll}{_calendar_view(figures, now=now)}"
        return page(body, title="Your calendars", wide=True, email=email, current="home")

    # --- the one-line answer, stamped. Failed calls stay out of it: they are
    # in the Succeeded figure and under Needs attention.
    unfinished = [item for item in troubled if item[1] == "Not finished"]
    if unfinished:
        verdict, tone = (
            f"{_plural(len(unfinished), 'connector')} need{'s' if len(unfinished) == 1 else ''} "
            "your attention."
        ), "attn"
        follow = "See Needs attention below."
    else:
        verdict, tone = "Everything is working.", "ok"
        follow = f"{_plural(o.last_24h, 'call')} in the last 24 hours."
    headline = f"""<section class="verdict verdict-{tone}" aria-label="Status">
  {_postmark(now)}
  <div>
    <h1>{esc(verdict)}</h1>
    <div class="waves" aria-hidden="true"></div>
    <p class="verdict-note">{esc(follow)}</p>
  </div>
</section>"""

    # --- key figures
    rate = o.success_rate
    active = sum(1 for c in connections if (c.get("activity") or {}).get("calls_7d"))
    kpis = "".join(
        [
            _kpi("Calls in 24 hours", _number(o.last_24h), f"{_number(o.previous_24h)} the day before"),
            _kpi(
                f"Succeeded, last {len(o.days)} days",
                f"{rate * 100:.0f}%" if rate is not None else "No calls",
                f"{_number(o.window_failed)} failed or refused" if rate is not None else "",
                alert=bool(o.window_failed),
            ),
            _kpi(
                "Response time",
                f"{o.median_ms} ms" if o.median_ms else "No calls",
                "median" if o.median_ms else "",
            ),
            _kpi(
                "Connectors",
                _number(len(connections)),
                f"{_plural(active, 'used', 'used')} this week",
            ),
        ]
    )

    # --- charts
    days = [
        charts.DayPoint(label=d["label"], full=d["full"], ok=d["ok"], failed=d["failed"])
        for d in o.days
    ]
    trend = charts.daily_activity_chart(days, title="Calls per day", sub=f"Last {len(days)} days")

    # --- connectors
    rows = []
    for connection, label, kind, _hint in healths:
        activity = connection.get("activity") or {}
        series = activity.get("series") or []
        spark = charts.sparkline(
            series, label=f"{sum(series)} calls over the last {len(series)} days"
        ) or '<span class="muted small-text">No calls</span>'
        rows.append(
            f"""<tr>
  <th scope="row"><a href="/connectors#c-{esc(connection['connection_id'])}">{esc(connection['label'] or 'Connector')}</a>
    <span class="muted small-text block">{esc(_attached(connection))}</span></th>
  <td>{_badge(label, kind)}</td>
  <td class="spark-cell">{spark}</td>
  <td class="num">{activity.get('calls_7d', 0)}</td>
  <td class="num">{activity.get('errors_7d', 0)}</td>
  <td>{esc(activity.get('last_used') or 'Never')}</td>
</tr>"""
        )
    health_table = f"""
<div class="table-wrap"><table class="health">
  <caption class="sr-only">Connectors</caption>
  <thead><tr>
    <th scope="col">Connector</th><th scope="col">Status</th>
    <th scope="col">Last {len(o.days)} days</th><th scope="col" class="num">Calls, 7 days</th>
    <th scope="col" class="num">Failed, 7 days</th><th scope="col">Last used</th>
  </tr></thead>
  <tbody>{"".join(rows)}</tbody>
</table></div>"""

    # --- what needs doing
    attention = []
    for connection, label, kind, hint in troubled:
        target = (
            f"/connections/{connection['connection_id']}"
            if label == "Not finished"
            else f"/logs?connection_id={connection['connection_id']}&status=error"
        )
        attention.append(
            f'<li><span class="feed-main">{_badge(label, kind)} <a href="{esc(target)}">'
            f"{esc(connection['label'] or 'Connector')}</a></span>"
            f'<span class="feed-sub"><span>{esc(hint)}</span></span></li>'
        )
    shown_failures = o.recent_failures[:3]
    for entry in shown_failures:
        detail = (entry.detail or "").strip()
        if len(detail) > 160:
            detail = detail[:159] + "…"
        more = f'<span class="block small-text">{esc(detail)}</span>' if detail else ""
        attention.append(
            f'<li><span class="feed-main">{_outcome_badge(entry.status)} '
            f"<code>{esc(entry.tool)}</code></span>"
            f'<span class="feed-sub"><span>{esc(entry.account or entry.connection_label or "")}</span>'
            f'<time title="{esc(_utc(entry.ts))}">{esc(humanise_age(entry.ts, now))}</time></span>'
            f"{more}</li>"
        )
    if open_registration:
        attention.append(
            f'<li><span class="feed-main">{_badge("Open sign-up", "attn")}</span> Anyone who '
            "can reach this gateway can create an account on it "
            "(<code>MAIL_OPEN_REGISTRATION</code> is on). Set <code>MAIL_ONBOARD_CODE</code> "
            "to require an invite code, or turn <code>MAIL_OPEN_REGISTRATION</code> off.</li>"
        )
    more_failures = (
        f'<p class="more"><a href="/logs?status=error">See the {o.window_failed} failed calls</a></p>'
        if o.window_failed > len(shown_failures)
        else ""
    )

    # --- latest calls
    feed = "".join(
        f"""<li><span class="feed-main"><code>{esc(entry.tool)}</code> {_outcome_badge(entry.status)}</span>
  <span class="feed-sub"><span>{esc(entry.account or entry.connection_label or '')}</span>
  <time title="{esc(_utc(entry.ts))}">{esc(humanise_age(entry.ts, now))}</time></span></li>"""
        for entry in o.recent[:6]
    )
    recent_html = (
        f'<ul class="feed">{feed}</ul><p class="more"><a href="/logs">See all activity</a></p>'
        if feed
        else '<p class="panel-empty">No call yet.</p>'
    )
    side = (
        f'<h2 class="panel-title" id="attention">Needs attention</h2>'
        f'<ul class="feed">{"".join(attention)}</ul>{more_failures}'
        if attention
        else charts.tool_usage_chart(o.tools[:6], title="Most used tools",
                                     sub=f"Last {len(days)} days")
        or '<h2 class="panel-title">Most used tools</h2><p class="panel-empty">No call yet.</p>'
    )
    summary = _summary_blocks(figures) if figures else ""
    body = f"""
{_notice(notice, "ok")}
{tabs}
{headline}
<dl class="figures" aria-label="Key figures">{kpis}</dl>
<div class="panels">
  <div class="panel wide">{trend}</div>
  <div class="panel">{side}</div>
  <div class="panel"><h2 class="panel-title" id="recent">Latest calls</h2>{recent_html}</div>
</div>
{_block("health", "Connectors", f'<div class="panel">{health_table}</div>',
        aside='<a href="/connectors">Manage connectors</a>')}
{poll}
{summary}
"""
    return page(body, title="Dashboard", wide=True, email=email, current="home")


def _mail_kpis(figures: dict[str, Any]) -> str:
    recent = figures["recent"]
    if figures["total"] is None:
        state = (
            "Counting your mailboxes on their servers."
            if figures["reading"]
            else "Your mailboxes could not be read. Each mailbox page says why."
        )
        return _kpi("Messages", "Counting" if figures["reading"] else "Failed", state)
    return "".join([
        _kpi("Messages", _number(figures["total"]),
             f"in {_plural(figures['counted'], 'mailbox', 'mailboxes')}"
             + (f", {figures['failed']} not read" if figures["failed"] else "")),
        _kpi("Unread", _number(figures["unseen"]), f"of {_number(figures['inbox'])} in the inboxes"),
        _kpi("Received in 30 days",
             _number(recent.total_received) if recent else "Not read yet",
             f"{_number(recent.total_sent)} sent" if recent and recent.has_sent else ""),
        _kpi("Spam in 30 days",
             f"{recent.spam_share * 100:.0f}%"
             if recent and recent.spam_share is not None else "None",
             f"{_number(recent.total_spam)} messages" if recent and recent.has_junk else ""),
    ])


def _themes_chart(figures: dict[str, Any]) -> str:
    """The themes of all the mail received, found by meaning, as a cloud."""
    import datetime as _dt

    from mail_mcp import themes

    title = "Themes of your mail"
    sub = "All the mail received"
    found = figures.get("themes")
    named = (
        [(label, count) for label, count in zip(found.labels, found.counts, strict=True)
         if label != "Other"]
        if found is not None
        else []
    )
    if not figures.get("themes_wanted"):
        message = (
            "Turn on \u201cSearch by meaning too\u201d in a mailbox's settings "
            "to see the themes of its mail."
        )
    elif found is None:
        message = "Grouping your mail by theme."
    elif found.reason == "failed":
        message = "The themes could not be found. The server log says why."
    elif not named and figures.get("themes_reading"):
        message = "The search by meaning is still reading your mail."
    elif not found.labels:
        message = (
            f"Too few messages: {_number(found.messages)}, "
            f"{themes.MIN_MESSAGES} needed."
        )
    elif not named:
        message = "No theme stands out in the subjects of your mail."
    else:
        sub = f"{_number(found.messages)} messages received"
        if found.first is not None:
            sub += f" since {_dt.date.fromtimestamp(found.first):%B %Y}"
        if figures.get("themes_reading"):
            sub += ". Older mail is still being read"
        elif figures.get("themes_naming"):
            sub += ". Naming more themes"
        return charts.theme_cloud(
            [label for label, _ in named], [count for _, count in named],
            title=title, sub=sub, total=found.messages,
        ) + _EDIT_THEMES
    return _empty_chart(title, message, sub) + (
        _EDIT_THEMES if figures.get("themes_wanted") else ""
    )


_EDIT_THEMES = '<p class="legend"><a href="/themes">Edit the themes</a></p>'


def themes_page(email: str, text: str, *, custom: bool, notice: str = "") -> str:
    """The list of themes a person's mail is sorted into first."""
    from mail_mcp import themes

    count = len(themes.parse_list(text))
    reset = (
        '<button type="submit" name="action" value="default" class="secondary" '
        'data-busy="Restoring">Use the default list</button>'
        if custom
        else ""
    )
    body = f"""
{_header("Themes", trail=[("Home", "/")])}
{_notice(notice, "ok")}
<form method="post" action="/themes">
  <div class="sheet">
    <label class="field" for="themes">One theme a line<span class="hint">Name : words that
      describe it. The groups that fit none get a name of their own.</span>
      <textarea id="themes" name="themes" rows="22" spellcheck="false">{esc(text)}</textarea>
    </label>
    <p class="muted small-text">{_plural(count, "theme")}, {themes.MAX_LISTED} at most.</p>
  </div>
  <div class="form-foot">
    <div class="actions">
      <button type="submit" name="action" value="save" data-busy="Saving">Save</button>
      {reset}
      <a class="btn secondary" href="/">Cancel</a>
    </div>
  </div>
</form>
"""
    return page(body, title="Themes", email=email, current="home")


def _summary_blocks(figures: dict[str, Any]) -> str:
    """Your mail and your calendars in four figures each, below the overview,
    and the themes of the mail."""
    out = []
    if figures["mailboxes"]:
        out.append(_block(
            "mail", "Your mail",
            f'<dl class="figures" aria-label="Your mail">{_mail_kpis(figures)}</dl>'
            + _panel(_themes_chart(figures)),
            aside='<a href="/?view=mail">All mail statistics</a>',
        ))
    if figures["calendars"]:
        stats = figures["calendar"]
        inner = (
            f'<dl class="figures" aria-label="Your calendars">{calendar_figures(stats)}</dl>'
            if stats is not None
            else '<p class="muted">Your calendars have not been read yet.</p>'
        )
        out.append(_block(
            "calendars", "Your calendars", inner,
            aside='<a href="/?view=calendars">All calendar statistics</a>',
        ))
    return "".join(out)


def _mail_view(figures: dict[str, Any], *, now: float, zone: str) -> str:
    """Every mailbox of the user, added up."""
    recent = figures["recent"]
    curve = _growth_chart(
        figures["days"], now, title="Messages in your mailboxes",
        waiting="Reading the date of every message. The curve shows once they are in."
        if figures["reading"] else "The dates of the messages could not be read.",
    )
    if figures["days"] is not None and figures["days_missing"]:
        curve += (
            f'<p class="chart-note">{esc(_plural(figures["days_missing"], "mailbox", "mailboxes"))} '
            "missing: the dates of their messages are not read yet.</p>"
        )
    blocks = mail_blocks(
        recent, junk=figures["junk"], junk_unseen=figures["junk_unseen"], people=True,
        zone=zone, curve=curve, index=figures["index"], senders=figures["senders"],
        state="Reading the last 30 days of your mailboxes." if figures["reading"]
        else "The last 30 days of your mailboxes could not be read.",
    )
    boxes = figures.get("boxes") or []
    links = ", ".join(
        f'<a href="/mailboxes/stats?connection_id={esc(cid)}&amp;account_id={esc(aid)}">'
        f"{esc(address)}</a>"
        for address, cid, aid in boxes
    )
    lead = (
        f'<p class="lead">{esc(_plural(len(boxes), "mailbox", "mailboxes"))} added up: {links}.</p>'
        if boxes else ""
    )
    jump = _jump([(label, ident) for ident, label, _ in blocks]) if len(blocks) > 2 else ""
    return (
        f'{_header("Your mail")}{lead}'
        f'<dl class="figures" aria-label="Key figures">{_mail_kpis(figures)}</dl>'
        f'{jump}{"".join(html for _, _, html in blocks)}'
    )


def _calendar_view(figures: dict[str, Any], *, now: float) -> str:
    """Every calendar account of the user, added up."""
    stats = figures["calendar"]
    failed = figures["calendars_failed"]
    if stats is None:
        state = (
            "Reading your calendars on their servers." if figures["reading"]
            else "Your calendars could not be read: " + ", ".join(failed) + "."
            if failed else "Your calendars have not been read yet."
        )
        content = f'<p class="muted">{esc(state)}</p>'
    else:
        warning = (
            f'<p class="muted small-text">Could not be read: {esc(", ".join(failed))}.</p>'
            if failed else ""
        )
        content = (
            f'<dl class="figures" aria-label="Key figures">{calendar_figures(stats)}</dl>'
            + warning + calendar_panels(stats, now=now)
        )
    lead = f'<p class="lead">{esc(_plural(figures["calendars"], "calendar account"))} added up.</p>'
    return f'{_header("Your calendars")}{lead}{content}'


def _attached(connection: dict[str, Any]) -> str:
    parts = []
    if connection["accounts"]:
        parts.append(_plural(len(connection["accounts"]), "mailbox", "mailboxes"))
    if connection.get("calendars"):
        parts.append(_plural(len(connection["calendars"]), "calendar"))
    return ", ".join(parts) or "Nothing attached"


def _utc(stamp: float) -> str:
    import time as _time

    return _time.strftime("%Y-%m-%d %H:%M:%S UTC", _time.gmtime(stamp))


def credentials_page(
    base_url: str,
    connection: dict[str, Any],
    client_secret: str | None,
    *,
    fresh: bool = False,
) -> str:
    """What to paste into the agent. ``client_secret`` is None when it is hidden."""
    redirects = ", ".join(esc(uri) for uri in connection.get("redirect_uris", []))
    intro = (
        "<p>Your connector is ready. In Claude, open <strong>Settings &rarr; "
        "Connectors &rarr; Add custom connector</strong> and paste these three "
        "values.</p>"
        if fresh
        else "<p>Paste these into the agent's custom-connector dialog.</p>"
    )
    if client_secret is None:
        secret_cell = (
            '<span class="muted">Hidden</span>\n'
            '      <button class="small secondary" type="button" '
            'data-action="reveal-secret">Show with my passkey</button>'
        )
    else:
        secret_cell = (
            f'<code id="client-secret">{esc(client_secret)}</code>\n'
            '      <button class="small secondary" type="button" '
            'data-action="copy" data-copy="client-secret">Copy</button>'
        )
    body = f"""
{_header(connection['label'] or 'Connector', trail=[("Connectors", "/connectors")])}
{intro}
<dl class="slip">
  <div><dt>MCP server URL</dt>
    <dd><code id="mcp-url">{esc(connection['mcp_url'])}</code>
      <button class="small secondary" type="button" data-action="copy" data-copy="mcp-url">Copy</button></dd></div>
  <div><dt>OAuth client ID</dt>
    <dd><code id="client-id">{esc(connection['client_id'])}</code>
      <button class="small secondary" type="button" data-action="copy" data-copy="client-id">Copy</button></dd></div>
  <div><dt>OAuth client secret</dt>
    <dd>{secret_cell}</dd></div>
</dl>
<p id="copy-status" class="status" role="status" aria-live="polite"></p>
<p class="muted">The secret is shown once: your passkey shows it again. If it has
leaked, issue a new one; the agent will then have to reconnect.</p>
<div class="actions">
  <a class="btn" href="/connections/{esc(connection['connection_id'])}">Add a mailbox</a>
  <form method="get" action="/connections/rotate" class="push">
    {_hidden({"connection_id": connection["connection_id"]})}
    <button class="danger">Issue a new secret</button>
  </form>
</div>
<p class="muted small-text">Authorized redirect URLs: {redirects or "(none configured)"}.</p>
"""
    return page(
        body,
        title=f"{connection['label'] or 'Connector'} details",
        email=connection.get("email", ""),
        current="connectors",
    )


def confirm_page(
    *,
    title: str,
    question: str,
    detail: str,
    action: str,
    fields: dict[str, str],
    confirm_label: str,
    email: str = "",
    cancel: str = "/connectors",
) -> str:
    """Server-rendered confirmation for anything destructive.

    A ``confirm()`` dialog is not a guard: it needs scripting, and putting the
    name of the thing inside a JavaScript string in an attribute is how
    escaping bugs happen. This page works with scripting off and puts no data
    in a script context.
    """
    body = f"""
{_header(title)}
<div class="sheet">
  <p><strong>{esc(question)}</strong></p>
  <p class="muted">{esc(detail)}</p>
  <form method="post" action="{esc(action)}">
    {_hidden({**fields, "confirm": "yes"})}
    <div class="actions form-foot">
      <button class="danger" type="submit" data-busy="Working">{esc(confirm_label)}</button>
      <a class="btn secondary" href="{esc(cancel)}">Cancel, keep it</a>
    </div>
  </form>
</div>
"""
    return page(body, title=title, email=email)


def logout_page(email: str) -> str:
    """Signing out is a POST: this is where a plain link to it lands."""
    body = f"""
{_header("Sign out")}
<div class="sheet">
  <p>Sign out of {esc(email) or "this browser"}? Every other browser signed in to
  this account is signed out too.</p>
  <form method="post" action="/logout">
    <div class="actions form-foot">
      <button type="submit">Sign out</button>
      <a class="btn secondary" href="/">Stay signed in</a>
    </div>
  </form>
</div>
"""
    return page(body, title="Sign out", email=email)


def expired_page(reason: str) -> str:
    """A refused form post, with the way back."""
    body = f"""
{_header("That did not go through")}
<div class="sheet">
  <p><strong>Nothing was changed.</strong> The request was refused because
  {esc(reason)}.</p>
  <p class="muted">This happens when a page stayed open across a sign-in, or when
  another site tried to act on your behalf. Go back, reload the page and try
  again.</p>
  <div class="actions form-foot"><a class="btn" href="/">Back to the dashboard</a></div>
</div>
"""
    return page(body, title="Request refused")


# ---------------------------------------------------------------------------
# Mailbox and calendar forms
# ---------------------------------------------------------------------------


def _value(values: dict[str, Any] | None, name: str, default: str = "") -> str:
    if not values:
        return esc(default)
    raw = values.get(name)
    if raw is None or raw == "":
        return esc(default)
    return esc(raw)


def _checked(values: dict[str, Any] | None, name: str, default: bool = False) -> str:
    if values is None:
        return " checked" if default else ""
    return " checked" if values.get(name) else ""


ACCESS_CHOICES = (
    ("full", "Send and delete",
     "Everything a mail app does: read, send, file and delete, within the sending "
     "limits below."),
    ("drafts", "Drafts only",
     "The agent writes drafts and you send them yourself. It can still file and delete mail."),
    ("read", "Read only",
     "The agent reads and searches this mailbox. It never sends, moves or deletes mail. "
     "It can create folders and delete empty ones."),
)


def mailbox_access(values: dict[str, Any] | None) -> str:
    """The access choice a form shows: typed, or worked out from a stored mailbox."""
    if not values:
        return "full"
    chosen = values.get("access")
    if chosen in {value for value, _, _ in ACCESS_CHOICES}:
        return str(chosen)
    if values.get("read_only"):
        return "read"
    if values.get("drafts_only"):
        return "drafts"
    return "full"


def _access_choices(values: dict[str, Any] | None) -> str:
    chosen = mailbox_access(values)
    return "".join(
        f'<label class="check" for="access_{value}">'
        f'<input type="radio" id="access_{value}" name="access" value="{value}"'
        f'{" checked" if value == chosen else ""}>'
        f"<span><strong>{esc(name)}.</strong> {esc(text)}</span></label>"
        for value, name, text in ACCESS_CHOICES
    )


def mailbox_form_page(
    connection: dict[str, Any],
    error: str = "",
    values: dict[str, Any] | None = None,
    *,
    editing: str = "",
) -> str:
    """Attach a mailbox, or change one (``editing`` is its account id).

    Everything typed survives a failed attempt but the password. When editing,
    the form starts from the mailbox's current settings, and an empty password
    field keeps the stored password.
    """
    title = "Edit a mailbox" if editing else "Add a mailbox"
    sends = mailbox_access(values) == "full"
    if editing:
        lost_password = ""
        action = "/mailboxes/update"
        ids = (
            f'<input type="hidden" id="connection_id" name="connection_id" '
            f'value="{esc(connection["connection_id"])}">'
            f'<input type="hidden" id="account_id" name="account_id" value="{esc(editing)}">'
        )
        secret_hint = (
            '<span class="hint">Leave empty to keep the current one.</span>'
        )
        secret_required = ""
        submit = "Save changes"
        saved_note = (
            "The changes are saved only once IMAP and SMTP have both answered "
            "with them. The agent uses the new settings from its next call."
        )
    else:
        lost_password = (
            '<p class="muted">Your password was not kept, so type it again. '
            "Everything else is as you left it.</p>"
            if error and values
            else ""
        )
        action = f"/connections/{connection['connection_id']}/mailboxes"
        ids = ""
        secret_hint = ""
        secret_required = " required"
        submit = "Add mailbox"
        saved_note = (
            "The mailbox is saved only once IMAP and SMTP have both answered, so "
            "a wrong password cannot be stored silently."
        )
    body = f"""
{_header(title, trail=_to_connector(connection["connection_id"], connection["label"]))}
{_notice(error, "error")}{lost_password}
<form method="post" action="{esc(action)}">
  {ids}
  <div class="sheet">
    <h2>Account</h2>
    <div class="row">
      <label class="field" for="address">Email address<span class="hint">The mailbox the agent
        will read and send from.</span>
        <input id="address" name="address" type="email" required autocomplete="email"
          placeholder="you@example.com" value="{_value(values, 'address')}"></label>
      <button type="button" class="secondary" data-action="detect">Detect settings</button>
    </div>

    <div class="field">
      <label for="secret" id="secret_label"><span id="secret_label_text">Password or app
        password</span>{secret_hint}</label>
      <input id="secret" name="secret" type="password"{secret_required} autocomplete="off">
    </div>
    <p id="provider_note" class="status" role="status"{"" if values and values.get("provider_note") else " hidden"}>
      {_value(values, "provider_note")}</p>
    <p class="note">Most providers refuse your normal password here and want an
      app password: Gmail, iCloud, Fastmail and Yahoo all do.</p>
    <p id="probe" class="status" role="status" aria-live="polite"></p>
  </div>

  <div class="sheet">
    <h2>Servers</h2>
    <fieldset class="server-group">
      <legend class="server-name">Incoming mail (IMAP)</legend>
      <div class="server">
        <label class="field" for="imap_host">Server<input id="imap_host" name="imap_host" required
          placeholder="imap.example.com" value="{_value(values, 'imap_host')}"></label>
        <label class="field" for="imap_port">Port<input id="imap_port" name="imap_port" type="number"
          min="1" max="65535" inputmode="numeric" value="{_value(values, 'imap_port', '993')}"></label>
        <label class="field" for="imap_security">Security<select id="imap_security" name="imap_security">
          {_option_list(SECURITY_CHOICES, (values or {}).get("imap_security", "ssl"))}</select></label>
      </div>
    </fieldset>
    <fieldset class="server-group">
      <legend class="server-name">Outgoing mail (SMTP)</legend>
      <div class="server">
        <label class="field" for="smtp_host">Server<input id="smtp_host" name="smtp_host" required
          placeholder="smtp.example.com" value="{_value(values, 'smtp_host')}"></label>
        <label class="field" for="smtp_port">Port<input id="smtp_port" name="smtp_port" type="number"
          min="1" max="65535" inputmode="numeric" value="{_value(values, 'smtp_port', '587')}"></label>
        <label class="field" for="smtp_security">Security<select id="smtp_security" name="smtp_security">
          {_option_list(SECURITY_CHOICES, (values or {}).get("smtp_security", "starttls"))}</select></label>
      </div>
    </fieldset>
  </div>

  <div class="sheet">
    <h2>Identity</h2>
    <label class="field" for="from_name">Display name<span class="hint">Optional, shown in the
      From header.</span><input id="from_name" name="from_name" autocomplete="off"
      placeholder="Ada Lovelace" value="{_value(values, 'from_name')}"></label>
    <label class="field" for="from_address">Send from<span class="hint">Optional. The address mail
      goes out as, if it is not the one above (an iCloud+ custom domain, for instance).</span>
      <input id="from_address" name="from_address" type="email" autocomplete="off"
      placeholder="you@your-domain.com" value="{_value(values, 'from_address')}"></label>
    <label class="field" for="aliases">Other sending addresses<span class="hint">Optional,
      separated by commas. The agent may send only as one of these.</span>
      <input id="aliases" name="aliases" autocomplete="off"
      placeholder="contact@your-domain.com, billing@your-domain.com"
      value="{_value(values, 'aliases')}"></label>
  </div>

  <fieldset class="scope">
    <legend>What the agent may do with this mailbox</legend>
    {_access_choices(values)}
  </fieldset>

  <fieldset class="scope" id="sending_limits"{"" if sends else " data-inactive"}>
    <legend>Sending limits</legend>
    <p id="sending_limits_note" class="inactive-note"{" hidden" if sends else ""}>The agent cannot send from
      this mailbox: these limits apply once it can.</p>
    <label class="field" for="allowed_recipients">Allowed recipients<span class="hint">Optional.
      Addresses or domains (@example.com), separated by commas. Every recipient, Cc and
      Bcc included, must match one. Empty: anyone.</span>
      <input id="allowed_recipients" name="allowed_recipients" autocomplete="off"
      placeholder="@your-domain.com, friend@example.com"
      value="{_value(values, 'allowed_recipients')}"></label>
    <div class="grid">
      <label class="field" for="send_limit_day">Messages a day<span class="hint">0: no
        limit.</span><input id="send_limit_day" name="send_limit_day" type="number"
        min="0" inputmode="numeric" value="{_value(values, 'send_limit_day', '50')}"></label>
      <label class="field" for="send_limit_minute">Messages a minute<span class="hint">0: no
        limit.</span><input id="send_limit_minute" name="send_limit_minute" type="number"
        min="0" inputmode="numeric" value="{_value(values, 'send_limit_minute', '5')}"></label>
    </div>
  </fieldset>

  <fieldset class="scope">
    <legend>Full-text index</legend>
    <label class="check" for="index">
      <input type="checkbox" id="index" name="index" value="1"{_checked(values, "index")}>
      <span><strong>Index this mailbox.</strong> The gateway keeps an encrypted copy of
      the text of every message, so the agent searches all folders at once. Turning
      this off deletes the copy.</span>
    </label>
    <label class="check" for="index_attachments" id="index_attachments_label"{"" if _checked(values, "index") else " data-inactive"}>
      <input type="checkbox" id="index_attachments" name="index_attachments" value="1"{_checked(values, "index_attachments")}>
      <span><strong>Index attachments too.</strong> Text, PDF, Word, Excel, PowerPoint
      and OpenDocument files up to 10 MB. Encrypted files, programs and documents with
      macros are skipped. Changing this reads the mailbox again.</span>
    </label>
    <label class="check" for="index_ocr" id="index_ocr_label"{"" if _checked(values, "index") and _checked(values, "index_attachments") else " data-inactive"}>
      <input type="checkbox" id="index_ocr" name="index_ocr" value="1"{_checked(values, "index_ocr")}>
      <span><strong>Read scans and pictures too (OCR).</strong> PNG, JPEG and TIFF
      pictures from 20 KB, and the first 5 pages without text of a PDF, read in French
      and English on this server. Slow on an older processor. Changing this reads the
      mailbox again, without computing the search by meaning again.</span>
    </label>
    <label class="check" for="index_semantic" id="index_semantic_label"{"" if _checked(values, "index") else " data-inactive"}>
      <input type="checkbox" id="index_semantic" name="index_semantic" value="1"{_checked(values, "index_semantic")}>
      <span><strong>Search by meaning too.</strong> The agent also finds messages by what
      they are about, not only by their words. Computed on this server,
      newest messages first. Nothing is sent elsewhere.</span>
    </label>
  </fieldset>

  <fieldset class="scope">
    <legend>Rules in the gateway</legend>
    <label class="check" for="rules_on">
      <input type="checkbox" id="rules_on" name="rules_on" value="1"{_checked(values, "rules_on")}>
      <span><strong>Apply rules in the gateway.</strong> The gateway sorts each new
      message of the inbox as soon as it arrives, on any mail service, iCloud and Gmail
      included. You or the agent write the rules on the Filters page. Mail that arrives
      while the gateway is stopped is sorted when it starts again. Not with Read
      only.</span>
    </label>
  </fieldset>

  <fieldset class="scope">
    <legend>Filters on the mail server</legend>
    <label class="check" for="sieve">
      <input type="checkbox" id="sieve" name="sieve" value="1"{_checked(values, "sieve")}>
      <span><strong>Let the agent read and change the filters (Sieve).</strong> The agent
      can sort, file and flag arriving mail. It cannot write rules that forward, answer,
      bounce or delete mail. With Read only above, it only reads the filters. iCloud and
      Gmail do not offer this.</span>
    </label>
    <fieldset class="server-group">
      <legend class="server-name">ManageSieve server</legend>
      <div class="server">
        <label class="field" for="sieve_host">Server<span class="hint">Empty: the IMAP
          server.</span><input id="sieve_host" name="sieve_host" autocomplete="off"
          placeholder="imap.example.com" value="{_value(values, 'sieve_host')}"></label>
        <label class="field" for="sieve_port">Port<input id="sieve_port" name="sieve_port" type="number"
          min="1" max="65535" inputmode="numeric" value="{_value(values, 'sieve_port', '4190')}"></label>
        <label class="field" for="sieve_security">Security<select id="sieve_security" name="sieve_security">
          {_option_list([("starttls", "STARTTLS"), ("ssl", "SSL/TLS")], (values or {}).get("sieve_security", "starttls"))}</select></label>
      </div>
    </fieldset>
  </fieldset>

  <details id="advanced">
    <summary>Advanced</summary>
    <div class="grid">
      <label class="field" for="imap_username">IMAP username<span class="hint">Defaults to the
        address.</span><input id="imap_username" name="imap_username" autocomplete="off"
        value="{_value(values, 'imap_username')}"></label>
      <label class="field" for="smtp_username">SMTP username<span class="hint">Defaults to the
        address.</span><input id="smtp_username" name="smtp_username" autocomplete="off"
        value="{_value(values, 'smtp_username')}"></label>
    </div>
    <label class="field" for="auth">Authentication<select id="auth" name="auth">
      <option value="password"{" selected" if (values or {}).get("auth") != "xoauth2" else ""}>
        Password or app password</option>
      <option value="xoauth2"{" selected" if (values or {}).get("auth") == "xoauth2" else ""}>
        OAuth 2 (XOAUTH2)</option>
    </select></label>
    <div id="oauth_fields" data-js-hidden="1">
      <label class="field" for="oauth_provider">OAuth provider<select id="oauth_provider" name="oauth_provider">
        {_option_list([("google", "Google"), ("microsoft", "Microsoft")],
                      (values or {}).get("oauth_provider", "google"))}</select></label>
      <div class="grid">
        <label class="field" for="oauth_client_id">OAuth client ID<input id="oauth_client_id"
          name="oauth_client_id" autocomplete="off"
          value="{_value(values, 'oauth_client_id')}"></label>
        <label class="field" for="oauth_client_secret">OAuth client secret{secret_hint}<input
          id="oauth_client_secret" name="oauth_client_secret" type="password"
          autocomplete="off"></label>
      </div>
      <label class="field" for="oauth_tenant">Microsoft tenant<span class="hint">Defaults to
        common.</span><input id="oauth_tenant" name="oauth_tenant"
        value="{_value(values, 'oauth_tenant', 'common')}"></label>
    </div>
    <label class="check" for="verify_ssl">
      <input type="checkbox" id="verify_ssl" name="verify_ssl" value="1"{_checked(values, "verify_ssl", True)}>
      <span>Verify TLS certificates. Turn this off only for a local bridge such as
      Proton Mail Bridge.</span>
    </label>
  </details>

  <div class="form-foot">
    <div class="actions">
      <button type="submit" data-busy="Checking and saving">{submit}</button>
      <button type="button" class="secondary" data-action="test-mailbox">Test connection</button>
      {'<a class="btn secondary" href="/connectors">Cancel</a>' if editing else ""}
    </div>
    <p class="muted">{saved_note}</p>
  </div>
</form>
"""
    return page(body, title=title, email=connection.get("email", ""), current="connectors")


def _password_lender(
    connection: dict[str, Any], values: dict[str, Any] | None
) -> tuple[dict[str, Any] | None, bool]:
    """The mailbox whose password a calendar may use, and whether it does.

    The mailbox the calendar already uses, else the connector's default
    mailbox; only one that signs in with a password.
    """
    chosen = str((values or {}).get("password_from", "") or "")
    boxes = [box for box in connection.get("accounts", []) if box.get("auth") == "password"]
    lender = next((box for box in boxes if box["account_id"] == chosen), None)
    if lender is None:
        lender = next((box for box in boxes if box.get("is_default")), None)
    return lender, lender is not None and lender["account_id"] == chosen


def _password_choice(lender: dict[str, Any] | None, borrowing: bool) -> str:
    if lender is None:
        return ""
    which = "the connector's default mailbox" if lender.get("is_default") else "a mailbox of this connector"
    return f"""<label class="check" for="password_from">
      <input type="checkbox" id="password_from" name="password_from"
        value="{esc(lender["account_id"])}"{" checked" if borrowing else ""}>
      <span><strong>Same password as {esc(lender["address"])}</strong>, {which}. The
      calendar uses that mailbox's password and follows it when you change it there.</span>
    </label>"""


def calendar_form_page(
    connection: dict[str, Any],
    error: str = "",
    values: dict[str, Any] | None = None,
    *,
    editing: str = "",
) -> str:
    """Attach a calendar account, or change one (``editing`` is its id).

    Same rules as the mailbox form: everything typed survives a failed
    attempt but the password, and when editing an empty password field keeps
    the stored one.
    """
    title = "Edit a calendar" if editing else "Add a calendar"
    connection_field = (
        f'<input type="hidden" id="connection_id" name="connection_id" '
        f'value="{esc(connection["connection_id"])}">'
    )
    lender, borrowing = _password_lender(connection, values)
    if editing:
        lost_password = ""
        action = "/calendars/update"
        ids = connection_field + (
            f'<input type="hidden" id="calendar_id" name="calendar_id" value="{esc(editing)}">'
        )
        secret_hint = '<span class="hint">Leave empty to keep the current one.</span>'
        secret_required = ""
        submit = "Save changes"
        saved_note = (
            "The changes are saved only once the server has answered with them. "
            "The agent uses the new settings from its next call."
        )
    else:
        lost_password = (
            '<p class="muted">Your password was not kept, so type it again. Everything '
            "else is as you left it.</p>"
            if error and values
            else ""
        )
        action = f"/connections/{connection['connection_id']}/calendars"
        ids = connection_field
        secret_hint = ""
        secret_required = "" if borrowing else " required"
        submit = "Add calendar"
        saved_note = "The calendar is saved only once the server has answered."
    body = f"""
{_header(title, trail=_to_connector(connection["connection_id"], connection["label"]))}
{_notice(error, "error")}{lost_password}
<form method="post" action="{esc(action)}">
  {ids}
  <div class="sheet">
    <h2>Account</h2>
    <label class="field" for="address">Account address<span class="hint">The account the
      calendars belong to.</span>
      <input id="address" name="address" type="email" required autocomplete="email"
        placeholder="you@icloud.com" value="{_value(values, 'address')}"></label>
    {_password_choice(lender, borrowing)}
    <label class="field" for="secret" id="secret_label"{" data-inactive" if borrowing else ""}>Password{secret_hint}<input id="secret" name="secret"
      type="password"{secret_required}{"" if editing else ' data-required="1"'} autocomplete="off"></label>
    <p class="note">Apple iCloud needs an <strong>app-specific password</strong>
      (appleid.apple.com &rarr; Sign-In and Security), not your Apple ID password.
      The server address is known for iCloud, Fastmail and Google.</p>
    <p id="probe" class="status" role="status" aria-live="polite"></p>
  </div>

  <div class="sheet">
    <h2>Server</h2>
    <div class="grid">
      <label class="field" for="url">CalDAV URL<span class="hint">Optional for known
        providers. Must start with https://.</span><input id="url" name="url"
        type="url" autocomplete="off"
        placeholder="https://caldav.example.com" value="{_value(values, 'url')}"></label>
      <label class="field" for="username">Username<span class="hint">Defaults to the
        address.</span><input id="username" name="username" autocomplete="off"
        value="{_value(values, 'username')}"></label>
      <label class="field" for="timezone">Timezone<span class="hint">How times written without an
        offset are read. Use your own, e.g. Europe/Paris or America/Chicago.</span>
        <input id="timezone" name="timezone" required placeholder="Europe/Paris"
        value="{_value(values, 'timezone')}"></label>
      <label class="field" for="default_calendar">Default calendar<span class="hint">Optional; the
        first one is used otherwise.</span>
        <input id="default_calendar" name="default_calendar" autocomplete="off"
        placeholder="Personal" value="{_value(values, 'default_calendar')}"></label>
      <label class="field" for="default_task_list">Default task list<span class="hint">Optional;
        otherwise the first list that holds only tasks.</span>
        <input id="default_task_list" name="default_task_list" autocomplete="off"
        placeholder="Tasks" value="{_value(values, 'default_task_list')}"></label>
    </div>
    <label class="field" for="default_calendar_pick" id="default_calendar_pick_label" data-js-hidden="1">
      Calendars found<span class="hint">Pick one to use as the default.</span>
      <select id="default_calendar_pick"></select></label>
    <label class="field" for="default_task_list_pick" id="default_task_list_pick_label" data-js-hidden="1">
      Task lists found<span class="hint">Pick one to use as the default.</span>
      <select id="default_task_list_pick"></select></label>
  </div>

  <fieldset class="scope">
    <legend>What the agent may do with these calendars</legend>
    <label class="check" for="read_only">
      <input type="checkbox" id="read_only" name="read_only" value="1"{_checked(values, "read_only")}>
      <span><strong>Read only.</strong> The agent can read events and tasks and find
      free time, but never create, change or delete them, nor answer invitations.</span>
    </label>
  </fieldset>

  <fieldset class="scope">
    <legend>Index</legend>
    <label class="check" for="index">
      <input type="checkbox" id="index" name="index" value="1"{_checked(values, "index")}>
      <span><strong>Index events and tasks.</strong> The agent searches all of them at
      once, whatever their dates. Kept in memory on this server, never on disk.</span>
    </label>
    <label class="check" for="index_semantic" id="index_semantic_label"{"" if _checked(values, "index") else " data-inactive"}>
      <input type="checkbox" id="index_semantic" name="index_semantic" value="1"{_checked(values, "index_semantic")}>
      <span><strong>Search by meaning too.</strong> The agent also finds events and tasks
      by what they are about, not only by their words. Computed on this server.
      Nothing is sent elsewhere.</span>
    </label>
  </fieldset>

  <div class="form-foot">
    <div class="actions">
      <button type="submit" data-busy="Checking and saving">{submit}</button>
      <button type="button" class="secondary" data-action="test-calendar">Test connection</button>
      {'<a class="btn secondary" href="/connectors">Cancel</a>' if editing else ""}
    </div>
    <p class="muted">{saved_note}</p>
  </div>
</form>
"""
    return page(body, title=title, email=connection.get("email", ""), current="connectors")


def contacts_form_page(
    connection: dict[str, Any],
    error: str = "",
    values: dict[str, Any] | None = None,
    *,
    editing: str = "",
) -> str:
    """Attach an address book account, or change one (``editing`` is its id).

    The same rules as the calendar form: everything typed survives a failed
    attempt but the password, and when editing an empty password field keeps
    the stored one.
    """
    title = "Edit an address book" if editing else "Add an address book"
    connection_field = (
        f'<input type="hidden" id="connection_id" name="connection_id" '
        f'value="{esc(connection["connection_id"])}">'
    )
    lender, borrowing = _password_lender(connection, values)
    if editing:
        lost_password = ""
        action = "/contacts/update"
        ids = connection_field + (
            f'<input type="hidden" id="contacts_id" name="contacts_id" value="{esc(editing)}">'
        )
        secret_hint = '<span class="hint">Leave empty to keep the current one.</span>'
        secret_required = ""
        submit = "Save changes"
        saved_note = (
            "The changes are saved only once the server has answered with them. "
            "The agent uses the new settings from its next call."
        )
    else:
        lost_password = (
            '<p class="muted">Your password was not kept, so type it again. Everything '
            "else is as you left it.</p>"
            if error and values
            else ""
        )
        action = f"/connections/{connection['connection_id']}/contacts"
        ids = connection_field
        secret_hint = ""
        secret_required = "" if borrowing else " required"
        submit = "Add address book"
        saved_note = "The address book is saved only once the server has answered."
    body = f"""
{_header(title, trail=_to_connector(connection["connection_id"], connection["label"]))}
{_notice(error, "error")}{lost_password}
<form method="post" action="{esc(action)}">
  {ids}
  <div class="sheet">
    <h2>Account</h2>
    <label class="field" for="address">Account address<span class="hint">The account the
      address books belong to.</span>
      <input id="address" name="address" type="email" required autocomplete="email"
        placeholder="you@icloud.com" value="{_value(values, 'address')}"></label>
    {_password_choice(lender, borrowing)}
    <label class="field" for="secret" id="secret_label"{" data-inactive" if borrowing else ""}>Password{secret_hint}<input id="secret" name="secret"
      type="password"{secret_required}{"" if editing else ' data-required="1"'} autocomplete="off"></label>
    <p class="note">Apple iCloud needs an <strong>app-specific password</strong>
      (appleid.apple.com &rarr; Sign-In and Security), not your Apple ID password.
      The server address is known for iCloud and Fastmail. Infomaniak:
      https://sync.infomaniak.com, with the username shown on config.infomaniak.com.</p>
    <p id="probe" class="status" role="status" aria-live="polite"></p>
  </div>

  <div class="sheet">
    <h2>Server</h2>
    <div class="grid">
      <label class="field" for="url">CardDAV URL<span class="hint">Optional for known
        providers. Must start with https://.</span><input id="url" name="url"
        type="url" autocomplete="off"
        placeholder="https://carddav.example.com" value="{_value(values, 'url')}"></label>
      <label class="field" for="username">Username<span class="hint">Defaults to the
        address.</span><input id="username" name="username" autocomplete="off"
        value="{_value(values, 'username')}"></label>
    </div>
  </div>

  <fieldset class="scope">
    <legend>What the agent may do with these address books</legend>
    <p>Find people and read their cards, with search_contacts and get_contact. The
    agent cannot add, change or delete a contact.</p>
  </fieldset>

  <div class="form-foot">
    <div class="actions">
      <button type="submit" data-busy="Checking and saving">{submit}</button>
      <button type="button" class="secondary" data-action="test-contacts">Test connection</button>
      {'<a class="btn secondary" href="/connectors">Cancel</a>' if editing else ""}
    </div>
    <p class="muted">{saved_note}</p>
  </div>
</form>
"""
    return page(body, title=title, email=connection.get("email", ""), current="connectors")


# ---------------------------------------------------------------------------
# Activity log
# ---------------------------------------------------------------------------


PERIOD_OPTIONS = [
    ("24h", "Last 24 hours"),
    ("7d", "Last 7 days"),
    ("30d", "Last 30 days"),
    ("90d", "Last 90 days"),
    ("1y", "Last year"),
    ("all", "Everything recorded"),
    ("custom", "The dates below"),
]


def _ms(value: int) -> str:
    return f"{value / 1000:.1f} s" if value >= 10_000 else f"{value:,} ms"


def _timings_table(timings: list[dict[str, Any]]) -> str:
    if not timings:
        return ""
    rows = "".join(
        "<tr>"
        f'<td><span class="label">Tool</span><code>{esc(row["tool"])}</code></td>'
        f'<td class="num"><span class="label">Calls</span>{row["calls"]:,}</td>'
        f'<td class="num"><span class="label">Failed or refused</span>{row["failed"]:,}'
        + (
            f'<span class="block muted small-text">{row["failed"] * 100 / row["calls"]:.0f}%</span>'
            if row["failed"]
            else ""
        )
        + "</td>"
        f'<td class="num"><span class="label">Median</span>{esc(_ms(row["median_ms"]))}</td>'
        f'<td class="num"><span class="label">95th percentile</span>{esc(_ms(row["p95_ms"]))}</td>'
        f'<td class="num"><span class="label">Slowest</span>{esc(_ms(row["max_ms"]))}</td>'
        "</tr>"
        for row in timings
    )
    return f"""
<div class="panel wide">
  <h2 class="panel-title" id="timings">Time per tool</h2>
  <div class="table-wrap"><table class="stack register">
    <caption class="sr-only">How long each tool took over the period</caption>
    <thead><tr><th scope="col">Tool</th><th scope="col" class="num">Calls</th>
      <th scope="col" class="num">Failed or refused</th><th scope="col" class="num">Median</th>
      <th scope="col" class="num">95th percentile</th><th scope="col" class="num">Slowest</th>
    </tr></thead><tbody>{rows}</tbody></table></div>
</div>"""


def logs_page(
    email: str,
    entries: list[dict[str, Any]],
    *,
    connections: list[tuple[str, str]],
    stats: dict[str, Any],
    filters: dict[str, str],
    limit: int,
    truncated: bool = False,
    filtered: bool = False,
    overview: Any = None,
    period: Any = None,
    recorded: int | None = None,
    retention_label: str = "",
    oldest: float | None = None,
    unit: str = "day",
    buckets: list[Any] | None = None,
    timings: list[dict[str, Any]] | None = None,
    grid: list[list[int]] | None = None,
    zone: str = "",
) -> str:
    """Every tool call the agents made, scoped to this user's connectors.

    ``stats`` covers the period shown; ``recorded`` is every call kept.
    """
    tool_options = [("", "All tools")] + [(t, t) for t in stats.get("tools", [])]
    account_options = [("", "All accounts")] + [(a, a) for a in stats.get("accounts", [])]
    connection_options = [("", "All connectors"), *connections]
    status_options = [
        ("", "Any outcome"),
        ("ok", "Succeeded"),
        ("error", "Failed"),
        ("denied", "Refused (read-only)"),
    ]
    total = stats.get("total", 0)
    recorded = total if recorded is None else recorded

    if entries:
        rows = []
        for entry in entries:
            arguments = ", ".join(
                f"{key}={value}" for key, value in (entry["arguments"] or {}).items()
            )
            detail = (
                f'<div class="muted small-text">{esc(entry["detail"])}</div>'
                if entry["detail"]
                else ""
            )
            rows.append(
                "<tr>"
                f'<td><span class="label">When</span>'
                f'<span data-ts="{esc(entry["ts"])}">{esc(entry["when"])}</span></td>'
                f'<td><span class="label">Action</span><code>{esc(entry["tool"])}</code>'
                + (
                    f'<div class="muted small-text mono">{esc(arguments)}</div>'
                    if arguments
                    else ""
                )
                + detail
                + "</td>"
                f'<td><span class="label">Account</span>{esc(entry["account"] or "-")}'
                f'<div class="muted small-text">'
                f'{esc(entry["connection_label"] or entry["connection_id"])}</div></td>'
                f'<td><span class="label">Outcome</span>{_outcome_badge(entry["status"])}</td>'
                f'<td class="num"><span class="label">Took</span>{esc(entry["duration_ms"])} ms</td>'
                "</tr>"
            )
        table = (
            '<div class="table-wrap"><table class="logs stack">'
            '<caption class="sr-only">Tool calls, most recent first</caption>'
            '<thead><tr><th scope="col">When</th><th scope="col">Action</th>'
            '<th scope="col">Account</th><th scope="col">Outcome</th>'
            '<th scope="col" class="num">Took</th></tr></thead>'
            f"<tbody>{''.join(rows)}</tbody></table></div>"
        )
        note = (
            f'<p class="muted">The {len(entries)} latest of {total:,} calls. Raise the '
            "limit to see more.</p>"
            if truncated
            else f'<p class="muted">{_plural(len(entries), "call")}.</p>'
        )
    elif filtered:
        table = (
            '<p><strong>No call matches these filters.</strong></p>'
            '<p class="muted">There are still '
            f"{esc(total)} calls in this period.</p>"
            '<p><a class="btn secondary" href="/logs">Clear filters</a></p>'
        )
        note = ""
    elif recorded:
        table = (
            "<p><strong>No call in this period.</strong></p>"
            f'<p class="muted">The log keeps {recorded:,} calls. Pick a longer period '
            "above to see them.</p>"
        )
        note = ""
    else:
        table = (
            "<p><strong>Nothing recorded yet.</strong></p>"
            '<p class="muted">Every tool call an agent makes through your connectors '
            "shows up here: what it ran, on which mailbox, and how it went.</p>"
        )
        note = ""

    span = period.label if period is not None else ""
    if buckets is not None and total:
        points = [
            charts.DayPoint(label=b.label, full=b.full, ok=b.ok, failed=b.failed)
            for b in buckets
        ]
        trend = charts.daily_activity_chart(
            points, title=f"Calls per {unit}", unit=unit, sub=span
        )
        used = (
            [(row["tool"], row["calls"]) for row in sorted(
                timings, key=lambda row: -row["calls"])[:6]]
            if timings else (overview.tools[:6] if overview else [])
        )
    elif overview is not None and overview.total and period is None:
        days = [
            charts.DayPoint(
                label=day["label"], full=day["full"], ok=day["ok"], failed=day["failed"]
            )
            for day in overview.days
        ]
        span = f"Last {len(days)} days"
        trend = charts.daily_activity_chart(days, title="Calls per day", sub=span)
        used = overview.tools[:6]
    else:
        trend, used = "", []
    heat = (
        charts.week_heatmap(grid, title="When agents call", unit="calls", zone=zone)
        if grid and total
        else ""
    )
    plots = _panels(
        _panel(trend, wide=True),
        _panel(charts.tool_usage_chart(used, title="Most used tools", sub=span)),
        _panel(heat),
        _timings_table(timings or []),
    ) if trend else ""

    if period is not None:
        errors = stats.get("errors", 0)
        median = stats.get("median_ms")
        kpis = "".join(
            [
                _kpi("Calls", _number(total), period.label),
                _kpi("Failed or refused", _number(errors),
                     f"{errors * 100 / total:.0f}% of calls" if total else "",
                     alert=bool(errors)),
                _kpi("Median duration", _ms(median) if median is not None and total else "None",
                     f"95th percentile: {_ms(stats.get('p95_ms', 0))}" if total else ""),
            ]
        )
        kept = (
            f"The log keeps calls for {retention_label.lower()}."
            if retention_label and retention_label != "Forever"
            else "The log keeps every call."
        ) + (f" Oldest call: {_date(oldest)}." if oldest else "")
    else:
        kpis = "".join(
            [
                _kpi("Recorded calls", str(total)),
                _kpi("Last 24 hours", str(stats.get("last_24h", 0))),
                _kpi("Failed or refused", str(stats.get("errors", 0))),
            ]
        )
        kept = ""

    def hidden(names: tuple[str, ...], values: dict[str, str]) -> str:
        return "".join(
            f'<input type="hidden" name="{name}" value="{esc(values[name])}">'
            for name in names
            if values.get(name)
        )

    if period is not None:
        import datetime as _dt

        since_value = period.since or _dt.date.fromtimestamp(period.start).isoformat()
        until_value = period.until or _dt.date.fromtimestamp(
            max(period.start, period.end - 1)).isoformat()
        period_values = {"period": period.key, "since": since_value if period.key == "custom"
                         else "", "until": until_value if period.key == "custom" else ""}
        period_form = f"""
<form method="get" action="/logs" class="filters period" aria-label="Period shown">
  <label class="field" for="f_period">Period<select id="f_period" name="period">
    {_option_list(PERIOD_OPTIONS, period.key)}</select></label>
  <label class="field" for="f_since">From<input id="f_since" type="date" name="since"
    value="{esc(since_value)}"></label>
  <label class="field" for="f_until">To<input id="f_until" type="date" name="until"
    value="{esc(until_value)}"></label>
  {hidden(("connection_id", "account", "tool", "status"), filters)}
  <input type="hidden" name="limit" value="{esc(limit)}">
  <div class="actions"><button type="submit">Show</button></div>
</form>
{f'<p class="muted small-text">{esc(kept)}</p>' if kept else ""}
{_notice(period.problem, "error")}"""
        carried = hidden(("period", "since", "until"), period_values)
    else:
        period_form = carried = ""

    body = f"""
{_header("Activity")}
{period_form}
<dl class="figures" aria-label="Key figures">
  {kpis}
</dl>
{plots}

<section class="part" aria-labelledby="register">
<div class="part-head"><h2 id="register">Every call</h2></div>
<form method="get" action="/logs" class="filters" aria-label="Filter the calls">
  {carried}
  <label class="field" for="f_connection">Connector<select id="f_connection" name="connection_id">
    {_option_list(connection_options, filters.get("connection_id", ""))}</select></label>
  <label class="field" for="f_account">Account<select id="f_account" name="account">
    {_option_list(account_options, filters.get("account", ""))}</select></label>
  <label class="field" for="f_tool">Tool<select id="f_tool" name="tool">
    {_option_list(tool_options, filters.get("tool", ""))}</select></label>
  <label class="field" for="f_status">Outcome<select id="f_status" name="status">
    {_option_list(status_options, filters.get("status", ""))}</select></label>
  <label class="field field-narrow" for="f_limit">Limit<input id="f_limit" type="number" name="limit"
    value="{esc(limit)}" min="1" max="1000"></label>
  <div class="actions">
    <button type="submit">Apply</button>
    <a class="btn secondary" href="/logs">Reset</a>
  </div>
</form>

{note}
<div class="panel">{table}</div>
<p class="muted small-text">The log records subjects, recipients, folders and message
numbers. It never records message bodies, attachments or passwords.</p>
</section>
"""
    return page(body, title="Activity", wide=True, email=email, current="logs")


# ---------------------------------------------------------------------------
# Administration
# ---------------------------------------------------------------------------


def not_found_page(email: str = "") -> str:
    body = f"""
{_header("Page not found")}
<div class="sheet">
  <p>There is nothing at this address, or it is not open to your account.</p>
  <p><a href="/">Back to the dashboard</a></p>
</div>
"""
    return page(body, title="Page not found", email=email)


def _number(value: int | None) -> str:
    return f"{value:,}" if value is not None else ""


def _size(octets: int | None) -> str:
    """A size in binary units: IMAP quotas count in blocks of 1,024 bytes."""
    if octets is None:
        return ""
    value = float(octets)
    for unit in ("bytes", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:,.0f} {unit}" if unit == "bytes" else f"{value:,.1f} {unit}"
        value /= 1024
    return ""  # pragma: no cover


def _ago(stamp: float, now: float, never: str = "Never") -> str:
    """How long ago, with the exact UTC time on hover."""
    from mail_mcp.activity import humanise_age

    if not stamp:
        return esc(never)
    return f'<time title="{esc(_utc(stamp))}">{esc(humanise_age(stamp, now))}</time>'


def _duration(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.0f} s"
    minutes = seconds / 60
    if minutes < 60:
        return f"{minutes:.0f} min"
    if minutes < 48 * 60:
        return f"{minutes / 60:.1f} h"
    return f"{minutes / 1440:.0f} days"


def _date(stamp: float) -> str:
    import time as _time

    return _time.strftime("%Y-%m-%d", _time.gmtime(stamp)) if stamp else ""


SIGNUP_STATES = {
    "closed": (
        "Closed",
        "good",
        "Only the accounts listed here can sign in. To let someone in, add them "
        "with Add a user: they get a link to create their passkey.",
    ),
    "invite": (
        "Open with an invite code",
        "attn",
        "Anyone who has the invite code set in MAIL_ONBOARD_CODE can create an "
        "account. Remove MAIL_OPEN_REGISTRATION to close sign-up again.",
    ),
    "open": (
        "Open to anyone",
        "bad",
        "Anyone who can reach this gateway can create an account on it. Set "
        "MAIL_ONBOARD_CODE to require an invite code, or remove "
        "MAIL_OPEN_REGISTRATION.",
    ),
}


def _env_names(text: str) -> str:
    """Escape a sentence, then set the environment variables it names as code."""
    return re.sub(r"(MAIL_[A-Z_]+(?:=1)?)", r"<code>\1</code>", esc(text))


def _user_badges(user: dict[str, Any], me: str, now: float) -> str:
    """Owner or Administrator, You, and where an invited account stands."""
    out = ""
    if user["is_owner"]:
        out += _badge("Owner", "default")
    elif user.get("admin"):
        out += _badge("Administrator", "default")
    if user["user_id"] == me:
        out += _badge("You", "idle")
    if not user["passkeys"]:
        expires = user.get("invite_expires_at", 0)
        if expires and expires > now:
            out += _badge("Invited", "attn")
        elif expires:
            out += _badge("Invitation expired", "bad")
        else:
            out += _badge("No passkey", "bad")
    return out


def _user_messages(user: dict[str, Any]) -> str:
    """The messages cell of a user: a figure, or why there is none yet."""
    if user["messages"] is not None:
        text = _number(user["messages"])
        if user["counted"] < len(user["mailboxes"]):
            text += (
                f'<span class="block muted small-text">{user["counted"]} of '
                f'{len(user["mailboxes"])} mailboxes</span>'
            )
        return text
    if not user["mailboxes"]:
        return '<span class="muted">No mailbox</span>'
    if user["counting"]:
        return _badge("Counting", "idle")
    return _badge("Not counted", "attn")


def _counting_status(counting: bool) -> str:
    if not counting:
        return ""
    return (
        '<p class="status status-busy" role="status" data-poll="/admin/counts">'
        "Counting the messages on the mail servers. The figures update when it is done.</p>"
    )


def admin_page(
    email: str,
    *,
    me: str,
    users: list[dict[str, Any]],
    index: dict[str, Any],
    signup: str,
    now: float,
    notice: str = "",
    error: str = "",
    new_user: dict[str, Any] | None = None,
    system: dict[str, Any] | None = None,
    index_busy: bool = False,
) -> str:
    """Every account on the gateway, the mail they hold, the index, the log."""
    mailboxes = sum(len(user["mailboxes"]) for user in users)
    calendars = sum(len(user["calendars"]) for user in users)
    counted = [user["messages"] for user in users if user["messages"] is not None]
    counted_boxes = sum(user["counted"] for user in users)
    counting = any(user["counting"] for user in users)
    calls = sum(user["calls_7d"] for user in users)
    failed = sum(user["failed_7d"] for user in users)
    signup_label, signup_kind, signup_text = SIGNUP_STATES[signup]

    if counted:
        messages_value = _number(sum(counted))
        messages_note = f"in {counted_boxes} of {_plural(mailboxes, 'mailbox', 'mailboxes')}"
    elif counting:
        messages_value, messages_note = "Counting", "on the mail servers"
    else:
        messages_value, messages_note = "None", "no mailbox counted"

    kpis = "".join(
        [
            _kpi("Users", str(len(users)), f"Sign-up {signup_label.lower()}"),
            _kpi("Mailboxes", str(mailboxes), _plural(calendars, "calendar")),
            _kpi("Messages", messages_value, messages_note),
            _kpi("Calls, last 7 days", _number(calls), f"{failed} failed or refused",
                 alert=bool(failed)),
        ]
    )

    rows = []
    for user in users:
        badges = _user_badges(user, me, now)
        rows.append(
            "<tr>"
            f'<td><span class="label">User</span><a class="strong" href="/admin/users/'
            f'{esc(user["user_id"])}">{esc(user["email"])}</a>'
            f'<span class="tags">{badges}</span></td>'
            f'<td><span class="label">Added</span>{esc(_date(user["created_at"]))}</td>'
            f'<td><span class="label">Last sign-in</span>{_ago(user["last_sign_in"], now)}</td>'
            f'<td class="num"><span class="label">Connectors</span>{len(user["connectors"])}</td>'
            f'<td class="num"><span class="label">Mailboxes</span>{len(user["mailboxes"])}</td>'
            f'<td class="num"><span class="label">Messages</span>{_user_messages(user)}</td>'
            f'<td class="num"><span class="label">Calls, 7 days</span>{_number(user["calls_7d"])}'
            + (
                f'<span class="block muted small-text">{user["failed_7d"]} failed</span>'
                if user["failed_7d"]
                else ""
            )
            + "</td>"
            f'<td><div class="actions"><a class="btn small secondary" href="/admin/users/'
            f'{esc(user["user_id"])}">Manage</a></div></td>'
            "</tr>"
        )
    users_table = (
        '<div class="table-wrap"><table class="stack register">'
        '<caption class="sr-only">Accounts on this gateway</caption>'
        '<thead><tr><th scope="col">User</th><th scope="col">Added</th>'
        '<th scope="col">Last sign-in</th><th scope="col" class="num">Connectors</th>'
        '<th scope="col" class="num">Mailboxes</th><th scope="col" class="num">Messages</th>'
        '<th scope="col" class="num">Calls, 7 days</th>'
        '<th scope="col"><span class="sr-only">Actions</span></th>'
        f"</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
    )

    typed = new_user or {}
    add_user = f"""
<section class="sheet" aria-labelledby="add-user">
  <div class="sheet-head"><h2 id="add-user">Add a user</h2></div>
  {_notice(error, "error")}
  <form method="post" action="/admin/users/new">
    <label class="field" for="new_email">Email<span class="hint">The address they will sign
      in with. It is never contacted.</span><input id="new_email" name="email" type="email"
      required autocomplete="off" placeholder="someone@example.com"
      value="{esc(typed.get('email', ''))}"></label>
    <label class="check" for="new_admin">
      <input type="checkbox" id="new_admin" name="admin" value="1"{" checked" if typed.get("admin") else ""}>
      <span><strong>Administrator:</strong> sees every account and can add, change
      and delete users.</span>
    </label>
    <div class="form-foot">
      <div class="actions"><button type="submit" data-busy="Creating">Create user</button></div>
      <p class="muted">You get a link to send them. They open it once, within 7 days,
      to create their passkey.</p>
    </div>
  </form>
</section>"""

    jump = _jump(
        [("Users", "users")]
        + [("Full-text index", "index")]
        + ([("Calendar index", "calendar-index")]
           if (index.get("calendars") or {}).get("enabled") else [])
        + ([("Activity log", "activity-log")] if system else [])
        + [("Sign-up", "signup")]
        + ([("System", "system")] if system else [])
    )
    body = f"""
{_header("Administration", '<a class="btn" href="#add-user">Add a user</a>')}
{_notice(notice, "ok")}
<dl class="figures" aria-label="Key figures">{kpis}</dl>
{jump}

<section class="sheet" aria-labelledby="users">
  <div class="sheet-head">
    <h2 id="users">Users</h2>
    <form method="post" action="/admin/count">
      <button class="small secondary" data-busy="Starting">Count messages again</button>
    </form>
  </div>
  {users_table}
  {_counting_status(counting)}
  <p class="muted small-text">Counted on the mail servers once an hour.</p>
</section>
{add_user}

{index_sections(index, now, busy=index_busy)}
{_activity_log_section(system, now) if system else ""}

<section class="sheet" aria-labelledby="signup">
  <div class="sheet-head"><h2 id="signup">Sign-up</h2>{_badge(signup_label, signup_kind)}</div>
  <p>{_env_names(signup_text)}</p>
</section>
{_system_section(system, now) if system else ""}
"""
    return page(body, title="Administration", wide=True, email=email, current="admin")


RETENTION_OPTIONS = [
    ("off", "None"),
    ("24h", "24 hours"),
    ("7d", "7 days"),
    ("30d", "30 days"),
    ("90d", "90 days"),
    ("1y", "1 year"),
    ("forever", "Forever"),
]


def _activity_log_section(system: dict[str, Any], now: float) -> str:
    retention = system["retention"]
    if retention == "off":
        state = _badge("Not recording", "idle")
    else:
        state = _badge(f"Keeps {system['retention_label'].lower()}"
                       if retention != "forever" else "Keeps every call", "default")
    facts = [
        ("Calls kept", esc(_number(system["log_calls"]))),
        ("Oldest call", _ago(system["log_oldest"], now, "None")),
        ("File size", esc(_size(system["log_bytes"] or 0))),
    ]
    facts_html = "".join(
        f"<div><dt>{esc(label)}</dt><dd>{value}</dd></div>" for label, value in facts
    )
    return f"""
<section class="sheet" aria-labelledby="activity-log">
  <div class="sheet-head"><h2 id="activity-log">Activity log</h2>{state}</div>
  <dl class="facts">{facts_html}</dl>
  <form method="post" action="/admin/activity" class="setting">
    <label class="field" for="retention">Keep calls for<select id="retention"
      name="retention">{_option_list(RETENTION_OPTIONS, retention)}</select></label>
    <button type="submit" data-busy="Saving">Save</button>
  </form>
  <p class="muted small-text">A shorter duration deletes the older calls once you
  confirm. None deletes the log and records nothing.</p>
</section>"""


def _system_section(system: dict[str, Any], now: float) -> str:
    tokens = system["tokens"]
    facts = [
        ("Version", esc(system["version"])),
        ("Python", esc(system["python"])),
        ("SQLite", esc(system["sqlite"])),
        ("Running for", f'<time title="{esc(_utc(system["started_at"]))}">'
                        f'{esc(_duration(system["uptime"]))}</time>'),
        ("Memory in use", esc(_size(system["memory_bytes"])) if system["memory_bytes"]
         else "Not reported"),
        ("Connection store", esc(_size(system["store_bytes"] or 0))),
        ("Message count history", esc(_size(system["history_bytes"] or 0))),
        ("MCP tools", esc(system["tools"])),
        ("Valid access tokens", esc(_number(tokens["access"]))),
        ("Valid refresh tokens", esc(_number(tokens["refresh"]))),
        ("Passkeys", esc(_number(system["passkeys"]))),
        ("Connectors", esc(_number(system["connectors"]))),
    ]
    facts_html = "".join(
        f"<div><dt>{esc(label)}</dt><dd>{value}</dd></div>" for label, value in facts
    )
    return f"""
<section class="sheet" aria-labelledby="system">
  <div class="sheet-head"><h2 id="system">System</h2></div>
  <dl class="facts">{facts_html}</dl>
</section>"""


def _meaning_fact(meaning: dict[str, Any]) -> str:
    """One line on the search by meaning, for the admin's index section."""
    if not meaning.get("enabled"):
        return ""
    if not meaning["available"]:
        return esc(f"Stopped: {meaning['problem'] or 'no model'}.")
    if not meaning["mailboxes"]:
        return "Off for every mailbox"
    return esc(
        f"{_number(meaning['done'])} of {_number(meaning['total'])} messages, "
        f"{meaning['model']} on {meaning['threads']} thread(s)"
    )


def _files_words(figures: dict[str, Any], ocr: bool, backlog: int = 0) -> list[str]:
    """What reading the attached files of a mailbox gave, a sentence a line:
    files, then OCR, then how many messages the counts cover."""
    lines = [f"{_number(figures['files'])} read, {_number(figures['failed'])} failed"]
    if ocr:
        line = (
            f"OCR: {_number(figures['ocr'])} with text, "
            f"{_number(figures['ocr_blank'])} without, {_number(figures['ocr_failed'])} failed"
        )
        if backlog:
            line += f", {_number(backlog)} messages left"
        lines.append(line)
    if figures["counted"] < figures["readable"]:
        lines.append(
            f"Counted on {_number(figures['counted'])} of {_number(figures['readable'])} "
            "messages: the others were read before the counts began."
        )
    return lines


def _files_fact(files: dict[str, Any]) -> str:
    """The attached files read in all mailboxes, for the admin's index facts."""
    if not files or not files["mailboxes"]:
        return ""
    return esc(f"{_number(files['files'])} read, {_number(files['failed'])} failed")


def _ocr_fact(files: dict[str, Any]) -> str:
    if not files or not files["ocr_mailboxes"]:
        return ""
    return esc(
        f"{_number(files['ocr'])} with text, {_number(files['ocr_blank'])} without, "
        f"{_number(files['ocr_failed'])} failed"
    )


def _progress(done: int, total: int) -> str:
    """How far a reading has gone: a bar, and the count in words."""
    if total <= 0:
        return '<span class="muted">Nothing to read</span>'
    if done >= total:
        return (
            '<span class="progress" aria-hidden="true"><span class="bar w100"></span></span>'
            f'<span class="block small-text">All {esc(_number(total))}</span>'
        )
    share = done * 100 // total  # never 100% before the end
    return (
        f'<span class="progress" aria-hidden="true"><span class="bar w{max(1, share)}">'
        "</span></span>"
        f'<span class="block small-text">{esc(_number(done))} of {esc(_number(total))}, '
        f"{share}%</span>"
    )


def _index_summary(index: dict[str, Any]) -> str:
    """Where the mail index stands, in a sentence or two."""
    boxes = index["mailboxes"]
    if not boxes:
        return ""
    parts = []
    if index["failing"]:
        parts.append(f"{_plural(index['failing'], 'mailbox', 'mailboxes')} failed their "
                     "last round.")
    if index["waiting"]:
        parts.append(f"{_plural(index['waiting'], 'mailbox', 'mailboxes')} waiting for "
                     "their first round.")
    reading = sum(1 for box in boxes if box["status"] and box["status"]["backlog"])
    if index["backlog"]:
        parts.append(f"{_number(index['backlog'])} messages left to read in "
                     f"{_plural(reading, 'mailbox', 'mailboxes')}.")
    if index["meaning_left"]:
        parts.append(f"{_number(index['meaning_left'])} messages left to read by meaning.")
    if not parts:
        parts.append(f"Up to date: {_number(index['messages'])} messages in "
                     f"{_plural(len(boxes), 'mailbox', 'mailboxes')}.")
    return f'<p class="lede">{esc(" ".join(parts))}</p>'


def _index_section(index: dict[str, Any], now: float, updating: str = "") -> str:
    if not index.get("enabled"):
        return ""
    boxes = index["mailboxes"]
    meaning = index.get("meaning") or {}
    if not index["available"]:
        state = _badge("Unavailable", "bad")
    elif not boxes:
        state = _badge("No mailbox indexed", "idle")
    elif index["failing"]:
        state = _badge(f"{index['failing']} failing", "bad")
    elif index["backlog"] or index["waiting"] or index["meaning_left"]:
        state = _badge("Reading", "attn")
    elif index["running"]:
        state = _badge("Updating", "default")
    else:
        state = _badge("Up to date", "good")

    if index["snapshot_bytes"] is not None:
        snapshot = (
            f'{esc(_size(index["snapshot_bytes"]))}, written {_ago(index["saved_at"], now)}'
        )
    else:
        snapshot = "Not written yet"
    last_round = (
        f'{_ago(index["round_finished_at"], now)}, took {esc(_duration(index["round_seconds"]))}'
        if index["round_finished_at"]
        else "Not yet"
    )
    facts = [
        ("Messages indexed", esc(_number(index["messages"]))),
        ("Still to read", esc(_number(index["backlog"]))),
        ("Size in memory", esc(_size(index["memory_bytes"]))),
        ("Encrypted file", snapshot),
        ("Last round", last_round),
        ("Round every", esc(_duration(index["interval"])) if index["interval"] else ""),
        ("Search by meaning", _meaning_fact(meaning)),
        ("Attached files", _files_fact(index.get("files") or {})),
        ("Pictures and scans (OCR)", _ocr_fact(index.get("files") or {})),
    ]
    facts_html = "".join(
        f"<div><dt>{esc(label)}</dt><dd>{value}</dd></div>" for label, value in facts if value
    )
    stopped = meaning.get("enabled") and not meaning.get("available")

    rows = []
    for box in boxes:
        status, detail = box["status"], box["detail"]
        left = 0
        if box["vectors"]:
            done, total = box["vectors"]
            left = total - done
        if status is None:
            badge = _badge("Waiting", "idle")
            note = "Waiting for its first round."
        elif status["error"]:
            badge = _badge("Failed", "bad")
            note = f"Last round failed: {status['error']}"
        elif status["backlog"] or left:
            badge = _badge("Reading", "attn")
            note = ""
        else:
            badge = _badge("Up to date", "good")
            note = ""
        reads = ["Attachments and OCR" if box["ocr"] else "Attachments" if box["attachments"]
                 else "Messages only"]
        if detail:
            reads.append(_plural(detail["folders"], "folder"))
        span = ""
        if detail and detail["oldest"] and detail["newest"]:
            span = f'{_date(detail["oldest"])} to {_date(detail["newest"])}'
        if status is None:
            words = '<span class="muted">Waiting</span>'
        else:
            words = _progress(status["messages"], status["messages"] + status["backlog"])
        if not box["semantic"]:
            by_meaning = '<span class="muted">Off</span>'
        elif stopped:
            by_meaning = _badge("Stopped", "bad")
        elif box["vectors"] is None:
            by_meaning = '<span class="muted">Waiting</span>'
        else:
            by_meaning = _progress(*box["vectors"])
        if not box["attachments"]:
            files = '<span class="muted">Off</span>'
        elif not box.get("files"):
            files = '<span class="muted">Waiting</span>'
        else:
            lines = _files_words(
                box["files"], box["ocr"], status["backlog"] if status else 0
            )
            files = esc(lines[0]) + "".join(
                f'<span class="block small-text{" muted" if line.startswith("Counted") else ""}">'
                f"{esc(line)}</span>"
                for line in lines[1:]
            )
        rows.append(
            "<tr>"
            f'<td><span class="label">Mailbox</span><a class="strong" '
            f'href="/admin/mailboxes/{esc(box["account_id"])}">{esc(box["address"])}</a>'
            f'<span class="block muted small-text">{esc(box["owner"])}</span>'
            f'<span class="block muted small-text">{esc(", ".join(reads))}</span>'
            + (f'<span class="block small-text">{esc(note)}</span>' if note else "")
            + "</td>"
            f'<td><span class="label">Text</span>{words}</td>'
            f'<td><span class="label">By meaning</span>{by_meaning}</td>'
            f'<td><span class="label">Files</span>{files}</td>'
            f'<td><span class="label">Dates</span>{esc(span)}</td>'
            f'<td><span class="label">Updated</span>'
            f'{_ago(status["synced_at"], now) if status else ""}</td>'
            f'<td><span class="label">State</span>{badge}</td>'
            "</tr>"
        )
    table = (
        '<div class="table-wrap"><table class="stack register">'
        '<caption class="sr-only">Indexed mailboxes</caption>'
        '<thead><tr><th scope="col">Mailbox</th><th scope="col">Text</th>'
        '<th scope="col">By meaning</th><th scope="col">Files</th><th scope="col">Dates</th>'
        '<th scope="col">Updated</th><th scope="col">State</th>'
        f"</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
        if rows
        else '<p class="muted">No mailbox is indexed. The index is turned on in the '
        "settings of each mailbox.</p>"
    )
    problem = _notice(f"The index cannot run: {index['problem']}.", "error") if (
        not index["available"]
    ) else ""
    action = (
        '<form method="post" action="/admin/index/round">'
        '<button class="small secondary" data-busy="Starting">Update the index now</button>'
        "</form>"
        if index["available"] and boxes
        else ""
    )
    return f"""
<section class="sheet" aria-labelledby="index">
  <div class="sheet-head"><h2 id="index">Full-text index</h2>{state}</div>
  {problem}
  {_index_summary(index) if index["available"] else ""}
  {updating}
  {table}
  <dl class="facts">{facts_html}</dl>
  <div class="actions form-foot">{action}
    <p class="muted small-text">Text: messages read, with their attachments as each
    mailbox asks. By meaning: messages the search by meaning has read, newest first.
    Files: attached files that gave text, and readers that failed or ran out of time;
    OCR: pictures and scans read, with or without text found.
    The encrypted file is saved at most once an hour, and when the gateway stops.</p>
  </div>
</section>"""


def _calendar_index_section(
    calendars: dict[str, Any], stopped: bool, now: float, updating: str = ""
) -> str:
    """Where the index of the events and tasks stands, for each calendar account."""
    if not calendars.get("enabled"):
        return ""
    rows_data = calendars["calendars"]
    if not calendars["available"]:
        state = _badge("Unavailable", "bad")
    elif not rows_data:
        state = _badge("No calendar indexed", "idle")
    elif calendars["failing"]:
        state = _badge(f"{calendars['failing']} failing", "bad")
    elif calendars["waiting"] or calendars["meaning_left"]:
        state = _badge("Reading", "attn")
    else:
        state = _badge("Up to date", "good")
    parts = []
    if rows_data:
        if calendars["failing"]:
            parts.append(f"{_plural(calendars['failing'], 'calendar account')} failed "
                         "their last round.")
        if calendars["waiting"]:
            parts.append(f"{_plural(calendars['waiting'], 'calendar account')} waiting "
                         "for their first round.")
        if calendars["meaning_left"]:
            parts.append(f"{_number(calendars['meaning_left'])} events and tasks left to "
                         "read by meaning.")
        if not parts:
            parts.append(f"Up to date: {_number(calendars['entries'])} events and tasks in "
                         f"{_plural(len(rows_data), 'calendar account')}.")
    rows = []
    for row in rows_data:
        status = row["status"]
        left = 0
        if row["vectors"]:
            done, total = row["vectors"]
            left = total - done
        if status is None:
            badge, note = _badge("Waiting", "idle"), "Waiting for its first round."
            entries = '<span class="muted">Waiting</span>'
        else:
            if status["error"]:
                badge, note = _badge("Failed", "bad"), f"Last round failed: {status['error']}"
            elif left:
                badge, note = _badge("Reading", "attn"), ""
            else:
                badge, note = _badge("Up to date", "good"), ""
            entries = (f"{esc(_number(status['events']))} events, "
                       f"{esc(_number(status['tasks']))} tasks")
        if not row["semantic"]:
            by_meaning = '<span class="muted">Off</span>'
        elif stopped:
            by_meaning = _badge("Stopped", "bad")
        elif row["vectors"] is None:
            by_meaning = '<span class="muted">Waiting</span>'
        else:
            by_meaning = _progress(*row["vectors"])
        rows.append(
            "<tr>"
            f'<td><span class="label">Calendar account</span>'
            f'<strong>{esc(row["address"])}</strong>'
            f'<span class="block muted small-text">{esc(row["owner"])}</span>'
            + (f'<span class="block small-text">{esc(note)}</span>' if note else "")
            + "</td>"
            f'<td><span class="label">Indexed</span>{entries}</td>'
            f'<td><span class="label">By meaning</span>{by_meaning}</td>'
            f'<td><span class="label">Read</span>'
            f'{_ago(status["synced_at"] or 0, now) if status else ""}</td>'
            f'<td><span class="label">State</span>{badge}</td>'
            "</tr>"
        )
    table = (
        '<div class="table-wrap"><table class="stack register">'
        '<caption class="sr-only">Indexed calendar accounts</caption>'
        '<thead><tr><th scope="col">Calendar account</th><th scope="col">Indexed</th>'
        '<th scope="col">By meaning</th><th scope="col">Read</th>'
        '<th scope="col">State</th>'
        f"</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
        if rows
        else '<p class="muted">No calendar account is indexed. The index is turned on in '
        "the settings of each calendar account.</p>"
    )
    problem = _notice(f"The calendar index cannot run: {calendars['problem']}.", "error") if (
        not calendars["available"]
    ) else ""
    return f"""
<section class="sheet" aria-labelledby="calendar-index">
  <div class="sheet-head"><h2 id="calendar-index">Calendar index</h2>{state}</div>
  {problem}
  {f'<p class="lede">{esc(" ".join(parts))}</p>' if parts else ""}
  {updating}
  {table}
  <p class="muted small-text">Every event and task, read again every 15 minutes and
  right after the agent changes one.</p>
</section>"""


def admin_indexes_fragment(index: dict[str, Any], now: float, *, busy: bool) -> str:
    """The index sections alone, for the admin page to put in place of its own."""
    return _with_csrf(index_sections(index, now, busy=busy))


def index_sections(index: dict[str, Any], now: float, *, busy: bool) -> str:
    """The mail and calendar index sections of the admin page; while an index
    is still reading, the page fetches them again every 10 seconds."""
    meaning = index.get("meaning") or {}
    stopped = bool(meaning.get("enabled") and not meaning.get("available"))
    refresh = ' data-refresh="/admin/indexes"' if busy else ""
    note = (
        '<p class="muted small-text refresh-note">Updates by itself every 10 seconds '
        "while reading.</p>"
        if busy
        else ""
    )
    on_mail = bool(index.get("enabled"))
    return (
        f'<div id="indexes"{refresh}>'
        + _index_section(index, now, note if on_mail else "")
        + _calendar_index_section(
            index.get("calendars") or {}, stopped, now, "" if on_mail else note
        )
        + "</div>"
    )


def _storage(count: Any) -> str:
    if count is None or count.used_kb is None:
        return '<span class="muted">Not reported</span>'
    used = _size(count.used_kb * 1024)
    if not count.limit_kb:
        return esc(used)
    share = count.used_kb * 100 / count.limit_kb
    return f"{esc(used)} of {esc(_size(count.limit_kb * 1024))}" + (
        f'<span class="block muted small-text">{share:.0f}% used</span>'
    )


def admin_user_page(
    email: str,
    user: dict[str, Any],
    *,
    me: str,
    now: float,
    notice: str = "",
    invite_link: str = "",
    can_delete: bool = True,
) -> str:
    """One account: what it has set up, the mail it holds, what can be done to it."""
    badges = _user_badges(user, me, now)
    user_id = esc(user["user_id"])

    kpis = "".join(
        [
            _kpi("Passkeys", str(len(user["passkeys"])), "last sign-in "
                 + _plain_ago(user["last_sign_in"], now)),
            _kpi("Connectors", str(len(user["connectors"])), _plural(len(user["calendars"]), "calendar")),
            _kpi("Mailboxes", str(len(user["mailboxes"])),
                 f"{sum(1 for box in user['mailboxes'] if box['indexed'])} indexed"),
            _kpi(
                "Messages",
                _number(user["messages"]) if user["messages"] is not None
                else ("Counting" if user["counting"] else "None"),
                f"in {user['counted']} of {_plural(len(user['mailboxes']), 'mailbox', 'mailboxes')}"
                if user["mailboxes"] else "no mailbox",
            ),
            _kpi("Calls, last 7 days", _number(user["calls_7d"]),
                 f"{user['failed_7d']} failed or refused"),
        ]
    )

    box_rows = []
    for box in user["mailboxes"]:
        count = box["count"]
        if box["counting"] and count is None:
            total = _badge("Counting", "idle")
            inbox = ""
        elif count is None:
            total, inbox = _badge("Not counted", "attn"), ""
        elif count.error:
            total = (
                _badge("Failed", "bad")
                + f'<span class="block small-text">{esc(count.error)}</span>'
            )
            inbox = ""
        else:
            total = (
                f"{esc(_number(count.total))}"
                f'<span class="block muted small-text">{_plural(count.folders, "folder")}, '
                f"counted {_plain_ago(count.counted_at, now)}</span>"
            )
            inbox = f"{esc(_number(count.inbox))}" + (
                f'<span class="block muted small-text">{_number(count.unseen)} unread</span>'
            )
        if not box["indexed"]:
            index = '<span class="muted">Off</span>'
        elif box["index_status"] is None:
            index = "Waiting for its first round"
        else:
            index = f'{esc(_number(box["index_status"]["messages"]))} messages' + (
                '<span class="block muted small-text">with attachments</span>'
                if box["attachments"]
                else ""
            )
        box_rows.append(
            "<tr>"
            f'<td><span class="label">Mailbox</span><a class="strong" '
            f'href="/admin/mailboxes/{esc(box["account_id"])}">{esc(box["address"])}</a>'
            f'<span class="block muted small-text">{esc(box["connector"])}</span></td>'
            f'<td><span class="label">Access</span>{access_badge(box["read_only"], box.get("drafts_only", False))}</td>'
            f'<td class="num"><span class="label">Messages</span>{total}</td>'
            f'<td class="num"><span class="label">Inbox</span>{inbox}</td>'
            f'<td><span class="label">Storage</span>{_storage(count)}</td>'
            f'<td><span class="label">Index</span>{index}</td>'
            "</tr>"
        )
    mailboxes = (
        '<div class="table-wrap"><table class="stack register">'
        '<caption class="sr-only">Mailboxes of this user</caption>'
        '<thead><tr><th scope="col">Mailbox</th><th scope="col">Access</th>'
        '<th scope="col" class="num">Messages</th><th scope="col" class="num">Inbox</th>'
        '<th scope="col">Storage</th><th scope="col">Index</th>'
        f"</tr></thead><tbody>{''.join(box_rows)}</tbody></table></div>"
        if box_rows
        else '<p class="muted">No mailbox.</p>'
    )

    calendar_rows = "".join(
        "<tr>"
        f'<td><span class="label">Calendar account</span><strong>{esc(c["address"])}</strong>'
        f'<span class="block muted small-text mono">{esc(c["url"])}</span></td>'
        f'<td><span class="label">Connector</span>{esc(c["connector"])}</td>'
        f'<td><span class="label">Access</span>{calendar_badge(c["read_only"])}</td>'
        "</tr>"
        for c in user["calendars"]
    )
    calendars = (
        '<section class="sheet" aria-labelledby="calendars">'
        '<div class="sheet-head"><h2 id="calendars">Calendars</h2></div>'
        '<div class="table-wrap"><table class="stack register">'
        '<caption class="sr-only">Calendar accounts of this user</caption>'
        '<thead><tr><th scope="col">Calendar account</th><th scope="col">Connector</th>'
        f'<th scope="col">Access</th></tr></thead><tbody>{calendar_rows}</tbody></table></div>'
        "</section>"
        if calendar_rows
        else ""
    )

    connector_rows = "".join(
        "<tr>"
        f'<td><span class="label">Connector</span><strong>{esc(c["label"] or "Connector")}</strong></td>'
        f'<td><span class="label">Created</span>{esc(_date(c["created_at"]))}</td>'
        f'<td class="num"><span class="label">Mailboxes</span>{c["mailboxes"]}</td>'
        f'<td class="num"><span class="label">Calendars</span>{c["calendars"]}</td>'
        "</tr>"
        for c in user["connectors"]
    )
    connectors = (
        '<div class="table-wrap"><table class="stack register">'
        '<caption class="sr-only">Connectors of this user</caption>'
        '<thead><tr><th scope="col">Connector</th><th scope="col">Created</th>'
        '<th scope="col" class="num">Mailboxes</th><th scope="col" class="num">Calendars</th>'
        f"</tr></thead><tbody>{connector_rows}</tbody></table></div>"
        if connector_rows
        else '<p class="muted">No connector.</p>'
    )

    passkey_rows = "".join(
        "<tr>"
        f'<td><span class="label">Added</span>{esc(_date(p["created_at"]))}</td>'
        f'<td><span class="label">Identifier</span><span class="mono">{esc(p["short_id"])}</span></td>'
        f'<td><span class="label">Last used</span>{_ago(p["last_used"], now)}</td>'
        "</tr>"
        for p in user["passkeys"]
    )
    passkeys = (
        '<div class="table-wrap"><table class="stack register">'
        '<caption class="sr-only">Passkeys of this user</caption>'
        '<thead><tr><th scope="col">Added</th><th scope="col">Identifier</th>'
        f'<th scope="col">Last used</th></tr></thead><tbody>{passkey_rows}</tbody></table></div>'
        if passkey_rows
        else '<p class="muted">No passkey: this account cannot sign in.</p>'
    )

    if user["is_owner"]:
        delete = (
            '<p class="muted">The owner of the gateway cannot be deleted: it is the '
            "account that administers it.</p>"
        )
    elif not can_delete:
        delete = '<p class="muted">You cannot delete your own account.</p>'
    else:
        delete = (
            '<div class="actions"><a class="btn danger" '
            f'href="/admin/users/{user_id}/delete">Delete this user</a></div>'
            '<p class="muted small-text">Deletes the account with its passkeys, connectors, '
            "mailbox and calendar settings and activity log. Agents using its connectors "
            "lose access at once.</p>"
        )

    rights = (
        "Sees every account and manages users."
        if user["is_owner"] or user.get("admin")
        else "Sees and manages only their own connectors."
    )
    if invite_link:
        invitation = f"""
<section class="sheet" aria-labelledby="invitation">
  <div class="sheet-head"><h2 id="invitation">Link to send</h2></div>
  <p>Send this link to {esc(user["email"])}. Opening it lets them create their
  passkey for this account. It works once, for 7 days, and is not shown again.</p>
  <dl class="slip">
    <div><dt>Invitation link</dt>
      <dd><code id="invite-link">{esc(invite_link)}</code>
        <button class="small secondary" type="button" data-action="copy" data-copy="invite-link">Copy</button></dd></div>
  </dl>
  <p id="copy-status" class="status" role="status" aria-live="polite"></p>
</section>"""
    elif not user["passkeys"]:
        expires = user.get("invite_expires_at", 0)
        if expires and expires > now:
            state = f"Waiting for them to create their passkey. The link works until {_date(expires)}."
        elif expires:
            state = "The link expired before they created their passkey."
        else:
            state = "This account has no passkey, so nobody can sign in to it."
        invitation = f"""
<section class="sheet" aria-labelledby="invitation">
  <div class="sheet-head"><h2 id="invitation">Invitation</h2></div>
  <p>{esc(state)}</p>
  <form method="post" action="/admin/users/{user_id}/invite">
    <button class="secondary" data-busy="Creating">Create a new link</button>
  </form>
  <p class="muted small-text">A new link replaces the previous one, which stops working.</p>
</section>"""
    else:
        invitation = ""

    body = f"""
{_header(user["email"], trail=[("Administration", "/admin")])}
<p class="lead">{badges}{esc(rights)} Account added {esc(_date(user["created_at"]))}.</p>
{_notice(notice, "ok")}
{invitation}
<dl class="figures" aria-label="Key figures">{kpis}</dl>

<section class="sheet" aria-labelledby="mailboxes">
  <div class="sheet-head"><h2 id="mailboxes">Mailboxes</h2></div>
  {mailboxes}
  {_counting_status(user["counting"])}
</section>
{calendars}
<div class="dash-grid even">
  <section class="sheet" aria-labelledby="connectors">
    <div class="sheet-head"><h2 id="connectors">Connectors</h2></div>
    {connectors}
  </section>
  <section class="sheet" aria-labelledby="passkeys">
    <div class="sheet-head"><h2 id="passkeys">Passkeys</h2></div>
    {passkeys}
  </section>
</div>

<section class="sheet" aria-labelledby="manage">
  <div class="sheet-head"><h2 id="manage">Manage this account</h2></div>
  <div class="actions">
    <a class="btn secondary" href="/admin/users/{user_id}/edit">Change email or rights</a>
    <a class="btn secondary" href="/admin/users/{user_id}/signout">Sign out everywhere</a>
  </div>
  <p class="muted small-text">Signing out everywhere closes every browser session of
  this account. Its agents keep working.</p>
  {delete}
</section>
"""
    return page(body, title=user["email"], wide=True, email=email, current="admin")


def _plain_ago(stamp: float, now: float) -> str:
    from mail_mcp.activity import humanise_age

    return humanise_age(stamp, now) if stamp else "never"


def admin_user_form_page(
    email: str,
    *,
    user_id: str,
    values: dict[str, Any],
    rights_locked: str = "",
    error: str = "",
    current_email: str = "",
) -> str:
    """Change an account's address and whether it is an administrator.

    ``current_email`` is the address on file, for the way back: ``values``
    holds what was typed.
    """
    checked = " checked" if values.get("admin") else ""
    if rights_locked:
        rights = (
            '<label class="check" for="admin">'
            f'<input type="checkbox" id="admin" name="admin" value="1"{checked} disabled>'
            f"<span><strong>Administrator.</strong> {esc(rights_locked)}</span></label>"
        )
    else:
        rights = (
            '<label class="check" for="admin">'
            f'<input type="checkbox" id="admin" name="admin" value="1"{checked}>'
            "<span><strong>Administrator.</strong> Can see every account on the admin "
            "page, and create, change and delete users.</span></label>"
        )
    body = f"""
{_header("Change a user", trail=[
    ("Administration", "/admin"),
    (current_email or values.get("email", "") or "User", f"/admin/users/{user_id}"),
])}
{_notice(error, "error")}
<form method="post" action="/admin/users/{esc(user_id)}/edit">
  <div class="sheet">
    <label class="field" for="email">Email<span class="hint">The address they sign in
      with. Their passkey keeps working; the name their device shows for it does not
      change.</span><input id="email" name="email" type="email" required
      autocomplete="off" value="{esc(values.get("email", ""))}"></label>
  </div>
  <fieldset class="scope">
    <legend>Rights</legend>
    {rights}
  </fieldset>
  <div class="form-foot">
    <div class="actions">
      <button type="submit" data-busy="Saving">Save changes</button>
      <a class="btn secondary" href="/admin/users/{esc(user_id)}">Cancel</a>
    </div>
  </div>
</form>
"""
    return page(body, title="Change a user", email=email, current="admin")


ROLE_NAMES = {
    "inbox": "Inbox",
    "sent": "Sent",
    "archive": "Archive",
    "drafts": "Drafts",
    "junk": "Junk",
    "trash": "Trash",
    "all": "All Mail",
    "flagged": "Starred",
    "other": "Other folders",
}


def _month_points(months: list[tuple[str, int]]) -> tuple[str, list[Any]]:
    """Mail received per month, or per year past three years of it."""
    import calendar as _calendar

    if len(months) > 36:
        years: dict[str, int] = {}
        for month, count in months:
            years[month[:4]] = years.get(month[:4], 0) + count
        return "Year", [charts.Point(year, year, count) for year, count in sorted(years.items())]
    # Fill the months without mail, so the columns keep their spacing.
    points = []
    if months:
        year, month = (int(part) for part in months[0][0].split("-"))
        counts = dict(months)
        last = months[-1][0]
        while True:
            key = f"{year:04d}-{month:02d}"
            label = str(year) if month == 1 else (
                _calendar.month_abbr[month] if month in (4, 7, 10) else ""
            )
            points.append(charts.Point(label, key, counts.get(key, 0)))
            if key >= last:
                break
            year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return "Month", points


def _signed(value: int | None) -> str:
    """+1,204 or \u2212320, with a real minus sign."""
    return "None yet" if value is None else f"{value:+,}".replace("-", "\u2212")


# ---------------------------------------------------------------------------
# Statistics shared by the mailbox, calendar and dashboard pages
# ---------------------------------------------------------------------------


def _share(part: int, whole: int) -> str:
    return f"{part * 100 / whole:.0f}%" if whole else "None"


def _panel(inner: str, *, wide: bool = False) -> str:
    return f'<div class="panel{" wide" if wide else ""}">{inner}</div>' if inner else ""


def _panels(*items: str) -> str:
    inner = "".join(item for item in items if item)
    return f'<div class="panels">{inner}</div>' if inner else ""


def _block(ident: str, title: str, inner: str, *, aside: str = "", level: int = 2) -> str:
    """A part of a long page: a heading, an optional link beside it, the content."""
    return (
        f'<section class="part" aria-labelledby="{esc(ident)}">'
        f'<div class="part-head"><h{level} id="{esc(ident)}">{esc(title)}</h{level}>{aside}</div>'
        f"{inner}</section>"
    )


def _empty_chart(title: str, message: str, sub: str = "") -> str:
    extra = f'<span class="sub">{esc(sub)}</span>' if sub else ""
    return (f'<figure class="chart"><figcaption><span>{esc(title)}</span>{extra}</figcaption>'
            f'<p class="panel-empty">{esc(message)}</p></figure>')


def _ranked(
    items: list[tuple[str, int]], *, title: str, unit: str, empty: str, sub: str = "",
    notes: list[str] | None = None,
) -> str:
    chart = charts.tool_usage_chart(items, title=title, unit=unit, sub=sub, notes=notes)
    return chart or _empty_chart(title, empty, sub)


def _sentence(*parts: str) -> str:
    """Short facts as one line of text rather than a grid of boxes."""
    text = " ".join(part for part in parts if part)
    return f'<p class="lead">{esc(text)}</p>' if text else ""


def mail_blocks(
    recent: Any,
    *,
    junk: int | None,
    junk_unseen: int | None,
    people: bool,
    zone: str,
    curve: str,
    index: dict[str, Any] | None = None,
    senders: Any = None,
    state: str = "",
) -> list[tuple[str, str, str]]:
    """The statistics of one mailbox or of several, as ``(id, label, html)``.

    ``people`` shows who writes and who is written to: only to the mailbox's
    own user. ``index`` and ``senders`` come from the full-text index, for
    the mailboxes it reads. ``state`` says why the last 30 days are missing.
    """
    from mail_mcp import mailstats

    blocks: list[tuple[str, str, str]] = []
    month = "Last 30 days"

    # --- volume
    volume = [_panel(curve, wide=True)]
    if recent is None:
        volume.append(_panel(f'<p class="panel-empty">{esc(state or "Not read yet.")}</p>',
                             wide=True))
    else:
        days = [
            charts.DayPoint(label=str(int(day[8:])), full=day, ok=recent.received[index_],
                            failed=recent.spam[index_])
            for index_, day in enumerate(recent.days)
        ]
        volume.append(_panel(charts.daily_activity_chart(
            days, title="Mail received per day", names=("Received", "Spam"), sub=month,
            empty="No mail arrived in the last 30 days.",
        ), wide=True))
        if recent.has_sent:
            sent_points = [
                charts.Point(str(int(day[8:])), day, recent.sent[index_])
                for index_, day in enumerate(recent.days)
            ]
            volume.append(_panel(charts.column_chart(
                sent_points, title="Mail sent per day", value_name="Messages",
                unit="messages", column="Day", sub=month,
            ) or _empty_chart("Mail sent per day", "No mail sent in the last 30 days.", month)))
    if index:
        volume.append(_panel(charts.week_heatmap(
            index["week_grid"], title="When mail arrives", unit="messages", zone=zone,
            sub=f"All indexed mail, hours in {zone}",
        )))
    elif recent is not None:
        volume.append(_panel(charts.week_heatmap(
            recent.grid, title="When mail arrives", unit="messages", zone=zone,
            sub=f"Last 30 days, hours in {zone}",
        )))
    if index:
        column, month_points = _month_points(index["months"])
        volume.append(_panel(charts.column_chart(
            month_points, title=f"Mail received per {column.lower()}", value_name="Messages",
            unit="messages", column=column, label_every=1 if column == "Month" else None,
            sub="All indexed mail",
        )))
        volume.append(_panel(_ranked(
            [(ROLE_NAMES.get(role, role), value) for role, value in index["roles"]],
            title="Where your mail is", unit="messages", sub="All indexed mail",
            empty="No indexed mail.",
        )))
    if recent is not None:
        notes = []
        if recent.capped:
            notes.append(f"A folder received more than {mailstats.FOLDER_LIMIT:,} messages in "
                         f"30 days: only its newest {mailstats.FOLDER_LIMIT:,} were read.")
        if recent.folders_skipped:
            notes.append(f"Only the first {mailstats.MAX_FOLDERS} folders of a mailbox are read.")
        lead = _sentence(
            f"{_number(recent.total_received)} messages received in 30 days,"
            f" {_share(recent.read, recent.total_received)} read,"
            f" {_share(recent.answered, recent.total_received)} answered."
            if recent.total_received else "",
            f"{_number(recent.total_sent)} sent." if recent.has_sent else "",
        ) + "".join(f'<p class="muted small-text">{esc(note)}</p>' for note in notes)
    else:
        lead = ""
    blocks.append(("volume", "Volume", _block("volume", "Volume", lead + _panels(*volume))))

    # --- who writes, who is written to
    if people:
        pairs = [
            _ranked(mailstats.top(recent.senders), title="Top senders", unit="messages",
                    sub=month, empty="No mail received in 30 days."),
            _ranked(mailstats.top(recent.domains), title="Top sender domains",
                    unit="messages", sub=month, empty="No mail received in 30 days."),
        ] if recent is not None else []
        if senders and senders[0]:
            by_address, by_domain = senders
            pairs += [
                _ranked(mailstats.top(by_address), title="Top senders", unit="messages",
                        sub="All indexed mail", empty=""),
                _ranked(mailstats.top(by_domain), title="Top sender domains",
                        unit="messages", sub="All indexed mail", empty=""),
            ]
        if recent is not None and recent.has_sent:
            pairs += [
                _ranked(mailstats.top(recent.recipients), title="People you write to",
                        unit="messages", sub=month, empty="No mail sent in 30 days."),
                _ranked(mailstats.top(recent.recipient_domains), title="Domains you write to",
                        unit="messages", sub=month, empty="No mail sent in 30 days."),
            ]
        if pairs:
            blocks.append(("senders", "Senders", _block(
                "senders", "Senders", _panels(*(_panel(item) for item in pairs))
            )))

    if recent is None:
        return blocks

    # --- spam
    if recent.has_junk:
        share = recent.spam_share
        lead = _sentence(
            f"{_number(recent.total_spam)} caught in 30 days"
            + (f", {share * 100:.0f}% of the mail that arrived." if share is not None else "."),
            f"{_number(junk)} in Junk now, {_number(junk_unseen)} unread."
            if junk is not None and junk_unseen is not None else "",
        )
        tops = _panels(
            _panel(_ranked(mailstats.top(recent.spam_senders), title="Top spam senders",
                           unit="messages", sub=month, empty="No spam in 30 days.")),
            _panel(_ranked(mailstats.top(recent.spam_domains), title="Top spam domains",
                           unit="messages", sub=month, empty="No spam in 30 days.")),
        ) if people else ""
        spam = lead + tops
    else:
        spam = '<p class="muted">No Junk folder found.</p>'
    blocks.append(("spam", "Spam", _block("spam", "Spam", spam)))

    # --- attachments
    files_in, files_out = recent.files_in, recent.files_out
    lead = _sentence(
        f"{_number(files_in.files)} files received in 30 days ({_size(files_in.bytes)}),"
        f" in {_number(files_in.messages)} messages."
        + (f" Largest: {_size(files_in.largest)}." if files_in.files else "")
        if files_in.files else "No file received in 30 days.",
        f"{_number(files_out.files)} files sent ({_size(files_out.bytes)})."
        if recent.has_sent and files_out.files else "",
    )
    kinds_in = files_in.by_kind()
    kinds_out = files_out.by_kind()
    files = _panels(
        _panel(_ranked([(kind, count) for kind, count, _ in kinds_in], title="Files received",
                       unit="files", sub=month, empty="None in 30 days.",
                       notes=[_size(size) for _, _, size in kinds_in])) if kinds_in else "",
        _panel(_ranked([(kind, count) for kind, count, _ in kinds_out], title="Files sent",
                       unit="files", sub=month, empty="None in 30 days.",
                       notes=[_size(size) for _, _, size in kinds_out]))
        if recent.has_sent and kinds_out else "",
    )
    blocks.append(("files", "Attachments", _block("files", "Attachments", lead + files)))
    return blocks


def _hours(value: float) -> str:
    return f"{value:,.0f} h" if value >= 10 else f"{value:,.1f} h"


def calendar_figures(stats: Any) -> str:
    """The four figures of a calendar account, or of several."""
    return "".join([
        _kpi("Next 7 days", _number(stats.next_7),
             f"events, {_hours(stats.hours_next_7)} booked"),
        _kpi("Next 30 days", _number(stats.next_30), "events"),
        _kpi("Past 30 days", _number(stats.past_30),
             f"events, {_hours(stats.hours_past_30)} booked"),
        _kpi("Invitations to answer", _number(stats.invitations)),
    ])


def calendar_panels(stats: Any, *, now: float, people: bool = True) -> str:
    """Events of one calendar account or of several: the past year, the next 90 days."""
    import calendar as _calendar
    import datetime as _dt

    from mail_mcp import mailstats

    today = _dt.date.fromtimestamp(now)
    # Twelve months back, this one, three ahead.
    months = []
    year, month = today.year, today.month
    for _ in range(12):
        year, month = (year - 1, 12) if month == 1 else (year, month - 1)
    for _ in range(16):
        key = f"{year:04d}-{month:02d}"
        # A label each quarter, with the year at January, as on the mailbox page.
        label = str(year) if month == 1 else (
            _calendar.month_abbr[month] if month in (4, 7, 10) else ""
        )
        months.append(charts.Point(label, key, stats.months.get(key, 0)))
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    monday = today - _dt.timedelta(days=today.weekday())
    weeks = []
    for offset in range(-11, 5):
        start = monday + _dt.timedelta(weeks=offset)
        weeks.append(charts.Point(
            f"{start.day} {start:%b}", f"Week of {start.isoformat()}",
            round(stats.weeks.get(start.isoformat(), 0.0)),
        ))
    span = "Past year and next 3 months"
    per_month = charts.column_chart(
        months, title="Events per month", value_name="Events", unit="events", column="Month",
        label_every=1, sub=span,
    ) or _empty_chart("Events per month", "No event in this period.", span)
    per_week = charts.column_chart(
        weeks, title="Hours booked per week", value_name="Hours", unit="hours",
        column="Week", label_every=2, sub="Past 12 weeks and next 4",
    )
    heat = charts.week_heatmap(
        stats.grid, title="When your events start", unit="events", zone=stats.zone,
        sub=f"Past year, hours in {stats.zone}",
    )
    by_calendar = _ranked(
        mailstats.top(stats.by_calendar), title="Events by calendar", unit="events",
        sub="Past year", empty="No event in the past year.",
    )
    met = _ranked(
        mailstats.top(stats.people), title="People you meet most", unit="events",
        sub="Past year", empty="No event with other people in the past year.",
    ) if people else ""
    unreadable = (
        f'<p class="muted small-text">Could not be read: {esc(", ".join(stats.unreadable))}.</p>'
        if stats.unreadable else ""
    )
    return unreadable + _panels(
        _panel(per_month, wide=True), _panel(per_week), _panel(heat),
        _panel(by_calendar), _panel(met),
    )


def _growth_chart(days: dict[int, int] | None, now: float, *, title: str, waiting: str) -> str:
    """How many messages there were, day by day, from the date of each message."""
    import datetime as _dt

    from mail_mcp import growth

    sub = "By the date of each message"
    points = growth.curve(days, _dt.date.fromtimestamp(now)) if days else []
    chart = charts.line_chart(
        [charts.Point(day, day, value) for day, value in points],
        title=title, value_name="Messages", unit="messages", sub=sub,
    )
    if chart:
        return chart
    return _empty_chart(title, "No message yet." if days is not None else waiting, sub)


def admin_mailbox_page(
    email: str, box: dict[str, Any], *, owner_id: str, now: float, zone: str
) -> str:
    """A mailbox of any user, from the admin pages: back to its user."""
    trail = [("Administration", "/admin"), (box["owner"], f"/admin/users/{owner_id}")]
    return mailbox_stats_page(email, box, now=now, zone=zone, trail=trail, current="admin")


def mailbox_stats_page(
    email: str, box: dict[str, Any], *, now: float, zone: str,
    trail: list[tuple[str, str]] | None = None, current: str = "connectors",
) -> str:
    """One mailbox in detail: how it grew, what arrives, who sends it."""
    if trail is None:
        trail = _to_connector(box["connection_id"], box["connector"])
        settings = (
            f'<a class="btn secondary" href="/mailboxes/edit?connection_id='
            f'{esc(box["connection_id"])}&amp;account_id={esc(box["account_id"])}">Edit settings</a>'
        )
        if box.get("sieve") or box.get("rules"):
            settings = (
                f'<div class="actions"><a class="btn secondary" href="/mailboxes/filters?'
                f'connection_id={esc(box["connection_id"])}&amp;account_id='
                f'{esc(box["account_id"])}">Filters</a>{settings}</div>'
            )
    else:
        settings = ""
    count = box["count"]
    good = count is not None and not count.error
    recent = count.recent if good else None
    if good:
        change = box["change_7d"]
        kpis = [
            _kpi("Messages", _number(count.total),
                 f"{_signed(change)} in 7 days" if change is not None
                 else _plural(count.folders, "folder")),
            _kpi("Unread", _number(count.unseen), f"of {_number(count.inbox)} in the inbox"),
            _kpi("Received in 30 days", _number(recent.total_received), (
                f"{recent.spam_share * 100:.0f}% spam" if recent.spam_share is not None else ""
            )) if recent is not None else "",
            _kpi(
                "Storage",
                _size(count.used_kb * 1024) if count.used_kb is not None else "Not reported",
                f"of {_size(count.limit_kb * 1024)}"
                if count.used_kb is not None and count.limit_kb else "",
            ),
        ]
    else:
        state = "Counting" if box["counting"] else ("Failed" if count else "Not counted")
        change = box["change_7d"]
        kpis = [_kpi("Messages", state, count.error if count else (
            f"{_signed(change)} in 7 days" if change is not None else ""))]
    if recent is None:
        if box["counting"]:
            reading = "Reading the last 30 days on the mail server."
        elif count is not None and count.error:
            reading = f"The mail server could not be read: {count.error}"
        elif count is not None and count.recent_error:
            reading = f"The last 30 days could not be read: {count.recent_error}"
        else:
            reading = "The last 30 days have not been read yet."
    else:
        reading = ""

    days = count.days if good else None
    if count is not None and count.days_error and days is None:
        waiting = f"The dates of the messages could not all be read: {count.days_error}."
    elif box["counting"]:
        waiting = "Reading the date of every message. The curve shows once they are all in."
    else:
        waiting = "The dates of the messages have not been read yet."
    curve = _growth_chart(days, now, title="Messages in this mailbox", waiting=waiting)

    figures = box["figures"]
    detail = box["index_detail"]
    index = figures if figures and detail else None
    blocks = mail_blocks(
        recent,
        junk=count.junk if count is not None else None,
        junk_unseen=count.junk_unseen if count is not None else None,
        people=bool(box.get("people")), zone=zone, curve=curve, index=index,
        senders=box.get("indexed_senders") if index else None, state=reading,
    )
    if index is None and box["indexed"]:
        index_note = ('<p class="muted small-text">The full-text index has not read this '
                      "mailbox yet.</p>")
    elif index is None and current == "admin":
        index_note = '<p class="muted small-text">The full-text index is off for this mailbox.</p>'
    elif index is None:
        index_note = ('<p class="muted small-text">Turn on <strong>Index this mailbox</strong> '
                      "in its settings to see its mail by month and by folder.</p>")
    else:
        index_note = ""
    poll = (
        f'<p class="status status-busy" role="status" '
        f'data-poll="{"/admin/counts" if current == "admin" else "/stats/pending"}">'
        "Reading this mailbox on its server. This page reloads when it is done.</p>"
        if box["counting"] and recent is None
        else ""
    )
    jump = _jump([(label, ident) for ident, label, _ in blocks]) if len(blocks) > 2 else ""
    body = f"""
{_header(box["address"], settings, trail=trail)}
<p class="lead">{access_badge(box["read_only"], box.get("drafts_only", False))} Connector {esc(box["connector"])},
  server <span class="mono">{esc(box["imap_host"])}</span>.</p>
{poll}
<dl class="figures" aria-label="Key figures">{"".join(kpis)}</dl>
{jump}
{"".join(html for _, _, html in blocks)}
{index_note}
"""
    return page(body, title=box["address"], wide=True, email=email, current=current)


def calendar_stats_page(email: str, view: dict[str, Any], *, now: float) -> str:
    """One calendar account in detail: what is coming, how busy the year was."""
    stats = view["stats"]
    if stats is not None and stats.error:
        state, stats = f"The calendar server could not be read: {stats.error}", None
    elif stats is None and view["counting"]:
        state = "Reading the calendars on the server."
    else:
        state = "The calendars have not been read yet."
    poll = (
        '<p class="status status-busy" role="status" data-poll="/stats/pending">'
        "Reading the calendars. This page reloads when they are in.</p>"
        if stats is None and view["counting"]
        else ""
    )
    settings = (
        f'<a class="btn secondary" href="/calendars/edit?connection_id='
        f'{esc(view["connection_id"])}&amp;calendar_id={esc(view["calendar_id"])}">Edit settings</a>'
        if view.get("calendar_id") else ""
    )
    trail = _to_connector(view.get("connection_id", ""), view["connector"])
    content = (
        f'<dl class="figures" aria-label="Key figures">{calendar_figures(stats)}</dl>'
        + calendar_panels(stats, now=now)
        if stats is not None
        else f'<p class="muted">{esc(state)}</p>'
    )
    body = f"""
{_header(view["address"], settings, trail=trail)}
<p class="lead">{calendar_badge(view["read_only"])} Connector {esc(view["connector"])},
  server <span class="mono">{esc(view["url"])}</span>, time zone {esc(view["timezone"])}.</p>
{poll}
{content}
"""
    return page(body, title=view["address"], wide=True, email=email, current="connectors")


RULES_EXAMPLE = """require ["fileinto", "imap4flags"];
if header :contains "list-id" "newsletter.example.com" {
    addflag "\\Seen";
    fileinto "Newsletters";
    stop;
}"""


def mailbox_filters_page(email: str, view: dict[str, Any]) -> str:
    """A mailbox's rules: those the gateway runs, and the scripts on its server."""
    query = (f'connection_id={esc(view["connection_id"])}'
             f'&amp;account_id={esc(view["account_id"])}')
    trail = [
        *_to_connector(view["connection_id"], view["connector"]),
        (view["address"], f"/mailboxes/stats?{query.replace('&amp;', '&')}"),
    ]
    settings = f'<a class="btn secondary" href="/mailboxes/edit?{query}">Edit settings</a>'
    body = f"""
{_header("Filters", settings, trail=trail)}
{_block("gateway", "Rules in the gateway", _gateway_rules(view))}
{_block("server", "Filters on the mail server", _server_filters(view))}
"""
    return page(body, title=f"Filters of {view['address']}", email=email, current="connectors")


def _gateway_rules(view: dict[str, Any]) -> str:
    if not view.get("rules_on"):
        return (
            '<div class="panel"><p class="panel-empty">Off. Turn on <strong>Apply rules in '
            "the gateway</strong> in the mailbox settings to sort new mail here, on any "
            "mail service.</p></div>"
        )
    watch = view.get("watch") or {}
    now = view.get("now") or 0
    if watch.get("mode") == "idle":
        state = "The gateway waits for new mail and sorts it as soon as it arrives."
    elif watch.get("mode") == "poll":
        state = (f"This server cannot announce new mail: the gateway checks the inbox every "
                 f"{max(1, round(watch.get('poll_seconds', 120) / 60))} min at this time of "
                 "day, more often when mail usually comes in.")
    else:
        state = "The gateway is starting to watch the inbox."
    parts = [f'<p class="lead">{esc(state)}'
             + (f" Last check {_ago(watch['checked_at'], now)}." if watch.get("checked_at") else "")
             + "</p>"]
    if watch.get("problem"):
        parts.append(_notice(f"Paused: {watch['problem']}", "error"))
    if view.get("rules_notice"):
        parts.append(_notice(view["rules_notice"], "ok"))
    if view.get("rules_error"):
        parts.append(_notice(view["rules_error"], "error"))
    hidden = _hidden({"connection_id": view["connection_id"], "account_id": view["account_id"]})
    parts.append(f"""<form method="post" action="/mailboxes/rules" class="rules-form">
  {hidden}
  <label class="field" for="rules">Rules (Sieve)<span class="hint">They apply to mail that
    arrives after you save, never to mail already in the inbox.</span>
    <textarea id="rules" name="rules" class="mono" rows="10" spellcheck="false"
      autocomplete="off" placeholder="{esc(RULES_EXAMPLE)}">{esc(view.get("rules", ""))}</textarea></label>
  <div class="actions">
    <button name="do" value="save" data-busy="Saving">Save</button>
    <button name="do" value="preview" class="secondary" data-busy="Trying">Try on the 20 newest messages</button>
  </div>
</form>
<details class="rules-help">
  <summary>What rules can do</summary>
  <p>Rules use Sieve (RFC 5228), with what IMAP allows. Actions: <code>fileinto</code>
  (with <code>:copy</code> to keep the message in the inbox too, <code>:create</code> to
  make the folder, <code>:flags</code>), <code>keep</code>, <code>stop</code>,
  <code>addflag</code>, <code>setflag</code>, <code>removeflag</code>. Tests:
  <code>header</code>, <code>address</code>, <code>exists</code>, <code>size</code>,
  <code>allof</code>, <code>anyof</code>, <code>not</code>. Rules cannot forward, answer,
  bounce or delete mail: file it into Trash instead.</p>
  <pre class="script"><code>{esc(RULES_EXAMPLE)}</code></pre>
</details>""")
    preview = view.get("preview")
    if preview is not None:
        parts.append(_rules_table(
            "preview", "Result of the try", preview,
            empty="The inbox is empty: nothing to try the rules on.", when=False,
        ))
    recent = watch.get("recent") or []
    parts.append(_rules_table(
        "recent", "Sorted lately", recent,
        empty="Nothing sorted since the gateway started.", when=True,
    ))
    return '<div class="panel">' + "\n".join(parts) + "</div>"


def _rules_table(ident: str, title: str, rows: list[dict[str, Any]], *, empty: str,
                 when: bool) -> str:
    heading = f'<h3 class="panel-title" id="{esc(ident)}">{esc(title)}</h3>'
    if not rows:
        return f'<div class="rules-list">{heading}<p class="panel-empty">{esc(empty)}</p></div>'
    lines = []
    for row in rows:
        result = row["did"]
        if row.get("missing"):
            result += (f" (no folder {', '.join(row['missing'])}: it would stay in the inbox)")
        if row.get("problem"):
            result += f" ({row['problem']})"
        cells = ""
        if when:
            cells += (f'<td><span class="label">When</span><span data-ts="{esc(row["at"])}">'
                      f'{esc(_utc(row["at"]))}</span></td>')
        cells += (
            f'<td><span class="label">From</span>{esc(row["from"] or "Unknown")}</td>'
            f'<td><span class="label">Subject</span>{esc(row["subject"] or "(no subject)")}</td>'
            f'<td><span class="label">Result</span>{esc(result)}</td>'
        )
        lines.append(f"<tr>{cells}</tr>")
    head = ('<th scope="col">When</th>' if when else "") + (
        '<th scope="col">From</th><th scope="col">Subject</th><th scope="col">Result</th>'
    )
    return (
        f'<div class="rules-list">{heading}<div class="table-wrap"><table class="stack">'
        f'<thead><tr>{head}</tr></thead><tbody>{"".join(lines)}</tbody></table></div></div>'
    )


def _server_filters(view: dict[str, Any]) -> str:
    if not view["enabled"]:
        return (
            '<div class="panel"><p class="panel-empty">Off. Turn on <strong>Let the agent '
            "read and change the filters (Sieve)</strong> in the mailbox settings. iCloud and "
            "Gmail do not offer them.</p></div>"
        )
    server = (
        f'<span class="mono">{esc(view["server"])}</span>'
        + (f", {esc(view['implementation'])}" if view.get("implementation") else "")
    )
    lead = (f'<p class="lead">Scripts on {server}. Only the active script runs, on every '
            "message that arrives.</p>")
    if view["error"]:
        return lead + (
            '<div class="panel"><p class="status status-error" role="alert">'
            f'{esc(view["error"])}</p></div>'
        )
    if not view["scripts"]:
        return lead + '<div class="panel"><p class="panel-empty">No script on the server.</p></div>'
    blocks = []
    if not any(script["active"] for script in view["scripts"]):
        blocks.append(
            '<p class="notice notice-warn">No script is active, so none of them runs.</p>'
        )
    for index, script in enumerate(view["scripts"], start=1):
        badge = (
            _badge("Active: it runs", "good") if script["active"] else _badge("Not active", "idle")
        )
        text = script["text"].rstrip("\n") or "(empty)"
        blocks.append(
            f'<section class="sheet" aria-labelledby="script-{index}">'
            f'<div class="sheet-head"><h3 id="script-{index}" class="mono">'
            f'{esc(script["name"])}</h3>{badge}</div>'
            f'<pre class="script"><code>{esc(text)}</code></pre></section>'
        )
    extensions = (
        f'<p class="muted">Extensions this server knows: '
        f'<span class="mono">{esc(view["extensions"])}</span></p>'
        if view.get("extensions")
        else ""
    )
    return lead + "\n".join(blocks) + extensions
