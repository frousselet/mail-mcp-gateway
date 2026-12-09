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
import zlib
from typing import Any

from mail_mcp import charts
from mail_mcp.assets import CSS_VERSION, FAVICON_VERSIONS, JS_VERSION
from mail_mcp.icons import ICONS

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
    the side bar carries the navigation, without it the page is one card in
    the middle (sign-in, sign-up, a refused request).
    """
    outside = not email
    return f"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>{esc(title)} - {PRODUCT}</title>
<link rel="icon" href="/favicon.ico?v={FAVICON_VERSIONS["favicon.ico"]}" sizes="32x32">
<link rel="icon" href="/favicon.svg?v={FAVICON_VERSIONS["favicon.svg"]}" type="image/svg+xml">
<link rel="apple-touch-icon" href="/apple-touch-icon.png?v={FAVICON_VERSIONS["apple-touch-icon.png"]}">
<link rel="stylesheet" href="/assets/app.css?v={CSS_VERSION}">
<script src="/assets/app.js?v={JS_VERSION}" defer></script>
</head>
<body class="{'outside' if outside else 'inside'}"{f' data-after="{esc(after)}"' if after else ""}>
<a class="skip" href="#main">Skip to content</a>
<div class="app">
{_with_csrf(_masthead(email, current))}
<div class="shell{' shell-wide' if wide else ''}">
{_with_csrf(nav)}
<main id="main">
{_with_csrf(body)}
</main>
</div>
</div>
</body></html>"""


def icon(name: str, label: str = "") -> str:
    """A Lucide icon, drawn in the colour of the text around it.

    Without ``label`` it is decoration, hidden from screen readers; with one,
    it is the only word for what it shows.
    """
    shape = ICONS[name]
    if label:
        return (
            f'<svg class="i" viewBox="0 0 24 24" role="img" aria-label="{esc(label)}">'
            f"<title>{esc(label)}</title>{shape}</svg>"
        )
    return f'<svg class="i" viewBox="0 0 24 24" aria-hidden="true" focusable="false">{shape}</svg>'


def _ico(name: str, tone: str = "", size: str = "") -> str:
    """An icon in a tinted tile: what a tile or a row is about."""
    classes = " ".join(c for c in ("ico", size, f"tone-{tone}" if tone else "") if c)
    return f'<span class="{classes}">{icon(name)}</span>'


def _initials(text: str) -> str:
    """Up to two letters for a name or an address."""
    name = (text or "?").split("@", 1)[0]
    if "@" not in (text or "") and "." in name and " " not in name:
        return name[:1].upper()  # a domain: its first letter
    words = [w for w in re.split(r"[^0-9A-Za-zÀ-ÿ]+", name) if w]
    if not words:
        return "?"
    if len(words) == 1:
        return words[0][:1].upper()
    return (words[0][:1] + words[1][:1]).upper()


def _avatar(text: str, size: str = "") -> str:
    """A face for an account or a connector: its initials on its own colour.

    The colour comes from the text, so the same account looks the same on
    every page.
    """
    hue = zlib.crc32((text or "").lower().encode()) % 8
    classes = " ".join(c for c in ("avatar", size, f"hue{hue}") if c)
    return f'<span class="{classes}" aria-hidden="true">{esc(_initials(text))}</span>'


def _ring(share: float | None, value: str, label: str = "", *, tone: str = "",
          size: str = "") -> str:
    """A share of a whole, drawn round, with its value in the middle."""
    pct = 0.0 if share is None else max(0.0, min(100.0, round(share * 100, 1)))
    classes = " ".join(c for c in ("ring", size, f"tone-{tone}" if tone else "") if c)
    fill = (
        f'<circle class="ring-fill" cx="50" cy="50" r="42" pathLength="100" '
        f'stroke-dasharray="{pct:g} 100"/>'
        if pct > 0
        else ""
    )
    caption = f"<span>{esc(label)}</span>" if label and size != "sm" else ""
    return (
        f'<div class="{classes}" role="img" aria-label="{esc(label + ": " if label else "")}{esc(value)}">'
        f'<svg viewBox="0 0 100 100" aria-hidden="true" focusable="false">'
        f'<circle class="ring-track" cx="50" cy="50" r="42"/>{fill}</svg>'
        f'<div class="ring-text" aria-hidden="true"><strong>{esc(value)}</strong>{caption}</div></div>'
    )


def _meter(parts: list[tuple[str, int, str]], *, label: str, key: bool = True,
           thin: bool = False) -> str:
    """Parts of a whole in one bar: ``(name, count, tone)``, then their key.

    Each part's exact count is in its tooltip and in the key; the bar is the
    picture of it.
    """
    total = sum(count for _, count, _ in parts)
    spans = []
    for name, count, tone in parts:
        if count <= 0 or total <= 0:
            continue
        width = max(1, round(count * 100 / total))
        spans.append(
            f'<span class="w{min(width, 100)} m-{esc(tone or "accent")}" '
            f'title="{esc(name)}: {count:,}"></span>'
        )
    bar = (
        f'<div class="meter{" thin" if thin else ""}" role="img" aria-label="{esc(label)}: '
        + esc(", ".join(f"{name} {count:,}" for name, count, _ in parts))
        + f'">{"".join(spans)}</div>'
    )
    if not key:
        return bar
    items = "".join(
        f'<li><span class="sw m-{esc(tone or "accent")}"></span>{esc(name)} '
        f"<strong>{count:,}</strong></li>"
        for name, count, tone in parts
    )
    return f'{bar}<ul class="meter-key" aria-hidden="true">{items}</ul>'


def _chip(text: str, name: str = "", *, title: str = "") -> str:
    """A short fact with its icon."""
    hover = f' title="{esc(title)}"' if title else ""
    return f'<span class="chip"{hover}>{icon(name) if name else ""}{text}</span>'


def _tip(text: str) -> str:
    """An info dot: the explanation, for whoever wants it, out of the way."""
    return (
        f'<span class="tip" tabindex="0" data-tip="{esc(text)}" role="note" '
        f'aria-label="{esc(text)}">{icon("info")}</span>'
    )


def _tile(inner: str, *, title: str = "", name: str = "", span: str = "",
          more: tuple[str, str] | None = None, ident: str = "", tone: str = "",
          action: str = "") -> str:
    """One tile of a grid: an icon and a title, then what it shows.

    ``more`` is a link to the rest, ``action`` markup at the end of the head
    (a badge, a button).
    """
    head = ""
    if title:
        link = (
            f'<a class="more-link" href="{esc(more[1])}">{esc(more[0])}{icon("chevron-right")}</a>'
            if more
            else ""
        )
        if action:
            link += f'<div class="tile-actions">{action}</div>'
        anchor = f' id="{esc(ident)}"' if ident else ""
        head = (
            f'<div class="tile-head">{_ico(name, tone, "sm") if name else ""}'
            f"<h2{anchor}>{esc(title)}</h2>{link}</div>"
        )
    classes = " ".join(c for c in ("tile", span) if c)
    return f'<section class="{classes}">{head}{inner}</section>'


def _mark() -> str:
    """The product mark: a postmark ring and its cancellation lines."""
    return (
        '<svg class="mark" viewBox="0 0 48 28" aria-hidden="true" focusable="false">'
        '<circle cx="14" cy="14" r="12.5" stroke-width="2.2"/>'
        '<circle cx="14" cy="14" r="6.5" stroke-width="1.6"/>'
        '<path d="M23 8.5q4-3 8 0t8 0t8 0M23 14q4-3 8 0t8 0t8 0M23 19.5q4-3 8 0t8 0t8 0" '
        'stroke-width="2.2"/>'
        "</svg>"
    )


NAV = (
    ("/", "Dashboard", "home", "layout-dashboard"),
    ("/connectors", "Connectors", "connectors", "plug"),
    ("/logs", "Activity", "logs", "activity"),
)


def _masthead(email: str = "", current: str = "") -> str:
    """The side bar: the product, the sections, and the menu of whoever is
    signed in (their passkeys, signing out)."""
    brand = f'<a class="brand" href="/">{_mark()}<span>{PRODUCT}</span></a>'
    if not email:
        return f'<header class="side masthead">{brand}</header>'

    def link(href: str, text: str, key: str, name: str) -> str:
        mark = ' aria-current="page"' if key == current else ""
        return f'<a href="{esc(href)}"{mark}>{icon(name)}<span>{esc(text)}</span></a>'

    links = [link(*item) for item in NAV]
    if IS_ADMIN.get():
        links.append(link("/admin", "Admin", "admin", "shield"))
    return f"""<header class="side masthead">
  {brand}
  <div class="pill">
  <nav class="main" aria-label="Main">{"".join(links)}</nav>
  <details class="who user-menu">
    <summary title="{esc(email)}">{_avatar(email, "sm")}<span class="who-email">{esc(email)}</span>{icon("chevron-down")}</summary>
    <div class="menu">
      <p class="menu-who">{esc(email)}</p>
      <a href="/account"{' aria-current="page"' if current == "account" else ""}>{icon("fingerprint")}Passkeys</a>
      <form method="post" action="/logout"><button type="submit" class="menu-item">{icon("log-out")}Sign out</button></form>
    </div>
  </details>
  </div>
</header>"""


def _header(title: str, aside: str = "", *, trail: list[tuple[str, str]] | None = None,
            name: str = "", face: str = "") -> str:
    """The page heading, with an optional action beside it.

    ``trail`` is the way back up, ``(label, href)`` from the top: it is drawn
    above the heading, ending with the page itself. ``name`` is an icon set
    before the title, ``face`` the initials of an account.
    """
    crumbs = _crumbs(trail, title) if trail else ""
    mark = _avatar(face, "lg") if face else _ico(name) if name else ""
    return f'{crumbs}<div class="page-head"><h1>{mark}{esc(title)}</h1>{aside}</div>'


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


def _notice(message: str, kind: str = "info") -> str:
    """A message about the page. A success is a toast that leaves by itself; an
    error or a warning stays where it is, since it asks for something."""
    if not message:
        return ""
    if kind == "ok":
        return (
            f'<div class="toast" role="status">{icon("circle-check")}'
            f"<span>{esc(message)}</span></div>"
        )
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


def _focus(name: str, title: str, sub: str = "", inner: str = "", *, tone: str = "accent",
           raw_sub: bool = False) -> str:
    """One thing to do, in the middle of the page: an icon, the question or the
    task, one line under it, then what to press."""
    line = sub if raw_sub else esc(sub)
    under = f'<p class="hero-sub">{line}</p>' if sub else ""
    return (
        f'<div class="wizard"><span class="orb tone-{tone}">{icon(name)}</span>'
        f"<h1>{esc(title)}</h1>{under}{inner}</div>"
    )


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
        f'<label class="field" for="code">{_named("Invite code", "This gateway asks for one before it creates an account.")}'
        '<input id="code" name="code" autocomplete="off" required></label>'
        if invite_required and not invite
        else ""
    )
    kinds = "Touch ID, Windows Hello, a security key or your phone. No password."
    if invite:
        title, sub, button = "Create your passkey", kinds, "Create my passkey"
        email_field = (
            f'<label class="field" for="email">{_named("Email", "Set by the administrator.")}'
            f'<input id="email" name="email" type="email" value="{esc(invited_email)}" '
            'readonly autocomplete="username webauthn"></label>'
            f'<input type="hidden" id="invite" value="{esc(invite)}">'
        )
    elif signed_in:
        title, sub, button = ("Add a passkey", "A second device, so losing one does not lock you out.",
                              "Add a passkey")
        email_field = (
            f'<label class="field" for="email">{_named("Email", "The account this passkey signs in to.")}'
            '<input id="email" name="email" type="email" autocomplete="username webauthn" '
            'required></label>'
        )
    else:
        title, sub, button = "Create your account", kinds, "Create my passkey"
        email_field = (
            f'<label class="field" for="email">{_named("Email", "Only used to tell accounts apart. It is never contacted.")}'
            '<input id="email" type="email" name="email" required '
            'autocomplete="username webauthn" placeholder="you@example.com"></label>'
        )
    form = f"""<div class="tile focus-card">
  {email_field}
  {code_field}
  <p id="err" class="status" role="alert"></p>
  <button type="button" class="big" data-action="register">{icon("fingerprint")}{esc(button)}</button>
</div>
{"" if signed_in else '<a class="btn secondary quiet" href="/login">I already have an account</a>'}"""
    body = _focus("fingerprint", title, sub, form)
    return page(
        body,
        title="Add a passkey" if signed_in else "Create your account",
        after="/account" if signed_in and not invite else "/",
    )


def invite_gone_page(reason: str) -> str:
    body = _focus("unplug", "This link no longer works", reason,
                  f'<a class="btn big" href="/login">{icon("log-in")}Sign in</a>', tone="warn")
    return page(body, title="This link no longer works")


def login_page(*, signup_open: bool = True) -> str:
    signup = (
        '<a class="btn secondary quiet" href="/register">Create an account</a>'
        if signup_open
        else ""
    )
    inner = f"""<p id="err" class="status" role="alert"></p>
<button type="button" class="big" data-action="login">{icon("fingerprint")}Sign in with a passkey</button>
{signup}"""
    return page(_focus("fingerprint", "Sign in", "With the passkey of this gateway.", inner),
                title="Sign in")


def signup_closed_page() -> str:
    """What a stranger sees at /register once the gateway has its owner."""
    body = _focus(
        "lock", "Sign-up is closed",
        "Ask the administrator to add you: you get a link to create your passkey.",
        f'<a class="btn big" href="/login">{icon("log-in")}Sign in</a>', tone="warn",
    )
    return page(body, title="Sign-up is closed")


def account_page(
    email: str, credentials: list[dict[str, Any]], *, open_registration: bool = False
) -> str:
    """Passkeys: the page that keeps a lost device from being a lost gateway."""
    only = len(credentials) == 1
    rows = "".join(
        f"""<li>{_ico("fingerprint", "", "sm")}
  <div class="row-main"><span class="row-title">Added <span data-ts="{esc(credential["created_at"])}" data-ts-part="date">{esc(credential["added"])}</span></span>
  <span class="row-sub mono">{esc(credential["short_id"])}</span></div>
  <div class="row-end"><span class="mini" title="Last used">{icon("clock")}{esc(credential["last_used"] or "Never used")}</span>
  {_chip("Only one", "triangle-alert") if only else _icon_form("/account/passkeys/delete", {"credential_id": credential["credential_id"]}, "trash-2", "Remove", cls="danger")}</div>
</li>"""
        for credential in credentials
    )
    keys = f'<ul class="rows">{rows}</ul>' if rows else _empty("fingerprint", "No passkey yet.")
    warning = (
        _notice("Only one passkey: lose that device and you lose this gateway. Add a second "
                "one, on another device.", "warn")
        if only
        else ""
    )
    registration = (
        _notice(
            "Anyone who can reach this address can create an account here "
            "(MAIL_OPEN_REGISTRATION is on). Set MAIL_ONBOARD_CODE, or turn "
            "MAIL_OPEN_REGISTRATION off.",
            "warn",
        )
        if open_registration
        else ""
    )
    me = (
        f'<div class="me">{_avatar(email, "lg")}<div><strong>{esc(email)}</strong>'
        f'<span class="row-sub">Signing out does not cut off your agents.</span></div>'
        f'<form method="post" action="/logout"><button class="secondary small" type="submit">'
        f'{icon("log-out")}Sign out</button></form></div>'
    )
    body = f"""
<div class="hero">
  <span class="orb tone-accent">{icon("fingerprint")}</span>
  <div><h1>Passkeys</h1><p class="hero-sub">{esc(_plural(len(credentials), "passkey"))}</p></div>
  <a class="btn" href="/register">{icon("plus")}Add a passkey</a>
</div>
{warning}{registration}
<div class="bento">
  {_tile(keys, title="Your passkeys", name="key-round", span="span-8", ident="keys")}
  {_tile(me, title="This account", name="user", span="span-4")}
</div>
"""
    return page(body, title="Passkeys", email=email, current="account")


# ---------------------------------------------------------------------------
# Connectors
# ---------------------------------------------------------------------------


def _icon_link(href: str, name: str, label: str, *, cls: str = "") -> str:
    """A button that is an icon alone; its word is for hover and screen readers."""
    return (
        f'<a class="icon-btn{" " + cls if cls else ""}" href="{href}" title="{esc(label)}">'
        f'{icon(name)}<span class="sr-only">{esc(label)}</span></a>'
    )


