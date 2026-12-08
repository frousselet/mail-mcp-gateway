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
    return _badge("Read only", "read") if read_only else _badge("Can change events", "write")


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
  <p class="muted">Signing out does not revoke anything: your connectors keep
  working, because they hold their own OAuth credentials.</p>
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
                if box.get("sieve")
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
            "This connector has no mailbox, no calendar and no address book, so an "
            "agent connected to it can do nothing. Add one below.",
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
        f'<button class="small secondary" data-busy="Saving">'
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
  <div class="connector-foot actions">
    <a class="btn small" href="/connections/{connection_id}">Add a mailbox</a>
    <a class="btn small secondary" href="/connections/{connection_id}/calendar">Add a calendar</a>
    <a class="btn small secondary" href="/connections/{connection_id}/contacts">Add an address book</a>
    <a class="btn small secondary" href="/connections/{connection_id}/credentials">Connection details</a>
    <a class="btn small secondary" href="/connections/{connection_id}/rename">Rename</a>
    {sending_toggle}
    <form method="get" action="/connections/remove" class="push">
      {_hidden({"connection_id": connection["connection_id"]})}
      <button class="small danger">Delete connector</button>
    </form>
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
  <p class="muted">A connector is one connection for one agent. It carries the
  mailboxes and calendars that agent may use, and its own credentials, so you
  can revoke it on its own. Create one below, then attach a mailbox to it.</p>
</div>"""
    )

    body = f"""
{_header("Connectors", '<a class="btn secondary" href="#new">New connector</a>' if connections else "")}
{_notice(error, "error")}{_notice(notice, "ok")}
{cards}

<div class="section-head"><h2 id="new">New connector</h2></div>
<div class="sheet">
  <p class="muted">Give it a name you will recognise later. One connector per
  agent, or per purpose, keeps revoking simple.</p>
  {_new_connector_form()}
</div>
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


def _kpi(label: str, value: str, note: str = "") -> str:
    """One box of the figures strip: caption, figure, and what it compares to."""
    note_html = f'<dd class="figure-note">{esc(note)}</dd>' if note else ""
    return (
        f'<div class="figure"><dt>{esc(label)}</dt>'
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
) -> str:
    """The answer to "is everything fine, and what have the agents been doing?".

    ``figures`` adds up the user's mailboxes and calendars below that.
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
    mailboxes = sum(len(c["accounts"]) for c in connections)
    calendars = sum(len(c.get("calendars", [])) for c in connections)
    read_only = sum(
        1
        for c in connections
        for item in [*c["accounts"], *c.get("calendars", [])]
        if item.get("read_only")
    )
    healths = [(c, *connector_health(c)) for c in connections]
    troubled = [item for item in healths if item[2] in ("attn", "bad")]

    # --- the one-line answer, stamped
    if o.failed_24h:
        verdict, tone = (
            f"{_plural(o.failed_24h, 'call')} failed or {'was' if o.failed_24h == 1 else 'were'} "
            "refused in the last 24 hours."
        ), "attn"
        follow = "The details are below, under Needs attention."
    elif troubled:
        verdict, tone = (
            f"{_plural(len(troubled), 'connector')} need{'s' if len(troubled) == 1 else ''} "
            "your attention."
        ), "attn"
        follow = "The details are below, under Needs attention."
    else:
        verdict, tone = "Everything is working.", "ok"
        follow = f"{_plural(o.last_24h, 'call')} in the last 24 hours, none failed or refused."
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
    kpis = "".join(
        [
            _kpi(
                "Calls, last 24 hours",
                str(o.last_24h),
                f"{o.previous_24h} the day before",
            ),
            _kpi(
                f"Calls, last {len(o.days)} days",
                str(o.window_calls),
                f"{_plural(sum(1 for c in connections if (c.get('activity') or {}).get('calls_7d')), 'connector')} "
                "active this week",
            ),
            _kpi(
                "Success rate",
                f"{rate * 100:.0f}%" if rate is not None else "No calls",
                f"{o.window_failed} failed or refused" if rate is not None else "",
            ),
            _kpi(
                "Typical response",
                f"{o.median_ms} ms" if o.median_ms else "No calls",
                "median time per call" if o.median_ms else "",
            ),
            _kpi(
                "Accounts reachable",
                str(mailboxes + calendars),
                f"{_plural(mailboxes, 'mailbox', 'mailboxes')}, "
                f"{_plural(calendars, 'calendar')}, {read_only} read only",
            ),
        ]
    )

    # --- charts
    days = [
        charts.DayPoint(label=d["label"], full=d["full"], ok=d["ok"], failed=d["failed"])
        for d in o.days
    ]
    trend = charts.daily_activity_chart(days, title=f"Calls per day, last {len(days)} days")
    tools = charts.tool_usage_chart(o.tools[:6], title="Most used tools") or (
        '<p class="muted">No tool used yet.</p>'
    )
    accounts = charts.tool_usage_chart(
        o.by_account[:6], title="Busiest accounts", column="Account"
    ) or '<p class="muted">No account used yet.</p>'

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
  <caption class="sr-only">Connector health</caption>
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
        '<p class="feed-more"><a href="/logs?status=error">See every failed call</a> '
        f"({o.window_failed} in the last {len(o.days)} days)</p>"
        if o.window_failed > len(shown_failures)
        else ""
    )
    attention_html = (
        f'<ul class="feed">{"".join(attention)}</ul>{more_failures}'
        if attention
        else f'<p class="muted">Nothing needs your attention.</p>{more_failures}'
    )

    # --- latest calls
    feed = "".join(
        f"""<li><span class="feed-main"><code>{esc(entry.tool)}</code> {_outcome_badge(entry.status)}</span>
  <span class="feed-sub"><span>{esc(entry.account or entry.connection_label or '')}</span>
  <time title="{esc(_utc(entry.ts))}">{esc(humanise_age(entry.ts, now))}</time></span></li>"""
        for entry in o.recent[:6]
    )
    recent_html = (
        f'<ul class="feed">{feed}</ul>'
        '<p class="feed-more"><a href="/logs">See all activity</a></p>'
        if feed
        else '<p class="muted">No call yet. Once an agent uses a connector, its '
        "calls appear here.</p>"
    )

    jump = ""
    if figures and (figures["mailboxes"] or figures["calendars"]):
        jump = _jump(
            [("Activity", "activity"), ("Needs attention", "attention"),
             ("Latest calls", "recent"), ("Connectors", "health")]
            + ([("Your mail", "mail")] if figures["mailboxes"] else [])
            + ([("Your calendars", "calendars")] if figures["calendars"] else [])
        )
    body = f"""
{_notice(notice, "ok")}
{headline}
<dl class="figures" aria-label="Key figures">{kpis}</dl>
{jump}
<section class="sheet" id="activity" aria-label="Activity over time">{trend}</section>