def _icon_form(action: str, fields: dict[str, str], name: str, label: str, *,
               method: str = "get", cls: str = "", busy: str = "") -> str:
    """An icon button that sends a form (removing, toggling)."""
    data = f' data-busy="{esc(busy)}"' if busy else ""
    return (
        f'<form method="{method}" action="{action}">{_hidden(fields)}'
        f'<button class="icon-btn{" " + cls if cls else ""}" title="{esc(label)}"{data}>'
        f'{icon(name)}<span class="sr-only">{esc(label)}</span></button></form>'
    )


def _server_chip(name: str, value: str, title: str) -> str:
    return f'<span class="mini" title="{esc(title)}">{icon(name)}{esc(value)}</span>' if value else ""


def _mailbox_rows(connection: dict[str, Any]) -> str:
    rows = []
    cid = connection["connection_id"]
    for box in connection["accounts"]:
        ids = {"connection_id": cid, "account_id": box["account_id"]}
        query = f'connection_id={esc(cid)}&amp;account_id={esc(box["account_id"])}'
        sends_as = box.get("sends_as") or [box["address"]]
        extra = [a for a in sends_as if a != box["address"]]
        default = (
            _badge("Default", "default")
            if box["is_default"]
            else (
                '<form method="post" action="/mailboxes/default">'
                f"{_hidden(ids)}"
                '<button class="small secondary quiet" data-busy="Setting">Set as default</button></form>'
            )
        )
        chips = [
            _server_chip("server", box["imap"].split(" ")[0], f"IMAP {box['imap']}"),
            _server_chip("send", box["smtp"].split(" ")[0], f"SMTP {box['smtp']}"),
            _server_chip("key-round", box["auth"], "Sign-in"),
        ]
        if extra:
            chips.append(_server_chip("at-sign", f"+{len(extra)}",
                                      f"Sends as {', '.join(sends_as)}"))
        if box.get("sieve"):
            chips.append(_server_chip("filter", "Filters", f"Filters: {box['sieve']}"))
        if box.get("rules"):
            chips.append(_server_chip("list-filter", "Rules", "Rules in the gateway"))
        if box.get("index"):
            chips.append(_server_chip("database", "Indexed", box["index"]))
        tools = (
            _icon_link(f"/mailboxes/stats?{query}", "chart-column", "Statistics")
            + (_icon_link(f"/mailboxes/filters?{query}", "filter", "Filters")
               if box.get("sieve") or box.get("rules") else "")
            + _icon_link(f"/mailboxes/edit?{query}", "pencil", "Edit")
            + _icon_form("/mailboxes/remove", ids, "trash-2", "Remove", cls="danger")
        )
        rows.append(
            f"""<li>{_ico("mail", "", "sm")}
  <div class="row-main"><div class="row-line"><a class="row-title" href="/mailboxes/stats?{query}">{esc(box["address"])}</a>{default}</div>
  <span class="row-sub minis">{"".join(chips)}</span></div>
  <div class="row-end">{access_badge(box["read_only"], box.get("drafts_only", False))}<span class="tools">{tools}</span></div>
</li>"""
        )
    return "".join(rows)


def _calendar_rows(connection: dict[str, Any]) -> str:
    cid = connection["connection_id"]
    rows = []
    for calendar in connection.get("calendars", []):
        ids = {"connection_id": cid, "calendar_id": calendar["account_id"]}
        query = f'connection_id={esc(cid)}&amp;calendar_id={esc(calendar["account_id"])}'
        host = re.sub(r"^https?://", "", calendar["url"] or "").split("/")[0]
        chips = [
            _server_chip("globe", host, f"CalDAV {calendar['url']}"),
            _server_chip("clock", calendar["timezone"], "Time zone"),
        ]
        if calendar.get("index"):
            chips.append(_server_chip("database", "Indexed", calendar["index"]))
        tools = (
            _icon_link(f"/calendars/stats?{query}", "chart-column", "Statistics")
            + _icon_link(f"/calendars/edit?{query}", "pencil", "Edit")
            + _icon_form("/calendars/remove", ids, "trash-2", "Remove", cls="danger")
        )
        rows.append(
            f"""<li>{_ico("calendar", "", "sm")}
  <div class="row-main"><a class="row-title" href="/calendars/stats?{query}">{esc(calendar["address"])}</a>
  <span class="row-sub minis">{"".join(chips)}</span></div>
  <div class="row-end">{calendar_badge(calendar["read_only"])}<span class="tools">{tools}</span></div>
</li>"""
        )
    return "".join(rows)


def _contacts_rows(connection: dict[str, Any]) -> str:
    cid = connection["connection_id"]
    rows = []
    for book in connection.get("contacts", []):
        ids = {"connection_id": cid, "contacts_id": book["account_id"]}
        host = re.sub(r"^https?://", "", book["url"] or "").split("/")[0]
        tools = (
            _icon_link(f'/contacts/edit?connection_id={esc(cid)}&amp;contacts_id='
                       f'{esc(book["account_id"])}', "pencil", "Edit")
            + _icon_form("/contacts/remove", ids, "trash-2", "Remove", cls="danger")
        )
        rows.append(
            f"""<li>{_ico("book-user", "", "sm")}
  <div class="row-main"><span class="row-title">{esc(book["address"])}</span>
  <span class="row-sub minis">{_server_chip("globe", host, f"CardDAV {book['url']}")}</span></div>
  <div class="row-end">{_badge("Read only", "read")}<span class="tools">{tools}</span></div>
</li>"""
        )
    return "".join(rows)


def _connector_card(connection: dict[str, Any]) -> str:
    activity = connection.get("activity") or {}
    series = activity.get("series") or []
    spark = charts.sparkline(
        series,
        label=(
            f"{sum(series)} calls over the last {len(series)} days, "
            f"{activity.get('errors_7d', 0)} of them failed or refused this week"
        ),
    )
    if activity.get("last_used"):
        used = (f'<span class="mini" title="Last used {esc(activity["last_used"])}">'
                f'{icon("clock")}{esc(activity["last_used"])}</span>')
    else:
        used = _badge("Never used", "idle")
    rows = _mailbox_rows(connection) + _calendar_rows(connection) + _contacts_rows(connection)
    connection_id = esc(connection["connection_id"])
    adds = (
        (f"/connections/{connection_id}", "mail", "Add a mailbox", "Mailbox"),
        (f"/connections/{connection_id}/calendar", "calendar", "Add a calendar", "Calendar"),
        (f"/connections/{connection_id}/contacts", "book-user", "Add an address book",
         "Address book"),
    )
    if rows:
        body = f'<ul class="rows attached-rows">{rows}</ul>'
    else:
        picks = "".join(
            f'<a class="pick" href="{href}">{_ico(name, "", "sm")}<span>{word}</span></a>'
            for href, name, _label, word in adds
        )
        body = (
            f'<div class="empty-note">{_ico("unplug", "warn", "sm")}<span>Nothing attached '
            f'yet: an agent can do nothing with it.</span></div><div class="picks">{picks}</div>'
        )
    can_send = connection.get("can_send", True)
    sending = (
        _badge("Can send mail", "write") if can_send else _badge("Sending off", "read")
    )
    add_menu = _pop(
        f'{icon("plus")}Add{icon("chevron-down")}', "btn small secondary",
        "".join(f'<a href="{href}">{icon(name)}{label}</a>' for href, name, label, _ in adds),
        label="Add to this connector",
    )
    more_menu = _pop(
        f'{icon("ellipsis")}<span class="sr-only">More</span>', "icon-btn",
        f'<a href="/connections/{connection_id}/rename">{icon("pencil")}Rename</a>'
        f'<form method="post" action="/connections/{connection_id}/sending">'
        f'{_hidden({"allow": "0" if can_send else "1"})}'
        f'<button class="menu-item plain" data-busy="Saving">{icon("ban" if can_send else "send")}'
        f'{"Stop sending" if can_send else "Allow sending"}</button></form>'
        f'<form method="get" action="/connections/remove">'
        f'{_hidden({"connection_id": connection["connection_id"]})}'
        f'<button class="menu-item">{icon("trash-2")}Delete connector</button></form>',
        label="More", end=True,
    )
    name = connection["label"] or "Connector"
    return f"""
<section class="tile connector" aria-labelledby="c-{connection_id}">
  <div class="connector-head">
    {_avatar(name)}
    <h2 id="c-{connection_id}">{esc(name)}</h2>
    <div class="vitals">{spark}{used}{sending}</div>
  </div>
  {body}
  <div class="connector-foot">
    {add_menu if rows else ""}
    <div class="actions manage">
      <a class="btn small secondary quiet" href="/connections/{connection_id}/credentials">{icon("key-round")}Connection details</a>
      {more_menu}
    </div>
  </div>
</section>"""


def _pop(face: str, cls: str, items: str, *, label: str, end: bool = False) -> str:
    """A button that opens a short menu; it closes on a click elsewhere or Escape."""
    return (
        f'<details class="pop{" end" if end else ""}"><summary class="{cls}" title="{esc(label)}">'
        f'{face}</summary><div class="menu">{items}</div></details>'
    )


def rename_connector_page(connection: dict[str, Any], error: str = "") -> str:
    """Give a connector a new name; nothing else about it changes."""
    current = connection["label"] or "Connector"
    form = f"""{_notice(error, "error")}
<form method="post" action="/connections/{esc(connection['connection_id'])}/rename" class="name-form">
  <label class="sr-only" for="label">New name</label>
  <input id="label" name="label" required autocomplete="off" autofocus value="{esc(connection['label'])}">
  <button type="submit" data-busy="Renaming">{icon("check")}Rename</button>
</form>
<a class="btn secondary quiet" href="/connectors">Cancel</a>"""
    body = _focus(
        "pencil", f"Rename {current}",
        "The agent keeps its access. Calls already logged keep the old name.", form,
    )
    return page(
        body, title="Rename a connector", email=connection.get("email", ""), current="connectors"
    )


WIZARD = (("Name", "tag"), ("Mailbox", "mail"), ("Connect", "key-round"))


def _stepper(current: int) -> str:
    """Where a new connector stands: three steps on a line that fills up."""
    items = []
    for number, (label, name) in enumerate(WIZARD, start=1):
        state = "done" if number < current else "now" if number == current else "next"
        mark = icon("check") if number < current else icon(name)
        aria = ' aria-current="step"' if number == current else ""
        items.append(
            f'<li class="step {state}"{aria}><span class="step-dot">{mark}</span>'
            f'<span class="step-label">{label}</span></li>'
        )
    return (
        f'<nav class="stepper at-{current}" aria-label="New connector, step {current} '
        f'of {len(WIZARD)}"><span class="stepper-track" aria-hidden="true">'
        f'<span class="stepper-fill"></span></span><ol>{"".join(items)}</ol></nav>'
    )


def _new_connector_form(error: str = "", value: str = "") -> str:
    return f"""
  <form method="post" action="/connections/new" class="name-form">
    <label class="sr-only" for="label">Name</label>
    <input id="label" name="label" required autocomplete="off" autofocus
      placeholder="Claude on my laptop" value="{esc(value)}"{' aria-invalid="true"' if error else ""}>
    <button type="submit" data-busy="Creating">Continue{icon("arrow-right")}</button>
  </form>"""


def new_connector_page(email: str, error: str = "", value: str = "") -> str:
    """Step 1 of 3: name the connector."""
    body = f"""
{_stepper(1)}
<div class="wizard">
  <span class="orb tone-accent">{icon("plug")}</span>
  <h1>Name your connector</h1>
  <p class="hero-sub">One per agent, so you can cut one off without touching the others.</p>
  {_notice(error, "error")}
  {_new_connector_form(error, value)}
  <a class="btn secondary quiet" href="/connectors">Cancel</a>
</div>
"""
    return page(body, title="New connector", email=email, current="connectors")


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
        else _tile(_empty("plug", "No connector yet. Create one for each agent."))
    )
    new = (
        ""
        if connections
        else f'<a class="tile add-tile" href="/connectors/new">{_ico("plus")}'
        "<span>New connector</span></a>"
    )
    body = f"""
<div class="hero">
  <span class="orb tone-accent">{icon("plug")}</span>
  <div><h1>Connectors</h1>
  <p class="hero-sub">{esc(_plural(len(connections), "connector"))}</p></div>
  <a class="btn" href="/connectors/new">{icon("plus")}New connector</a>
</div>
{_notice(error, "error")}{_notice(notice, "ok")}
<div class="cards">{cards}{new}</div>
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
    if not activity.get("calls_7d"):
        return "Quiet this week", "idle", "No call in the last 7 days."
    return "Working", "good", ""


def _kpi(label: str, value: str, note: str = "", *, alert: bool = False, name: str = "",
         extra: str = "") -> str:
    """One figure: its icon and caption, the figure, and what it compares to.

    ``alert`` turns it red, for a figure that says something failed; ``extra``
    is markup under it, a bar for instance.
    """
    note_html = f'<dd class="figure-note">{esc(note)}</dd>' if note else ""
    if extra:
        note_html += f'<dd class="figure-extra">{extra}</dd>'
    mark = _ico(name, "bad" if alert else "", "sm") if name else ""
    return (
        f'<div class="figure{" figure-alert" if alert else ""}"><dt>{mark}{esc(label)}</dt>'
        f'<dd class="figure-value">{esc(value)}</dd>'
        f"{note_html}</div>"
    )


def _stat(name: str, label: str, value: str, foot: str = "", *, raw: bool = False,
          span: str = "span-3", tone: str = "") -> str:
    """A figure tile: its icon and caption, the figure, then ``foot`` (markup)."""
    shown = value if raw else esc(value)
    foot_html = f'<div class="stat-foot">{foot}</div>' if foot else ""
    return (
        f'<div class="tile stat {span}"><div class="stat-top">{_ico(name, tone, "sm")}'
        f'{esc(label)}</div><div class="stat-value">{shown}</div>{foot_html}</div>'
    )


# Badge kinds to the tones of dots, icons and rings.
_TONES = {"good": "good", "read": "good", "attn": "warn", "write": "warn", "bad": "bad",
          "idle": "idle", "default": ""}


def _tool_icon(tool: str) -> str:
    """The icon of an MCP tool, by what it does."""
    t = tool or ""
    checks = (
        (("find_free_time",), "calendar-clock"),
        (("task",), "list-checks"),
        (("event", "calendar"), "calendar"),
        (("contact",), "book-user"),
        (("filter", "rules"), "filter"),
        (("attachment",), "paperclip"),
        (("unsubscribe", "subscription"), "ban"),
        (("send", "reply", "forward"), "send"),
        (("draft", "edit_message"), "square-pen"),
        (("delete",), "trash-2"),
        (("move", "folder"), "folder"),
        (("mark",), "mail-open"),
        (("search", "spam", "trash"), "search"),
        (("account",), "user"),
    )
    for words, name in checks:
        if any(word in t for word in words):
            return name
    return "mail"


def _short_age(stamp: float, now: float) -> str:
    """How long ago, in the fewest characters: now, 6 min, 3 h, 2 d."""
    seconds = max(0, now - stamp)
    if seconds < 60:
        return "now"
    if seconds < 3600:
        return f"{int(seconds // 60)} min"
    if seconds < 86400:
        return f"{int(seconds // 3600)} h"
    return f"{int(seconds // 86400)} d"


def _outcome_dot(status: str) -> str:
    """How a call ended, as a dot with its word for screen readers and hover."""
    text, tone = {"ok": ("Succeeded", "good"), "denied": ("Refused", "warn")}.get(
        status, ("Failed", "bad")
    )
    return f'<span class="dot tone-{tone}" role="img" aria-label="{text}" title="{text}"></span>'


def _empty(name: str, text: str) -> str:
    """An empty tile: an icon, and what would be there."""
    return f'<div class="empty">{_ico(name)}<span>{esc(text)}</span></div>'


def _plural(count: int, word: str, many: str = "") -> str:
    return f"{count} {word if count == 1 else (many or word + 's')}"


def _outcome_badge(status: str) -> str:
    text, kind = {
        "ok": ("Succeeded", "good"),
        "denied": ("Refused", "attn"),
    }.get(status, ("Failed", "bad"))
    return _badge(text, kind)


SERVICE_KINDS = {
    "imap": ("Incoming mail", "inbox"),
    "smtp": ("Outgoing mail", "send"),
    "caldav": ("Calendar", "calendar"),
    "carddav": ("Contacts", "book-user"),
}


def _service_dot(row: dict[str, Any]) -> str:
    kind = SERVICE_KINDS.get(row["kind"], ("Server", "server"))[0]
    state = ("answers" if row["ok"] else "does not answer" if row["ok"] is False
             else "not checked yet")
    tone = "good" if row["ok"] else "bad" if row["ok"] is False else "idle"
    words = f'{row["host"]}, {kind.lower()} of {row["address"]}: {state}'
    return f'<span class="dot tone-{tone}" title="{esc(words)}"></span>'


def _servers_tile(servers: list[dict[str, Any]], enabled: bool) -> str:
    """How many of the user's servers answer, as a ring and a dot each."""
    if not enabled:
        return _stat("server", "Servers", "Not checked",
                     _tip("MAIL_HEALTH_INTERVAL is 0: the gateway does not check them."))
    if not servers:
        return _stat("server", "Servers", "None")
    checked = [row for row in servers if row["ok"] is not None]
    answering = sum(1 for row in checked if row["ok"])
    dots = f'<span class="dots">{"".join(_service_dot(row) for row in servers)}</span>'
    if not checked:
        return _stat("server", "Servers", "Checking", dots)
    share = answering / len(checked)
    return (
        f'<div class="tile stat span-3"><div class="stat-top">{_ico("server", "", "sm")}'
        f'Servers</div><div class="split">'
        f'{_ring(share, f"{answering}/{len(checked)}", "answering", tone="good", size="md")}'
        f'<div class="split-side"><span class="split-label">answering</span>{dots}</div></div></div>'
    )


def _outage_tile(down: list[dict[str, Any]], now: float) -> str:
    """The servers that do not answer: which, for whom, why, since when."""
    rows = "".join(
        f"""<li>{_ico(SERVICE_KINDS.get(row["kind"], ("", "server"))[1], "bad", "sm")}
  <div class="row-main"><span class="row-title">{esc(row["host"])}</span>
  <span class="row-sub">{esc(SERVICE_KINDS.get(row["kind"], ("Server", ""))[0])} of {esc(row["address"])}</span>
  <span class="row-note">{esc(row["problem"])}</span></div>
  <div class="row-end"><span class="mini" title="Not answering since {esc(_utc(row["down_since"]))}">{icon("clock")}{esc(_short_age(row["down_since"], now))}</span>
  {_icon_link(row["edit"], "pencil", "Edit settings")}</div></li>"""
        for row in down
    )
    return (
        '<div class="bento">'
        + _tile(f'<ul class="rows">{rows}</ul>', title="Not answering", name="server-off",
                tone="bad", span="span-12 outage", ident="outage")
        + "</div>"
    )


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
    services: dict[str, Any] | None = None,
) -> str:
    """The answer to "is everything fine, and what have the agents been doing?".

    ``services``: the servers of the user's accounts and whether they answer
    (:func:`web._health_view`). One that does not is the only failure the
    page puts first: a failed call is in the activity log.

    ``figures`` adds up the user's mailboxes and calendars: four figures each
    under the overview, everything in the Mail and Calendars views (``view``).
    """
    if not connections:
        steps = "".join(
            f'<li><span class="orb tone-accent">{icon(name)}</span><strong>{esc(title)}</strong>'
            f"<span>{esc(text)}</span></li>"
            for name, title, text in (
                ("tag", "Name a connector", "One per agent."),
                ("mail", "Attach a mailbox", "Or a calendar, or an address book."),
                ("key-round", "Paste it into Claude", "Every call then shows up here."),
            )
        )
        body = f"""
{_notice(notice, "ok")}
<div class="wizard">
  <span class="orb tone-accent">{_mark()}</span>
  <h1>Give an agent your mail</h1>
  <p class="hero-sub">Within the limits you set, with a record of every call.</p>
  <ol class="intro-steps">{steps}</ol>
  <a class="btn big" href="/connectors/new">{icon("plus")}Create a connector</a>
</div>"""
        return page(body, title="Dashboard", wide=True, email=email, current="home")

    o = overview
    healths = [(c, *connector_health(c)) for c in connections]
    troubled = [item for item in healths if item[2] in ("attn", "bad")]

    tabs = ""
    if figures and (figures["mailboxes"] or figures["calendars"]):
        def tab(key: str, label: str, href: str, name: str) -> str:
            mark = ' aria-current="page"' if key == view else ""
            return f'<a href="{href}"{mark}>{icon(name)}{esc(label)}</a>'

        tabs = (
            '<nav class="tabs" aria-label="Dashboard">'
            + tab("", "Overview", "/", "layout-dashboard")
            + (tab("mail", "Mail", "/?view=mail", "mail") if figures["mailboxes"] else "")
            + (tab("calendars", "Calendars", "/?view=calendars", "calendar")
               if figures["calendars"] else "")
            + "</nav>"
        )
    poll = (
        '<p class="status status-busy" role="status" data-poll="/stats/pending">'
        "Reading your mailboxes and calendars.</p>"
        if figures and figures["pending"]
        else ""
    )
    if figures and view == "mail" and figures["mailboxes"]:
        body = f"{poll}{_mail_view(figures, now=now, zone=zone, tabs=tabs)}"
        return page(body, title="Your mail", wide=True, email=email, current="home")
    if figures and view == "calendars" and figures["calendars"]:
        body = f"{poll}{_calendar_view(figures, now=now, tabs=tabs)}"
        return page(body, title="Your calendars", wide=True, email=email, current="home")

    # --- the one-line answer: a server that does not answer, then a connector
    # left half made. Failed calls stay out of it: they are in the log.
    servers = (services or {}).get("services") or []
    down = [row for row in servers if row["ok"] is False]
    unfinished = [item for item in troubled if item[1] == "Not finished"]
    if down:
        verdict, tone, mark = (
            "A server is not answering." if len(down) == 1
            else f"{len(down)} servers are not answering."
        ), "bad", "server-off"
    elif unfinished:
        verdict, tone, mark = (
            f"{_plural(len(unfinished), 'connector')} need{'s' if len(unfinished) == 1 else ''} "
            "your attention."
        ), "warn", "triangle-alert"
    else:
        verdict, tone, mark = "Everything is working.", "good", "check"
    headline = f"""<div class="hero">
  <span class="orb tone-{tone}">{icon(mark)}</span>
  <div><h1>{esc(verdict)}</h1>
  <p class="hero-sub">{esc(_plural(o.last_24h, 'call'))} in 24 hours</p></div>
  {tabs}
</div>"""

    # --- key figures, as tiles
    active = sum(1 for c in connections if (c.get("activity") or {}).get("calls_7d"))
    day_totals = [d["ok"] + d["failed"] for d in o.days]
    change = o.last_24h - o.previous_24h
    delta = (
        f'<span class="delta {"up" if change > 0 else "down" if change < 0 else ""}">'
        f'{icon("trending-up" if change >= 0 else "trending-down")}{change:+,}</span>'
        f"<span>vs day before</span>"
    )
    calls_tile = _stat(
        "activity", "Calls, 24 hours", _number(o.last_24h),
        delta + charts.sparkline(day_totals, label=f"Calls over the last {len(day_totals)} days"),
    )
    rate_tile = _servers_tile(servers, (services or {}).get("enabled", True))
    speed_tile = _stat(
        "timer", "Response time",
        f'{o.median_ms}<small>ms</small>' if o.median_ms else "No calls",
        "median" if o.median_ms else "", raw=True,
    )
    dots = "".join(
        f'<span class="dot tone-{_TONES.get(kind, "idle")}" title="{esc(c["label"] or "Connector")}: {esc(label)}"></span>'
        for c, label, kind, _hint in healths
    )
    conn_tile = _stat(
        "plug", "Connectors", _number(len(connections)),
        f'<span class="dots">{dots}</span><span>{esc(_plural(active, "active", "active"))}</span>',
    )
    kpis = f'<div class="bento">{calls_tile}{rate_tile}{speed_tile}{conn_tile}</div>'

    # --- charts
    days = [
        charts.DayPoint(label=d["label"], full=d["full"], ok=d["ok"], failed=d["failed"])
        for d in o.days
    ]
    trend = charts.daily_activity_chart(days, title="Calls per day", sub=f"Last {len(days)} days",
                                        stacked=False)

    # --- connectors
    rows = []
    for connection, label, kind, _hint in healths:
        activity = connection.get("activity") or {}
        series = activity.get("series") or []
        spark = charts.sparkline(
            series, label=f"{sum(series)} calls over the last {len(series)} days"
        )
        name = connection["label"] or "Connector"
        rows.append(
            f"""<li>{_avatar(name)}
  <div class="row-main"><a class="row-title" href="/connectors#c-{esc(connection['connection_id'])}">{esc(name)}</a>
  <span class="row-sub">{_attached_chips(connection)}</span></div>
  <div class="row-end">{spark}<span class="count" title="Calls in 7 days">{_number(activity.get('calls_7d', 0))}</span>{_badge(label, kind)}</div>
</li>"""
        )
    health_list = f'<ul class="rows conn-rows">{"".join(rows)}</ul>'

    # --- what needs doing
    attention = []
    for connection, _label, kind, hint in troubled:
        target = f"/connections/{connection['connection_id']}"
        attention.append(
            f'<li>{_ico("triangle-alert" if kind == "attn" else "circle-x", _TONES.get(kind, "warn"), "sm")}'
            f'<div class="row-main"><a class="row-title" href="{esc(target)}">'
            f"{esc(connection['label'] or 'Connector')}</a>"
            f'<span class="row-sub">{esc(hint)}</span></div></li>'
        )
    if open_registration:
        attention.append(
            f'<li>{_ico("users", "warn", "sm")}<div class="row-main"><span class="row-title">'
            "Open sign-up</span><span class=\"row-sub\">Anyone can create an account: set "
            "<code>MAIL_ONBOARD_CODE</code> or turn <code>MAIL_OPEN_REGISTRATION</code> off."
            "</span></div></li>"
        )

    # --- latest calls
    feed = "".join(
        f"""<li>{_ico(_tool_icon(entry.tool), "", "sm")}
  <div class="row-main"><span class="row-title"><code>{esc(entry.tool)}</code></span>
  <span class="row-sub">{esc(entry.account or entry.connection_label or '')}</span></div>
  <div class="row-end"><time title="{esc(_utc(entry.ts))}">{esc(_short_age(entry.ts, now))}</time>{_outcome_dot(entry.status)}</div></li>"""
        for entry in o.recent[:6]
    )
    recent_html = (
        f'<ul class="rows">{feed}</ul>'
        if feed
        else _empty("activity", "No call yet.")
    )
    tools = (
        charts.tool_usage_chart(o.tools[:4] if attention else o.tools[:6],
                                title="Most used tools", sub=f"Last {len(days)} days")
        or _empty("chart-column", "No call yet.")
    )
    if attention:
        # What needs doing first, the tools under it: one column, no empty tile.
        side = (
            '<div class="span-4 stack">'
            + _tile(f'<ul class="rows">{"".join(attention)}</ul>', title="Needs attention",
                    name="bell", tone="warn", ident="attention")
            + _tile(tools) + "</div>"
        )
    else:
        side = _tile(tools, span="span-4")
    summary = _summary_blocks(figures) if figures else ""
    outage = _outage_tile(down, now) if down else ""
    body = f"""
{_notice(notice, "ok")}
{headline}
{outage}
{kpis}
<div class="bento">
  <section class="tile span-8">{trend}</section>
  {side}
  {_tile(health_list, title="Connectors", name="plug", span="span-8", ident="health",
         more=("Manage", "/connectors"))}
  {_tile(recent_html, title="Latest calls", name="activity", span="span-4", ident="recent",
         more=("All", "/logs"))}
</div>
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
        return _kpi("Messages", "Counting" if figures["reading"] else "Failed", state,
                    name="mails")
    return "".join([
        _kpi("Messages", _number(figures["total"]),
             f"in {_plural(figures['counted'], 'mailbox', 'mailboxes')}"
             + (f", {figures['failed']} not read" if figures["failed"] else ""), name="mails"),
        _kpi("Unread", _number(figures["unseen"]), f"of {_number(figures['inbox'])} in the inboxes",
             name="mail"),
        _kpi("Received in 30 days",
             _number(recent.total_received) if recent else "Not read yet",
             f"{_number(recent.total_sent)} sent" if recent and recent.has_sent else "",
             name="inbox"),
        _kpi("Spam in 30 days",
             f"{recent.spam_share * 100:.0f}%"
             if recent and recent.spam_share is not None else "None",
             f"{_number(recent.total_spam)} messages" if recent and recent.has_junk else "",
             name="shield-alert"),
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
{_header("Themes", _chip(f"{count} / {themes.MAX_LISTED}", "tag", title="Themes listed, and the most allowed"), trail=[("Home", "/")], name="tag")}
{_notice(notice, "ok")}
<form method="post" action="/themes">
  <div class="sheet">
    <label class="field" for="themes">{_named("One theme a line", "Name : words that describe it. The groups that fit none get a name of their own.")}
      <textarea id="themes" name="themes" rows="22" spellcheck="false">{esc(text)}</textarea>
    </label>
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
            aside=_more("Statistics", "/?view=mail"), name="mail",
        ))
    if figures["calendars"]:
        stats = figures["calendar"]
        inner = (
            f'<dl class="figures" aria-label="Your calendars">{calendar_figures(stats)}</dl>'
            if stats is not None
            else _empty("calendar", "Not read yet.")
        )
        out.append(_block(
            "calendars", "Your calendars", inner,
            aside=_more("Statistics", "/?view=calendars"), name="calendar",
        ))
    return "".join(out)


def _view_head(title: str, name: str, sub: str, tabs: str) -> str:
    """The head of a dashboard view: its icon, its title, the tabs."""
    return (
        f'<div class="hero"><span class="orb tone-accent">{icon(name)}</span>'
        f'<div><h1>{esc(title)}</h1><p class="hero-sub">{sub}</p></div>{tabs}</div>'
    )


def _mail_view(figures: dict[str, Any], *, now: float, zone: str, tabs: str = "") -> str:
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
            "not read yet.</p>"
        )
    blocks = mail_blocks(
        recent, junk=figures["junk"], junk_unseen=figures["junk_unseen"], people=True,
        zone=zone, curve=curve, index=figures["index"], senders=figures["senders"],
        state="Reading the last 30 days of your mailboxes." if figures["reading"]
        else "The last 30 days of your mailboxes could not be read.",
        counted_above=True,
    )
    boxes = figures.get("boxes") or []
    links = "".join(
        f'<a class="chip" href="/mailboxes/stats?connection_id={esc(cid)}&amp;account_id={esc(aid)}">'
        f"{_avatar(address, 'sm')}{esc(address)}</a>"
        for address, cid, aid in boxes
    )
    lead = f'<nav class="chips boxes" aria-label="Your mailboxes">{links}</nav>' if boxes else ""
    jump = _jump([(label, ident) for ident, label, _ in blocks]) if len(blocks) > 2 else ""
    return (
        f'{_view_head("Your mail", "mail", esc(_plural(len(boxes), "mailbox", "mailboxes")), tabs)}'
        f'{lead}<dl class="figures" aria-label="Key figures">{_mail_kpis(figures)}</dl>'
        f'{jump}{"".join(html for _, _, html in blocks)}'
    )


def _calendar_view(figures: dict[str, Any], *, now: float, tabs: str = "") -> str:
    """Every calendar account of the user, added up."""
    stats = figures["calendar"]
    failed = figures["calendars_failed"]
    if stats is None:
        state = (
            "Reading your calendars on their servers." if figures["reading"]
            else "Your calendars could not be read: " + ", ".join(failed) + "."
            if failed else "Your calendars have not been read yet."
        )
        content = _empty("calendar", state)
    else:
        warning = (
            _notice(f"Could not be read: {', '.join(failed)}.", "warn") if failed else ""
        )
        content = (
            f'<dl class="figures" aria-label="Key figures">{calendar_figures(stats)}</dl>'
            + warning + calendar_panels(stats, now=now)
        )
    sub = esc(_plural(figures["calendars"], "calendar account"))
    return f'{_view_head("Your calendars", "calendar", sub, tabs)}{content}'


def _attached_chips(connection: dict[str, Any]) -> str:
    """What a connector holds, as counts beside their icons."""
    chips = []
    for key, name, one, many in (
        ("accounts", "mail", "mailbox", "mailboxes"),
        ("calendars", "calendar", "calendar", "calendars"),
        ("contacts", "book-user", "address book", "address books"),
    ):
        count = len(connection.get(key) or [])
        if count:
            chips.append(
                f'<span class="mini" title="{esc(_plural(count, one, many))}">'
                f"{icon(name)}{count}</span>"
            )
    return "".join(chips) or "Nothing attached"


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


def _copy_row(ident: str, label: str, value: str, name: str, *, extra: str = "") -> str:
    """One value to paste into the agent, with its copy button."""
    return (
        f'<li class="copy-row">{_ico(name, "", "sm")}<div class="row-main">'
        f'<span class="copy-label">{esc(label)}{extra}</span>'
        f'<code id="{ident}">{esc(value)}</code></div>'
        f'<button class="icon-btn copy-btn" type="button" data-action="copy" data-copy="{ident}" '
        f'title="Copy">{icon("copy")}{icon("check")}<span class="sr-only">Copy {esc(label)}</span>'
        "</button></li>"
    )


def credentials_page(
    base_url: str,
    connection: dict[str, Any],
    client_secret: str | None,
    *,
    fresh: bool = False,
) -> str:
    """What to paste into the agent. ``client_secret`` is None when it is hidden.

    ``fresh``: the last step of a new connector.
    """
    connection_id = esc(connection["connection_id"])
    redirects = ", ".join(connection.get("redirect_uris", [])) or "none configured"
    secret_tip = _tip("Shown once. Your passkey shows it again. If it has leaked, issue a new "
                      "one: the agent then has to reconnect.")
    rows = (
        _copy_row("mcp-url", "MCP server URL", connection["mcp_url"], "link")
        + _copy_row("client-id", "OAuth client ID", connection["client_id"], "fingerprint")
    )
    if client_secret is None:
        rows += (
            f'<li class="copy-row">{_ico("lock", "", "sm")}<div class="row-main">'
            f'<span class="copy-label">OAuth client secret{secret_tip}</span>'
            '<span class="muted">Hidden</span></div>'
            '<button class="small secondary" type="button" data-action="reveal-secret">'
            f'{icon("fingerprint")}Show</button></li>'
        )
    else:
        rows += _copy_row("client-secret", "OAuth client secret", client_secret, "key-round",
                          extra=secret_tip)
    path = "".join(
        f'<span class="chip">{esc(step)}</span>{icon("chevron-right") if i < 2 else ""}'
        for i, step in enumerate(("Settings", "Connectors", "Add custom connector"))
    )
    attached = (
        connection.get("accounts") or connection.get("calendars") or connection.get("contacts")
    )
    if fresh:
        head = f"""{_stepper(3)}