<div class="dash-grid even">
  <section aria-labelledby="attention">
    <div class="section-head"><h2 id="attention">Needs attention</h2></div>
    <div class="sheet">{attention_html}</div>
  </section>
  <section aria-labelledby="recent">
    <div class="section-head"><h2 id="recent">Latest calls</h2></div>
    <div class="sheet">{recent_html}</div>
  </section>
</div>

<section aria-labelledby="health">
  <div class="section-head">
    <h2 id="health">Connectors</h2>
    <a class="btn small secondary" href="/connectors">Manage connectors</a>
  </div>
  <div class="sheet">{health_table}</div>
</section>

<div class="dash-grid even">
  <section class="sheet" aria-label="Most used tools">{tools}</section>
  <section class="sheet" aria-label="Busiest accounts">{accounts}</section>
</div>
{_personal_sections(figures, now=now, zone=zone) if figures else ""}
"""
    return page(body, title="Dashboard", wide=True, email=email, current="home")


def _personal_sections(figures: dict[str, Any], *, now: float, zone: str) -> str:
    """Every mailbox and calendar of the user, added up."""
    poll = (
        '<p class="status status-busy" role="status" data-poll="/stats/pending">'
        "Reading your mailboxes and calendars on their servers. This page reloads when "
        "they are in.</p>"
        if figures["pending"]
        else ""
    )
    out = [poll]
    if figures["mailboxes"]:
        recent = figures["recent"]
        counted = figures["counted"]
        if figures["total"] is None:
            state = (
                "Counting your mailboxes on their servers."
                if figures["reading"]
                else "Your mailboxes could not be read. Each mailbox page says why."
            )
            kpis = _kpi("Messages", "Counting" if figures["reading"] else "Failed", state)
        else:
            kpis = "".join([
                _kpi("Messages", _number(figures["total"]),
                     f"in {_plural(counted, 'mailbox', 'mailboxes')}"
                     + (f", {figures['failed']} not read" if figures["failed"] else "")),
                _kpi("Unread in the inboxes", _number(figures["unseen"]),
                     f"of {_number(figures['inbox'])}"),
                _kpi("Received, last 30 days",
                     _number(recent.total_received) if recent else "Not read yet",
                     f"{_number(recent.total_sent)} sent" if recent and recent.has_sent else ""),
                _kpi("Spam, last 30 days",
                     f"{recent.spam_share * 100:.0f}%"
                     if recent and recent.spam_share is not None else "None",
                     f"{_number(recent.total_spam)} caught, {_number(figures['junk'])} in Junk now"
                     if recent and recent.has_junk and figures["junk"] is not None else
                     "of arriving mail"),
                _kpi("Files received, last 30 days",
                     _number(recent.files_in.files) if recent else "Not read yet",
                     _size(recent.files_in.bytes) if recent else ""),
            ])
        curve = _growth_chart(
            figures["days"], now, title="Messages in your mailboxes",
            waiting="Reading the date of every message. The curve shows once they are in."
            if figures["reading"] else "The dates of the messages could not be read.",
        )
        if figures["days"] is not None and figures["days_missing"]:
            curve += (
                f'<p class="muted small-text">{esc(_plural(figures["days_missing"], "mailbox", "mailboxes"))} '
                "not in the curve yet: the dates of their messages are still being read, or "
                "could not be. Each mailbox page says which.</p>"
            )
        index = figures["index"]
        indexed = (
            '<section class="sheet" aria-labelledby="indexed">'
            '<div class="sheet-head"><h3 id="indexed">From the full-text index</h3></div>'
            f"{_index_charts(index, zone)}"
            '<p class="muted small-text">Only the mailboxes whose index is on. Dates are those '
            f"the messages carry, in {esc(zone)}.</p></section>"
            + indexed_senders_section(figures["senders"], level=3)
            if index
            else ""
        )
        recent_html = recent_mail_sections(
            recent, junk=figures["junk"], junk_unseen=figures["junk_unseen"], people=True,
            heat=not index, zone=zone, level=3,
            state="Reading the last 30 days of your mailboxes." if figures["reading"]
            else "The last 30 days of your mailboxes could not be read.",
        )
        count_line = _plural(figures["mailboxes"], "mailbox", "mailboxes")
        out.append(f"""
<section aria-labelledby="mail">
  <div class="section-head"><h2 id="mail">Your mail</h2>
    <span class="muted small-text">{esc(count_line)} added up. Each one has its own
    page: Connectors, then Statistics.</span></div>
  <dl class="figures" aria-label="Your mail in figures">{kpis}</dl>
  <div class="sheet charts">{curve}</div>
  {recent_html}
  {indexed}
</section>""")
    if figures["calendars"]:
        failed = figures["calendars_failed"]
        state = (
            "Reading your calendars on their servers." if figures["reading"]
            else "Your calendars could not be read: " + ", ".join(failed) + "."
            if failed else "Your calendars have not been read yet."
        )
        warning = (
            f'<p class="muted small-text">Could not be read: {esc(", ".join(failed))}.</p>'
            if failed and figures["calendar"] is not None else ""
        )
        calendar_line = _plural(figures["calendars"], "calendar account")
        out.append(f"""