<div class="wizard wizard-tight">
  <span class="orb tone-good">{icon("check")}</span>
  <h1>Paste it into Claude</h1>
  <p class="path">{path}</p>
</div>"""
        foot = (
            f'<a class="btn" href="/connectors">{icon("check")}Done</a>'
            + ("" if attached else
               f'<a class="btn secondary" href="/connections/{connection_id}">{icon("plus")}'
               "Add a mailbox</a>")
        )
    else:
        head = _header(connection["label"] or "Connector", trail=[("Connectors", "/connectors")],
                       name="key-round") + f'<p class="path">{path}</p>'
        foot = (
            f'<form method="get" action="/connections/rotate">'
            f'{_hidden({"connection_id": connection["connection_id"]})}'
            f'<button class="secondary danger-text">{icon("refresh-cw")}Issue a new secret</button>'
            "</form>"
        )
    body = f"""
{head}
<section class="tile copy-tile">
  <ul class="rows">{rows}</ul>
  <p id="copy-status" class="status" role="status" aria-live="polite"></p>
</section>
<div class="form-foot"><div class="actions">{foot}
  {_tip("Authorized redirect URLs: " + redirects + ".")}</div></div>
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
    inner = f"""<form method="post" action="{esc(action)}" class="focus-actions">
  {_hidden({**fields, "confirm": "yes"})}
  <button class="danger-solid big" type="submit" data-busy="Working">{icon("trash-2")}{esc(confirm_label)}</button>
  <a class="btn secondary big" href="{esc(cancel)}">Cancel, keep it</a>
</form>"""
    return page(_focus("triangle-alert", question, detail, inner, tone="bad"), title=title,
                email=email)


def logout_page(email: str) -> str:
    """Signing out is a POST: this is where a plain link to it lands."""
    inner = f"""<form method="post" action="/logout" class="focus-actions">
  <button type="submit" class="big">{icon("log-out")}Sign out</button>
  <a class="btn secondary big" href="/">Stay signed in</a>
</form>"""
    return page(
        _focus("log-out", "Sign out?", f"Every browser signed in as {email or 'you'} is signed out.",
               inner),
        title="Sign out", email=email,
    )


def expired_page(reason: str) -> str:
    """A refused form post, with the way back."""
    why = _tip("This happens when a page stayed open across a sign-in, or when another site "
               "tried to act on your behalf.")
    inner = f'<a class="btn big" href="/">{icon("layout-dashboard")}Back to the dashboard</a>'
    return page(
        _focus("refresh-cw", "That did not go through",
               f"Nothing was changed: {esc(reason)}. Reload the page and try again. {why}",
               inner, tone="warn", raw_sub=True),
        title="Request refused",
    )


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
    ("full", "Send and delete", "Reads, sends, files and deletes, within the sending limits."),
    ("drafts", "Drafts only", "Writes drafts that you send yourself. Can file and delete."),
    ("read", "Read only", "Reads and searches. Never sends, moves or deletes."),
)
_ACCESS_ICONS = {"full": "send", "drafts": "square-pen", "read": "eye"}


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
    cards = "".join(
        f'<label class="check card" for="access_{value}">'
        f'<input type="radio" id="access_{value}" name="access" value="{value}"'
        f'{" checked" if value == chosen else ""}>'
        f'<span class="card-body">{_ico(_ACCESS_ICONS[value], "", "sm")}'
        f"<strong>{esc(name)}</strong><small>{esc(text)}</small></span></label>"
        for value, name, text in ACCESS_CHOICES
    )
    return f'<div class="choices">{cards}</div>'


def _switch(ident: str, label: str, tip: str = "", *, checked: str = "", name: str = "",
            value: str = "1", line_id: str = "", inactive: bool = False) -> str:
    """A setting that is on or off: the switch, its name, and the details in a tip."""
    line = f' id="{esc(line_id)}"' if line_id else ""
    return (
        f'<div class="check-line"{line}{" data-inactive" if inactive else ""}>'
        f'<label class="check" for="{esc(ident)}"><input type="checkbox" id="{esc(ident)}" '
        f'name="{esc(name or ident)}" value="{esc(value)}"{checked}>'
        f"<span>{label}</span></label>{_tip(tip) if tip else ''}</div>"
    )


def _named(label: str, tip: str = "") -> str:
    """A field's name, with its explanation in a tip beside it."""
    return f'<span class="field-name">{esc(label)}{_tip(tip) if tip else ""}</span>'


def _server_line(prefix: str, title: str, name: str, values: dict[str, Any] | None, *,
                 port: str, security: str, choices: list[tuple[str, str]] | None = None,
                 required: bool = True, placeholder: str = "", tip: str = "") -> str:
    """One server: its host, port and security on one line."""
    return f"""<fieldset class="server-group">
      <legend class="server-name">{icon(name)}{esc(title)}{_tip(tip) if tip else ""}</legend>
      <div class="server">
        <label class="field" for="{prefix}_host"><span class="sr-only">{esc(title)} </span>Server<input id="{prefix}_host" name="{prefix}_host"{" required" if required else ""}
          autocomplete="off" placeholder="{esc(placeholder)}" value="{_value(values, f'{prefix}_host')}"></label>
        <label class="field" for="{prefix}_port">Port<input id="{prefix}_port" name="{prefix}_port" type="number"
          min="1" max="65535" inputmode="numeric" value="{_value(values, f'{prefix}_port', port)}"></label>
        <label class="field" for="{prefix}_security">Security<select id="{prefix}_security" name="{prefix}_security">
          {_option_list(choices or SECURITY_CHOICES, (values or {}).get(f"{prefix}_security", security))}</select></label>
      </div>
    </fieldset>"""


def mailbox_form_page(
    connection: dict[str, Any],
    error: str = "",
    values: dict[str, Any] | None = None,
    *,
    editing: str = "",
    wizard: bool = False,
) -> str:
    """Attach a mailbox, or change one (``editing`` is its account id).

    ``wizard``: step 2 of a new connector, which can be skipped.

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
        secret_hint = '<span class="hint">Leave empty to keep the current one.</span>'
        secret_required = ""
        submit = "Save changes"
        saved_note = (
            "Saved only once IMAP and SMTP have both answered with the new settings. "
            "The agent uses them from its next call."
        )
    else:
        lost_password = (
            _notice("Your password was not kept, so type it again. Everything else is "
                    "as you left it.", "info")
            if error and values
            else ""
        )
        action = f"/connections/{connection['connection_id']}/mailboxes"
        ids = '<input type="hidden" name="wizard" value="1">' if wizard else ""
        secret_hint = ""
        secret_required = " required"
        submit = "Add mailbox"
        saved_note = (
            "Saved only once IMAP and SMTP have both answered, so a wrong password "
            "cannot be stored silently."
        )
    indexed = bool(_checked(values, "index"))
    identity_set = any((values or {}).get(key) for key in ("from_name", "from_address", "aliases"))
    advanced_set = any(
        (values or {}).get(key) for key in ("imap_username", "smtp_username", "oauth_client_id")
    ) or (values or {}).get("auth") == "xoauth2"

    account = f"""
    <div class="row">
      <label class="field" for="address">Email address
        <input id="address" name="address" type="email" required autocomplete="email"
          placeholder="you@example.com" value="{_value(values, 'address')}"></label>
      <button type="button" class="secondary" data-action="detect">{icon("sparkles")}Detect settings</button>
    </div>
    <div class="field">
      <label for="secret" id="secret_label"><span id="secret_label_text">Password or app
        password</span>{_tip("Most providers refuse your normal password here and want an app password: Gmail, iCloud, Fastmail and Yahoo all do.")}{secret_hint}</label>
      <input id="secret" name="secret" type="password"{secret_required} autocomplete="off">
    </div>
    <p id="provider_note" class="status" role="status"{"" if values and values.get("provider_note") else " hidden"}>
      {_value(values, "provider_note")}</p>
    <p id="probe" class="status" role="status" aria-live="polite"></p>"""

    servers = (
        _server_line("imap", "Incoming mail (IMAP)", "inbox", values, port="993",
                     security="ssl", placeholder="imap.example.com")
        + _server_line("smtp", "Outgoing mail (SMTP)", "send", values, port="587",
                       security="starttls", placeholder="smtp.example.com")
    )

    limits = f"""
    <div id="sending_limits" class="limits"{"" if sends else " data-inactive"}>
    <p id="sending_limits_note" class="inactive-note"{" hidden" if sends else ""}>{icon("info")}Applies once the agent can send.</p>
    <label class="field" for="allowed_recipients">{_named("Allowed recipients", "Addresses or domains (@example.com), separated by commas. Every recipient, Cc and Bcc included, must match one. Empty: anyone.")}
      <input id="allowed_recipients" name="allowed_recipients" autocomplete="off"
      placeholder="Anyone" value="{_value(values, 'allowed_recipients')}"></label>
    <div class="grid">
      <label class="field" for="send_limit_day">{_named("Messages a day", "0: no limit.")}<input id="send_limit_day" name="send_limit_day" type="number"
        min="0" inputmode="numeric" value="{_value(values, 'send_limit_day', '50')}"></label>
      <label class="field" for="send_limit_minute">{_named("Messages a minute", "0: no limit.")}<input id="send_limit_minute" name="send_limit_minute" type="number"
        min="0" inputmode="numeric" value="{_value(values, 'send_limit_minute', '5')}"></label>
    </div>
    </div>"""

    index = (
        _switch("index", "Index this mailbox",
                "The gateway keeps an encrypted copy of the text of every message, so the "
                "agent searches all folders at once. Turning this off deletes the copy.",
                checked=_checked(values, "index"))
        + _switch("index_attachments", "Index attachments too",
                  "Text, PDF, Word, Excel, PowerPoint and OpenDocument files up to 10 MB. "
                  "Encrypted files, programs and documents with macros are skipped. "
                  "Changing this reads the mailbox again.",
                  checked=_checked(values, "index_attachments"),
                  line_id="index_attachments_label", inactive=not indexed)
        + _switch("index_ocr", "Read scans and pictures too (OCR)",
                  "PNG, JPEG and TIFF pictures from 20 KB, and the first 5 pages without "
                  "text of a PDF, read in French and English on this server. Slow on an older "
                  "processor. Changing this reads the mailbox again.",
                  checked=_checked(values, "index_ocr"), line_id="index_ocr_label",
                  inactive=not (indexed and _checked(values, "index_attachments")))
        + _switch("index_semantic", "Search by meaning too",
                  "The agent also finds messages by what they are about, not only by their "
                  "words. Computed on this server, newest messages first. Nothing is sent "
                  "elsewhere.",
                  checked=_checked(values, "index_semantic"), line_id="index_semantic_label",
                  inactive=not indexed)
    )

    sorting = (
        _switch("rules_on", "Apply rules in the gateway",
                "The gateway sorts each new message of the inbox as soon as it arrives, on "
                "any mail service, iCloud and Gmail included. You or the agent write the rules "
                "on the Filters page. Mail that arrives while the gateway is stopped is sorted "
                "when it starts again. Not with Read only.",
                checked=_checked(values, "rules_on"))
        + _switch("sieve", "Let the agent read and change the filters (Sieve)",
                  "Filters kept on the mail server. The agent can sort, file and flag arriving "
                  "mail; it cannot write rules that forward, answer, bounce or delete mail. "
                  "With Read only, it only reads them. iCloud and Gmail do not offer this.",
                  checked=_checked(values, "sieve"))
        + '<div class="sieve-server">'
        + _server_line("sieve", "ManageSieve server", "server", values, port="4190",
                       security="starttls", choices=[("starttls", "STARTTLS"), ("ssl", "SSL/TLS")],
                       required=False, placeholder="The IMAP server",
                       tip="Empty: the IMAP server.")
        + "</div>"
    )

    identity = f"""
    <label class="field" for="from_name">{_named("Display name", "Shown in the From header.")}<input id="from_name" name="from_name" autocomplete="off"
      placeholder="Ada Lovelace" value="{_value(values, 'from_name')}"></label>
    <label class="field" for="from_address">{_named("Send from", "The address mail goes out as, if it is not the one above: an iCloud+ custom domain, for instance.")}
      <input id="from_address" name="from_address" type="email" autocomplete="off"
      placeholder="you@your-domain.com" value="{_value(values, 'from_address')}"></label>
    <label class="field" for="aliases">{_named("Other sending addresses", "Separated by commas. The agent may send only as one of these.")}
      <input id="aliases" name="aliases" autocomplete="off"
      placeholder="contact@your-domain.com, billing@your-domain.com"
      value="{_value(values, 'aliases')}"></label>"""

    advanced = f"""
    <div class="grid">
      <label class="field" for="imap_username">{_named("IMAP username", "Defaults to the address.")}<input id="imap_username" name="imap_username" autocomplete="off"
        value="{_value(values, 'imap_username')}"></label>
      <label class="field" for="smtp_username">{_named("SMTP username", "Defaults to the address.")}<input id="smtp_username" name="smtp_username" autocomplete="off"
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
      <label class="field" for="oauth_tenant">{_named("Microsoft tenant", "Defaults to common.")}<input id="oauth_tenant" name="oauth_tenant"
        value="{_value(values, 'oauth_tenant', 'common')}"></label>
    </div>
    {_switch("verify_ssl", "Verify TLS certificates", "Turn this off only for a local bridge such as Proton Mail Bridge.", checked=_checked(values, "verify_ssl", True))}"""

    def fold(inner: str, title: str, name: str, ident: str, opened: bool) -> str:
        return (
            f'<details class="tile fold span-6" id="{ident}"{" open" if opened else ""}>'
            f'<summary>{_ico(name, "", "sm")}<span>{esc(title)}</span></summary>{inner}</details>'
        )

    head = (
        _stepper(2) + _header(title, name="mail")
        if wizard
        else _header(title, trail=_to_connector(connection["connection_id"], connection["label"]),
                     name="mail")
    )
    skip = (
        f'<a class="btn secondary quiet" href="/connections/{esc(connection["connection_id"])}'
        f'/credentials?fresh=1">Skip{icon("arrow-right")}</a>'
        if wizard
        else ""
    )
    body = f"""
{head}
{_notice(error, "error")}{lost_password}
<form method="post" action="{esc(action)}" class="tiles-form">
  {ids}
  <div class="bento">
    {_tile(account, title="Account", name="at-sign", span="span-6")}
    {_tile(servers, title="Servers", name="server", span="span-6")}
    {_tile(_access_choices(values), title="What the agent may do", name="shield", span="span-12")}
    {_tile(limits, title="Sending limits", name="gauge", span="span-6")}
    {_tile(index, title="Full-text index", name="database", span="span-6")}
    {_tile(sorting, title="Rules and filters", name="filter", span="span-12")}
    {fold(identity, "Identity", "user", "identity", identity_set)}
    {fold(advanced, "Advanced", "sliders-horizontal", "advanced", advanced_set)}
  </div>
  <div class="form-foot">
    <div class="actions">
      <button type="submit" data-busy="Checking and saving">{submit}</button>
      <button type="button" class="secondary" data-action="test-mailbox">{icon("zap")}Test connection</button>
      {'<a class="btn secondary quiet" href="/connectors">Cancel</a>' if editing else ""}
      {skip}
      {_tip(saved_note)}
    </div>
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
    which = ("the connector's default mailbox" if lender.get("is_default")
             else "a mailbox of this connector")
    return _switch(
        "password_from",
        f"Same password as {esc(lender['address'])}",
        f"{lender['address']} is {which}. This account uses that mailbox's password and "
        "follows it when you change it there.",
        name="password_from", value=lender["account_id"],
        checked=" checked" if borrowing else "",
    )


def _dav_form(
    connection: dict[str, Any], error: str, values: dict[str, Any] | None, *,
    editing: str, kind: str,
) -> str:
    """The calendar and the address book forms: an account on a DAV server."""
    calendar = kind == "calendar"
    noun = "calendar" if calendar else "address book"
    article = "a" if calendar else "an"
    title = f"Edit {article} {noun}" if editing else f"Add {article} {noun}"
    id_name = "calendar_id" if calendar else "contacts_id"
    connection_field = (
        f'<input type="hidden" id="connection_id" name="connection_id" '
        f'value="{esc(connection["connection_id"])}">'
    )
    lender, borrowing = _password_lender(connection, values)
    if editing:
        lost_password = ""
        action = "/calendars/update" if calendar else "/contacts/update"
        ids = connection_field + (
            f'<input type="hidden" id="{id_name}" name="{id_name}" value="{esc(editing)}">'
        )
        secret_hint = '<span class="hint">Leave empty to keep the current one.</span>'
        secret_required = ""
        submit = "Save changes"
        saved_note = ("Saved only once the server has answered with the new settings. "
                      "The agent uses them from its next call.")
    else:
        lost_password = (
            _notice("Your password was not kept, so type it again. Everything else is "
                    "as you left it.", "info")
            if error and values
            else ""
        )
        action = (f"/connections/{connection['connection_id']}/"
                  f"{'calendars' if calendar else 'contacts'}")
        ids = connection_field
        secret_hint = ""
        secret_required = "" if borrowing else " required"
        submit = f"Add {noun}"
        saved_note = f"The {noun} is saved only once the server has answered."
    providers = (
        "Apple iCloud needs an app-specific password (appleid.apple.com, Sign-In and "
        "Security), not your Apple ID password. "
        + ("The server address is known for iCloud, Fastmail and Google." if calendar else
           "The server address is known for iCloud and Fastmail. Infomaniak: "
           "https://sync.infomaniak.com, with the username shown on config.infomaniak.com.")
    )
    account = f"""
    <label class="field" for="address">{_named("Account address", f"The account the {noun}s belong to.")}
      <input id="address" name="address" type="email" required autocomplete="email"
        placeholder="you@icloud.com" value="{_value(values, 'address')}"></label>
    {_password_choice(lender, borrowing)}
    <label class="field" for="secret" id="secret_label"{" data-inactive" if borrowing else ""}>{_named("Password", providers)}{secret_hint}<input id="secret" name="secret"
      type="password"{secret_required}{"" if editing else ' data-required="1"'} autocomplete="off"></label>
    <p class="note">{icon("info")}<span>iCloud: an <strong>app-specific password</strong>.</span></p>
    <p id="probe" class="status" role="status" aria-live="polite"></p>"""
    dav = "CalDAV" if calendar else "CardDAV"
    server = f"""
    <label class="field" for="url">{_named(f"{dav} URL", "Optional for known providers. Must start with https://.")}<input id="url" name="url"
      type="url" autocomplete="off"
      placeholder="https://{'caldav' if calendar else 'carddav'}.example.com" value="{_value(values, 'url')}"></label>
    <label class="field" for="username">{_named("Username", "Defaults to the address.")}<input id="username" name="username" autocomplete="off"
      value="{_value(values, 'username')}"></label>"""
    tiles = [
        _tile(account, title="Account", name="at-sign", span="span-6"),
    ]
    if calendar:
        server += f"""
    <label class="field" for="timezone">{_named("Timezone", "How times written without an offset are read. Use your own, e.g. Europe/Paris or America/Chicago.")}
      <input id="timezone" name="timezone" required placeholder="Europe/Paris"
      value="{_value(values, 'timezone')}"></label>"""
        tiles.append(_tile(server, title="Server", name="server", span="span-6"))
        defaults = f"""
    <div class="grid">
      <label class="field" for="default_calendar">{_named("Default calendar", "Optional; the first one is used otherwise.")}
        <input id="default_calendar" name="default_calendar" autocomplete="off"
        placeholder="Personal" value="{_value(values, 'default_calendar')}"></label>
      <label class="field" for="default_task_list">{_named("Default task list", "Optional; otherwise the first list that holds only tasks.")}
        <input id="default_task_list" name="default_task_list" autocomplete="off"
        placeholder="Tasks" value="{_value(values, 'default_task_list')}"></label>
    </div>
    <label class="field" for="default_calendar_pick" id="default_calendar_pick_label" data-js-hidden="1">
      {_named("Calendars found", "Pick one to use as the default.")}
      <select id="default_calendar_pick"></select></label>
    <label class="field" for="default_task_list_pick" id="default_task_list_pick_label" data-js-hidden="1">
      {_named("Task lists found", "Pick one to use as the default.")}
      <select id="default_task_list_pick"></select></label>"""
        rights = _switch(
            "read_only", "Read only",
            "The agent can read events and tasks and find free time, but never create, "
            "change or delete them, nor answer invitations.",
            checked=_checked(values, "read_only"),
        )
        index = (
            _switch("index", "Index events and tasks",
                    "The agent searches all of them at once, whatever their dates. Kept in "
                    "memory on this server, never on disk.",
                    checked=_checked(values, "index"))
            + _switch("index_semantic", "Search by meaning too",
                      "The agent also finds events and tasks by what they are about, not only "
                      "by their words. Computed on this server. Nothing is sent elsewhere.",
                      checked=_checked(values, "index_semantic"),
                      line_id="index_semantic_label", inactive=not _checked(values, "index"))
        )
        tiles += [
            _tile(defaults, title="Defaults", name="calendar-days", span="span-6"),
            _tile(rights + index, title="What the agent may do", name="shield", span="span-6"),
        ]
    else:
        tiles.append(_tile(server, title="Server", name="server", span="span-6"))
        tiles.append(_tile(
            f'<div class="fact-line">{_ico("eye", "good", "sm")}<span><strong>Read only.</strong> '
            "The agent finds people and reads their cards with search_contacts and "
            "get_contact. It cannot add, change or delete a contact.</span></div>",
            title="What the agent may do", name="shield", span="span-12",
        ))
    body = f"""
{_header(title, trail=_to_connector(connection["connection_id"], connection["label"]), name="calendar" if calendar else "book-user")}
{_notice(error, "error")}{lost_password}
<form method="post" action="{esc(action)}" class="tiles-form">
  {ids}
  <div class="bento">{"".join(tiles)}</div>
  <div class="form-foot">
    <div class="actions">
      <button type="submit" data-busy="Checking and saving">{submit}</button>
      <button type="button" class="secondary" data-action="test-{'calendar' if calendar else 'contacts'}">{icon("zap")}Test connection</button>
      {'<a class="btn secondary quiet" href="/connectors">Cancel</a>' if editing else ""}
      {_tip(saved_note)}
    </div>
  </div>
</form>
"""
    return page(body, title=title, email=connection.get("email", ""), current="connectors")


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
    return _dav_form(connection, error, values, editing=editing, kind="calendar")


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
    return _dav_form(connection, error, values, editing=editing, kind="contacts")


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
    """How long each tool took: one row a tool, its figures as small chips."""
    if not timings:
        return ""
    rows = "".join(
        f"""<li>{_ico(_tool_icon(row["tool"]), "", "sm")}
  <div class="row-main"><span class="row-title"><code>{esc(row["tool"])}</code></span>
  <span class="row-sub minis"><span class="mini" title="Calls">{icon("activity")}{row["calls"]:,}</span></span></div>
  <div class="row-end timing"><span title="Median"><small>median</small>{esc(_ms(row["median_ms"]))}</span>
  <span title="95th percentile"><small>p95</small>{esc(_ms(row["p95_ms"]))}</span>
  <span title="Slowest"><small>max</small>{esc(_ms(row["max_ms"]))}</span></div>
</li>"""
        for row in timings
    )
    return _tile(f'<ul class="rows">{rows}</ul>', title="Time per tool", name="timer",
                 span="span-6", ident="timings")


def _call_row(entry: dict[str, Any]) -> str:
    """One tool call: what ran, on what, how it went and how long it took.

    A click opens the whole call in a side panel (``details`` underneath, so
    without scripting it opens in place).
    """
    args = entry["arguments"] or {}
    arguments = ", ".join(f"{key}={value}" for key, value in args.items())
    status = entry["status"]
    tone = "" if status == "ok" else "warn" if status == "denied" else "bad"
    sub = (
        f'<span class="row-sub mono">{esc(arguments)}</span>'
        if arguments
        else ""
    )
    who = esc(entry["connection_label"] or entry["connection_id"])
    listed = "".join(
        f"<div><dt>{esc(key)}</dt><dd><code>{esc(value)}</code></dd></div>"
        for key, value in args.items()
    )
    detail = f"""<div class="call-detail">
    <div class="cd-head">{_ico(_tool_icon(entry["tool"]), tone, "lg")}<div><code>{esc(entry["tool"])}</code>{_outcome_badge(status)}</div></div>
    <dl class="facts">
      <div><dt>{icon("clock")}When</dt><dd><span data-ts="{esc(entry["ts"])}">{esc(entry["when"])}</span></dd></div>
      <div><dt>{icon("timer")}Took</dt><dd>{esc(entry["duration_ms"])} ms</dd></div>
      <div><dt>{icon("at-sign")}Account</dt><dd>{esc(entry["account"] or "-")}</dd></div>
      <div><dt>{icon("plug")}Connector</dt><dd>{who}</dd></div>
    </dl>
    <h3>Arguments</h3>
    {f'<dl class="args">{listed}</dl>' if listed else '<p class="muted">None.</p>'}
    {f'<h3>{"Error" if tone == "bad" else "Refused" if tone == "warn" else "Detail"}</h3><pre class="call-text">{esc(entry["detail"])}</pre>' if entry["detail"] else ""}
  </div>"""
    return f"""<li><details class="call"><summary>{_ico(_tool_icon(entry["tool"]), "", "sm")}
  <div class="row-main"><span class="row-title"><code>{esc(entry["tool"])}</code></span>{sub}</div>
  <div class="row-end call-end"><span class="mini call-account" title="Account">{icon("at-sign")}{esc(entry["account"] or "-")}</span>
  <span class="mini call-connector" title="Connector">{icon("plug")}{who}</span>
  <span class="mini" title="Took">{icon("timer")}{esc(entry["duration_ms"])} ms</span>
  <span class="call-when" data-ts="{esc(entry["ts"])}">{esc(entry["when"])}</span>{_outcome_dot(status)}</div>
  </summary>{detail}</details></li>"""


LIVE_OUTCOMES = [
    ("", "Any outcome"),
    ("ok", "Succeeded"),
    ("error", "Failed"),
    ("denied", "Refused"),
]


def _activity_head(view: str, sub: str) -> str:
    def tab(key: str, label: str, href: str, name: str) -> str:
        mark = ' aria-current="page"' if key == view else ""
        return f'<a href="{href}"{mark}>{icon(name)}{esc(label)}</a>'

    tabs = (
        '<nav class="tabs" aria-label="Activity">'
        + tab("live", "Live", "/logs", "radio")
        + tab("stats", "Statistics", "/logs?view=stats", "chart-column")
        + "</nav>"
    )
    return f"""<div class="hero">
  <span class="orb tone-accent">{icon("activity")}</span>
  <div><h1>Activity</h1>{f'<p class="hero-sub">{esc(sub)}</p>' if sub else ""}</div>
  {tabs}
</div>"""


def call_rows(entries: list[dict[str, Any]]) -> str:
    """The rows of the live log, also sent alone to the page as calls arrive."""
    return "".join(_call_row(entry) for entry in entries)


def live_log_page(
    email: str,
    entries: list[dict[str, Any]],
    *,
    connections: list[tuple[str, str]],
    tools: list[str],
    accounts: list[str],
    filters: dict[str, str],
    limit: int,
    cursor: str,
    more: bool,
    last_24h: int,
    recorded: int,
) -> str:
    """Every call as it happens, newest first. The page asks the gateway for
    the new ones by itself (:func:`web.logs_feed`); the filters apply at once.
    Without scripting it is a list with a form."""
    def options(pairs: list[tuple[str, str]], key: str) -> str:
        return _option_list(pairs, filters.get(key, ""))

    filtered = any(filters.values())
    form = f"""<form method="get" action="/logs" class="filter-bar live-filters" id="live-filters"
  aria-label="Filter the calls">
  <label class="search" for="f_q">{icon("search")}<span class="sr-only">Search</span><input
    id="f_q" type="search" name="q" value="{esc(filters.get("q", ""))}" placeholder="Search"
    autocomplete="off"></label>
  <label class="sr-only" for="f_connection">Connector</label><select id="f_connection" name="connection_id">
    {options([("", "All connectors"), *connections], "connection_id")}</select>
  <label class="sr-only" for="f_account">Account</label><select id="f_account" name="account">
    {options([("", "All accounts")] + [(a, a) for a in accounts], "account")}</select>
  <label class="sr-only" for="f_tool">Tool</label><select id="f_tool" name="tool">
    {options([("", "All tools")] + [(t, t) for t in tools], "tool")}</select>
  <label class="sr-only" for="f_status">Outcome</label><select id="f_status" name="status">
    {options(LIVE_OUTCOMES, "status")}</select>
  <button type="submit" class="small apply">{icon("filter")}Apply</button>
  <a class="btn small secondary quiet{"" if filtered else " is-hidden"}" href="/logs" id="live-reset">{icon("x")}Reset</a>
</form>"""
    if recorded:
        empty_text = "No call matches these filters." if filtered else "No call yet."
    else:
        empty_text = "Nothing recorded yet. Every call an agent makes shows up here, live."
    empty = (
        f'<div class="empty" id="live-empty"{" hidden" if entries else ""}>'
        f'{_ico("filter" if filtered else "radio")}<span>{esc(empty_text)}</span></div>'
    )
    query = "&amp;".join(
        f"{key}={esc(value)}" for key, value in filters.items() if value
    )
    older = (
        f'<a class="btn secondary small" id="live-more" href="/logs?limit={limit + 100}'
        f'{"&amp;" + query if query else ""}"{"" if more else " hidden"}>'
        f'{icon("chevrons-down")}Older calls</a>'
    )
    toggle = (
        '<button type="button" class="live-chip" id="live-toggle" data-state="live" '
        'aria-pressed="false" hidden title="Pause or resume"><span class="live-dot"></span>'
        '<span class="live-text">Live</span></button>'
    )
    privacy = _tip("The log records subjects, recipients, folders and message numbers. "
                   "It never records message bodies, attachments or passwords.")
    drawer = (
        '<dialog id="call-panel" class="drawer" aria-labelledby="call-panel-title">'
        '<div class="drawer-head"><h2 id="call-panel-title">Call</h2>'
        f'<button type="button" class="icon-btn" data-close title="Close">{icon("x")}'
        '<span class="sr-only">Close</span></button></div>'
        '<div class="drawer-body"></div></dialog>'
    )
    body = f"""
{_activity_head("live", f"{_plural(last_24h, 'call')} in 24 hours")}
<section class="tile live-tile" aria-labelledby="live-title">
  <div class="tile-head">{_ico("list", "", "sm")}<h2 id="live-title">Calls</h2>
    <div class="tile-actions">{toggle}{privacy}</div></div>
  {form}
  <ul class="rows calls" id="live-list" data-cursor="{esc(cursor)}" data-limit="{limit}"
    aria-live="polite" aria-relevant="additions">{call_rows(entries)}</ul>
  {empty}
  <div class="live-foot">{older}</div>
</section>
{drawer}
"""
    return page(body, title="Activity", wide=True, email=email, current="logs")