<section aria-labelledby="calendars">
  <div class="section-head"><h2 id="calendars">Your calendars</h2>
    <span class="muted small-text">{esc(calendar_line)} added up.</span></div>
  {warning}
  {calendar_sections(figures["calendar"], now=now, level=3, state=state)}
</section>""")
    return "".join(out)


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
<p class="muted">The secret is shown once. To see it again, confirm with your
passkey. If it has leaked, issue a new one: the agent will have to
reconnect.</p>
<p class="muted">Each connector has its own MCP server URL, so Claude accepts
several. An agent already connected to {esc(base_url)}/mcp keeps working.</p>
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
     "The agent reads and searches this mailbox. It never sends, moves or deletes."),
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
    <label class="field" for="from_address">Send from<span class="hint">Optional. Set this when mail
      should go out as another address, such as an iCloud+ custom domain.</span>
      <input id="from_address" name="from_address" type="email" autocomplete="off"
      placeholder="you@your-domain.com" value="{_value(values, 'from_address')}"></label>
    <label class="field" for="aliases">Other sending addresses<span class="hint">Optional,
      comma-separated. The agent may only send as one of these.</span>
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
      this mailbox, so these limits do not apply. They are kept for when it can.</p>
    <label class="field" for="allowed_recipients">Allowed recipients<span class="hint">Optional.
      Addresses or domains (@example.com), comma-separated. Every recipient, Cc and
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
      <span><strong>Index this mailbox.</strong> The gateway keeps the text of every
      message, in memory and in a file encrypted with its key, and the agent searches
      it with search_fulltext: all folders at once, accents ignored. Trash and Junk
      are searched apart, with search_trash and search_spam. Turn this off to delete
      that copy.</span>
    </label>
    <label class="check" for="index_attachments" id="index_attachments_label"{"" if _checked(values, "index") else " data-inactive"}>
      <input type="checkbox" id="index_attachments" name="index_attachments" value="1"{_checked(values, "index_attachments")}>
      <span><strong>Index attachments too.</strong> Text files, PDF with a text layer,
      Word, Excel, PowerPoint and OpenDocument files up to 10 MB, read in an isolated
      process. Scans and images are not read (no OCR); encrypted files, programs,
      scripts and documents with macros are skipped. Files in Junk are never read,
      only their names. Needs the box above. Changing this reads the mailbox
      again.</span>
    </label>
  </fieldset>

  <fieldset class="scope">
    <legend>Filters on the mail server</legend>
    <label class="check" for="sieve">
      <input type="checkbox" id="sieve" name="sieve" value="1"{_checked(values, "sieve")}>
      <span><strong>Let the agent read and change the filters (Sieve).</strong> The
      gateway signs in to the server's ManageSieve service with this mailbox's
      password. The agent can sort, file and flag arriving mail; it cannot write
      rules that forward, answer, bounce or delete mail, and leaves such rules as
      they are. With Read only above, it reads the filters only. iCloud and Gmail do
      not offer ManageSieve.</span>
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
    </div>
    <label class="field" for="default_calendar_pick" id="default_calendar_pick_label" data-js-hidden="1">
      Calendars found<span class="hint">Pick one to use as the default.</span>
      <select id="default_calendar_pick"></select></label>
  </div>

  <fieldset class="scope">
    <legend>What the agent may do with these calendars</legend>
    <label class="check" for="read_only">
      <input type="checkbox" id="read_only" name="read_only" value="1"{_checked(values, "read_only")}>
      <span><strong>Read only.</strong> The agent can read events and find free time,
      but never create, change, delete or answer invitations.</span>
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
<section class="sheet" aria-labelledby="timings">
  <div class="sheet-head"><h2 id="timings">Time per tool</h2></div>
  <div class="table-wrap"><table class="stack register">
    <caption class="sr-only">How long each tool took over the period</caption>
    <thead><tr><th scope="col">Tool</th><th scope="col" class="num">Calls</th>
      <th scope="col" class="num">Failed or refused</th><th scope="col" class="num">Median</th>
      <th scope="col" class="num">95th percentile</th><th scope="col" class="num">Slowest</th>
    </tr></thead><tbody>{rows}</tbody></table></div>
  <p class="muted small-text">Measured on the gateway, from the call arriving to the
  answer leaving: it includes the time the mail server took.</p>
</section>"""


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
            f'<p class="muted">Showing the {len(entries)} most recent of '
            f"{total:,} calls in this period. Raise the limit to see more.</p>"
            if truncated
            else f'<p class="muted">{len(entries)} call(s).</p>'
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

    if buckets is not None and total:
        points = [
            charts.DayPoint(label=b.label, full=b.full, ok=b.ok, failed=b.failed)
            for b in buckets
        ]
        plots = f"""
<div class="sheet charts">
  {charts.daily_activity_chart(points, title=f"Calls per {unit}, {period.label.lower()}",
                               unit=unit)}
  {charts.tool_usage_chart(overview.tools[:6] if overview else [], title="Most used tools")}
</div>"""
    elif overview is not None and overview.total and period is None:
        days = [
            charts.DayPoint(
                label=day["label"], full=day["full"], ok=day["ok"], failed=day["failed"]
            )
            for day in overview.days
        ]
        plots = f"""
<div class="sheet charts">
  {charts.daily_activity_chart(days, title=f"Calls per day, last {len(days)} days")}
  {charts.tool_usage_chart(overview.tools[:6], title="Most used tools")}
</div>"""
    else:
        plots = ""

    heat = (
        charts.week_heatmap(grid, title="When agents call", unit="calls", zone=zone)
        if grid and total
        else ""
    )
    nerd = ""
    if heat or timings:
        nerd = (
            f'<section class="sheet" aria-label="When agents call">{heat}</section>'
            if heat
            else ""
        ) + _timings_table(timings or [])

    if period is not None:
        errors = stats.get("errors", 0)
        median = stats.get("median_ms")
        kpis = "".join(
            [
                _kpi("Calls", _number(total), period.label),
                _kpi("Failed or refused", _number(errors),
                     f"{errors * 100 / total:.0f}% of calls" if total else "no call"),
                _kpi("Median duration", _ms(median) if median is not None and total else "None",
                     f"95th percentile {_ms(stats.get('p95_ms', 0))}" if total else "no call"),
                _kpi("Oldest call kept", _date(oldest) if oldest else "None",
                     f"the log keeps calls for {retention_label.lower()}"
                     if retention_label and retention_label != "Forever"
                     else "the log keeps every call"),
            ]
        )
    else:
        kpis = "".join(
            [
                _kpi("Recorded calls", str(total)),
                _kpi("Last 24 hours", str(stats.get("last_24h", 0))),
                _kpi("Failed or refused", str(stats.get("errors", 0))),
            ]
        )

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
<form method="get" action="/logs" class="sheet filters" aria-label="Period shown">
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
{nerd}

<div class="section-head"><h2 id="register">Every call</h2></div>
<form method="get" action="/logs" class="sheet filters" aria-label="Filter the calls">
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
<div class="sheet">{table}</div>
<p class="muted small-text">Subjects, recipients, folders and UIDs are recorded, so this can
answer what was sent and to whom. Message bodies, attachments and credentials
never are.</p>
"""
    return page(body, title="Activity", email=email, current="logs")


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

    if not index.get("enabled"):
        indexed_value, indexed_note = "Off", "the index is not running"
    elif not index["available"]:
        indexed_value, indexed_note = "Unavailable", index["problem"]
    else:
        indexed_value = _number(index["messages"])
        indexed_note = f"in {_plural(len(index['mailboxes']), 'mailbox', 'mailboxes')}"
        if index["backlog"]:
            indexed_note += f", {_number(index['backlog'])} still to read"

    kpis = "".join(
        [
            _kpi("Users", str(len(users)), f"Sign-up {signup_label.lower()}"),
            _kpi("Mailboxes", str(mailboxes), _plural(calendars, "calendar")),
            _kpi("Messages", messages_value, messages_note),
            _kpi("Indexed messages", indexed_value, indexed_note),
            _kpi("Calls, last 7 days", _number(calls), f"{failed} failed or refused"),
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
      <span><strong>Administrator.</strong> Can see every account on this page, and
      create, change and delete users.</span>
    </label>
    <div class="form-foot">
      <div class="actions"><button type="submit" data-busy="Creating">Create user</button></div>
      <p class="muted">You get a link to send them. They open it to create their
      passkey; it works once, for 7 days.</p>
    </div>
  </form>
</section>"""

    jump = _jump(
        [("Users", "users")]
        + [("Full-text index", "index")]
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
  <p class="muted small-text">Messages are counted on each mail server, in every
  folder but virtual ones such as Gmail's All Mail and Starred, which repeat mail
  stored elsewhere. Counts are kept for an hour.</p>
</section>
{add_user}

{_index_section(index, now)}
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
  <p>Every tool call agents make is recorded for its user: what ran, on which
  mailbox, and how it went. Calls older than the duration below are deleted.</p>
  <dl class="facts">{facts_html}</dl>
  <form method="post" action="/admin/activity" class="setting">
    <label class="field" for="retention">Keep calls for<select id="retention"
      name="retention">{_option_list(RETENTION_OPTIONS, retention)}</select></label>
    <button type="submit" data-busy="Saving">Save</button>
  </form>
  <p class="muted small-text">A shorter duration deletes the older calls at once,
  after you confirm. None records nothing and deletes the log. Forever lets the
  file grow without limit.</p>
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


def _index_section(index: dict[str, Any], now: float) -> str:
    if not index.get("enabled"):
        return ""
    boxes = index["mailboxes"]
    if not index["available"]:
        state = _badge("Unavailable", "bad")
    elif not boxes:
        state = _badge("No mailbox indexed", "idle")
    elif index["running"]:
        state = _badge("Updating", "default")
    elif index["failing"]:
        state = _badge(f"{index['failing']} failing", "bad")
    elif index["backlog"] or index["waiting"]:
        state = _badge("Still reading", "attn")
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
        ("Changes not yet written", "Yes, within the hour" if index["unsaved"] else "No"),
        ("Last round", last_round),
        ("Round every", esc(_duration(index["interval"])) if index["interval"] else ""),
        ("Attached files read at once", esc(index["workers"]) if index["workers"] else ""),
    ]
    facts_html = "".join(
        f"<div><dt>{esc(label)}</dt><dd>{value}</dd></div>" for label, value in facts if value
    )

    rows = []
    for box in boxes:
        status, detail = box["status"], box["detail"]
        if status is None:
            badge = _badge("Waiting", "idle")
            note = "Waiting for its first round."
        elif status["error"]:
            badge = _badge("Failed", "bad")
            note = f"Last round failed: {status['error']}"
        elif status["backlog"]:
            badge = _badge("Reading", "attn")
            note = ""
        else:
            badge = _badge("Up to date", "good")
            note = ""
        span = ""
        if detail and detail["oldest"] and detail["newest"]:
            span = f'{_date(detail["oldest"])} to {_date(detail["newest"])}'
        rows.append(
            "<tr>"
            f'<td><span class="label">Mailbox</span><a class="strong" '
            f'href="/admin/mailboxes/{esc(box["account_id"])}">{esc(box["address"])}</a>'
            f'<span class="block muted small-text">{esc(box["owner"])}'
            f'{", with attachments" if box["attachments"] else ""}</span>'
            + (f'<span class="block small-text">{esc(note)}</span>' if note else "")
            + "</td>"
            f'<td class="num"><span class="label">Messages</span>'
            f'{esc(_number(status["messages"])) if status else ""}</td>'
            f'<td class="num"><span class="label">Folders</span>'
            f'{esc(detail["folders"]) if detail else ""}</td>'
            f'<td class="num"><span class="label">Still to read</span>'
            f'{esc(_number(status["backlog"])) if status else ""}</td>'
            f'<td><span class="label">Dates</span>{esc(span)}</td>'
            f'<td><span class="label">Updated</span>'
            f'{_ago(status["synced_at"], now) if status else ""}</td>'
            f'<td><span class="label">State</span>{badge}</td>'
            "</tr>"
        )
    table = (
        '<div class="table-wrap"><table class="stack register">'
        '<caption class="sr-only">Indexed mailboxes</caption>'
        '<thead><tr><th scope="col">Mailbox</th><th scope="col" class="num">Messages</th>'
        '<th scope="col" class="num">Folders</th><th scope="col" class="num">Still to read</th>'
        '<th scope="col">Dates</th><th scope="col">Updated</th><th scope="col">State</th>'
        f"</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
        if rows
        else '<p class="muted">No mailbox is indexed. Each user turns indexing on '
        "for a mailbox in its settings.</p>"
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
  <dl class="facts">{facts_html}</dl>
  {table}
  <div class="actions form-foot">{action}
    <p class="muted small-text">Trash and Junk are indexed apart: search_fulltext
    leaves them out, search_trash and search_spam search them. The encrypted
    file is written at most once an hour while mail keeps coming, and when the
    gateway stops.</p>
  </div>
</section>"""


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
  <p class="muted small-text">Closes every browser session of this account. Its
  connectors keep working: agents hold their own credentials.</p>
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


def _facts(pairs: list[tuple[str, str]]) -> str:
    items = "".join(f"<div><dt>{esc(label)}</dt><dd>{esc(value)}</dd></div>"
                    for label, value in pairs)
    return f'<dl class="facts">{items}</dl>'


def _ranked(
    items: list[tuple[str, int]], *, title: str, column: str, unit: str, empty: str,
    value_name: str = "Messages",
) -> str:
    chart = charts.tool_usage_chart(
        items, title=title, column=column, value_name=value_name, unit=unit, wide_labels=True
    )
    if chart:
        return chart
    return (f'<figure class="chart"><figcaption>{esc(title)}</figcaption>'
            f'<p class="muted">{esc(empty)}</p></figure>')


def _block(level: int, ident: str, title: str, inner: str) -> str:
    return (
        f'<section class="sheet" aria-labelledby="{esc(ident)}">'
        f'<div class="sheet-head"><h{level} id="{esc(ident)}">{esc(title)}</h{level}></div>'
        f"{inner}</section>"
    )


def recent_mail_sections(
    recent: Any,
    *,
    junk: int | None,
    junk_unseen: int | None,
    people: bool,
    heat: bool,
    zone: str,
    level: int = 2,
    state: str = "",
) -> str:
    """The last 30 days of one mailbox or of several: arrivals, spam, files, tops.

    ``people`` shows who writes and who is written to: only on the pages of
    the mailbox's own user. ``state`` explains a missing reading.
    """
    from mail_mcp import mailstats

    if recent is None:
        return (f'<section class="sheet"><p class="muted">{esc(state or "Not read yet.")}'
                "</p></section>")

    received = recent.total_received
    days = [
        charts.DayPoint(label=str(int(day[8:])), full=day, ok=recent.received[index],
                        failed=recent.spam[index])
        for index, day in enumerate(recent.days)
    ]
    arrivals = charts.daily_activity_chart(
        days, title="Mail received per day", names=("Received", "Spam"),
        empty="No mail arrived in the last 30 days.",
    )
    sent_points = [
        charts.Point(str(int(day[8:])), day, recent.sent[index])
        for index, day in enumerate(recent.days)
    ]
    sent_chart = charts.column_chart(
        sent_points, title="Mail sent per day", value_name="Messages", unit="messages",
        column="Day",
    ) if recent.has_sent else ""
    heatmap = charts.week_heatmap(
        recent.grid, title="When mail arrives", unit="messages", zone=zone
    ) if heat else ""
    notes = []
    if recent.capped:
        notes.append(f"A folder received more than {mailstats.FOLDER_LIMIT:,} messages in "
                     f"30 days: only its newest {mailstats.FOLDER_LIMIT:,} were read.")
    if recent.folders_skipped:
        notes.append(f"{_plural(recent.folders_skipped, 'folder')} past the first "
                     f"{mailstats.MAX_FOLDERS} of a mailbox {'was' if recent.folders_skipped == 1 else 'were'} "
                     "not read.")
    notes.append(f"Days and hours are those the server received the mail on, in {zone}. "
                 "Mail sitting in Trash is not counted.")
    note_html = "".join(f'<p class="muted small-text">{esc(note)}</p>' for note in notes)
    arrivals_html = _block(level, "last30", "Last 30 days", (
        _facts([
            ("Received", _number(received)),
            ("Read", _share(recent.read, received)),
            ("Answered", _share(recent.answered, received)),
            ("Starred", _number(recent.flagged)),
            ("Sent", _number(recent.total_sent) if recent.has_sent else "No Sent folder"),
            ("Size of mail received", _size(recent.bytes_received)),
            ("Median message", _size(recent.median_size)),
        ])
        + f'<div class="charts">{arrivals}{sent_chart}{heatmap}</div>{note_html}'
    ))

    # --- spam
    if recent.has_junk:
        share = recent.spam_share
        spam_facts = _facts([
            ("Spam caught", _number(recent.total_spam)),
            ("Share of arriving mail", f"{share * 100:.0f}%" if share is not None else "None"),
            ("In Junk now", _number(junk) if junk is not None else "Unknown"),
            ("Unread in Junk", _number(junk_unseen) if junk_unseen is not None else "Unknown"),
        ])
        if people:
            tops = (
                '<div class="dash-grid even">'
                + _ranked(mailstats.top(recent.spam_senders), title="Top spam senders",
                          column="Sender", unit="messages", empty="No spam in 30 days.")
                + _ranked(mailstats.top(recent.spam_domains), title="Top spam domains",
                          column="Domain", unit="messages", empty="No spam in 30 days.")
                + "</div>"
            )
        else:
            tops = ('<p class="muted small-text">Who sends the spam is shown only to the '
                    "mailbox's own user.</p>")
        spam_inner = (spam_facts + tops
                      + '<p class="muted small-text">Spam is what the server filed in the Junk '
                      "folder. Its own rules may empty that folder after a few weeks.</p>")
    else:
        spam_inner = ('<p class="muted">No Junk folder was found, so spam cannot be counted. '
                      "A server that rejects spam before delivery has none to show.</p>")
    spam_html = _block(level, "spam", "Spam, last 30 days", spam_inner)

    # --- attachments
    files_in, files_out = recent.files_in, recent.files_out
    kinds = [(f"{kind}, {_size(size)}", files) for kind, files, size in files_in.by_kind()]
    kinds_out = [(f"{kind}, {_size(size)}", files) for kind, files, size in files_out.by_kind()]
    files_html = _block(level, "files", "Attachments, last 30 days", (
        _facts([
            ("Files received", _number(files_in.files)),
            ("Messages with files", f"{_number(files_in.messages)} ({_share(files_in.messages, received)})"),
            ("Size of files received", _size(files_in.bytes)),
            ("Largest file received", _size(files_in.largest) if files_in.files else "None"),
            ("Files sent", _number(files_out.files) if recent.has_sent else "No Sent folder"),
            ("Size of files sent", _size(files_out.bytes) if recent.has_sent else "No Sent folder"),
        ])
        + '<div class="dash-grid even">'
        + _ranked(kinds, title="Files received, by type", column="Type", unit="files",
                  empty="No file received in 30 days.", value_name="Files")
        + (_ranked(kinds_out, title="Files sent, by type", column="Type", unit="files",
                   empty="No file sent in 30 days.", value_name="Files")
           if recent.has_sent else "")
        + "</div>"
        + '<p class="muted small-text">A file is a part of a message with a name or marked as '
        "an attachment, logos in signatures included. Sizes are worked out from the encoded "
        "size the server reports.</p>"
    ))

    # --- people
    if people:
        people_html = _block(level, "tops", "Top senders and recipients, last 30 days", (
            '<div class="dash-grid even">'
            + _ranked(mailstats.top(recent.senders), title="Top senders", column="Sender",
                      unit="messages", empty="No mail received in 30 days.")
            + _ranked(mailstats.top(recent.domains), title="Top sender domains",
                      column="Domain", unit="messages", empty="No mail received in 30 days.")
            + _ranked(mailstats.top(recent.recipients), title="People you write to most",
                      column="Recipient", unit="messages", empty="No mail sent in 30 days.")
            + _ranked(mailstats.top(recent.recipient_domains), title="Domains you write to most",
                      column="Domain", unit="messages", empty="No mail sent in 30 days.")
            + "</div>"
            + '<p class="muted small-text">Shown only to you. These names are kept in memory, '
            "never written to disk.</p>"
        ))
    else:
        people_html = ""
    return arrivals_html + spam_html + files_html + people_html


def indexed_senders_section(senders: Any, *, level: int = 2) -> str:
    """Who wrote all the indexed mail, for its own user only."""
    from mail_mcp import mailstats

    if not senders or not senders[0]:
        return ""
    by_address, by_domain = senders
    return _block(level, "alltime", "Top senders, all indexed mail", (
        '<div class="dash-grid even">'
        + _ranked(mailstats.top(by_address), title="Top senders", column="Sender",
                  unit="messages", empty="")
        + _ranked(mailstats.top(by_domain), title="Top sender domains", column="Domain",
                  unit="messages", empty="")
        + "</div>"
        + '<p class="muted small-text">From the full-text index: every message it holds, '
        "outside Sent, Drafts, Junk and Trash. Shown only to you.</p>"
    ))


def _hours(value: float) -> str:
    return f"{value:,.0f} h" if value >= 10 else f"{value:,.1f} h"


def _minutes(value: int) -> str:
    if value < 60:
        return f"{value} min"
    hours, minutes = divmod(value, 60)
    return f"{hours} h {minutes:02d}" if minutes else f"{hours} h"


def calendar_sections(
    stats: Any, *, now: float, people: bool = True, level: int = 2, state: str = ""
) -> str:
    """Events of one calendar account or of several: the past year, the next 90 days."""
    import calendar as _calendar
    import datetime as _dt

    from mail_mcp import mailstats

    if stats is None:
        return (f'<section class="sheet"><p class="muted">{esc(state or "Not read yet.")}'
                "</p></section>")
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
    per_month = charts.column_chart(
        months, title="Events per month, past year and next 3 months", value_name="Events",
        unit="events", column="Month", label_every=1,
    ) or '<p class="muted">No event in this period.</p>'
    per_week = charts.column_chart(
        weeks, title="Hours booked per week, past 12 weeks and next 4", value_name="Hours",
        unit="hours", column="Week", label_every=2,
    )
    heat = charts.week_heatmap(
        stats.grid, title="When your events start, past year", unit="events",
        zone=stats.zone,
    )
    by_calendar = charts.tool_usage_chart(
        mailstats.top(stats.by_calendar), title="Events by calendar", column="Calendar",
        value_name="Events", unit="events", wide_labels=True,
    )
    met = (
        _ranked(mailstats.top(stats.people), title="People you meet most, past year",
                column="Attendee", unit="events", value_name="Events",
                empty="No event with other attendees in the past year.")
        if people else ""
    )
    busiest = stats.busiest_day
    unreadable = (
        f'<p class="muted small-text">Could not be read: {esc(", ".join(stats.unreadable))}.</p>'
        if stats.unreadable else ""
    )
    return _block(level, "events", "Events", (
        _facts([
            ("Next 7 days", f"{_number(stats.next_7)} ({_hours(stats.hours_next_7)} booked)"),
            ("Next 30 days", _number(stats.next_30)),
            ("Past 30 days", f"{_number(stats.past_30)} ({_hours(stats.hours_past_30)} booked)"),
            ("Invitations waiting for your answer", _number(stats.invitations)),
            ("Recurring", _share(stats.recurring, stats.events)),
            ("Median length", _minutes(stats.median_minutes) if stats.durations else "None"),
            ("All-day events", _number(stats.all_day)),
            ("Cancelled", _number(stats.cancelled)),
            ("Busiest day, past year",
             f"{busiest[0]}, {_plural(busiest[1], 'event')}" if busiest else "None"),
            ("Calendars", _number(stats.calendars)),
        ])
        + f'<div class="charts">{per_month}{per_week}{heat}</div>'
        + f'<div class="dash-grid even">{by_calendar}{met}</div>'
        + unreadable
        + f'<p class="muted small-text">Past year and next 90 days, recurring events counted '
        f"once per occurrence, in {esc(stats.zone)}. Hours booked count timed events, up to "
        "24 hours each.</p>"
    ))


GROWTH_NOTE = (
    "Worked out from the date each message carries, for the messages there now: "
    "mail deleted since does not count in the past."
)


def _growth_chart(days: dict[int, int] | None, now: float, *, title: str, waiting: str) -> str:
    """How many messages there were, day by day, from the date of each message."""
    import datetime as _dt

    from mail_mcp import growth

    points = growth.curve(days, _dt.date.fromtimestamp(now)) if days else []
    chart = charts.line_chart(
        [charts.Point(day, day, value) for day, value in points],
        title=title, value_name="Messages", unit="messages", note=GROWTH_NOTE,
    )
    if chart:
        return chart
    message = "No message yet." if days is not None else waiting
    return (f'<figure class="chart"><figcaption>{esc(title)}</figcaption>'
            f'<p class="muted">{esc(message)}</p></figure>')


def _index_charts(figures: dict[str, Any], zone: str) -> str:
    """Mail received per month, when it arrives, where it sits: from the index."""
    column, month_points = _month_points(figures["months"])
    received = charts.column_chart(
        month_points, title=f"Mail received per {column.lower()}",
        value_name="Messages", unit="messages", column=column,
        label_every=1 if column == "Month" else None,
    )
    heat = charts.week_heatmap(
        figures["week_grid"], title="When mail arrives", unit="messages", zone=zone
    )
    roles = charts.tool_usage_chart(
        [(ROLE_NAMES.get(role, role), value) for role, value in figures["roles"]],
        title="Where the indexed mail is", column="Folder",
        value_name="Messages", unit="messages",
    )
    return f'<div class="charts">{received}{heat}{roles}</div>'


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
    """One mailbox in detail: how it grew, when its mail arrives, where it sits."""
    if trail is None:
        trail = _to_connector(box["connection_id"], box["connector"])
        settings = (
            f'<a class="btn secondary" href="/mailboxes/edit?connection_id='
            f'{esc(box["connection_id"])}&amp;account_id={esc(box["account_id"])}">Edit settings</a>'
        )
        if box.get("sieve"):
            settings = (
                f'<div class="actions"><a class="btn secondary" href="/mailboxes/filters?'
                f'connection_id={esc(box["connection_id"])}&amp;account_id='
                f'{esc(box["account_id"])}">Filters</a>{settings}</div>'
            )
    else:
        settings = ""
    count = box["count"]
    if count is not None and not count.error:
        messages = _kpi("Messages", _number(count.total),
                        f"{_plural(count.folders, 'folder')}, counted "
                        f"{_plain_ago(count.counted_at, now)}")
        unread = _kpi("Unread in the inbox", _number(count.unseen),
                      f"of {_number(count.inbox)} in the inbox")
        quota = (
            f"{count.used_kb * 100 / count.limit_kb:.0f}% of {_size(count.limit_kb * 1024)}"
            if count.used_kb is not None and count.limit_kb
            else "no quota reported"
        )
        average = (
            f", {_size(count.used_kb * 1024 // count.total)} a message on average"
            if count.used_kb and count.total
            else ""
        )
        storage = _kpi(
            "Storage",
            _size(count.used_kb * 1024) if count.used_kb is not None else "Not reported",
            quota + average,
        )
    else:
        state = "Counting" if box["counting"] else ("Failed" if count else "Not counted")
        messages = _kpi("Messages", state, count.error if count else "on the mail server")
        unread = storage = ""
    change = _kpi("Change, last 7 days", _signed(box["change_7d"]),
                  f"last 30 days: {_signed(box['change_30d'])}")
    recent = count.recent if count is not None and not count.error else None
    junk = (
        _kpi("Junk", _number(count.junk), f"{_number(count.junk_unseen)} unread")
        if count is not None and not count.error and count.junk is not None
        else ""
    )
    arrived = (
        _kpi("Received, last 30 days", _number(recent.total_received),
             f"spam: {recent.spam_share * 100:.0f}% of arriving mail"
             if recent.spam_share is not None else "no Junk folder")
        if recent is not None
        else ""
    )
    kpis = messages + change + arrived + unread + junk + storage
    if recent is None:
        if box["counting"]:
            reading = "Reading the last 30 days from the mail server. Reload in a minute."
        elif count is not None and count.error:
            reading = f"The mail server could not be read: {count.error}"
        elif count is not None and count.recent_error:
            reading = f"The last 30 days could not be read: {count.recent_error}"
        else:
            reading = "The last 30 days have not been read yet."
    else:
        reading = ""

    days = count.days if count is not None and not count.error else None
    if count is not None and count.days_error and days is None:
        waiting = f"The dates of the messages could not all be read: {count.days_error}."
    elif box["counting"]:
        waiting = "Reading the date of every message. The curve shows once they are all in."
    else:
        waiting = "The dates of the messages have not been read yet."
    curve = _growth_chart(days, now, title="Messages in this mailbox", waiting=waiting)

    figures = box["figures"]
    detail = box["index_detail"]
    if figures and detail:
        facts = [
            ("Messages indexed", esc(_number(detail["messages"]))),
            ("Size of indexed mail", esc(_size(detail["bytes"]))),
            ("Median message", esc(_size(figures["median_size"]))),
            ("Largest message", esc(_size(figures["largest_size"]))),
            ("Oldest message", esc(_date(detail["oldest"])) if detail["oldest"] else "None"),
            ("Newest message", esc(_date(detail["newest"])) if detail["newest"] else "None"),
        ]
        facts_html = "".join(
            f"<div><dt>{esc(label)}</dt><dd>{value}</dd></div>" for label, value in facts
        )
        indexed = f"""
<section class="sheet" aria-labelledby="indexed">
  <div class="sheet-head"><h2 id="indexed">From the full-text index</h2></div>
  <dl class="facts">{facts_html}</dl>
  {_index_charts(figures, zone)}
  <p class="muted small-text">Dates are those the messages carry, in {esc(zone)}.
  Arrivals, sizes and dates leave Trash and Junk out.</p>
</section>"""
    elif box["indexed"]:
        indexed = (
            '<section class="sheet"><p class="muted">The full-text index has not read this '
            "mailbox yet. When mail arrives and where it sits show up here after its first "
            "round.</p></section>"
        )
    elif current == "admin":
        indexed = (
            '<section class="sheet"><p class="muted">When mail arrives and where it sits '
            "come from the full-text index, which is off for this mailbox.</p></section>"
        )
    else:
        indexed = (
            '<section class="sheet"><p class="muted">When mail arrives and where it sits '
            "come from the full-text index, which is off for this mailbox. Turn on "
            "<strong>Index this mailbox</strong> in its settings (Edit) to see them.</p>"
            "</section>"
        )

    recent_html = recent_mail_sections(
        recent,
        junk=count.junk if count is not None else None,
        junk_unseen=count.junk_unseen if count is not None else None,
        people=bool(box.get("people")), heat=not (figures and detail), zone=zone,
        state=reading,
    )
    alltime = (
        indexed_senders_section(box.get("indexed_senders"))
        if box.get("people") and figures and detail
        else ""
    )
    poll = (
        f'<p class="status status-busy" role="status" '
        f'data-poll="{"/admin/counts" if current == "admin" else "/stats/pending"}">'
        "Reading this mailbox on its server. This page reloads when it is done.</p>"
        if box["counting"] and recent is None
        else ""
    )
    sections = [("Overview", "overview")]
    if recent is not None:
        sections += [("Last 30 days", "last30"), ("Spam", "spam"), ("Attachments", "files")]
        if box.get("people"):
            sections.append(("Top senders", "tops"))
    if figures and detail:
        sections.append(("Full-text index", "indexed"))
        if alltime:
            sections.append(("All indexed mail", "alltime"))
    jump = _jump(sections) if len(sections) > 2 else ""
    body = f"""
{_header(box["address"], settings, trail=trail)}
<p class="lead">{access_badge(box["read_only"], box.get("drafts_only", False))} Connector {esc(box["connector"])},
  server <span class="mono">{esc(box["imap_host"])}</span>.</p>
{poll}
{jump}
<dl class="figures" id="overview" aria-label="Key figures">{kpis}</dl>
<div class="sheet charts">{curve}</div>
{recent_html}
{indexed}
{alltime}
"""
    return page(body, title=box["address"], wide=True, email=email, current=current)


def calendar_stats_page(email: str, view: dict[str, Any], *, now: float) -> str:
    """One calendar account in detail: what is coming, how busy the year was."""
    stats = view["stats"]
    if stats is not None and stats.error:
        state, stats = f"The calendar server could not be read: {stats.error}", None
    elif stats is None and view["counting"]:
        state = "Reading the calendars from the server."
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
    body = f"""
{_header(view["address"], settings, trail=trail)}
<p class="lead">{calendar_badge(view["read_only"])} Connector {esc(view["connector"])},
  server <span class="mono">{esc(view["url"])}</span>, time zone {esc(view["timezone"])}.</p>
{poll}
{calendar_sections(stats, now=now, state=state)}
"""
    return page(body, title=view["address"], wide=True, email=email, current="connectors")


def mailbox_filters_page(email: str, view: dict[str, Any]) -> str:
    """The filter scripts on a mailbox's server, as they are: read only."""
    query = (f'connection_id={esc(view["connection_id"])}'
             f'&amp;account_id={esc(view["account_id"])}')
    trail = [
        *_to_connector(view["connection_id"], view["connector"]),
        (view["address"], f"/mailboxes/stats?{query.replace('&amp;', '&')}"),
    ]
    settings = f'<a class="btn secondary" href="/mailboxes/edit?{query}">Edit settings</a>'
    if not view["enabled"]:
        body = f"""
{_header("Filters", settings, trail=trail)}
<section class="sheet">
  <p>Server-side filters are off for {esc(view["address"])}. Turn on <strong>Let the
  agent read and change the filters (Sieve)</strong> in its settings to show them here;
  the mail service must offer ManageSieve (iCloud and Gmail do not).</p>
</section>
"""
        return page(body, title=f"Filters of {view['address']}", email=email, current="connectors")
    server = (
        f'<span class="mono">{esc(view["server"])}</span>'
        + (f", {esc(view['implementation'])}" if view.get("implementation") else "")
    )
    if view["error"]:
        content = (
            '<section class="sheet"><p class="status status-error" role="alert">'
            f'{esc(view["error"])}</p></section>'
        )
    elif not view["scripts"]:
        content = (
            '<section class="sheet"><p class="muted">No filter script on the server: '
            "nothing sorts the mail as it arrives.</p></section>"
        )
    else:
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
                f'<div class="sheet-head"><h2 id="script-{index}" class="mono">'
                f'{esc(script["name"])}</h2>{badge}</div>'
                f'<pre class="script"><code>{esc(text)}</code></pre></section>'
            )
        content = "\n".join(blocks)
    extensions = (
        f'<p class="muted">Extensions this server knows: '
        f'<span class="mono">{esc(view["extensions"])}</span></p>'
        if view.get("extensions")
        else ""
    )
    body = f"""
{_header("Filters", settings, trail=trail)}
<p class="lead">The filter scripts (Sieve) of {esc(view["address"])} on {server}. Only the
  active script runs, on every message that arrives. This page shows them as they are on
  the server; the agent changes them with set_filter.</p>
{content}
{extensions}
"""
    return page(body, title=f"Filters of {view['address']}", email=email, current="connectors")