def logs_page(
    email: str,
    *,
    stats: dict[str, Any],
    period: Any,
    recorded: int,
    retention_label: str = "",
    oldest: float | None = None,
    unit: str = "day",
    buckets: list[Any] | None = None,
    timings: list[dict[str, Any]] | None = None,
    grid: list[list[int]] | None = None,
    tools: list[tuple[str, int]] | None = None,
    zone: str = "",
) -> str:
    """The statistics of the activity log over a period: how much, when,
    which tools, how fast. ``stats`` covers the period; ``recorded`` is
    every call kept."""
    import datetime as _dt

    total = stats.get("total", 0)
    span = period.label
    kept = (
        f"Kept for {retention_label.lower()}"
        if retention_label and retention_label != "Forever"
        else "Every call kept"
    ) + (f", since {_date(oldest)}" if oldest else "")

    since_value = period.since or _dt.date.fromtimestamp(period.start).isoformat()
    until_value = period.until or _dt.date.fromtimestamp(
        max(period.start, period.end - 1)).isoformat()
    short = {"24h": "24 h", "7d": "7 days", "30d": "30 days", "90d": "90 days",
             "1y": "1 year", "all": "All", "custom": "Dates"}
    period_form = f"""
<form method="get" action="/logs" class="period-bar" aria-label="Period shown" data-auto>
  <input type="hidden" name="view" value="stats">
  {_segmented("period", "Period", PERIOD_OPTIONS, period.key, short)}
  <span class="dates"><label class="sr-only" for="f_since">From</label><input id="f_since" type="date" name="since"
    value="{esc(since_value)}"><span aria-hidden="true">{icon("arrow-right")}</span><label class="sr-only" for="f_until">To</label><input id="f_until" type="date" name="until"
    value="{esc(until_value)}"></span>
  <button type="submit" class="small">Show</button>
</form>
{_notice(period.problem, "error")}"""

    if not total:
        listing = (
            _empty("history", f"No call in this period. The log keeps {recorded:,} calls: "
                   "pick a longer period.")
            if recorded
            else _empty("activity", "Nothing recorded yet.")
        )
        body = f"""
{_activity_head("stats", kept)}
{period_form}
{_tile(listing)}
"""
        return page(body, title="Activity statistics", wide=True, email=email, current="logs")

    median = stats.get("median_ms")
    kpis = (
        '<div class="bento">'
        + _stat("activity", "Calls", _number(total), f"<span>{esc(span)}</span>", span="span-4")
        + _stat("timer", "Median duration", _ms(median) if median is not None else "None",
                f"<span>p95 {esc(_ms(stats.get('p95_ms', 0)))}</span>", span="span-4")
        + _stat("at-sign", "Accounts used", _number(len(stats.get("accounts", []))),
                f"<span>{esc(_plural(len(stats.get('tools', [])), 'tool'))}</span>",
                span="span-4")
        + "</div>"
    )
    points = [
        charts.DayPoint(label=b.label, full=b.full, ok=b.ok, failed=b.failed)
        for b in (buckets or [])
    ]
    trend = charts.daily_activity_chart(
        points, title=f"Calls per {unit}", unit=unit, sub=span, stacked=False
    )
    used = list(tools or [])[:6]
    tools_chart = charts.tool_usage_chart(
        used, title="Most used tools", sub=span,
        marks=[_ico(_tool_icon(name), "", "sm") for name, _ in used],
    )
    heat = (
        charts.week_heatmap(grid, title="When agents call", unit="calls", zone=zone)
        if grid else ""
    )
    plots = (
        '<div class="bento">'
        f'<section class="tile span-8">{trend}</section>'
        + (f'<section class="tile span-4">{tools_chart}</section>' if tools_chart else "")
        + (f'<section class="tile span-6 fit">{heat}</section>' if heat else "")
        + _timings_table(timings or [])
        + "</div>"
    )
    body = f"""
{_activity_head("stats", kept)}
{period_form}
{kpis}
{plots}
"""
    return page(body, title="Activity statistics", wide=True, email=email, current="logs")


# ---------------------------------------------------------------------------
# Administration
# ---------------------------------------------------------------------------


def not_found_page(email: str = "") -> str:
    body = _focus("search", "Page not found", "Nothing here, or not for your account.",
                  f'<a class="btn big" href="/">{icon("layout-dashboard")}Back to the dashboard</a>',
                  tone="idle")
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
        "Only the users listed here can sign in.",
    ),
    "invite": (
        "Open with an invite code",
        "attn",
        "Anyone with the code in MAIL_ONBOARD_CODE can sign up. Remove "
        "MAIL_OPEN_REGISTRATION to close it.",
    ),
    "open": (
        "Open to anyone",
        "bad",
        "Anyone who reaches this gateway can sign up. Set MAIL_ONBOARD_CODE to "
        "require a code, or remove MAIL_OPEN_REGISTRATION.",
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

    # --- key figures, as tiles
    faces = "".join(_avatar(user["email"], "sm") for user in users[:5])
    more_faces = f'<span class="faces-more">+{len(users) - 5}</span>' if len(users) > 5 else ""
    users_tile = _stat(
        "users", "Users", _number(len(users)),
        f'<span class="faces">{faces}{more_faces}</span>',
    )
    boxes_tile = _stat(
        "mail", "Mailboxes", _number(mailboxes),
        _chip(esc(_plural(calendars, "calendar")), "calendar"),
    )
    if counted:
        messages_tile = _stat(
            "mails", "Messages", _number(sum(counted)),
            f"<span>in {counted_boxes} of {esc(_plural(mailboxes, 'mailbox', 'mailboxes'))}</span>",
        )
    elif counting:
        messages_tile = _stat("mails", "Messages", "Counting")
    else:
        messages_tile = _stat("mails", "Messages", "None", "<span>no mailbox counted</span>")
    active = sum(1 for user in users if user["calls_7d"])
    calls_tile = _stat(
        "activity", "Calls, 7 days", _number(calls),
        f'<span title="{esc(_plural(failed, "failed call"))}">'
        f'{esc(_plural(active, "user", "users"))} active</span>',
    )

    # --- users
    rows = "".join(_user_row(user, me, now) for user in users)
    count_again = (
        f'{_tip("The messages are counted on the mail servers once an hour.")}'
        '<form method="post" action="/admin/count">'
        f'<button class="small secondary" data-busy="Starting">{icon("refresh-cw")}'
        "Count again</button></form>"
    )
    users_html = (
        f'<ul class="rows user-rows">{rows}</ul>{_counting_status(counting)}'
        if rows
        else _empty("users", "No user yet.")
    )

    typed = new_user or {}
    add_user = f"""{_notice(error, "error")}
<form method="post" action="/admin/users/new" class="stack-form">
  <label class="field" for="new_email">Email<input id="new_email" name="email" type="email"
    required autocomplete="off" placeholder="someone@example.com"
    value="{esc(typed.get('email', ''))}"></label>
  <div class="check-line"><label class="check" for="new_admin">
    <input type="checkbox" id="new_admin" name="admin" value="1"{" checked" if typed.get("admin") else ""}>
    <span>Administrator</span></label>
    {_tip("Sees every account, and adds, changes and deletes users.")}</div>
  <button type="submit" data-busy="Creating">{icon("user-plus")}Create user</button>
  <p class="note">You get a link for them, valid 7 days.</p>
</form>"""

    jump = _jump(
        [("Users", "users")]
        + ([("Full-text index", "index")] if index.get("enabled") else [])
        + ([("Calendar index", "calendar-index")]
           if (index.get("calendars") or {}).get("enabled") else [])
        + ([("Activity log", "activity-log")] if system else [])
        + [("Sign-up", "signup")]
        + ([("System", "system")] if system else [])
    )
    signup_icon = {"closed": "lock", "invite": "key-round"}.get(signup, "globe")
    signup_tone = _TONES.get(signup_kind, "")
    signup_tile = _tile(
        f'<div class="state-card"><span class="orb tone-{signup_tone or "accent"}">'
        f"{icon(signup_icon)}</span><strong>{esc(signup_label)}</strong>"
        f"<p>{_env_names(signup_text)}</p></div>",
        title="Sign-up", name="user-plus", span="span-4" if system else "span-12",
        ident="signup",
    )
    sub = (
        f'<p class="hero-sub">Version {esc(system["version"])}, running for '
        f'{esc(_duration(system["uptime"]))}</p>'
        if system
        else ""
    )
    body = f"""
<div class="hero">
  <span class="orb tone-accent">{icon("shield")}</span>
  <div><h1>Administration</h1>
  {sub}</div>
  <a class="btn" href="#add-user">{icon("user-plus")}Add a user</a>
</div>
{_notice(notice, "ok")}
<div class="bento">{users_tile}{boxes_tile}{messages_tile}{calls_tile}</div>
{jump}
<div class="bento">
  {_tile(users_html, title="Users", name="users", span="span-8", ident="users",
         action=count_again)}
  {_tile(add_user, title="Add a user", name="user-plus", span="span-4", ident="add-user")}
</div>
{index_sections(index, now, busy=index_busy)}
<div class="bento">
  {_activity_log_section(system, now) if system else ""}
  {signup_tile}
  {_system_section(system, now) if system else ""}
</div>
"""
    return page(body, title="Administration", wide=True, email=email, current="admin")


def _user_row(user: dict[str, Any], me: str, now: float) -> str:
    """One account: its face, its address and roles, then what it holds."""
    href = f"/admin/users/{esc(user['user_id'])}"
    last = user["last_sign_in"]
    signed = (
        f'<span class="mini" title="Last sign-in: {esc(_utc(last))}">{icon("clock")}'
        f"{esc(_short_age(last, now))}</span>"
        if last
        else f'<span class="mini" title="Never signed in">{icon("clock")}Never</span>'
    )
    failed_note = f", {_number(user['failed_7d'])} failed" if user["failed_7d"] else ""
    calls = (
        f'<span class="mini" title="Calls in 7 days{esc(failed_note)}">{icon("activity")}'
        f'{esc(_number(user["calls_7d"]))}</span>'
    )
    minis = (
        f'<span class="mini" title="{esc(_plural(len(user["connectors"]), "connector"))}">'
        f'{icon("plug")}{len(user["connectors"])}</span>'
        f'<span class="mini" title="{esc(_plural(len(user["mailboxes"]), "mailbox", "mailboxes"))}">'
        f'{icon("mail")}{len(user["mailboxes"])}</span>'
        f"{_user_messages(user)}{calls}{signed}"
    )
    return f"""<li>{_avatar(user["email"])}
  <div class="row-main"><div class="row-line"><a class="row-title" href="{href}">{esc(user["email"])}</a>{_user_badges(user, me, now)}</div>
  <span class="row-sub minis">{minis}</span></div>
  <div class="row-end"><a class="btn small secondary" href="{href}">Manage</a></div>
</li>"""


def _user_messages(user: dict[str, Any]) -> str:
    """The messages of a user: a figure, or why there is none yet."""
    if user["messages"] is not None:
        boxes = len(user["mailboxes"])
        partial = user["counted"] < boxes
        title = "Messages" + (f", {user['counted']} of {boxes} mailboxes counted" if partial else "")
        return (
            f'<span class="mini" title="{esc(title)}">{icon("mails")}'
            f'{esc(_number(user["messages"]))}'
            + (f"<small>{user['counted']}/{boxes}</small>" if partial else "")
            + "</span>"
        )
    if not user["mailboxes"]:
        return ""
    if user["counting"]:
        return _badge("Counting", "idle")
    return _badge("Not counted", "attn")


def _counting_status(counting: bool) -> str:
    if not counting:
        return ""
    return (
        '<p class="status status-busy" role="status" data-poll="/admin/counts">'
        "Counting the messages on the mail servers.</p>"
    )


RETENTION_OPTIONS = [
    ("off", "None"),
    ("24h", "24 hours"),
    ("7d", "7 days"),
    ("30d", "30 days"),
    ("90d", "90 days"),
    ("1y", "1 year"),
    ("forever", "Forever"),
]
# The same choices, as short as a segmented control needs them.
_RETENTION_SHORT = {"off": "None", "24h": "24 h", "7d": "7 d", "30d": "30 d", "90d": "90 d",
                    "1y": "1 year", "forever": "Forever"}


def _segmented(name: str, legend: str, options: list[tuple[str, str]], current: str,
               short: dict[str, str] | None = None) -> str:
    """A choice among a few, as a row of buttons: radio buttons underneath."""
    items = "".join(
        f'<label title="{esc(label)}"><input type="radio" name="{esc(name)}" '
        f'value="{esc(value)}"{" checked" if value == current else ""}>'
        f"<span>{esc((short or {}).get(value, label))}</span></label>"
        for value, label in options
    )
    return f'<div class="choice" role="radiogroup" aria-label="{esc(legend)}">{items}</div>'


def _activity_log_section(system: dict[str, Any], now: float) -> str:
    retention = system["retention"]
    if retention == "off":
        state = _badge("Not recording", "idle")
    else:
        state = _badge(f"Keeps {system['retention_label'].lower()}"
                       if retention != "forever" else "Keeps every call", "default")
    oldest = system["log_oldest"]
    facts = _strip(
        _fact(_ico("activity", "", "sm"), _number(system["log_calls"]), "calls kept"),
        _fact(_ico("history", "", "sm"), _short_age(oldest, now) if oldest else "None",
              "oldest call"),
        _fact(_ico("hard-drive", "", "sm"), _size(system["log_bytes"] or 0), "on disk"),
    )
    form = f"""<form method="post" action="/admin/activity" class="choice-form">
  <span class="choice-label">Keep calls for</span>
  <div class="choice-row">
  {_segmented("retention", "Keep calls for", RETENTION_OPTIONS, retention, _RETENTION_SHORT)}
  <button type="submit" class="small" data-busy="Saving">Save</button>
  {_tip("A shorter duration deletes the older calls once you confirm. None deletes the log and records nothing.")}
  </div>
</form>"""
    return _tile(f"{facts}{form}", title="Activity log", name="scroll-text", span="span-8",
                 ident="activity-log", action=state)


def _system_section(system: dict[str, Any], now: float) -> str:
    tokens = system["tokens"]
    facts = [
        ("tag", "Version", esc(system["version"])),
        ("cpu", "Python", esc(system["python"])),
        ("database", "SQLite", esc(system["sqlite"])),
        ("power", "Running for", f'<time title="{esc(_utc(system["started_at"]))}">'
                                 f'{esc(_duration(system["uptime"]))}</time>'),
        ("memory-stick", "Memory in use", esc(_size(system["memory_bytes"]))
         if system["memory_bytes"] else "Not reported"),
        ("hard-drive", "Connection store", esc(_size(system["store_bytes"] or 0))),
        ("history", "Message count history", esc(_size(system["history_bytes"] or 0))),
        ("bot", "MCP tools", esc(system["tools"])),
        ("key", "Valid access tokens", esc(_number(tokens["access"]))),
        ("refresh-cw", "Valid refresh tokens", esc(_number(tokens["refresh"]))),
        ("fingerprint", "Passkeys", esc(_number(system["passkeys"]))),
        ("plug", "Connectors", esc(_number(system["connectors"]))),
    ]
    facts_html = "".join(
        f"<div><dt>{icon(name)}{esc(label)}</dt><dd>{value}</dd></div>"
        for name, label, value in facts
    )
    return _tile(f'<dl class="facts">{facts_html}</dl>', title="System", name="server",
                 span="span-12", ident="system")


def _gauge(label: str, share: float | None, value: str, *, tone: str = "",
           title: str = "") -> str:
    """A small ring with its word under it, for a row of figures."""
    hover = f' title="{esc(title)}"' if title else ""
    return (
        f'<div class="gauge"{hover}>{_ring(share, value, label, tone=tone, size="sm")}'
        f"<span>{esc(label)}</span></div>"
    )


def _reading_gauge(label: str, pair: tuple[int, int] | None, *, on: bool = True,
                   stopped: bool = False) -> str:
    """How far one reading has gone, as a gauge: off, stopped, waiting, or a share."""
    if not on:
        return _gauge(label, None, "Off", tone="idle")
    if stopped:
        return _gauge(label, None, "Stop", tone="bad", title=f"{label}: stopped")
    if pair is None:
        return _gauge(label, None, "Wait", tone="idle", title=f"{label}: waiting")
    done, total = pair
    if total <= 0:
        return _gauge(label, None, "0", tone="idle", title=f"{label}: nothing to read")
    if done >= total:
        return _gauge(label, 1.0, "100%", tone="good", title=f"{label}: all {_number(total)}")
    share = done * 100 // total  # never 100% before the end
    return _gauge(label, done / total, f"{share}%",
                  title=f"{label}: {_number(done)} of {_number(total)}, {share}%")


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


def _state_badge(status: dict[str, Any] | None, reading: bool) -> tuple[str, str]:
    """The state of one indexed account, as a badge, and what went wrong."""
    if status is None:
        return _badge("Waiting", "idle"), ""
    if status["error"]:
        return _badge("Failed", "bad"), f"Last round failed: {status['error']}"
    if reading:
        return _badge("Reading", "attn"), ""
    return _badge("Up to date", "good"), ""


def _index_section(index: dict[str, Any], now: float, live: str = "") -> str:
    if not index.get("enabled"):
        return ""
    boxes = index["mailboxes"]
    meaning = index.get("meaning") or {}
    files = index.get("files") or {}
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
    stopped = bool(meaning.get("enabled") and not meaning.get("available"))

    # --- the whole index, at a glance
    total = index["messages"] + index["backlog"]
    if index["backlog"]:
        text_tip = f"{_number(index['backlog'])} messages left to read"
    else:
        text_tip = "Every message read"
    glance = [
        _fact(_ring(index["messages"] / total if total else None,
                    f"{index['messages'] * 100 // total}%" if total else "-",
                    tone="good" if not index["backlog"] else "", size="sm"),
              _number(index["messages"]), "messages indexed"),
    ]
    if meaning.get("enabled"):
        if not meaning["available"]:
            glance.append(_fact(_ico("brain", "bad", "sm"), "Stopped",
                                meaning["problem"] or "no model"))
        elif meaning["mailboxes"] and meaning["total"]:
            done, whole = meaning["done"], meaning["total"]
            glance.append(_fact(
                _ring(done / whole, f"{done * 100 // whole}%",
                      tone="good" if done >= whole else "", size="sm"),
                _number(done), "read by meaning"))
    if files.get("mailboxes"):
        glance.append(_fact(_ico("paperclip", "", "sm"), _number(files["files"]),
                            f"files read, {_number(files['failed'])} failed"))
    if files.get("ocr_mailboxes"):
        glance.append(_fact(_ico("scan-text", "", "sm"), _number(files["ocr"]),
                            "scans with text"))
    glance.append(_fact(_ico("memory-stick", "", "sm"), _size(index["memory_bytes"]),
                        "in memory"))
    if index["round_finished_at"]:
        every = f", every {_duration(index['interval'])}" if index["interval"] else ""
        glance.append(_fact(_ico("clock", "", "sm"), _short_age(index["round_finished_at"], now),
                            f"last round, {_duration(index['round_seconds'])}{every}"))
    if index["snapshot_bytes"] is not None:
        saved = f"saved {_short_age(index['saved_at'], now)} ago" if index["saved_at"] else "saved"
        glance.append(_fact(_ico("lock", "", "sm"), _size(index["snapshot_bytes"]),
                            f"encrypted file, {saved}"))
    else:
        glance.append(_fact(_ico("lock", "idle", "sm"), "No file", "Not written yet"))
    strip = _strip(
        *glance,
        tip=(f"{text_tip}. Text: messages read, with their attachments as each mailbox asks. "
             "By meaning: newest first. Files: attached files that gave text. "
             "The encrypted file is saved at most once an hour, and when the gateway stops."),
    )

    # --- each mailbox
    rows = []
    for box in boxes:
        status, detail = box["status"], box["detail"]
        left = 0
        if box["vectors"]:
            done, whole = box["vectors"]
            left = whole - done
        badge, note = _state_badge(status, bool(status and status["backlog"]) or bool(left))
        if status is None:
            note = "Waiting for its first round."
        reads = ("Attachments and OCR" if box["ocr"] else "Attachments" if box["attachments"]
                 else "Messages only")
        if detail:
            reads += f", {_plural(detail['folders'], 'folder')}"
        chips = [f'<span class="mini">{icon("user")}{esc(box["owner"])}</span>',
                 f'<span class="mini">{icon("folder")}{esc(reads)}</span>']
        if detail and detail["oldest"] and detail["newest"]:
            chips.append(
                f'<span class="mini" title="{esc(_date(detail["oldest"]))} to '
                f'{esc(_date(detail["newest"]))}">{icon("calendar-days")}'
                f'{esc(_date(detail["oldest"])[:4])} to {esc(_date(detail["newest"])[:4])}</span>'
            )
        text = _reading_gauge(
            "Text", (status["messages"], status["messages"] + status["backlog"]) if status
            else None)
        by_meaning = _reading_gauge("Meaning", box["vectors"], on=bool(box["semantic"]),
                                    stopped=stopped)
        if not box["attachments"]:
            attached = _gauge("Files", None, "Off", tone="idle")
        elif not box.get("files"):
            attached = _gauge("Files", None, "Wait", tone="idle", title="Files: waiting")
        else:
            lines = _files_words(box["files"], box["ocr"], status["backlog"] if status else 0)
            figures = box["files"]
            readable = figures["files"] + figures["failed"]
            attached = _gauge(
                "Files", figures["files"] / readable if readable else None,
                _compact(figures["files"]),
                tone="good" if not figures["failed"] else "warn",
                title=" ".join(f"{line}." if not line.endswith(".") else line
                               for line in lines),
            )
        updated = (
            f'<time class="row-age" title="{esc(_utc(status["synced_at"]))}">'
            f'{esc(_short_age(status["synced_at"], now))}</time>'
            if status and status["synced_at"] else ""
        )
        rows.append(
            f"""<li>{_ico("mail", "", "sm")}
  <div class="row-main"><a class="row-title" href="/admin/mailboxes/{esc(box["account_id"])}">{esc(box["address"])}</a>
  <span class="row-sub minis">{"".join(chips)}</span>{f'<span class="row-note">{esc(note)}</span>' if note else ""}</div>
  <div class="row-end gauges">{text}{by_meaning}{attached}{updated}{badge}</div>
</li>"""
        )
    listing = (
        f'<ul class="rows index-rows">{"".join(rows)}</ul>'
        if rows
        else _empty("database", "No mailbox indexed. Turn it on in the settings of a mailbox.")
    )
    problem = _notice(f"The index cannot run: {index['problem']}.", "error") if (
        not index["available"]
    ) else ""
    action = (
        '<form method="post" action="/admin/index/round">'
        f'<button class="small secondary" data-busy="Starting">{icon("refresh-cw")}'
        "Update now</button></form>"
        if index["available"] and boxes
        else ""
    )
    return _tile(
        f"{problem}{strip if index['available'] and boxes else ''}{listing}",
        title="Full-text index", name="database", span="span-12", ident="index",
        action=f"{live}{state}{action}",
    )


def _compact(count: int) -> str:
    """A count in at most four characters: 950, 18k, 1.2M."""
    if count < 1000:
        return str(count)
    if count < 10_000:
        return f"{count / 1000:.1f}k".replace(".0k", "k")
    if count < 1_000_000:
        return f"{count // 1000}k"
    return f"{count / 1_000_000:.1f}M".replace(".0M", "M")


def _calendar_index_section(
    calendars: dict[str, Any], stopped: bool, now: float, live: str = ""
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
    rows = []
    for row in rows_data:
        status = row["status"]
        left = 0
        if row["vectors"]:
            done, total = row["vectors"]
            left = total - done
        badge, note = _state_badge(status, bool(left))
        if status is None:
            note = "Waiting for its first round."
            counts = ""
        else:
            counts = (
                f'<span class="mini" title="Events">{icon("calendar")}'
                f'{esc(_number(status["events"]))} events</span>'
                f'<span class="mini" title="Tasks">{icon("list-checks")}'
                f'{esc(_number(status["tasks"]))} tasks</span>'
            )
        by_meaning = _reading_gauge("Meaning", row["vectors"], on=bool(row["semantic"]),
                                    stopped=stopped)
        updated = (
            f'<time class="row-age" title="{esc(_utc(status["synced_at"]))}">'
            f'{esc(_short_age(status["synced_at"], now))}</time>'
            if status and status["synced_at"] else ""
        )
        rows.append(
            f"""<li>{_ico("calendar-days", "", "sm")}
  <div class="row-main"><span class="row-title">{esc(row["address"])}</span>
  <span class="row-sub minis"><span class="mini">{icon("user")}{esc(row["owner"])}</span>{counts}</span>{f'<span class="row-note">{esc(note)}</span>' if note else ""}</div>
  <div class="row-end gauges">{by_meaning}{updated}{badge}</div>
</li>"""
        )
    listing = (
        f'<ul class="rows index-rows">{"".join(rows)}</ul>'
        if rows
        else _empty("calendar-days",
                    "No calendar account indexed. Turn it on in the settings of a calendar account.")
    )
    problem = _notice(f"The calendar index cannot run: {calendars['problem']}.", "error") if (
        not calendars["available"]
    ) else ""
    tip = _tip("Every event and task is read again every 15 minutes, and right after the "
               "agent changes one.")
    return _tile(f"{problem}{listing}", title="Calendar index", name="calendar-days",
                 span="span-12", ident="calendar-index", action=f"{live}{tip}{state}")


def admin_indexes_fragment(index: dict[str, Any], now: float, *, busy: bool) -> str:
    """The index sections alone, for the admin page to put in place of its own."""
    return _with_csrf(index_sections(index, now, busy=busy))


def index_sections(index: dict[str, Any], now: float, *, busy: bool) -> str:
    """The mail and calendar index sections of the admin page; while an index
    is still reading, the page fetches them again every 10 seconds."""
    meaning = index.get("meaning") or {}
    stopped = bool(meaning.get("enabled") and not meaning.get("available"))
    refresh = ' data-refresh="/admin/indexes"' if busy else ""
    live = (
        f'<span class="chip live" title="Updates by itself every 10 seconds while reading.">'
        f'{icon("refresh-cw")}Live</span>'
        if busy
        else ""
    )
    on_mail = bool(index.get("enabled"))
    return (
        f'<div id="indexes" class="bento"{refresh}>'
        + _index_section(index, now, live if on_mail else "")
        + _calendar_index_section(
            index.get("calendars") or {}, stopped, now, "" if on_mail else live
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
    boxes = user["mailboxes"]
    indexed = sum(1 for box in boxes if box["indexed"])
    messages = (
        _number(user["messages"]) if user["messages"] is not None
        else ("Counting" if user["counting"] else "None")
    )
    kpis = (
        '<div class="bento">'
        + _stat("fingerprint", "Passkeys", str(len(user["passkeys"])),
                f"<span>last sign-in {esc(_plain_ago(user['last_sign_in'], now))}</span>")
        + _stat("mail", "Mailboxes", str(len(boxes)), f"<span>{indexed} indexed</span>")
        + _stat("mails", "Messages", messages,
                f"<span>in {user['counted']} of {len(boxes)}</span>" if boxes else "")
        + _stat("activity", "Calls, 7 days", _number(user["calls_7d"]))
        + "</div>"
    )

    box_rows = []
    for box in boxes:
        count = box["count"]
        chips = []
        if box["counting"] and count is None:
            chips.append(_chip("Counting", "loader"))
        elif count is None:
            chips.append(_chip("Not counted", "circle-dashed"))
        elif count.error:
            chips.append(_chip("Not read", "circle-alert", title=count.error))
        else:
            chips.append(_chip(_number(count.total), "mails",
                               title=f"{_plural(count.folders, 'folder')}, counted "
                                     f"{_plain_ago(count.counted_at, now)}"))
            chips.append(_chip(f"{_number(count.unseen)} unread", "mail"))
            if count.used_kb is not None:
                used = _size(count.used_kb * 1024)
                text = (f"{used} of {_size(count.limit_kb * 1024)}" if count.limit_kb else used)
                chips.append(_chip(esc(text), "hard-drive"))
        if box["indexed"]:
            status = box["index_status"]
            chips.append(_chip(
                f"{_number(status['messages'])} indexed" if status else "Index waiting",
                "database", title="With attachments" if box["attachments"] else "",
            ))
        box_rows.append(
            f"""<li>{_ico("mail", "", "sm")}
  <div class="row-main"><a class="row-title" href="/admin/mailboxes/{esc(box["account_id"])}">{esc(box["address"])}</a>
  <span class="row-sub">{esc(box["connector"])}</span></div>
  <div class="row-end"><span class="minis">{"".join(chips)}</span>{access_badge(box["read_only"], box.get("drafts_only", False))}</div>
</li>"""
        )
    mailboxes = (
        f'<ul class="rows">{"".join(box_rows)}</ul>{_counting_status(user["counting"])}'
        if box_rows else _empty("mail", "No mailbox.")
    )
    calendar_rows = "".join(
        f"""<li>{_ico("calendar", "", "sm")}
  <div class="row-main"><span class="row-title">{esc(c["address"])}</span>
  <span class="row-sub mono">{esc(c["url"])}</span></div>
  <div class="row-end">{_chip(esc(c["connector"]), "plug")}{calendar_badge(c["read_only"])}</div></li>"""
        for c in user["calendars"]
    )
    connector_rows = "".join(
        f"""<li>{_avatar(c["label"] or "Connector")}
  <div class="row-main"><span class="row-title">{esc(c["label"] or "Connector")}</span>
  <span class="row-sub">{esc(_date(c["created_at"]))}</span></div>
  <div class="row-end">{_chip(str(c["mailboxes"]), "mail", title="Mailboxes")}{_chip(str(c["calendars"]), "calendar", title="Calendars")}</div></li>"""
        for c in user["connectors"]
    )
    passkey_rows = "".join(
        f"""<li>{_ico("fingerprint", "", "sm")}
  <div class="row-main"><span class="row-title">{esc(_date(p["created_at"]))}</span>
  <span class="row-sub mono">{esc(p["short_id"])}</span></div>
  <div class="row-end"><span class="mini">{icon("clock")}{_ago(p["last_used"], now)}</span></div></li>"""
        for p in user["passkeys"]
    )

    if user["is_owner"] or not can_delete:
        delete = ""
    else:
        delete = (
            f'<a class="btn secondary danger-text" href="/admin/users/{user_id}/delete">'
            f'{icon("trash-2")}Delete</a>'
        )
    rights = (
        "Sees every account and manages users."
        if user["is_owner"] or user.get("admin")
        else "Sees and manages only their own connectors."
    )
    if invite_link:
        invitation = _tile(
            f'<ul class="rows">{_copy_row("invite-link", "Invitation link", invite_link, "link")}</ul>'
            '<p id="copy-status" class="status" role="status" aria-live="polite"></p>',
            title="Link to send", name="send", span="span-12",
            action=_tip(f"Opening it lets {user['email']} create their passkey. It works once, "
                        "for 7 days, and is not shown again."),
        )
    elif not user["passkeys"]:
        expires = user.get("invite_expires_at", 0)
        if expires and expires > now:
            state = f"Waiting for their passkey. The link works until {_date(expires)}."
        elif expires:
            state = "The link expired before they created their passkey."
        else:
            state = "No passkey: nobody can sign in to this account."
        invitation = _tile(
            f'<div class="fact-line">{_ico("hourglass", "warn", "sm")}<span>{esc(state)}</span>'
            f'<form method="post" action="/admin/users/{user_id}/invite">'
            f'<button class="secondary small" data-busy="Creating">{icon("refresh-cw")}New link'
            "</button></form></div>",
            title="Invitation", name="send", span="span-12",
            action=_tip("A new link replaces the previous one, which stops working."),
        )
    else:
        invitation = ""
    actions = (
        f'<div class="hero-actions"><a class="btn secondary" href="/admin/users/{user_id}/edit">'
        f'{icon("pencil")}Edit</a>'
        f'<a class="btn secondary" href="/admin/users/{user_id}/signout" '
        f'title="Closes every browser session of this account. Its agents keep working.">'
        f'{icon("log-out")}Sign out everywhere</a>{delete}</div>'
    )
    body = f"""
{_crumbs([("Administration", "/admin")], user["email"])}
<div class="hero">
  {_avatar(user["email"], "lg")}
  <div><h1>{esc(user["email"])}</h1>
  <p class="hero-sub">{badges} {esc(rights)} Added {esc(_date(user["created_at"]))}.</p></div>
  {actions}
</div>
{_notice(notice, "ok")}
<div class="bento">{invitation}</div>
{kpis}
<div class="bento">
  {_tile(mailboxes, title="Mailboxes", name="mail", span="span-12", ident="mailboxes")}
  {_tile(f'<ul class="rows">{calendar_rows}</ul>', title="Calendars", name="calendar", span="span-12", ident="calendars") if calendar_rows else ""}
  {_tile(f'<ul class="rows">{connector_rows}</ul>' if connector_rows else _empty("plug", "No connector."), title="Connectors", name="plug", span="span-6", ident="connectors")}
  {_tile(f'<ul class="rows">{passkey_rows}</ul>' if passkey_rows else _empty("fingerprint", "No passkey: this account cannot sign in."), title="Passkeys", name="fingerprint", span="span-6", ident="passkeys")}
</div>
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


def _block(ident: str, title: str, inner: str, *, aside: str = "", level: int = 2,
           name: str = "") -> str:
    """A part of a long page: a heading, an optional link beside it, the content."""
    mark = _ico(name, "", "sm") if name else ""
    return (
        f'<section class="part" aria-labelledby="{esc(ident)}">'
        f'<div class="part-head"><h{level} id="{esc(ident)}">{mark}{esc(title)}</h{level}>{aside}</div>'
        f"{inner}</section>"
    )


def _more(label: str, href: str) -> str:
    """A link to the rest: a word and a chevron."""
    return f'<a class="more-link" href="{esc(href)}">{esc(label)}{icon("chevron-right")}</a>'


def _empty_chart(title: str, message: str, sub: str = "") -> str:
    extra = f'<span class="sub">{esc(sub)}</span>' if sub else ""
    return (f'<figure class="chart"><figcaption><span>{esc(title)}</span>{extra}</figcaption>'
            f'<p class="panel-empty">{esc(message)}</p></figure>')


def _ranked(
    items: list[tuple[str, int]], *, title: str, unit: str, empty: str, sub: str = "",
    notes: list[str] | None = None, faces: bool = False, icons: dict[str, str] | None = None,
) -> str:
    """A ranking; ``faces`` puts each name's initials before it, ``icons`` an
    icon by name."""
    marks = None
    if faces:
        marks = [_avatar(name, "sm") for name, _ in items]
    elif icons is not None:
        marks = [_ico(icons.get(name, "file"), "", "sm") for name, _ in items]
    chart = charts.tool_usage_chart(items, title=title, unit=unit, sub=sub, notes=notes,
                                    marks=marks)
    return chart or _empty_chart(title, empty, sub)


# Attached files by kind, as icons.
KIND_ICONS = {
    "PDF": "file-text", "Images": "image", "Documents": "file-text",
    "Spreadsheets": "chart-column", "Presentations": "layers", "Archives": "archive",
    "Calendar invitations": "calendar", "Attached messages": "mail", "Audio and video": "file",
    "Other": "file",
}
# Folders by role, as icons.
ROLE_ICONS = {
    "Inbox": "inbox", "Sent": "send", "Archive": "archive", "Drafts": "square-pen",
    "Junk": "shield-alert", "Trash": "trash-2", "All Mail": "mails", "Starred": "tag",
    "Other folders": "folder",
}


def _fact(visual: str, value: str, label: str) -> str:
    """One fact of a strip: a picture (a ring, an icon), a figure, a word."""
    return (
        f'<div class="fact">{visual}<div><strong>{esc(value)}</strong>'
        f"<span>{esc(label)}</span></div></div>"
    )


def _strip(*facts: str, tip: str = "") -> str:
    """Facts in a row, read at a glance; ``tip`` explains, out of the way."""
    shown = "".join(fact for fact in facts if fact)
    if not shown:
        return ""
    return f'<div class="strip">{shown}{_tip(tip) if tip else ""}</div>'


def _pct_ring(part: int, whole: int, tone: str = "") -> str:
    share = part / whole if whole else None
    return _ring(share, f"{share * 100:.0f}%" if share is not None else "-", tone=tone, size="sm")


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
    counted_above: bool = False,
) -> list[tuple[str, str, str]]:
    """The statistics of one mailbox or of several, as ``(id, label, html)``.

    ``counted_above``: the page already shows the mail received and sent in
    30 days in its figures, so the Volume section leaves them out.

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
            empty="No indexed mail.", icons=ROLE_ICONS,
        )))
    if recent is not None:
        notes = []
        if recent.capped:
            notes.append(f"A folder received more than {mailstats.FOLDER_LIMIT:,} messages in "
                         f"30 days: only its newest {mailstats.FOLDER_LIMIT:,} were read.")
        if recent.folders_skipped:
            notes.append(f"Only the first {mailstats.MAX_FOLDERS} folders of a mailbox are read.")
        got = recent.total_received
        lead = _strip(
            "" if counted_above else _fact(_ico("inbox"), _number(got), "received, 30 days"),
            _fact(_pct_ring(recent.read, got), _share(recent.read, got), "read") if got else "",
            _fact(_pct_ring(recent.answered, got), _share(recent.answered, got), "answered")
            if got else "",
            _fact(_ico("send"), _number(recent.total_sent), "sent")
            if recent.has_sent and not counted_above else "",
            tip=" ".join(notes),
        )
    else:
        lead = ""
    blocks.append(("volume", "Volume", _block("volume", "Volume", lead + _panels(*volume),
                                              name="chart-column")))

    # --- who writes, who is written to
    if people:
        few = 6
        pairs = [
            _ranked(mailstats.top(recent.senders, few), title="Top senders", unit="messages",
                    sub=month, empty="No mail received in 30 days.", faces=True),
            _ranked(mailstats.top(recent.domains, few), title="Top sender domains",
                    unit="messages", sub=month, empty="No mail received in 30 days.",
                    faces=True),
        ] if recent is not None else []
        if senders and senders[0]:
            by_address, by_domain = senders
            pairs += [
                _ranked(mailstats.top(by_address, few), title="Top senders", unit="messages",
                        sub="All indexed mail", empty="", faces=True),
                _ranked(mailstats.top(by_domain, few), title="Top sender domains",
                        unit="messages", sub="All indexed mail", empty="", faces=True),
            ]
        if recent is not None and recent.has_sent:
            pairs += [
                _ranked(mailstats.top(recent.recipients, few), title="People you write to",
                        unit="messages", sub=month, empty="No mail sent in 30 days.",
                        faces=True),
                _ranked(mailstats.top(recent.recipient_domains, few),
                        title="Domains you write to", unit="messages", sub=month,
                        empty="No mail sent in 30 days.", faces=True),
            ]
        if pairs:
            blocks.append(("senders", "Senders", _block(
                "senders", "Senders", _panels(*(_panel(item) for item in pairs)), name="users"
            )))

    if recent is None:
        return blocks

    # --- spam
    if recent.has_junk:
        share = recent.spam_share
        lead = _strip(
            _fact(_ring(share, f"{share * 100:.0f}%" if share is not None else "-", tone="bad",
                        size="sm"),
                  _number(recent.total_spam), "spam, 30 days"),
            _fact(_ico("shield-alert", "bad"), _number(junk), "in Junk now")
            if junk is not None else "",
            _fact(_ico("mail", "warn"), _number(junk_unseen), "unread in Junk")
            if junk_unseen is not None else "",
        )
        tops = _panels(
            _panel(_ranked(mailstats.top(recent.spam_senders, 6), title="Top spam senders",
                           unit="messages", sub=month, empty="No spam in 30 days.",
                           faces=True)),
            _panel(_ranked(mailstats.top(recent.spam_domains, 6), title="Top spam domains",
                           unit="messages", sub=month, empty="No spam in 30 days.",
                           faces=True)),
        ) if people else ""
        spam = lead + tops
    else:
        spam = _empty("shield-alert", "No Junk folder found.")
    blocks.append(("spam", "Spam", _block("spam", "Spam", spam, name="shield-alert")))

    # --- attachments
    files_in, files_out = recent.files_in, recent.files_out
    lead = _strip(
        _fact(_ico("paperclip"), _number(files_in.files), "files received, 30 days"),
        _fact(_ico("hard-drive"), _size(files_in.bytes), f"in {_number(files_in.messages)} messages")
        if files_in.files else "",
        _fact(_ico("file"), _size(files_in.largest), "largest") if files_in.files else "",
        _fact(_ico("send"), _number(files_out.files), f"sent, {_size(files_out.bytes)}")
        if recent.has_sent and files_out.files else "",
    )
    kinds_in = files_in.by_kind()
    kinds_out = files_out.by_kind()
    files = _panels(
        _panel(_ranked([(kind, count) for kind, count, _ in kinds_in], title="Files received",
                       unit="files", sub=month, empty="None in 30 days.",
                       notes=[_size(size) for _, _, size in kinds_in], icons=KIND_ICONS))
        if kinds_in else "",
        _panel(_ranked([(kind, count) for kind, count, _ in kinds_out], title="Files sent",
                       unit="files", sub=month, empty="None in 30 days.",
                       notes=[_size(size) for _, _, size in kinds_out], icons=KIND_ICONS))
        if recent.has_sent and kinds_out else "",
    )
    blocks.append(("files", "Attachments", _block("files", "Attachments", lead + files,
                                                  name="paperclip")))
    return blocks


def _hours(value: float) -> str:
    return f"{value:,.0f} h" if value >= 10 else f"{value:,.1f} h"


def calendar_figures(stats: Any) -> str:
    """The four figures of a calendar account, or of several."""
    return "".join([
        _kpi("Next 7 days", _number(stats.next_7),
             f"events, {_hours(stats.hours_next_7)} booked", name="calendar-clock"),
        _kpi("Next 30 days", _number(stats.next_30), "events", name="calendar-days"),
        _kpi("Past 30 days", _number(stats.past_30),
             f"events, {_hours(stats.hours_past_30)} booked", name="history"),
        _kpi("Invitations to answer", _number(stats.invitations), name="users"),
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
        icons={name: "calendar" for name, _ in stats.by_calendar.items()},
    )
    met = _ranked(
        mailstats.top(stats.people, 8), title="People you meet most", unit="events",
        sub="Past year", empty="No event with other people in the past year.", faces=True,
    ) if people else ""
    unreadable = (
        _notice(f"Could not be read: {', '.join(stats.unreadable)}.", "warn")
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
            f'{esc(box["connection_id"])}&amp;account_id={esc(box["account_id"])}">'
            f'{icon("settings")}Edit settings</a>'
        )
        if box.get("sieve") or box.get("rules"):
            settings = (
                f'<div class="actions"><a class="btn secondary" href="/mailboxes/filters?'
                f'connection_id={esc(box["connection_id"])}&amp;account_id='
                f'{esc(box["account_id"])}">{icon("filter")}Filters</a>{settings}</div>'
            )
    else:
        settings = ""
    count = box["count"]
    good = count is not None and not count.error
    recent = count.recent if good else None
    if good:
        change = box["change_7d"]
        quota = (
            _meter([("Used", count.used_kb, "accent"),
                    ("Free", max(0, count.limit_kb - count.used_kb), "idle")],
                   label="Storage", key=False, thin=True)
            if count.used_kb is not None and count.limit_kb else ""
        )
        kpis = [
            _kpi("Messages", _number(count.total),
                 f"{_signed(change)} in 7 days" if change is not None
                 else _plural(count.folders, "folder"), name="mails"),
            _kpi("Unread", _number(count.unseen), f"of {_number(count.inbox)} in the inbox",
                 name="mail"),
            _kpi("Received in 30 days", _number(recent.total_received), (
                f"{recent.spam_share * 100:.0f}% spam" if recent.spam_share is not None else ""
            ), name="inbox") if recent is not None else "",
            _kpi(
                "Storage",
                _size(count.used_kb * 1024) if count.used_kb is not None else "Not reported",
                f"of {_size(count.limit_kb * 1024)}"
                if count.used_kb is not None and count.limit_kb else "",
                name="hard-drive", extra=quota,
            ),
        ]
    else:
        state = "Counting" if box["counting"] else ("Failed" if count else "Not counted")
        change = box["change_7d"]
        kpis = [_kpi("Messages", state, count.error if count else (
            f"{_signed(change)} in 7 days" if change is not None else ""), name="mails",
            alert=bool(count and count.error))]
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
        waiting = "Reading the date of every message."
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
        index_note = _notice("The index has not read this mailbox yet.", "info")
    elif index is None and current == "admin":
        index_note = _notice("The index is off for this mailbox.", "info")
    elif index is None:
        index_note = _notice("Index this mailbox in its settings to see its mail by month "
                             "and by folder.", "info")
    else:
        index_note = ""
    poll = (
        f'<p class="status status-busy" role="status" '
        f'data-poll="{"/admin/counts" if current == "admin" else "/stats/pending"}">'
        "Reading this mailbox.</p>"
        if box["counting"] and recent is None
        else ""
    )
    jump = _jump([(label, ident) for ident, label, _ in blocks]) if len(blocks) > 2 else ""
    body = f"""
{_header(box["address"], settings, trail=trail, face=box["address"])}
<div class="chips page-chips">{access_badge(box["read_only"], box.get("drafts_only", False))}
  {_chip(esc(box["connector"]), "plug", title="Connector")}
  {_chip(f'<span class="mono">{esc(box["imap_host"])}</span>', "server", title="Mail server")}</div>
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
        "Reading the calendars.</p>"
        if stats is None and view["counting"]
        else ""
    )
    settings = (
        f'<a class="btn secondary" href="/calendars/edit?connection_id='
        f'{esc(view["connection_id"])}&amp;calendar_id={esc(view["calendar_id"])}">'
        f'{icon("settings")}Edit settings</a>'
        if view.get("calendar_id") else ""
    )
    trail = _to_connector(view.get("connection_id", ""), view["connector"])
    content = (
        f'<dl class="figures" aria-label="Key figures">{calendar_figures(stats)}</dl>'
        + calendar_panels(stats, now=now)
        if stats is not None
        else _empty("calendar", state)
    )
    body = f"""
{_header(view["address"], settings, trail=trail, face=view["address"])}
<div class="chips page-chips">{calendar_badge(view["read_only"])}
  {_chip(esc(view["connector"]), "plug", title="Connector")}
  {_chip(f'<span class="mono">{esc(view["url"])}</span>', "server", title="Calendar server")}
  {_chip(esc(view["timezone"]), "globe", title="Time zone")}</div>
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
