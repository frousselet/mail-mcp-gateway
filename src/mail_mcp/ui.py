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
import json
import re
import zlib
from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

from mail_mcp import charts, dlp, i18n, jobs, rulebuilder
from mail_mcp.assets import CSS_VERSION, FAVICON_VERSIONS, JS_VERSION
from mail_mcp.i18n import N_, num, pct, tr, trn
from mail_mcp.icons import ICONS
from mail_mcp.responses import RESPONSE_CHARS
from mail_mcp.shares import DEFAULT_EXCLUDE, MARKER
from mail_mcp.store import NAME_MAX

PRODUCT = "Mail MCP Gateway"

# The anti-forgery token of the request being rendered, set by the web app.
CSRF_TOKEN: contextvars.ContextVar[str] = contextvars.ContextVar("csrf_token", default="")
# Whether the signed-in user owns the gateway, set by the web app: the
# masthead links to the admin pages for them only.
IS_ADMIN: contextvars.ContextVar[bool] = contextvars.ContextVar("is_admin", default=False)
# The signed-in user's name, set by the web app: the pages show it in place of
# their address when they gave one.
USER_NAME: contextvars.ContextVar[str] = contextvars.ContextVar("user_name", default="")
# The signed-in user's connectors and what each holds, set by the web app as
# a function: only the pages that draw the tree of the Connectors pages call it.
TREE: contextvars.ContextVar[Callable[[], list[dict[str, Any]]] | None] = (
    contextvars.ContextVar("tree", default=None)
)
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

# What the page script writes itself (mail_mcp.assets): it reads them, in the
# language of the page, from the data-i18n attribute of the document.
SCRIPT_TEXTS = (
    N_("Passkeys need a secure page. Open this over https, or on http://localhost while you are setting it up."),
    N_("This browser has no passkey support. Try Safari, Chrome, Edge or Firefox."),
    N_("That was cancelled, or it timed out. Try again."),
    N_("This device already has a passkey for this account. Sign in instead."),
    N_("The page address does not match the passkey. Open the gateway on its usual https address."),
    N_("Something went wrong."),
    N_("Enter your email address."),
    N_("Waiting for your passkey"),
    N_("Enter the address first."),
    N_("Looking up"),
    N_("Looking up this provider..."),
    N_("No published settings for this domain. Fill the servers in by hand."),
    N_("Settings filled in ({source}). Now enter the password."),
    N_("Testing"),
    N_("{name} (read-only on the server)"),
    N_("(first calendar)"),
    N_("(first task list)"),
    N_("Copied."),
    N_("Connecting to IMAP and SMTP. This can take up to a minute."),
    N_("OAuth refresh token"),
    N_("Password"),
    N_("Connecting to the CalDAV server..."),
    N_("Connecting to the CardDAV server..."),
    N_("Could not copy. Select the text and copy it by hand."),
    N_("No call matches these filters."),
    N_("No call yet."),
)


def _html_lang() -> str:
    language = i18n.current()
    return language if language in i18n.LANGUAGES else i18n.DEFAULT


def _html_dir() -> str:
    """Right to left for Arabic: the browser mirrors the page."""
    return ' dir="rtl"' if _html_lang() in i18n.RIGHT_TO_LEFT else ""


def _script_texts() -> str:
    """The texts of the page script in the language of the page, as data."""
    if i18n.current() == i18n.DEFAULT:
        return ""
    texts = {text: tr(text) for text in SCRIPT_TEXTS}
    return f' data-i18n="{esc(json.dumps(texts, ensure_ascii=False))}"'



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
<html lang="{_html_lang()}"{_html_dir()}{_script_texts()}><head>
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
<a class="skip" href="#main">{tr("Skip to content")}</a>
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


# Tones that say something needs attention: their icon carries meaning.
_ALERT = ("bad", "warn")


def _ico(name: str, tone: str = "", size: str = "") -> str:
    """An icon in a tinted tile: what a tile or a row is about."""
    classes = " ".join(c for c in ("ico", size, f"tone-{tone}" if tone else "") if c)
    return f'<span class="{classes}">{icon(name)}</span>'


def _initials(text: str) -> str:
    """Up to two letters for a name or an address."""
    name = (text or "?").split("@", 1)[0]
    if "@" not in (text or "") and "." in name and " " not in name:
        return name[:1].upper()  # a domain: its first letter
    words = [w for w in re.split(r"[\W_]+", name) if w]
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


def _level(share: float | None, value: str, label: str = "", *, tone: str = "",
           size: str = "") -> str:
    """A share of a whole: its figure, then a short bar under it.

    A bar, not a ring: a length is read more exactly than an arc (NN/G,
    "Dashboards: Making Charts and Graphs Easier to Understand").
    """
    width = 0 if share is None else max(0, min(100, round(share * 100)))
    if share is not None and share > 0 and width == 0:
        width = 1
    classes = " ".join(c for c in ("level", size, f"tone-{tone}" if tone else "") if c)
    fill = f'<span class="level-fill w{width}"></span>' if width > 0 else ""
    track = f'<span class="level-track" aria-hidden="true">{fill}</span>'
    if not value:
        # The bar alone, beside a figure that already says it.
        return f'<div class="{classes}" aria-hidden="true">{track}</div>'
    caption = f'<span class="level-label">{esc(label)}</span>' if label and size not in ("sm", "md") else ""
    return (
        f'<div class="{classes}" role="img" aria-label="{esc(label + ": " if label else "")}{esc(value)}">'
        f'<strong aria-hidden="true">{esc(value)}</strong>{caption}{track}</div>'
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
            f'title="{esc(name)}: {num(count)}"></span>'
        )
    bar = (
        f'<div class="meter{" thin" if thin else ""}" role="img" aria-label="{esc(label)}: '
        + esc(", ".join(f"{name} {num(count)}" for name, count, _ in parts))
        + f'">{"".join(spans)}</div>'
    )
    if not key:
        return bar
    items = "".join(
        f'<li><span class="sw m-{esc(tone or "accent")}"></span>{esc(name)} '
        f"<strong>{num(count)}</strong></li>"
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
    """One tile of a grid: a title, then what it shows.

    ``more`` is a link to the rest, ``action`` markup at the end of the head
    (a badge, a button). The icon ``name`` is drawn only for a state that
    needs attention (``tone`` bad or warn): elsewhere it would only decorate
    (NN/G: decorative icons add clutter and compete with the content).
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
            f'<div class="tile-head">{_ico(name, tone, "sm") if name and tone in _ALERT else ""}'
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
    ("/", N_("Dashboard"), "home", "layout-dashboard"),
    ("/connectors", N_("Connectors"), "connectors", "plug"),
    ("/logs", N_("Activity"), "logs", "activity"),
    ("/jobs", N_("Background tasks"), "jobs", "layers"),
)


def _masthead(email: str = "", current: str = "") -> str:
    """The side bar: the product, the sections, and the menu of whoever is
    signed in (their passkeys, signing out)."""
    brand = f'<a class="brand" href="/">{_mark()}<span>{PRODUCT}</span></a>'
    if not email:
        return f'<header class="side masthead">{brand}</header>'

    def link(href: str, text: str, key: str, name: str) -> str:
        mark = ' aria-current="page"' if key == current else ""
        return f'<a href="{esc(href)}"{mark}>{icon(name)}<span>{esc(tr(text))}</span></a>'

    links = [link(*item) for item in NAV]
    who = USER_NAME.get() or email
    if IS_ADMIN.get():
        links.append(link("/admin", N_("Admin"), "admin", "shield"))
    menu = f"""<details class="who user-menu">
    <summary title="{esc(who)}">{_avatar(who, "sm")}<span class="who-email">{esc(who)}</span>{icon("chevron-down")}</summary>
    <div class="menu">
      <p class="menu-who">{esc(who)}</p>
      <a href="/account"{' aria-current="page"' if current == "account" else ""}>{icon("fingerprint")}{tr("Passkeys")}</a>
      <a href="/account#language">{icon("languages")}{tr("Language")}</a>
      <form method="post" action="/logout"><button type="submit" class="menu-item">{icon("log-out")}{tr("Sign out")}</button></form>
    </div>
  </details>"""
    # The menu sits at the foot of the side bar; on a phone, at the end of the
    # top bar, which leaves the bottom bar to the sections (one is hidden by CSS).
    return f"""<header class="side masthead">
  {brand}
  <nav class="main" aria-label="{tr("Main")}">{"".join(links)}</nav>
  <div class="side-foot">{menu}</div>
  {menu}
</header>"""


def _header(title: str, aside: str = "", *, trail: list[tuple[str, str]] | None = None,
            name: str = "", face: str = "") -> str:
    """The page heading, with an optional action beside it.

    ``trail`` is the way back up, ``(label, href)`` from the top: it is drawn
    above the heading, ending with the page itself. ``name`` is an icon set
    before the title, ``face`` the initials of an account.
    """
    crumbs = _crumbs(trail, title) if trail else ""
    mark = _avatar(face, "lg") if face else ""
    return f'{crumbs}<div class="page-head"><h1>{mark}{esc(title)}</h1>{aside}</div>'


def _crumbs(trail: list[tuple[str, str]], here: str) -> str:
    steps = "".join(f'<li><a href="{esc(href)}">{esc(label)}</a></li>' for label, href in trail)
    return (
        f'<nav class="crumbs" aria-label="{tr("Breadcrumb")}"><ol>{steps}'
        f'<li aria-current="page">{esc(here)}</li></ol></nav>'
    )


_CURRENT = ' aria-current="page"'
# What a connector holds, by kind: its icon, and where it opens.
_KIND_ICONS = {"mail": "mail", "calendar": "calendar", "contacts": "book-user",
               "share": "hard-drive", "feed": "rss"}
# Where each kind opens, and the name of its id in the address.
_KIND_PAGES = {"mail": ("/mailboxes", "account_id"), "calendar": ("/calendars", "calendar_id"),
               "contacts": ("/contacts", "contacts_id"), "share": ("/shares", "share_id"),
               "feed": ("/feeds", "feed_id")}


def _object_href(kind: str, connection_id: str, object_id: str, page: str = "") -> str:
    """Where one thing a connector holds opens: its summary, or its setup for
    an address book or a share, which have nothing else to show. ``page``
    picks a tab."""
    base, key = _KIND_PAGES[kind]
    if not page:
        page = "edit" if kind in ("contacts", "share", "feed") else "stats"
    return f"{base}/{page}?{urlencode({'connection_id': connection_id, key: object_id})}"


def _tree(selected: str) -> str:
    """The connectors and what each holds, the open one marked: ``selected``
    is the id of a connector, a mailbox, a calendar or an address book."""
    provider = TREE.get()
    groups = []
    for connector in provider() if provider else []:
        cid = connector["connection_id"]
        name = connector["label"] or tr("Connector")
        kids = "".join(
            f'<li><a class="tree-node child" href="{esc(_object_href(kind, cid, oid))}"'
            f'{_CURRENT if oid == selected else ""}>{_ico(_KIND_ICONS[kind], "", "sm")}'
            f'<span class="tree-label">{esc(address)}</span>{icon("chevron-right")}</a></li>'
            for kind, oid, address, _default in connector["items"]
        )
        groups.append(
            f'<li class="tree-group"><a class="tree-node" href="/connectors/{esc(cid)}"'
            f'{_CURRENT if cid == selected else ""}>{_avatar(name)}'
            f'<span class="tree-label">{esc(name)}</span></a>'
            f'{f"<ul>{kids}</ul>" if kids else ""}</li>'
        )
    return (
        f'<nav class="tree" aria-label="{tr("Connectors")}"><div class="tree-head">'
        f'<h2>{tr("Connectors")}</h2>'
        f'{_icon_link("/connectors/new", "plus", tr("New connector"))}</div>'
        f'<ul class="tree-list">{"".join(groups)}</ul></nav>'
    )


def _workspace(body: str, selected: str, *, index: bool = False) -> str:
    """A page of the Connectors section: the tree beside what is open.

    ``index`` is the page of the connectors themselves: on a small screen it
    shows the tree alone, as a list; every other page shows what is open
    alone, with a link back up.
    """
    # What is open comes first in the page, the tree after it: the stylesheet
    # puts the tree on the left.
    return (
        f'<div class="ws{" ws-index" if index else ""}"><div class="ws-main">{body}</div>'
        f'{_tree(selected)}</div>'
    )


def _object_head(
    connection_id: str, connector: str, title: str, *, chips: str = "",
    tabs: list[tuple[str, str, str]] | None = None, current: str = "", aside: str = "",
) -> str:
    """The head of a mailbox, a calendar or an address book: its connector
    (the way back up), its name, what the agent may do with it, its tabs."""
    up = (
        f'<a class="ws-up" href="/connectors/{esc(connection_id)}">{icon("chevron-left")}'
        f'<span>{esc(connector or tr("Connector"))}</span></a>'
    )
    nav = ""
    if tabs:
        links = "".join(
            f'<a href="{esc(href)}"{_CURRENT if key == current else ""}>{esc(label)}</a>'
            for key, label, href in tabs
        )
        nav = f'<nav class="tabs obj-tabs" aria-label="{esc(title)}">{links}</nav>'
    chips_row = f'<div class="chips page-chips">{chips}</div>' if chips else ""
    return f'{up}<div class="page-head obj-head"><h1>{esc(title)}</h1>{aside}</div>{chips_row}{nav}'


def _object_tabs(kind: str, connection_id: str, object_id: str) -> list[tuple[str, str, str]]:
    """The tabs of one thing a connector holds."""
    def tab(key: str, label: str, page: str) -> tuple[str, str, str]:
        return key, label, _object_href(kind, connection_id, object_id, page)

    tabs = ([] if kind in ("contacts", "share", "feed")
            else [tab("summary", tr("Summary"), "stats")])
    if kind == "mail":
        tabs.append(tab("filters", tr("Filters"), "filters"))
    tabs += [tab("setup", tr("Setup"), "edit"), tab("calls", tr("Calls"), "calls")]
    return tabs


def _held_default(object_id: str) -> bool | None:
    """Whether one thing a connector holds is its default, or None when the
    connector has nothing else of that kind to choose between."""
    provider = TREE.get()
    for connector in provider() if provider else []:
        for _kind, oid, _address, default in connector["items"]:
            if oid == object_id:
                return default
    return None


def _object_menu(kind: str, connection_id: str, object_id: str) -> str:
    """The rest of what can be done with one thing a connector holds: make it
    the default when there is a choice, take it off the connector."""
    default = _held_default(object_id)
    base, key = _KIND_PAGES[kind]
    ids = {"connection_id": connection_id, key: object_id}
    items = ""
    if default is False:
        items += (
            f'<form method="post" action="{base}/default">{_hidden(ids)}'
            f'<button class="menu-item plain" data-busy="{tr("Setting")}">{icon("circle-check")}'
            f'{tr("Set as default")}</button></form>'
        )
    items += (
        f'<form method="get" action="{base}/remove">{_hidden(ids)}'
        f'<button class="menu-item">{icon("trash-2")}{tr("Remove")}</button></form>'
    )
    return _pop(
        f'{icon("ellipsis")}<span class="sr-only">{tr("More")}</span>', "icon-btn", items,
        label=tr("More"), end=True,
    )


def _jump(links: list[tuple[str, str]]) -> str:
    """The index of a long page: ``(label, id of the section)``."""
    items = "".join(f'<a href="#{esc(target)}">{esc(label)}</a>' for label, target in links)
    return f'<nav class="jump" aria-label="{tr("On this page")}">{items}</nav>'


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
        return _badge(tr("Read only"), "read")
    if drafts_only:
        return _badge(tr("Drafts only"), "read")
    return _badge(tr("Can send and delete"), "write")


def calendar_badge(read_only: bool) -> str:
    """What the agent may do with a calendar account, in words."""
    return _badge(tr("Read only"), "read") if read_only else _badge(tr("Can change events and tasks"), "write")


def _option_list(options: list[tuple[str, str]], selected: str) -> str:
    return "".join(
        f'<option value="{esc(value)}"{" selected" if value == selected else ""}>'
        f"{esc(text)}</option>"
        for value, text in options
    )


def _query(fields: dict[str, str]) -> str:
    """A query string, escaped for an href."""
    return esc(urlencode(fields))


def _hidden(fields: dict[str, str]) -> str:
    return "".join(
        f'<input type="hidden" name="{esc(name)}" value="{esc(value)}">'
        for name, value in fields.items()
    )


SECURITY_CHOICES = [("ssl", "SSL/TLS"), ("starttls", "STARTTLS"), ("none", N_("None (plain)"))]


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
        f'<label class="field" for="code">{_named(tr("Invite code"), tr("This gateway asks for one before it creates an account."))}'
        '<input id="code" name="code" autocomplete="off" required></label>'
        if invite_required and not invite
        else ""
    )
    kinds = tr("Touch ID, Windows Hello, a security key or your phone. No password.")
    if invite:
        title, sub, button = tr("Create your passkey"), kinds, tr("Create my passkey")
        email_field = (
            f'<label class="field" for="email">{_named(tr("Email"), tr("Set by the administrator."))}'
            f'<input id="email" name="email" type="email" value="{esc(invited_email)}" '
            'readonly autocomplete="username webauthn"></label>'
            f'<input type="hidden" id="invite" value="{esc(invite)}">'
        )
    elif signed_in:
        title, sub, button = (tr("Add a passkey"),
                              tr("A second device, so losing one does not lock you out."),
                              tr("Add a passkey"))
        email_field = (
            f'<label class="field" for="email">{_named(tr("Email"), tr("The account this passkey signs in to."))}'
            '<input id="email" name="email" type="email" autocomplete="username webauthn" '
            'required></label>'
        )
    else:
        title, sub, button = tr("Create your account"), kinds, tr("Create my passkey")
        email_field = (
            f'<label class="field" for="email">{_named(tr("Email"), tr("Only used to tell accounts apart. It is never contacted."))}'
            '<input id="email" type="email" name="email" required '
            f'autocomplete="username webauthn" placeholder="{tr("you@example.com")}"></label>'
        )
    form = f"""<div class="tile focus-card">
  {email_field}
  {code_field}
  <p id="err" class="status" role="alert"></p>
  <button type="button" class="big" data-action="register">{icon("fingerprint")}{esc(button)}</button>
</div>
{"" if signed_in else f'<a class="btn secondary quiet" href="/login">{tr("I already have an account")}</a>'}"""
    body = _focus("fingerprint", title, sub, form)
    return page(
        body,
        title=tr("Add a passkey") if signed_in else tr("Create your account"),
        after="/account" if signed_in and not invite else "/",
    )


def invite_gone_page(reason: str) -> str:
    body = _focus("unplug", tr("Invalid link"), reason,
                  f'<a class="btn big" href="/login">{icon("log-in")}{tr("Sign in")}</a>', tone="warn")
    return page(body, title=tr("Invalid link"))


def login_page(*, signup_open: bool = True) -> str:
    signup = (
        f'<a class="btn secondary quiet" href="/register">{tr("Create an account")}</a>'
        if signup_open
        else ""
    )
    inner = f"""<p id="err" class="status" role="alert"></p>
<button type="button" class="big" data-action="login">{icon("fingerprint")}{tr("Sign in with a passkey")}</button>
{signup}"""
    return page(_focus("fingerprint", tr("Sign in"), tr("With the passkey of this gateway."), inner),
                title=tr("Sign in"))


def signup_closed_page() -> str:
    """What a stranger sees at /register once the gateway has its owner."""
    body = _focus(
        "lock", tr("Sign-up is closed"),
        tr("Ask the administrator to add you: you get a link to create your passkey."),
        f'<a class="btn big" href="/login">{icon("log-in")}{tr("Sign in")}</a>', tone="warn",
    )
    return page(body, title=tr("Sign-up is closed"))


def account_page(
    email: str, credentials: list[dict[str, Any]], *, open_registration: bool = False,
    language: str = "", notice: str = "", name: str = "",
) -> str:
    """Passkeys: the page that keeps a lost device from being a lost gateway."""
    who = name or email
    only = len(credentials) == 1
    rows = "".join(
        f"""<li>{_ico("fingerprint", "", "sm")}
  <div class="row-main"><span class="row-title">{tr("Added {date}", date=f'<span data-ts="{esc(credential["created_at"])}" data-ts-part="date">{esc(credential["added"])}</span>')}</span>
  <span class="row-sub mono">{esc(credential["short_id"])}</span></div>
  <div class="row-end"><span class="mini" title="{tr("Last used")}">{icon("clock")}{esc(credential["last_used"] or tr("Never used"))}</span>
  {"" if only else _icon_form("/account/passkeys/delete", {"credential_id": credential["credential_id"]}, "trash-2", tr("Remove"), cls="danger")}</div>
</li>"""
        for credential in credentials
    )
    keys = f'<ul class="rows">{rows}</ul>' if rows else _empty("fingerprint", tr("No passkey yet."))
    warning = (
        _notice(tr("Only one passkey: lose that device and you lose this gateway. Add a second "
                   "one, on another device."), "warn")
        if only
        else ""
    )
    registration = (
        _notice(
            tr("Anyone who can reach this address can create an account here "
               "(MAIL_OPEN_REGISTRATION is on). Set MAIL_ONBOARD_CODE, or turn "
               "MAIL_OPEN_REGISTRATION off."),
            "warn",
        )
        if open_registration
        else ""
    )
    me = (
        f'<div class="me">{_avatar(who, "lg")}<div><strong>{esc(who)}</strong>'
        f'<span class="row-sub wrap">{tr("Signing out does not cut off your agents.")}</span></div>'
        f'<form method="post" action="/logout"><button class="secondary small" type="submit">'
        f'{icon("log-out")}{tr("Sign out")}</button></form></div>'
    )
    body = f"""
<div class="hero">
  <div><h1>{tr("Passkeys")}</h1></div>
  <a class="btn" href="/register">{icon("plus")}{tr("Add a passkey")}</a>
</div>
{_notice(notice, "ok")}{warning}{registration}
<div class="bento">
  {_tile(keys, title=tr("Passkeys"), name="key-round", span="span-8", ident="keys")}
  {_tile(me, title=tr("This account"), name="user", span="span-4")}
  {_tile(_name_form(name), title=tr("Name"), name="user", span="span-12", ident="name")}
  {_tile(_language_form(language), title=tr("Language"), name="languages", span="span-12", ident="language")}
</div>
"""
    return page(body, title=tr("Passkeys"), email=email, current="account")


def _name_form(name: str) -> str:
    """The name the pages show in place of the address."""
    return (
        '<form method="post" action="/account/name" class="inline-form">'
        f'<label class="sr-only" for="name">{tr("Name")}</label>'
        f'<input id="name" name="name" type="text" maxlength="{NAME_MAX}" autocomplete="name" '
        f'value="{esc(name)}">'
        f'<button class="secondary small" type="submit">{tr("Save")}</button></form>'
    )


def _language_form(setting: str) -> str:
    """The language of the pages: the browser's, or one chosen here."""
    choices = [(i18n.AUTOMATIC, tr("Browser language")), *i18n.LANGUAGES.items()]
    options = "".join(
        f'<option value="{esc(code)}" lang="{esc(code if code in i18n.LANGUAGES else "")}"'
        f'{" selected" if code == (setting or i18n.AUTOMATIC) else ""}>{esc(name)}</option>'
        for code, name in choices
    )
    return (
        '<form method="post" action="/account/language" class="inline-form">'
        f'<label class="sr-only" for="language">{tr("Language")}</label>'
        f'<select id="language" name="language">{options}</select>'
        f'<button class="secondary small" type="submit">{tr("Save")}</button></form>'
    )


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


def _held_row(kind: str, connection_id: str, object_id: str, title: str, badges: str,
              chips: list[str]) -> str:
    """One thing a connector holds: the whole row opens it."""
    return (
        f'<li>{_ico(_KIND_ICONS[kind], "", "sm")}<div class="row-main"><div class="row-line">'
        f'<a class="row-title" href="{esc(_object_href(kind, connection_id, object_id))}">'
        f'{esc(title)}</a></div><span class="row-sub minis">{badges}{"".join(chips)}</span></div>'
        f'<div class="row-end">{icon("chevron-right")}</div></li>'
    )


def _mailbox_rows(connection: dict[str, Any]) -> str:
    rows = []
    cid = connection["connection_id"]
    for box in connection["accounts"]:
        sends_as = box.get("sends_as") or [box["address"]]
        extra = [a for a in sends_as if a != box["address"]]
        # "Default" means something only beside another mailbox.
        default = (
            _badge(tr("Default"), "default")
            if len(connection["accounts"]) > 1 and box["is_default"] else ""
        )
        # The incoming server says which service it is; the outgoing one and
        # the way it signs in are in its tooltip.
        chips = [
            _server_chip("server", box["imap"].split(" ")[0].rsplit(":", 1)[0],
                         f"IMAP {box['imap']} · SMTP {box['smtp']} · {box['auth']}"),
        ]
        if extra:
            chips.append(_server_chip("at-sign", f"+{len(extra)}",
                                      tr("Sends as {addresses}", addresses=", ".join(sends_as))))
        if box.get("sieve"):
            chips.append(_server_chip("filter", tr("Filters"),
                                      tr("Filters: {server}", server=box["sieve"])))
        if box.get("rules"):
            chips.append(_server_chip("list-filter", tr("Rules"), tr("Rules in the gateway")))
        if box.get("index"):
            chips.append(_server_chip("database", tr("Indexed"), box["index"]))
        badges = default + access_badge(box["read_only"], box.get("drafts_only", False))
        rows.append(_held_row("mail", cid, box["account_id"], box["address"], badges, chips))
    return "".join(rows)


def _calendar_rows(connection: dict[str, Any]) -> str:
    cid = connection["connection_id"]
    calendars = connection.get("calendars", [])
    rows = []
    for calendar in calendars:
        host = re.sub(r"^https?://", "", calendar["url"] or "").split("/")[0]
        chips = [
            _server_chip("globe", host, f"CalDAV {calendar['url']}"),
            _server_chip("clock", calendar["timezone"], tr("Time zone")),
        ]
        if calendar.get("index"):
            chips.append(_server_chip("database", tr("Indexed"), calendar["index"]))
        default = (
            _badge(tr("Default"), "default")
            if len(calendars) > 1 and calendar.get("is_default") else ""
        )
        badges = default + calendar_badge(calendar["read_only"])
        rows.append(_held_row("calendar", cid, calendar["account_id"], calendar["address"],
                              badges, chips))
    return "".join(rows)


def _contacts_rows(connection: dict[str, Any]) -> str:
    cid = connection["connection_id"]
    rows = []
    for book in connection.get("contacts", []):
        host = re.sub(r"^https?://", "", book["url"] or "").split("/")[0]
        rows.append(_held_row(
            "contacts", cid, book["account_id"], book["address"], _badge(tr("Read only"), "read"),
            [_server_chip("globe", host, f"CardDAV {book['url']}")],
        ))
    return "".join(rows)


def share_badge(read_only: bool) -> str:
    """What the agent may do with a share, in words."""
    return _badge(tr("Read only"), "read") if read_only else _badge(tr("Can change files"), "write")


def _share_rows(connection: dict[str, Any]) -> str:
    cid = connection["connection_id"]
    return "".join(
        _held_row("share", cid, share["account_id"], share["label"], share_badge(share["read_only"]),
                  [_server_chip("globe" if share.get("protocol") == "webdav" else "server",
                                share["host"], share["address"])]
                  + ([_server_chip("database", tr("Indexed"), share["index"])]
                     if share.get("index") else []))
        for share in connection.get("shares", [])
    )


def feed_badge(read_only: bool) -> str:
    """What the agent may do with a FreshRSS account, in words."""
    return _badge(tr("Read only"), "read") if read_only else _badge(tr("Can mark articles and add feeds"), "write")


def _feed_rows(connection: dict[str, Any]) -> str:
    cid = connection["connection_id"]
    return "".join(
        _held_row("feed", cid, feed["account_id"], feed["label"], feed_badge(feed["read_only"]),
                  [_server_chip("globe", re.sub(r"^https?://", "", feed["url"]).split("/")[0],
                                f"FreshRSS {feed['url']}")]
                  + ([_server_chip("database", tr("Indexed"), feed["index"])]
                     if feed.get("index") else []))
        for feed in connection.get("feeds", [])
    )


def _connector_pane(connection: dict[str, Any]) -> str:
    """One connector: what it holds, whether its agent uses it, and what can
    be done with it."""
    activity = connection.get("activity") or {}
    series = activity.get("series") or []
    connection_id = esc(connection["connection_id"])
    name = connection["label"] or tr("Connector")
    adds = (
        (f"/connections/{connection_id}", "mail", tr("Add a mailbox"), tr("Mailbox")),
        (f"/connections/{connection_id}/calendar", "calendar", tr("Add a calendar"), tr("Calendar")),
        (f"/connections/{connection_id}/contacts", "book-user", tr("Add an address book"),
         tr("Address book")),
    )
    adds += ((f"/connections/{connection_id}/shares", "hard-drive", tr("Add a share"),
              tr("Share")),
             (f"/connections/{connection_id}/feeds", "rss", tr("Add FreshRSS"), "FreshRSS"))
    rows = (_mailbox_rows(connection) + _calendar_rows(connection) + _contacts_rows(connection)
            + _share_rows(connection) + _feed_rows(connection))
    if rows:
        add_menu = _pop(
            f'{icon("plus")}{tr("Add")}{icon("chevron-down")}', "btn small secondary",
            "".join(f'<a href="{href}">{icon(ico)}{label}</a>' for href, ico, label, _ in adds),
            label=tr("Add to this connector"), end=True,
        )
        held = f'<ul class="rows held-rows">{rows}</ul>'
    else:
        add_menu = ""
        picks = "".join(
            f'<a class="pick" href="{href}">{_ico(ico, "", "sm")}<span>{word}</span></a>'
            for href, ico, _label, word in adds
        )
        held = (
            f'<div class="empty-note">{_ico("unplug", "warn", "sm")}<span>'
            f'{tr("Nothing attached yet: an agent can do nothing with it.")}</span></div>'
            f'<div class="picks">{picks}</div>'
        )
    can_send = connection.get("can_send", True)
    more_menu = _pop(
        f'{icon("ellipsis")}<span class="sr-only">{tr("More")}</span>', "icon-btn",
        f'<a href="/connections/{connection_id}/rename">{icon("pencil")}{tr("Rename")}</a>'
        + (
            f'<form method="post" action="/connections/{connection_id}/sending">'
            f'{_hidden({"allow": "0"})}'
            f'<button class="menu-item plain" data-busy="{tr("Saving")}">{icon("ban")}'
            f'{tr("Stop sending")}</button></form>'
            if can_send else ""
        )
        + f'<form method="get" action="/connections/remove">'
        f'{_hidden({"connection_id": connection["connection_id"]})}'
        f'<button class="menu-item">{icon("trash-2")}{tr("Delete connector")}</button></form>',
        label=tr("More"), end=True,
    )
    # The agent's calls: whether it uses this connector at all.
    spark = charts.sparkline(
        series,
        label=tr("{calls} calls over the last {days} days, {failed} of them failed or refused this week",
                 calls=num(sum(series)), days=num(len(series)),
                 failed=num(activity.get("errors_7d", 0))),
    )
    if activity.get("last_used"):
        used = esc(tr("Last used {when}", when=activity["last_used"]))
    elif rows:
        used = esc(tr("Never used")) + ". " + esc(tr("Paste its connection details into Claude."))
    else:
        used = esc(tr("Never used"))
    calls = (
        f'<section class="tile" aria-labelledby="calls-{connection_id}"><div class="tile-head">'
        f'<h2 id="calls-{connection_id}">'
        f'{esc(trn("Calls, last {count} day", "Calls, last {count} days", len(series)))}</h2>'
        f'<div class="tile-actions"><a class="more-link" href="/logs?connection_id={connection_id}">'
        f'{tr("Activity")}{icon("chevron-right")}</a></div></div>'
        f'<div class="big-spark">{spark}</div><p class="tile-note">{used}</p></section>'
    )
    # Sending is said only when it is off: then it is one click away.
    sending = "" if can_send else (
        f'<section class="tile send-off" aria-labelledby="send-{connection_id}">'
        f'<div class="tile-head">{_ico("ban", "warn", "sm")}'
        f'<h2 id="send-{connection_id}">{tr("Sending off")}</h2></div>'
        f'<p class="tile-note">{tr("None of its mailboxes sends, whatever its own setting.")}</p>'
        f'<form method="post" action="/connections/{connection_id}/sending">'
        f'{_hidden({"allow": "1"})}'
        f'<button class="small secondary" data-busy="{tr("Saving")}">{icon("send")}'
        f'{tr("Allow sending")}</button></form></section>'
    )
    masking = connection.get("masking", False)
    masked = (
        f'<section class="tile" aria-labelledby="mask-{connection_id}">'
        f'<div class="tile-head">{_ico("eye-off" if masking else "eye", "" if masking else "warn", "sm")}'
        f'<h2 id="mask-{connection_id}">{tr("Masking")}</h2>'
        f'{_badge(tr("Active"), "good") if masking else _badge(tr("Not active"), "idle")}</div>'
        f'<p class="tile-note">{tr("One-time codes, sign-in links, card numbers, IBAN")}</p>'
        f'<form method="post" action="/connections/{connection_id}/masking">'
        f'{_hidden({"on": "0" if masking else "1"})}'
        f'<button class="small secondary" data-busy="{tr("Saving")}">'
        f'{icon("eye" if masking else "eye-off")}{tr("Deactivate") if masking else tr("Activate")}'
        f"</button></form></section>"
    )
    return f"""
<a class="ws-up ws-up-list" href="/connectors">{icon("chevron-left")}<span>{tr("Connectors")}</span></a>
<div class="page-head"><h1>{_avatar(name, "lg")}{esc(name)}</h1>
  <div class="actions"><a class="btn" href="/connections/{connection_id}/credentials">{icon("key-round")}{tr("Connection details")}</a>{more_menu}</div></div>
<div class="ws-cols">
  <section class="tile" aria-labelledby="held-{connection_id}">
    <div class="tile-head"><h2 id="held-{connection_id}">{tr("Contents")}</h2><div class="tile-actions">{add_menu}</div></div>
    {held}
  </section>
  <div class="ws-side">{sending}{masked}{calls}</div>
</div>"""


def _pop(face: str, cls: str, items: str, *, label: str, end: bool = False) -> str:
    """A button that opens a short menu; it closes on a click elsewhere or Escape."""
    return (
        f'<details class="pop{" end" if end else ""}"><summary class="{cls}" title="{esc(label)}">'
        f'{face}</summary><div class="menu">{items}</div></details>'
    )


def rename_connector_page(connection: dict[str, Any], error: str = "") -> str:
    """Give a connector a new name; nothing else about it changes."""
    current = connection["label"] or tr("Connector")
    form = f"""{_notice(error, "error")}
<form method="post" action="/connections/{esc(connection['connection_id'])}/rename" class="name-form">
  <label class="sr-only" for="label">{tr('New name')}</label>
  <input id="label" name="label" required autocomplete="off" autofocus value="{esc(connection['label'])}">
  <button type="submit" data-busy="{tr('Renaming')}">{icon("check")}{tr("Rename")}</button>
</form>
<a class="btn secondary quiet" href="/connectors">{tr('Cancel')}</a>"""
    body = _focus(
        "pencil", tr("Rename {name}", name=current),
        tr("The agent keeps its access. Calls already logged keep the old name."), form,
    )
    return page(
        body, title=tr("Rename a connector"), email=connection.get("email", ""), current="connectors"
    )


WIZARD = ((N_("Name"), "tag"), (N_("Mailbox"), "mail"), (N_("Connect"), "key-round"))


def _stepper(current: int) -> str:
    """Where a new connector stands: three steps on a line that fills up."""
    items = []
    for number, (label, name) in enumerate(WIZARD, start=1):
        state = "done" if number < current else "now" if number == current else "next"
        mark = icon("check") if number < current else icon(name)
        aria = ' aria-current="step"' if number == current else ""
        items.append(
            f'<li class="step {state}"{aria}><span class="step-dot">{mark}</span>'
            f'<span class="step-label">{esc(tr(label))}</span></li>'
        )
    return (
        f'<nav class="stepper at-{current}" aria-label="'
        f'{esc(tr("New connector, step {step} of {steps}", step=current, steps=len(WIZARD)))}">'
        f'<span class="stepper-track" aria-hidden="true">'
        f'<span class="stepper-fill"></span></span><ol>{"".join(items)}</ol></nav>'
    )


def _new_connector_form(error: str = "", value: str = "") -> str:
    return f"""
  <form method="post" action="/connections/new" class="name-form">
    <label class="sr-only" for="label">{tr('Name')}</label>
    <input id="label" name="label" required autocomplete="off" autofocus
      placeholder="{tr('Claude on my laptop')}" value="{esc(value)}"{' aria-invalid="true"' if error else ""}>
    <button type="submit" data-busy="{tr('Creating')}">{tr("Continue")}{icon("arrow-right")}</button>
  </form>"""


def new_connector_page(email: str, error: str = "", value: str = "") -> str:
    """Step 1 of 3: name the connector."""
    body = f"""
{_stepper(1)}
<div class="wizard">
  <span class="orb tone-accent">{icon("plug")}</span>
  <h1>{tr('New connector')}</h1>
  <p class="hero-sub">{tr('One per agent, so you can cut one off without touching the others.')}</p>
  {_notice(error, "error")}
  {_new_connector_form(error, value)}
  <a class="btn secondary quiet" href="/connectors">{tr('Cancel')}</a>
</div>
"""
    return page(body, title=tr("New connector"), email=email, current="connectors")


def connectors_page(
    email: str,
    connections: list[dict[str, Any]],
    error: str = "",
    notice: str = "",
    *,
    open_registration: bool = False,
    selected: str = "",
) -> str:
    """The connectors and what each holds, one of them open: ``selected``,
    else the newest (``index``, where a small screen shows the list alone)."""
    notices = _notice(error, "error") + _notice(notice, "ok")
    if not connections:
        body = f"""
<div class="hero">
  <div><h1>{tr('Connectors')}</h1></div>
  <a class="btn" href="/connectors/new">{icon("plus")}{tr("New connector")}</a>
</div>
{notices}
<div class="cards">{_tile(_empty("plug", tr("No connector yet. Create one for each agent.")))}<a class="tile add-tile" href="/connectors/new">{_ico("plus")}<span>{tr('New connector')}</span></a></div>
"""
        return page(body, title=tr("Connectors"), wide=True, email=email, current="connectors")
    shown = next((c for c in connections if c["connection_id"] == selected), connections[0])
    title = shown["label"] or tr("Connector") if selected else tr("Connectors")
    body = notices + _workspace(_connector_pane(shown), shown["connection_id"], index=not selected)
    return page(body, title=title, wide=True, email=email, current="connectors")


# ---------------------------------------------------------------------------
# Home: the dashboard
# ---------------------------------------------------------------------------


def connector_health(connection: dict[str, Any]) -> tuple[str, str, str]:
    """``(label, badge kind, what to do)`` for one connector, in words."""
    activity = connection.get("activity") or {}
    attached = (
        connection.get("accounts") or connection.get("calendars") or connection.get("contacts")
        or connection.get("shares") or connection.get("feeds")
    )
    if not attached:
        return (tr("Not finished"), "attn",
                tr("Attach a mailbox, a calendar or an address book to it."))
    if not activity.get("last_used"):
        return (
            tr("Waiting for the agent"),
            "idle",
            tr("Paste its connection details into Claude."),
        )
    if not activity.get("calls_7d"):
        return tr("Idle"), "idle", tr("No call in the last 7 days.")
    return tr("Working"), "good", ""


def _kpi(label: str, value: str, note: str = "", *, alert: bool = False, name: str = "",
         extra: str = "") -> str:
    """One figure: its caption, the figure, and what it compares to.

    ``alert`` turns it red, for a figure that says something failed, with its
    icon ``name``; ``extra`` is markup under it, a bar for instance.
    """
    note_html = f'<dd class="figure-note">{esc(note)}</dd>' if note else ""
    if extra:
        note_html += f'<dd class="figure-extra">{extra}</dd>'
    mark = _ico(name, "bad", "sm") if name and alert else ""
    return (
        f'<div class="figure{" figure-alert" if alert else ""}"><dt>{mark}{esc(label)}</dt>'
        f'<dd class="figure-value">{esc(value)}</dd>'
        f"{note_html}</div>"
    )


def _stat(name: str, label: str, value: str, foot: str = "", *, raw: bool = False,
          span: str = "span-3", tone: str = "") -> str:
    """A figure tile: its caption, the figure, then ``foot`` (markup). The
    icon ``name`` shows only with a tone that needs attention."""
    shown = value if raw else esc(value)
    foot_html = f'<div class="stat-foot">{foot}</div>' if foot else ""
    mark = _ico(name, tone, "sm") if tone in _ALERT else ""
    return (
        f'<div class="tile stat {span}"><div class="stat-top">{mark}'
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
        (("feed", "article", "mark_all_read"), "rss"),
        (("save_attachment",), "paperclip"),
        (("delete_file",), "trash-2"),
        (("put_file", "get_file", "list_files", "find_files", "move_file", "make_folder"),
         "file"),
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
        return tr("now")
    if seconds < 3600:
        return tr("{n} min", n=num(seconds // 60))
    if seconds < 86400:
        return tr("{n} h", n=num(seconds // 3600))
    return tr("{n} d", n=num(seconds // 86400))


def _outcome_dot(status: str) -> str:
    """How a call ended, as a dot with its word for screen readers and hover."""
    text, tone = {"ok": (tr("Succeeded"), "good"), "denied": (tr("Refused"), "warn")}.get(
        status, (tr("Failed"), "bad")
    )
    return f'<span class="dot tone-{tone}" role="img" aria-label="{esc(text)}" title="{esc(text)}"></span>'


def _empty(name: str, text: str) -> str:
    """An empty tile: an icon, and what would be there."""
    return f'<div class="empty">{_ico(name)}<span>{esc(text)}</span></div>'


def _outcome_badge(status: str) -> str:
    text, kind = {
        "ok": (N_("Succeeded"), "good"),
        "denied": (N_("Refused"), "attn"),
    }.get(status, (N_("Failed"), "bad"))
    return _badge(tr(text), kind)


SERVICE_KINDS = {
    "imap": (N_("Incoming mail"), "inbox"),
    "smtp": (N_("Outgoing mail"), "send"),
    "caldav": (N_("Calendar"), "calendar"),
    "carddav": (N_("Contacts"), "book-user"),
    "smb": (N_("Share"), "hard-drive"),
    "freshrss": ("FreshRSS", "rss"),
}


def _outage_tile(down: list[dict[str, Any]], now: float) -> str:
    """The servers that do not answer: which, for whom, why, since when."""
    rows = "".join(
        f"""<li>{_ico(SERVICE_KINDS.get(row["kind"], ("", "server"))[1], "bad", "sm")}
  <div class="row-main"><span class="row-title">{esc(row["host"])}</span>
  <span class="row-sub">{esc(tr("{kind} of {address}", kind=tr(SERVICE_KINDS.get(row["kind"], (N_("Server"), ""))[0]), address=row["address"]))}</span>
  <span class="row-note">{esc(row["problem"])}</span></div>
  <div class="row-end"><span class="mini" title="{esc(tr("Not answering since {when}", when=_utc(row["down_since"])))}">{icon("clock")}{esc(_short_age(row["down_since"], now))}</span>
  {_icon_link(row["edit"], "pencil", tr("Edit settings"))}</div></li>"""
        for row in down
    )
    return (
        '<div class="bento">'
        + _tile(f'<ul class="rows">{rows}</ul>', title=tr("Not answering"), name="server-off",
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
    zone: str = "",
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
                ("tag", tr("Name a connector"), tr("One per agent.")),
                ("mail", tr("Attach a mailbox"), tr("Or a calendar, or an address book.")),
                ("key-round", tr("Paste it into Claude"), tr("Every call then shows up here.")),
            )
        )
        body = f"""
{_notice(notice, "ok")}
<div class="wizard">
  <span class="orb tone-accent">{_mark()}</span>
  <h1>{tr('Getting started')}</h1>
  <p class="hero-sub">{tr('Within the limits you set, with a record of every call.')}</p>
  <ol class="intro-steps">{steps}</ol>
  <a class="btn big" href="/connectors/new">{icon("plus")}{tr("Create a connector")}</a>
</div>"""
        return page(body, title=tr("Dashboard"), wide=True, email=email, current="home")

    o = overview
    healths = [(c, *connector_health(c)) for c in connections]
    troubled = [item for item in healths if item[2] in ("attn", "bad")]

    tabs = ""
    if figures and (figures["mailboxes"] or figures["calendars"] or figures.get("shares")
                    or figures.get("feed_accounts")):
        def tab(key: str, label: str, href: str, name: str) -> str:
            mark = ' aria-current="page"' if key == view else ""
            return f'<a href="{href}"{mark}>{icon(name)}{esc(label)}</a>'

        tabs = (
            f'<nav class="tabs" aria-label="{tr("Dashboard")}">'
            + tab("", tr("Overview"), "/", "layout-dashboard")
            + (tab("mail", tr("Mail"), "/?view=mail", "mail") if figures["mailboxes"] else "")
            + (tab("calendars", tr("Calendars"), "/?view=calendars", "calendar")
               if figures["calendars"] else "")
            + (tab("files", tr("Files"), "/?view=files", "folder") if figures.get("shares") else "")
            + (tab("articles", tr("Articles"), "/?view=articles", "rss")
               if figures.get("feed_accounts") else "")
            + "</nav>"
        )
    poll = (
        '<p class="status status-busy" role="status" data-poll="/stats/pending">'
        + (tr("Reading your shares.") if view == "files"
           else tr("Reading FreshRSS.") if view == "articles"
           else tr("Reading your mailboxes and calendars."))
        + "</p>"
        if figures and figures["pending"]
        else ""
    )
    if figures and view == "mail" and figures["mailboxes"]:
        body = f"{poll}{_mail_view(figures, now=now, zone=zone, tabs=tabs)}"
        return page(body, title=tr("Mail"), wide=True, email=email, current="home")
    if figures and view == "calendars" and figures["calendars"]:
        body = f"{poll}{_calendar_view(figures, now=now, tabs=tabs)}"
        return page(body, title=tr("Calendars"), wide=True, email=email, current="home")
    if figures and view == "files" and figures.get("shares"):
        body = f"{poll}{_files_view(figures, overview, now=now, tabs=tabs)}"
        return page(body, title=tr("Files"), wide=True, email=email, current="home")
    if figures and view == "articles" and figures.get("feed_accounts"):
        body = f"{poll}{_articles_view(figures, overview, now=now, tabs=tabs)}"
        return page(body, title=tr("Articles"), wide=True, email=email, current="home")

    # --- what does not work, and only that: a server that does not answer,
    # a connector left half made, sign-up open to anyone. When all is well
    # the page says nothing about it. Failed calls are in the activity log.
    servers = (services or {}).get("services") or []
    down = [row for row in servers if row["ok"] is False]
    outage = _outage_tile(down, now) if down else ""
    attention = []
    for connection, _label, kind, hint in troubled:
        if kind not in ("attn", "bad"):
            continue
        attention.append(
            f'<li>{_ico("triangle-alert" if kind == "attn" else "circle-x", _TONES.get(kind, "warn"), "sm")}'
            f'<div class="row-main"><a class="row-title" href="/connections/{esc(connection["connection_id"])}">'
            f"{esc(connection['label'] or tr('Connector'))}</a>"
            f'<span class="row-sub">{esc(hint)}</span></div></li>'
        )
    if open_registration:
        attention.append(
            f'<li>{_ico("users", "warn", "sm")}<div class="row-main"><span class="row-title">'
            f'{tr("Open sign-up")}</span><span class="row-sub">'
            + tr("Anyone can create an account: set {code} or turn {open} off.",
                 code="<code>MAIL_ONBOARD_CODE</code>", open="<code>MAIL_OPEN_REGISTRATION</code>")
            + "</span></div></li>"
        )
    needs = (
        '<div class="bento">'
        + _tile(f'<ul class="rows">{"".join(attention)}</ul>', title=tr("Needs attention"),
                name="bell", tone="warn", span="span-12", ident="attention")
        + "</div>"
        if attention else ""
    )
    headline = f"""<div class="hero">
  <div><h1>{tr("Dashboard")}</h1></div>
  {tabs}
</div>"""

    # --- what asks for the user: unread mail, invitations, late tasks; and
    # what the agents changed this week.
    calendar = figures["calendar"] if figures and figures["calendars"] else None
    todo = _open_tasks(calendar, now) if calendar is not None else []
    late = [task for task in todo if task["late"]]
    tiles = []
    if figures and figures["mailboxes"]:
        unread = (
            _number(figures["unseen"]) if figures["total"] is not None
            else tr("Counting") if figures["reading"] else tr("Failed")
        )
        tiles.append(_stat_link("/?view=mail", tr("Unread"), unread,
                                esc(tr("in the inboxes"))))
    if calendar is not None:
        invited = [item for item in calendar.coming if item.invitation and item.start > now]
        tiles.append(_stat_link(
            "/?view=calendars", tr("Invitations"), _number(calendar.invitations),
            esc(", ".join(item.summary or tr("No title") for item in invited[:2])),
        ))
        tiles.append(_stat_link(
            "#agenda", tr("Overdue tasks"), _number(len(late)),
            esc(", ".join(task["summary"] or tr("No title") for task in late[:2])),
        ))
    tiles.append(_stat_link("/logs", tr("Actions"), _number(sum(o.change_counts.values())),
                            esc(_change_counts(o.change_counts))))
    span = {1: "span-12", 2: "span-6", 3: "span-4"}.get(len(tiles), "span-3")
    kpis = (
        '<div class="bento home-kpis">'
        + "".join(tile.replace('class="tile stat span-3', f'class="tile stat {span}', 1) for tile in tiles)
        + "</div>"
    )
    year = (
        _tile(_year_chart(figures, now), span="home-year")
        if figures and figures["mailboxes"] else ""
    )
    agenda = _agenda_tile(calendar, todo, now) if calendar is not None else ""
    changes = _changes_tile(o)
    summary = _summary_blocks(figures) if figures else ""
    body = f"""
{_notice(notice, "ok")}
{headline}
{outage}
{needs}
<div class="home">
  {kpis}
  {year}
  <div class="home-pair">{agenda}{changes}</div>
  {summary}
</div>
{poll}
"""
    return page(body, title=tr("Dashboard"), wide=True, email=email, current="home")


def _stat_link(href: str, label: str, value: str, foot: str = "") -> str:
    """A figure tile that leads to where the figure comes from (``foot`` is markup)."""
    foot_html = f'<div class="stat-foot"><span>{foot}</span></div>' if foot else ""
    return (
        f'<a class="tile stat span-3 stat-link" href="{esc(href)}"><div class="stat-top">{esc(label)}</div>'
        f'<div class="stat-value">{esc(value)}</div>{foot_html}</a>'
    )


# What the dashboard calls each kind of change (activity.CHANGES), as the
# label of a count: plural nouns, as column headings are.
_CHANGE_KINDS = {
    "sent": N_("Sent messages"), "drafts": N_("Drafts"), "moved": N_("Moves"),
    "deleted": N_("Deletions"), "marked": N_("Flag changes"), "folders": N_("Folders"),
    "unsubscribed": N_("Unsubscriptions"), "events": N_("Calendar changes"),
    "tasks": N_("Task changes"), "filters": N_("Filter changes"), "files": N_("Files"),
}


def _change_counts(counts: dict[str, int]) -> str:
    """The three kinds of change made most this week, with their counts."""
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:3]
    if not ranked:
        return tr("in 7 days")
    parts = []
    for kind, count in ranked:
        label = tr(_CHANGE_KINDS[kind])
        # A heading word inside a sentence: its first letter in lower case.
        parts.append(tr("{label} {count}", label=label[:1].lower() + label[1:], count=num(count)))
    return tr("in 7 days: {changes}", changes=", ".join(parts))


def _open_tasks(calendar: Any, now: float) -> list[dict[str, Any]]:
    """The open tasks, the late ones first: a task due on a day is late the
    day after, one due at a time once that time has passed."""
    import datetime as _dt

    today = _dt.date.fromtimestamp(now).isoformat()
    tasks = []
    for task in calendar.todo:
        # A day is compared as a day, a time as a time.
        late = task.due_day < today if task.due_day else task.due is not None and task.due < now
        tasks.append({"summary": task.summary, "due": task.due, "day": task.due_day,
                      "late": late, "list": task.task_list})
    return tasks


def _day(stamp: float) -> str:
    """A day, in the reader's time: today, tomorrow, a weekday, a date."""
    return f'<span data-ts="{esc(stamp)}" data-ts-part="relday">{esc(_utc(stamp)[:10])}</span>'


def _agenda_tile(calendar: Any, todo: list[dict[str, Any]], now: float) -> str:
    """The next events, then the open tasks."""
    rows = []
    for item in [item for item in calendar.coming if item.start > now][:6]:
        if item.all_day:
            hours = esc(tr("All day"))
        else:
            hours = f'<span data-ts="{esc(item.start)}" data-ts-part="time">{esc(_utc(item.start)[11:16])}</span>'
            if item.end:
                hours += f'\u2013<span data-ts="{esc(item.end)}" data-ts-part="time">{esc(_utc(item.end)[11:16])}</span>'
        mark = _badge(tr("To answer"), "attn") if item.invitation else ""
        rows.append(
            f'<li><span class="when"><span class="when-day">{_day(item.start)}</span>'
            f'<span class="when-time">{hours}</span></span>'
            f'<div class="row-main"><span class="row-title">{esc(item.summary or tr("No title"))}</span>'
            f'<span class="row-sub">{esc(item.calendar)}</span></div>'
            f'{f"<div class=row-end>{mark}</div>" if mark else ""}</li>'
        )
    events = (
        f'<ul class="rows agenda-rows">{"".join(rows)}</ul>' if rows
        else _empty("calendar", tr("No event in the next 3 months."))
    )
    tasks = ""
    if todo:
        items = []
        for task in todo[:5]:
            if task["due"] is None:
                due = esc(tr("No due date"))
            elif task["late"]:
                due = tr("Overdue, due {day}", day=_day(task["due"]))
            else:
                due = tr("Due {day}", day=_day(task["due"]))
            items.append(
                f'<li><div class="row-main"><span class="row-title">{esc(task["summary"] or tr("No title"))}</span>'
                f'<span class="row-sub{" late" if task["late"] else ""}">{due}</span></div></li>'
            )
        tasks = f'<h3 class="tile-sub">{tr("To do")}</h3><ul class="rows todo-rows">{"".join(items)}</ul>'
    return _tile(events + tasks, title=tr("Agenda"), span="home-agenda", ident="agenda",
                 more=(tr("All"), "/?view=calendars"))


def _change_sentence(entry: Any) -> str:
    """What one call changed, in words (markup): the log keeps recipients,
    subjects, folders and names, never a message's text."""
    args = entry.arguments or {}

    def quoted(name: str) -> str:
        return esc(str(args.get(name) or "").strip())

    count = len(args.get("uids") or [])
    # The log keeps the first 20 identifiers of a list.
    many = f"{num(count)}+" if count >= 20 else num(count)
    tool = entry.tool
    if tool == "send_message":
        if quoted("subject") and quoted("to"):
            return tr("Sent “{subject}” to {to}", subject=quoted("subject"), to=quoted("to"))
        return esc(tr("Sent a message"))
    if tool == "reply_message":
        return esc(tr("Replied to a message"))
    if tool == "forward_message":
        if quoted("to"):
            return tr("Forwarded a message to {to}", to=quoted("to"))
        return esc(tr("Forwarded a message"))
    if tool == "send_draft":
        return esc(tr("Sent a draft"))
    if tool == "save_draft":
        if quoted("subject"):
            return tr("Saved the draft “{subject}”", subject=quoted("subject"))
        return esc(tr("Saved a draft"))
    if tool == "update_draft":
        return esc(tr("Changed a draft"))
    if tool == "edit_message":
        return esc(tr("Edited a message"))
    if tool == "move_messages":
        return trn("Moved {count} message to {folder}", "Moved {count} messages to {folder}",
                   count, count=many, folder=quoted("destination"))
    if tool == "delete_messages":
        return trn("Deleted {count} message", "Deleted {count} messages", count, count=many)
    if tool == "mark_messages":
        return trn("Changed the flags of {count} message", "Changed the flags of {count} messages",
                   count, count=many)
    if tool == "create_folder":
        return tr("Created the folder {folder}", folder=quoted("name"))
    if tool == "delete_folder":
        return tr("Deleted the folder {folder}", folder=quoted("name"))
    if tool == "unsubscribe":
        return esc(tr("Asked to unsubscribe from a mailing list"))
    if tool == "create_event":
        return tr("Created the event “{summary}”", summary=quoted("summary"))
    if tool == "update_event":
        return esc(tr("Changed an event"))
    if tool == "delete_event":
        return esc(tr("Deleted an event"))
    if tool == "respond_to_event":
        return esc(tr("Answered an invitation"))
    if tool == "create_task":
        return tr("Created the task “{summary}”", summary=quoted("summary"))
    if tool == "update_task":
        return esc(tr("Changed a task"))
    if tool == "complete_task":
        return esc(tr("Reopened a task") if args.get("done") is False else tr("Completed a task"))
    if tool == "delete_task":
        return esc(tr("Deleted a task"))
    if tool == "set_filter":
        return tr("Changed the server filter {name}", name=quoted("name"))
    if tool == "delete_filter":
        return tr("Deleted the server filter {name}", name=quoted("name"))
    if tool == "set_rules":
        return esc(tr("Changed the gateway rules"))
    if tool == "put_file":
        if args.get("replace"):
            return tr("Replaced the file {path}", path=quoted("path"))
        return tr("Saved the file {path}", path=quoted("path"))
    if tool == "make_folder":
        return tr("Created the folder {folder}", folder=quoted("path"))
    if tool == "move_file":
        return tr("Moved {path} to {to}", path=quoted("path"), to=quoted("to") or "/")
    if tool == "delete_file":
        return tr("Deleted {path}", path=quoted("path"))
    if tool == "save_attachment":
        return tr("Saved an attachment in {folder}", folder=quoted("path") or "/")
    return f"<code>{esc(tool)}</code>"


def _changes_tile(o: Any) -> str:
    """What the agents changed in the last 7 days, the latest first."""
    rows = "".join(
        f"""<li>{_ico(_tool_icon(entry.tool), "", "sm")}
  <div class="row-main"><span class="row-title">{_change_sentence(entry)}</span>
  <span class="row-sub">{esc(entry.account or entry.connection_label or "")}</span></div>
  <div class="row-end"><span data-ts="{esc(entry.ts)}" data-ts-part="relday-time">{esc(_utc(entry.ts))}</span></div></li>"""
        for entry in o.changes
    )
    listed = (
        f'<ul class="rows change-rows">{rows}</ul>' if rows
        else _empty("circle-check", tr("The agents changed nothing this week."))
    )
    reads = (
        f'<p class="tile-note">{esc(tr("Reads and searches this week: {count}. They changed nothing.", count=num(o.reads_7d)))}</p>'
        if o.reads_7d else ""
    )
    return _tile(listed + reads, title=tr("Changes"), span="home-changes",
                 ident="changes", more=(tr("Activity"), "/logs"))


def _year_chart(figures: dict[str, Any], now: float) -> str:
    """The mail of every mailbox day by day over the last year, by the date of
    each message: the first thing under the key figures of the overview."""
    import datetime as _dt

    title = tr("Mail activity")
    days = figures["days"]
    if days is None:
        return _empty_chart(
            title,
            tr("Reading the date of every message.") if figures["reading"]
            else tr("The dates of the messages could not be read."),
        )
    chart = charts.year_heatmap(days, _dt.date.fromtimestamp(now), title=title)
    if figures["days_missing"]:
        chart += (
            f'<p class="chart-note">{esc(trn("{count} mailbox not read yet.", "{count} mailboxes not read yet.", figures["days_missing"]))}</p>'
        )
    return chart


def _mail_kpis(figures: dict[str, Any]) -> str:
    recent = figures["recent"]
    if figures["total"] is None:
        state = (
            tr("Counting your mailboxes on their servers.")
            if figures["reading"]
            else tr("Your mailboxes could not be read. Each mailbox page says why.")
        )
        return _kpi(tr("Messages"), tr("Counting") if figures["reading"] else tr("Failed"), state,
                    name="mails")
    return "".join([
        _kpi(tr("Messages"), _number(figures["total"]),
             trn("in {count} mailbox", "in {count} mailboxes", figures["counted"])
             + (", " + trn("{count} not read", "{count} not read", figures["failed"])
                if figures["failed"] else ""), name="mails"),
        _kpi(tr("Unread"), _number(figures["unseen"]),
             tr("of {count} in the inboxes", count=_number(figures["inbox"])), name="mail"),
        _kpi(tr("Received in 30 days"),
             _number(recent.total_received) if recent else tr("Not read yet"),
             trn("{count} sent", "{count} sent", recent.total_sent)
             if recent and recent.has_sent else "",
             name="inbox"),
        _kpi(tr("Spam in 30 days"),
             pct(recent.spam_share)
             if recent and recent.spam_share is not None else tr("None"),
             trn("{count} message", "{count} messages", recent.total_spam)
             if recent and recent.has_junk else "",
             name="shield-alert"),
    ])


def _reading_kpis(recent: Any) -> list[str]:
    """How much of the mail of the last 30 days was read and answered: two
    key figures with their bar, beside the mail received."""
    if recent is None or not recent.total_received:
        return []
    got = recent.total_received
    return [
        _kpi(tr("Read"), _share(recent.read, got), extra=_pct_level(recent.read, got)),
        _kpi(tr("Answered"), _share(recent.answered, got), extra=_pct_level(recent.answered, got)),
    ]


def _themes_chart(figures: dict[str, Any]) -> str:
    """The themes of all the mail received, found by meaning, as a cloud."""
    import datetime as _dt

    from mail_mcp import themes

    title = tr("Themes")
    sub = tr("Received mail")
    found = figures.get("themes")
    named = (
        [(label, count) for label, count in zip(found.labels, found.counts, strict=True)
         if label != "Other"]
        if found is not None
        else []
    )
    if not figures.get("themes_wanted"):
        message = tr(
            "Turn on \u201cNatural-language search\u201d in a mailbox's settings "
            "to see the themes of its mail."
        )
    elif found is None:
        message = tr("Grouping your mail by theme.")
    elif found.reason == "failed":
        message = tr("The themes could not be found. The server log says why.")
    elif not named and figures.get("themes_reading"):
        message = tr("The natural-language search is still reading your mail.")
    elif not found.labels:
        message = tr("Too few messages: {count}, {needed} needed.",
                     count=_number(found.messages), needed=num(themes.MIN_MESSAGES))
    elif not named:
        message = tr("No theme stands out in the subjects of your mail.")
    else:
        if found.first is not None:
            first = _dt.date.fromtimestamp(found.first)
            sub = trn("{count} message received since {month}",
                      "{count} messages received since {month}", found.messages,
                      month=i18n.month_year(first.month, first.year))
        else:
            sub = trn("{count} message received", "{count} messages received", found.messages)
        if figures.get("themes_reading"):
            sub += ". " + tr("Older mail is still being read")
        elif figures.get("themes_naming"):
            sub += ". " + tr("Naming more themes")
        return charts.theme_cloud(
            [label for label, _ in named], [count for _, count in named],
            title=title, sub=sub, total=found.messages,
        ) + _edit_themes()
    return _empty_chart(title, message, sub) + (
        _edit_themes() if figures.get("themes_wanted") else ""
    )


def _edit_themes() -> str:
    return f'<p class="legend"><a href="/themes">{tr("Edit the themes")}</a></p>'


def themes_page(email: str, text: str, *, custom: bool, notice: str = "") -> str:
    """The list of themes a person's mail is sorted into first."""
    from mail_mcp import themes

    count = len(themes.parse_list(text))
    reset = (
        '<button type="submit" name="action" value="default" class="secondary" '
        f'data-busy="{tr("Restoring")}">{tr("Use the default list")}</button>'
        if custom
        else ""
    )
    body = f"""
{_header(tr("Themes"), _chip(num(count), "tag", title=tr("Themes listed")), trail=[(tr("Home"), "/")], name="tag")}
{_notice(notice, "ok")}
<form method="post" action="/themes">
  <div class="sheet">
    <label class="field" for="themes">{_named(tr("One theme a line"), tr("Name : words that describe it. The groups that fit none get a name of their own."))}
      <textarea id="themes" name="themes" rows="22" spellcheck="false">{esc(text)}</textarea>
    </label>
  </div>
  <div class="form-foot">
    <div class="actions">
      <button type="submit" name="action" value="save" data-busy="{tr('Saving')}">{tr('Save')}</button>
      {reset}
      <a class="btn secondary" href="/">{tr('Cancel')}</a>
    </div>
  </div>
</form>
"""
    return page(body, title=tr("Themes"), email=email, current="home")


def _summary_blocks(figures: dict[str, Any]) -> str:
    """The themes of the mail, under the overview. The figures of the mail and
    of the calendars are in their own views, one tab away: not twice."""
    if figures["mailboxes"]:
        return f'<div class="panel home-themes">{_themes_chart(figures)}</div>'
    return ""


def _view_head(title: str, name: str, sub: str, tabs: str) -> str:
    """The head of a dashboard view: its title, the tabs (``name``, an icon,
    is no longer drawn: the title says it)."""
    under = f'<p class="hero-sub">{sub}</p>' if sub else ""
    return (
        f'<div class="hero">'
        f'<div><h1>{esc(title)}</h1>{under}</div>{tabs}</div>'
    )


def _mail_view(figures: dict[str, Any], *, now: float, zone: str, tabs: str = "") -> str:
    """Every mailbox of the user, added up."""
    recent = figures["recent"]
    curve = _growth_chart(
        figures["days"], now, title=tr("Messages"),
        waiting=tr("Reading the date of every message. The curve shows once they are in.")
        if figures["reading"] else tr("The dates of the messages could not be read."),
    )
    if figures["days"] is not None and figures["days_missing"]:
        curve += (
            f'<p class="chart-note">{esc(trn("{count} mailbox not read yet.", "{count} mailboxes not read yet.", figures["days_missing"]))}</p>'
        )
    blocks = mail_blocks(
        recent, junk=figures["junk"], junk_unseen=figures["junk_unseen"], people=True,
        zone=zone, curve=curve, index=figures["index"], senders=figures["senders"],
        totals=figures.get("totals"),
        state=tr("Reading the last 30 days of your mailboxes.") if figures["reading"]
        else tr("The last 30 days of your mailboxes could not be read."),
        received=figures.get("received"),
        period_form=received_period_form(
            "/", {"view": "mail"}, figures.get("received_key", "30d")
        ) if figures.get("index") else "",
    )
    boxes = figures.get("boxes") or []
    links = "".join(
        f'<a class="chip" href="/mailboxes/stats?connection_id={esc(cid)}&amp;account_id={esc(aid)}">'
        f"{_avatar(address, 'sm')}{esc(address)}</a>"
        for address, cid, aid in boxes
    )
    lead = f'<nav class="chips boxes" aria-label="{tr("Your mailboxes")}">{links}</nav>' if boxes else ""
    jump = _jump([(label, ident) for ident, label, _ in blocks]) if len(blocks) > 2 else ""
    return (
        f'{_view_head(tr("Mail"), "mail", "" if boxes else esc(trn("{count} mailbox", "{count} mailboxes", 0)), tabs)}'
        f'{lead}<dl class="figures" aria-label="{tr("Key figures")}">{_mail_kpis(figures)}'
        f'{"".join(_reading_kpis(figures["recent"]) if figures["total"] is not None else [])}</dl>'
        f'{jump}{_parts(blocks)}'
    )


def _calendar_view(figures: dict[str, Any], *, now: float, tabs: str = "") -> str:
    """Every calendar account of the user, added up."""
    stats = figures["calendar"]
    failed = figures["calendars_failed"]
    if stats is None:
        state = (
            tr("Reading your calendars on their servers.") if figures["reading"]
            else tr("Your calendars could not be read: {names}.", names=", ".join(failed))
            if failed else tr("Your calendars have not been read yet.")
        )
        content = _empty("calendar", state)
    else:
        warning = (
            _notice(tr("Could not be read: {names}.", names=", ".join(failed)), "warn")
            if failed else ""
        )
        content = (
            f'<dl class="figures" aria-label="{tr("Key figures")}">{calendar_figures(stats)}</dl>'
            + warning + calendar_panels(stats, now=now)
        )
    sub = esc(trn("{count} calendar account", "{count} calendar accounts", figures["calendars"]))
    return f'{_view_head(tr("Calendars"), "calendar", sub, tabs)}{content}'


def _files_view(figures: dict[str, Any], overview: Any, *, now: float, tabs: str = "") -> str:
    """Every file share of the user, added up."""
    stats = figures["files"]
    failed = figures["shares_failed"]
    sub = esc(trn("{count} share", "{count} shares", figures["shares"]))
    head = _view_head(tr("Files"), "folder", sub, tabs)
    if stats is None:
        state = (
            tr("Reading your shares.") if figures["shares_reading"] or not failed
            else tr("Could not be read: {names}.", names=", ".join(failed))
        )
        return head + _empty("folder", state)
    warning = (
        _notice(tr("Could not be read: {names}.", names=", ".join(failed)), "warn")
        if failed else ""
    )
    return (
        f'{head}<dl class="figures" aria-label="{tr("Key figures")}">'
        f"{share_figures(stats, now=now)}</dl>{warning}"
        + share_panels(stats, now=now, tools=overview.tools if overview is not None else [])
    )


def _articles_view(
    figures: dict[str, Any], overview: Any, *, now: float, tabs: str = ""
) -> str:
    """Every FreshRSS account of the user, added up."""
    import time as _time

    stats = figures["news"]
    failed = figures["feeds_failed"]
    head = _view_head(tr("Articles"), "rss", "", tabs)
    if stats is None:
        state = (
            tr("Reading FreshRSS.") if figures["feeds_reading"] or not failed
            else tr("Could not be read: {names}.", names=", ".join(failed))
        )
        return head + _empty("rss", state)
    warning = (
        _notice(tr("Could not be read: {names}.", names=", ".join(failed)), "warn")
        if failed else ""
    )
    return (
        f'{head}<dl class="figures" aria-label="{tr("Key figures")}">'
        f"{feed_figures(stats, now=now)}</dl>{warning}"
        + feed_panels(stats, now=now, tools=overview.tools if overview is not None else [],
                      feeds_read=overview.feeds_read if overview is not None else [],
                      zone=_time.strftime("%Z") or tr("the server's time zone"))
    )


def feed_figures(stats: Any, *, now: float) -> str:
    """The key figures of one FreshRSS account or of several."""
    categories = len([name for name in stats.categories if name])
    return "".join([
        _kpi(tr("Feeds"), _number(stats.feed_count),
             trn("{count} category", "{count} categories", categories), name="rss"),
        _kpi(tr("Articles"), _number(stats.articles),
             trn("{count} unread", "{count} unread", stats.unread), name="newspaper"),
        _kpi(tr("Favorites"), _number(stats.starred)),
        _kpi(tr("Received"), _number(stats.added_since(now - 29 * 86400)),
             tr("Last 30 days"), name="history"),
    ])


def _quiet_rows(feeds: list[Any], *, several: bool) -> str:
    """Feeds that brought nothing lately: the name, its category, its last article."""
    rows = []
    for feed in feeds:
        where = " / ".join(part for part in (feed.account if several else "", feed.category)
                           if part)
        end = (
            f'<span data-ts="{esc(feed.latest)}" data-ts-part="relday-time">'
            f"{esc(_utc(feed.latest))}</span>"
            if feed.latest else esc(tr("None"))
        )
        rows.append(
            f'<li><div class="row-main"><span class="row-title">{esc(feed.title)}</span>'
            f'<span class="row-sub">{esc(where)}</span></div>'
            f'<div class="row-end">{end}</div></li>'
        )
    return f'<ul class="rows file-rows">{"".join(rows)}</ul>'


def _change(share: float) -> str:
    """+35 %, \u221220 %: a change, with its sign (a minus sign, not a hyphen)."""
    return ("+" if share > 0 else "\u2212" if share < 0 else "") + pct(abs(share))


def _trend_rows(feeds: list[Any], *, several: bool) -> str:
    """Each feed's articles by week, and the last 4 weeks against the 4 before."""
    rows = []
    for feed in feeds:
        where = " / ".join(part for part in (feed.account if several else "", feed.category)
                           if part)
        change = feed.change
        spark = charts.sparkline(
            feed.weeks, label=f"{feed.title}: "
            + trn("{count} article", "{count} articles", sum(feed.weeks)),
        )
        said = (f'<span class="row-note tone-ink">{esc(_change(change))}</span>'
                if change is not None else "")
        rows.append(
            f'<li><div class="row-main"><span class="row-title">{esc(feed.title)}</span>'
            f'<span class="row-sub">{esc(where)}</span></div>'
            f'<div class="row-end">{spark}{said}</div></li>'
        )
    return f'<ul class="rows file-rows trend-rows">{"".join(rows)}</ul>'


def _share_ranking(rows: list[tuple[str, float, int]], *, title: str, sub: str,
                   empty: str, icon: str = "rss") -> str:
    """A ranking of shares: ``(name, share of 1, articles it is of)``."""
    return _ranked(
        [(name, round(share * 100)) for name, share, _ in rows], title=title, sub=sub,
        unit="%", empty=empty, shown=[pct(share) for _, share, _ in rows],
        notes=[trn("{count} article", "{count} articles", count) for _, _, count in rows],
        icons={name: icon for name, _, _ in rows}, top=100,
    )


def feed_panels(
    stats: Any, *, now: float, tools: list[tuple[str, int]],
    feeds_read: list[tuple[str, int]] | None = None, zone: str = "",
) -> str:
    """What one FreshRSS account or several hold: articles by day and by
    month, the busiest feeds, the unread ones, the read rate and trend of
    each feed, how long the unread ones have waited, the categories, the
    feeds gone quiet; from the index, publication times, authors, title
    words and excerpts; the articles the agents read and their tools."""
    import datetime as _dt
    from collections import Counter

    from mail_mcp import feedstats, mailstats, toolsets

    today = _dt.date.fromtimestamp(now)
    heat = charts.year_heatmap(dict(stats.days), today, title=tr("Activity"), unit="articles")
    column, points = _month_points(sorted(stats.months.items()))
    age = charts.column_chart(
        points, title=tr("Age"), value_name="Articles", unit="articles", column=column,
        label_every=1 if column == "Month" else None,
    )
    several = stats.accounts > 1
    names = {id(feed): (f"{feed.title} ({feed.account})" if several else feed.title)
             for feed in stats.feeds}
    busiest = sorted((feed for feed in stats.feeds if feed.recent),
                     key=lambda feed: (-feed.recent, feed.title.casefold()))[:8]
    by_feed = _ranked(
        [(names[id(feed)], feed.recent) for feed in busiest], title=tr("Feeds"),
        sub=tr("Last 30 days"), unit="articles", empty=tr("No article"),
        notes=[trn("{count} unread", "{count} unread", feed.unread) for feed in busiest],
        icons={names[id(feed)]: "rss" for feed in busiest},
    )
    waiting = sorted((feed for feed in stats.feeds if feed.unread),
                     key=lambda feed: (-feed.unread, feed.title.casefold()))[:8]
    unread = _ranked(
        [(names[id(feed)], feed.unread) for feed in waiting], title=tr("Unread"),
        unit="articles", empty=tr("No unread article"),
        icons={names[id(feed)]: "rss" for feed in waiting},
    )
    groups = mailstats.top(Counter({name or tr("No category"): count
                                    for name, count in stats.categories.items() if count}), 8)
    categories = _ranked(groups, title=tr("Categories"), unit="articles", empty="",
                         icons={name: "folder" for name, _ in groups})
    quiet = stats.quiet(now)
    silent = (
        f'<h3 class="panel-title">{tr("Inactive feeds")}</h3>'
        + _quiet_rows(quiet[:8], several=several)
        if quiet else ""
    )
    feed_tools = [(tool, count) for tool, count in tools
                  if toolsets.TOOLS.get(tool) == toolsets.FEEDS]
    feed_tools.sort(key=lambda item: (-item[1], item[0]))
    calls = _ranked(
        feed_tools, title=tr("Tools"), unit="calls", empty="",
        icons={tool: _tool_icon(tool) for tool, _ in feed_tools},
    ) if feed_tools else ""
    read = sorted((feed for feed in stats.feeds if feed.recent >= 3),
                  key=lambda feed: (feed.read_rate, -feed.recent, feed.title.casefold()))[:8]
    rates = _share_ranking(
        [(names[id(feed)], feed.read_rate, feed.recent) for feed in read],
        title=tr("Read rate"), sub=tr("Last 30 days"), empty=tr("No article"),
    )
    ages = [(tr(label), stats.unread_ages.get(key, 0)) for key, label in (
        ("day", N_("Less than a day")), ("week", N_("Less than a week")),
        ("month", N_("Less than a month")), ("older", N_("Older")),
    )]
    waited = _ranked(ages if any(count for _, count in ages) else [], title=tr("Unread age"),
                     unit="articles", empty=tr("No unread article"))
    moving = sorted((feed for feed in stats.feeds if sum(feed.weeks)),
                    key=lambda feed: (-sum(feed.weeks), feed.title.casefold()))[:8]
    trend = (
        f'<figure class="chart">{charts._caption(tr("Trend"), tr("Last 13 weeks"))}'
        f"{_trend_rows(moving, several=several)}</figure>"
        if moving else ""
    )
    index = stats.index
    hours = authors = excerpts = words = ""
    if index is not None:
        hours = charts.week_heatmap(
            index.hours, title=tr("Publication times"), unit="articles", zone=zone,
            sub=tr("Last 12 months, hours in {zone}", zone=zone),
        )
        people = mailstats.top(index.authors, 8)
        authors = _ranked(people, title=tr("Authors"), sub=tr("Last 90 days"),
                          unit="articles", empty=tr("No article"), faces=True)
        judged = [feed for feed in stats.feeds if feed.checked >= feedstats.EXCERPT_MIN]
        cut = sorted((feed for feed in judged if feed.cut),
                     key=lambda feed: (-feed.cut / feed.checked, feed.title.casefold()))[:8]
        excerpts = _share_ranking(
            [(names[id(feed)], feed.cut / feed.checked, feed.checked) for feed in cut],
            title=tr("Excerpts"), sub=tr("Last 90 days"),
            empty=tr("No excerpt") if judged else "",
        )
        common = [(key, count) for key, count in index.words.most_common(40) if count > 1]
        words = charts.theme_cloud(
            [index.spelled.get(key, key) for key, _ in common], [count for _, count in common],
            title=tr("Themes"), sub=tr("Last 90 days"), total=index.articles, unit="articles",
        )
    agent = _ranked(
        list((feeds_read or [])[:8]), title=tr("Read by the agent"), unit="articles", empty="",
        icons={name: "rss" for name, _ in (feeds_read or [])[:8]},
    )
    return _panels(
        _panel(heat, wide=True), _panel(age, wide=True),
        _panel(by_feed), _panel(unread),
        _panel(rates), _panel(waited),
        _panel(trend, wide=True),
        _panel(categories), _panel(silent),
        _panel(hours, wide=True),
        _panel(authors), _panel(excerpts),
        _panel(words, wide=True),
        _panel(agent), _panel(calls),
    )


def share_figures(stats: Any, *, now: float) -> str:
    """The key figures of one share or of several."""
    folders = trn("{count} folder", "{count} folders", stats.folders)
    if stats.unreadable:
        folders += ", " + trn("{count} not read", "{count} not read", stats.unreadable)
    total, free = stats.total_space, stats.free_space
    space = ""
    if total:
        used = total - free
        space = _kpi(
            tr("Free"), _size(free), tr("of {size}", size=_size(total)),
            extra=_pct_level(used, total, "warn" if free < total * 0.1 else ""),
        )
    return "".join([
        _kpi(tr("Files"), _number(stats.files), folders, name="files"),
        _kpi(tr("Size"), _size(stats.bytes), name="hard-drive"),
        space,
        _kpi(tr("Changes"), _number(stats.changed_since(now - 29 * 86400)),
             tr("Last 30 days"), name="history"),
    ])


def _file_rows(items: list[Any], *, now: float, when: bool) -> str:
    """Files in a list: the name, where it is, then its size or its date."""
    rows = []
    for item in items:
        folder, _, name = item.path.rpartition("/")
        where = f"{item.share}/{folder}" if folder else item.share
        end = (
            f'<span data-ts="{esc(item.modified)}" data-ts-part="relday-time">'
            f"{esc(_utc(item.modified))}</span>"
            if when else esc(_size(item.size))
        )
        rows.append(
            f'<li title="{esc(item.share)}/{esc(item.path)}">'
            f'<div class="row-main"><span class="row-title">{esc(name)}</span>'
            f'<span class="row-sub">{esc(where)}</span></div>'
            f'<div class="row-end">{end}</div></li>'
        )
    return f'<ul class="rows file-rows">{"".join(rows)}</ul>'


def share_panels(stats: Any, *, now: float, tools: list[tuple[str, int]]) -> str:
    """What one share or several hold: changes by day, age, kinds, folders,
    the largest and latest files, and what the agents asked of them."""
    import datetime as _dt

    from mail_mcp import mailstats, toolsets

    today = _dt.date.fromtimestamp(now)
    heat = charts.year_heatmap(dict(stats.days), today, title=tr("Activity"), unit="files")
    column, points = _month_points(sorted(stats.months.items()))
    age = charts.column_chart(
        points, title=tr("Age"), value_name="Files", unit="files", column=column,
        label_every=1 if column == "Month" else None,
    )
    kinds = sorted(stats.kinds.items(), key=lambda item: (-item[1][0], -item[1][1], item[0]))
    kind_icons = {tr(name): mark for name, mark in KIND_ICONS.items()}
    by_kind = _ranked(
        [(tr(kind), files) for kind, (files, _) in kinds], title=tr("Types"), unit="files",
        empty=tr("No file"), notes=[_size(size) for _, (_, size) in kinds], icons=kind_icons,
    )
    heaviest = mailstats.top(stats.folder_bytes, 8)
    folders = _ranked(
        heaviest, title=tr("Folders"), unit="bytes", empty="",
        shown=[_size(size) for _, size in heaviest],
        notes=[trn("{count} file", "{count} files", stats.folder_files.get(name, 0))
               for name, _ in heaviest],
        icons={name: "folder" for name, _ in heaviest},
    )
    largest = (
        f'<h3 class="panel-title">{tr("Largest files")}</h3>'
        + _file_rows(stats.largest, now=now, when=False)
        if stats.largest else ""
    )
    latest = (
        f'<h3 class="panel-title">{tr("Changes")}</h3>'
        + _file_rows(stats.latest, now=now, when=True)
        if stats.latest else ""
    )
    file_tools = [(tool, count) for tool, count in tools
                  if toolsets.TOOLS.get(tool) == toolsets.SHARES]
    file_tools.sort(key=lambda item: (-item[1], item[0]))
    calls = _ranked(
        file_tools, title=tr("Tools"), unit="calls", empty="",
        icons={tool: _tool_icon(tool) for tool, _ in file_tools},
    ) if file_tools else ""
    return _panels(
        _panel(heat, wide=True), _panel(age, wide=True),
        _panel(by_kind), _panel(folders),
        _panel(largest), _panel(latest),
        _panel(calls, wide=True),
    )


def _attached(connection: dict[str, Any]) -> str:
    parts = []
    if connection["accounts"]:
        parts.append(trn("{count} mailbox", "{count} mailboxes", len(connection["accounts"])))
    if connection.get("calendars"):
        parts.append(trn("{count} calendar", "{count} calendars", len(connection["calendars"])))
    return ", ".join(parts) or tr("Nothing attached")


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
        f'title="{tr("Copy")}">{icon("copy")}{icon("check")}<span class="sr-only">{esc(tr("Copy {label}", label=label))}</span>'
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
    redirects = ", ".join(connection.get("redirect_uris", [])) or tr("none configured")
    secret_tip = _tip(tr("Shown once. Your passkey shows it again. If it has leaked, issue a new "
                      "one: the agent then has to reconnect."))
    rows = (
        _copy_row("mcp-url", tr("MCP server URL"), connection["mcp_url"], "link")
        + _copy_row("client-id", tr("OAuth client ID"), connection["client_id"], "fingerprint")
    )
    if client_secret is None:
        rows += (
            f'<li class="copy-row">{_ico("lock", "", "sm")}<div class="row-main">'
            f'<span class="copy-label">{tr("OAuth client secret")}{secret_tip}</span>'
            f'<span class="muted">{tr("Hidden")}</span></div>'
            '<button class="small secondary" type="button" data-action="reveal-secret">'
            f'{icon("fingerprint")}{tr("Show")}</button></li>'
        )
    else:
        rows += _copy_row("client-secret", tr("OAuth client secret"), client_secret, "key-round",
                          extra=secret_tip)
    path = "".join(
        f'<span class="chip">{esc(tr(step))}</span>{icon("chevron-right") if i < 2 else ""}'
        for i, step in enumerate((N_("Settings"), N_("Connectors"), N_("Add custom connector")))
    )
    attached = (
        connection.get("accounts") or connection.get("calendars") or connection.get("contacts")
        or connection.get("shares") or connection.get("feeds")
    )
    if fresh:
        head = f"""{_stepper(3)}
<div class="wizard wizard-tight">
  <span class="orb tone-good">{icon("check")}</span>
  <h1>{tr('Paste it into Claude')}</h1>
  <p class="path">{path}</p>
</div>"""
        foot = (
            f'<a class="btn" href="/connectors/{connection_id}">{icon("check")}{tr("Done")}</a>'
            + ("" if attached else
               f'<a class="btn secondary" href="/connections/{connection_id}">{icon("plus")}'
               f'{tr("Add a mailbox")}</a>')
        )
    else:
        head = (
            _object_head(connection["connection_id"], connection["label"],
                         tr("Connection details"))
            + f'<p class="path">{path}</p>'
        )
        foot = (
            f'<form method="get" action="/connections/rotate">'
            f'{_hidden({"connection_id": connection["connection_id"]})}'
            f'<button class="secondary danger-text">{icon("refresh-cw")}{tr("New secret")}</button>'
            "</form>"
        )
    body = f"""
{head}
<section class="tile copy-tile">
  <ul class="rows">{rows}</ul>
  <p id="copy-status" class="status" role="status" aria-live="polite"></p>
</section>
<div class="form-foot"><div class="actions">{foot}
  {_tip(tr("Authorized redirect URLs: {urls}.", urls=redirects))}</div></div>
"""
    return page(
        body if fresh else _workspace(body, connection["connection_id"]),
        title=tr("{name} details", name=connection["label"] or tr("Connector")),
        email=connection.get("email", ""),
        wide=not fresh,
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
  <button class="danger-solid big" type="submit" data-busy="{tr('Working')}">{icon("trash-2")}{esc(confirm_label)}</button>
  <a class="btn secondary big" href="{esc(cancel)}">{tr('Cancel')}</a>
</form>"""
    return page(_focus("triangle-alert", question, detail, inner, tone="bad"), title=title,
                email=email)


def logout_page(email: str) -> str:
    """Signing out is a POST: this is where a plain link to it lands."""
    inner = f"""<form method="post" action="/logout" class="focus-actions">
  <button type="submit" class="big">{icon("log-out")}{tr("Sign out")}</button>
  <a class="btn secondary big" href="/">{tr('Stay signed in')}</a>
</form>"""
    return page(
        _focus("log-out", tr("Sign out?"),
               tr("Every browser signed in as {email} is signed out.",
                  email=USER_NAME.get() or email) if email
               else tr("Every browser signed in to this account is signed out."),
               inner),
        title=tr("Sign out"), email=email,
    )


def expired_page(reason: str) -> str:
    """A refused form post, with the way back."""
    why = _tip(tr("This happens when a page stayed open across a sign-in, or when another site "
               "tried to act on your behalf."))
    inner = f'<a class="btn big" href="/">{icon("layout-dashboard")}{tr("Back to the dashboard")}</a>'
    return page(
        _focus("refresh-cw", tr("Request refused"),
               esc(tr("Nothing was changed: {reason}. Reload the page and try again.",
                      reason=reason)) + " " + why,
               inner, tone="warn", raw_sub=True),
        title=tr("Request refused"),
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
    ("full", N_("Send and delete"), N_("Reads, sends, files and deletes, within the sending limits.")),
    ("drafts", N_("Drafts only"), N_("Writes drafts that you send yourself. Can file and delete.")),
    ("read", N_("Read only"), N_("Reads and searches. Never sends, moves or deletes.")),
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


def _access_choices(values: dict[str, Any] | None, *, connector_sends: bool = True) -> str:
    """The three accesses; with the connector's sending off, says so under
    them and offers to allow it (shown while "Send and delete" is chosen)."""
    chosen = mailbox_access(values)
    gate = ""
    if not connector_sends:
        allow = " checked" if (values or {}).get("allow_sending") else ""
        gate = (
            f'<div id="connector_sending" class="connector-gate"'
            f'{"" if chosen == "full" else " hidden"}>'
            f'<p class="inactive-note">{icon("ban")}'
            f'{tr("Sending off")}</p>'
            + _switch("allow_sending", tr("Allow sending"), checked=allow)
            + "</div>"
        )
    cards = "".join(
        f'<label class="check card" for="access_{value}">'
        f'<input type="radio" id="access_{value}" name="access" value="{value}"'
        f'{" checked" if value == chosen else ""}>'
        f'<span class="card-body">{_ico(_ACCESS_ICONS[value], "", "sm")}'
        f"<strong>{esc(tr(name))}</strong><small>{esc(tr(text))}</small></span></label>"
        for value, name, text in ACCESS_CHOICES
    )
    return f'<div class="choices">{cards}</div>{gate}'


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
    """One server: its host and port on one line, its security under them."""
    options = [(v, tr(t)) for v, t in choices or SECURITY_CHOICES]
    chosen = (values or {}).get(f"{prefix}_security") or security
    if chosen not in {v for v, _ in options}:
        chosen = options[0][0]  # as a list would have shown its first choice
    return f"""<fieldset class="server-group">
      <legend class="server-name">{icon(name)}{esc(title)}{_tip(tip) if tip else ""}</legend>
      <div class="server">
        <label class="field" for="{prefix}_host"><span class="sr-only">{esc(title)} </span>{tr('Server')}<input id="{prefix}_host" name="{prefix}_host"{" required" if required else ""}
          autocomplete="off" placeholder="{esc(placeholder)}" value="{_value(values, f'{prefix}_host')}"></label>
        <label class="field" for="{prefix}_port">{tr('Port')}<input id="{prefix}_port" name="{prefix}_port" type="number"
          min="1" max="65535" inputmode="numeric" value="{_value(values, f'{prefix}_port', port)}"></label>
        <div class="field field-choice"><span id="{prefix}_security_name">{tr('Security')}</span>
          {_segmented(f"{prefix}_security", "", options, chosen, ident=f"{prefix}_security", labelled_by=f"{prefix}_security_name")}</div>
      </div>
    </fieldset>"""


def _form_side(index: list[tuple[str, str]], actions: str) -> str:
    """The buttons of a long form, with the list of its sections: on a wide
    screen a column beside the form that stays in view, on a smaller one a
    bar at the bottom (the stylesheet). ``index`` is ``(id, title)``."""
    links = "".join(f'<a href="#{esc(ident)}">{esc(label)}</a>' for ident, label in index)
    nav = (f'<nav class="form-index" aria-label="{tr("On this page")}">{links}</nav>'
           if len(index) > 3 else "")
    return (f'<div class="form-side">{nav}<div class="form-foot"><div class="actions">'
            f"{actions}</div></div></div>")


def _section_form(index: list[tuple[str, str]], tiles: str, actions: str) -> str:
    """The inside of a setup form shown one section at a time: the list of
    its sections, then the sections and the buttons under them. The script
    shows the section picked in the list and hides the others; without it,
    every section shows and the list jumps to them. ``index`` is ``(id, title)``."""
    links = "".join(f'<a href="#{esc(ident)}">{esc(label)}</a>' for ident, label in index)
    return (
        f'<nav class="section-nav" aria-label="{tr("Sections")}">{links}</nav>'
        f'<div class="section-body"><div class="bento">{tiles}</div>'
        f'<div class="form-foot"><div class="actions">{actions}</div></div></div>'
    )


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
    title = tr("Edit a mailbox") if editing else tr("Add a mailbox")
    sends = mailbox_access(values) == "full"
    if editing:
        lost_password = ""
        action = "/mailboxes/update"
        ids = (
            f'<input type="hidden" id="connection_id" name="connection_id" '
            f'value="{esc(connection["connection_id"])}">'
            f'<input type="hidden" id="account_id" name="account_id" value="{esc(editing)}">'
        )
        secret_hint = f'<span class="hint">{tr("Leave empty to keep the current one.")}</span>'
        secret_required = ""
        submit = tr("Save changes")
        saved_note = tr(
            "Saved only once IMAP and SMTP have both answered with the new settings. "
            "The agent uses them from its next call."
        )
    else:
        lost_password = (
            _notice(tr("Your password was not kept, so type it again. Everything else is "
                    "as you left it."), "info")
            if error and values
            else ""
        )
        action = f"/connections/{connection['connection_id']}/mailboxes"
        ids = '<input type="hidden" name="wizard" value="1">' if wizard else ""
        secret_hint = ""
        secret_required = " required"
        submit = tr("Add mailbox")
        saved_note = tr(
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
      <label class="field" for="address">{tr('Email address')}
        <input id="address" name="address" type="email" required autocomplete="email"
          placeholder="{tr('you@example.com')}" value="{_value(values, 'address')}"></label>
      <button type="button" class="secondary" data-action="detect">{icon("sparkles")}{tr("Detect settings")}</button>
    </div>
    <div class="field">
      <label for="secret" id="secret_label"><span id="secret_label_text">{tr('Password')}</span>{_tip(tr("Most providers refuse your normal password here and want an app password: Gmail, iCloud, Fastmail and Yahoo all do."))}{secret_hint}</label>
      <input id="secret" name="secret" type="password"{secret_required} autocomplete="off">
    </div>
    <p id="provider_note" class="status" role="status"{"" if values and values.get("provider_note") else " hidden"}>
      {_value(values, "provider_note")}</p>
    <p id="probe" class="status" role="status" aria-live="polite"></p>"""

    servers = (
        _server_line("imap", tr("Incoming mail (IMAP)"), "inbox", values, port="993",
                     security="ssl", placeholder="imap.example.com")
        + _server_line("smtp", tr("Outgoing mail (SMTP)"), "send", values, port="587",
                       security="starttls", placeholder="smtp.example.com")
    )

    limits = f"""
    <div id="sending_limits" class="limits"{"" if sends else " data-inactive"}>
    <p id="sending_limits_note" class="inactive-note"{" hidden" if sends else ""}>{icon("info")}{tr("Applies once the agent can send.")}</p>
    <label class="field" for="allowed_recipients">{_named(tr("Allowed recipients"), tr("Addresses or domains (@example.com), separated by commas. Every recipient, Cc and Bcc included, must match one. Empty: anyone."))}
      <input id="allowed_recipients" name="allowed_recipients" autocomplete="off"
      placeholder="{tr('Anyone')}" value="{_value(values, 'allowed_recipients')}"></label>
    <div class="grid">
      <label class="field" for="send_limit_day">{_named(tr("Messages a day"), tr("0: no limit."))}<input id="send_limit_day" name="send_limit_day" type="number"
        min="0" inputmode="numeric" value="{_value(values, 'send_limit_day', '50')}"></label>
      <label class="field" for="send_limit_minute">{_named(tr("Messages a minute"), tr("0: no limit."))}<input id="send_limit_minute" name="send_limit_minute" type="number"
        min="0" inputmode="numeric" value="{_value(values, 'send_limit_minute', '5')}"></label>
    </div>
    </div>"""

    proposed = dlp.DEFAULT_ACTION if editing else dlp.NEW_MAILBOX_ACTION
    dlp_actions = [(action, tr(dlp.ACTION_LABELS[action])) for action in dlp.ACTIONS]
    guard = '<div class="grid">' + "".join(
        f'<label class="field" for="dlp_{category}">{esc(tr(dlp.LABELS[category]))}'
        f'<select id="dlp_{category}" name="dlp_{category}">'
        f'{_option_list(dlp_actions, str((values or {}).get(f"dlp_{category}") or proposed))}'
        "</select></label>"
        for category in dlp.CATEGORIES
    ) + "</div>"
    guard += (
        f'<label class="field" for="protected_folders">'
        f'{_named(tr("Protected folders"), tr("One a line. A folder covers its subfolders. The agent never reads them."))}'
        f'<textarea id="protected_folders" class="short" name="protected_folders" rows="3" '
        f'dir="auto" spellcheck="false" autocomplete="off">'
        f'{esc(str((values or {}).get("protected_folders") or ""))}</textarea></label>'
    )

    index = (
        _switch("index", tr("Index this mailbox"),
                tr("The gateway keeps an encrypted copy of the text of every message, so the "
                "agent searches all folders at once. Turning this off deletes the copy."),
                checked=_checked(values, "index"))
        + _switch("index_attachments", tr("Attachments"),
                  tr("Text, PDF, Word, Excel, PowerPoint and OpenDocument files up to 10 MB. "
                  "Encrypted files, programs and documents with macros are skipped. "
                  "Changing this reads the mailbox again."),
                  checked=_checked(values, "index_attachments"),
                  line_id="index_attachments_label", inactive=not indexed)
        + _switch("index_ocr", tr("OCR"),
                  tr("PNG, JPEG and TIFF pictures from 20 KB, and the first 5 pages without "
                  "text of a PDF, read in French and English on this server. Slow on an older "
                  "processor. Changing this reads the mailbox again."),
                  checked=_checked(values, "index_ocr"), line_id="index_ocr_label",
                  inactive=not (indexed and _checked(values, "index_attachments")))
        + _switch("index_semantic", tr("Natural-language search"),
                  tr("The agent also finds messages by what they are about, not only by their "
                  "words. Computed on this server, newest messages first. Nothing is sent "
                  "elsewhere."),
                  checked=_checked(values, "index_semantic"), line_id="index_semantic_label",
                  inactive=not indexed)
    )

    sorting = (
        _switch("rules_on", tr("Gateway rules"),
                tr("The gateway sorts each new message of the inbox as soon as it arrives, on "
                "any mail service, iCloud and Gmail included. You or the agent write the rules "
                "on the Filters page. Mail that arrives while the gateway is stopped is sorted "
                "when it starts again. Not with Read only."),
                checked=_checked(values, "rules_on"))
        + _switch("sieve", tr("Sieve filters"),
                  tr("Filters kept on the mail server. The agent can sort, file and flag arriving "
                  "mail; it cannot write rules that forward, answer, bounce or delete mail. "
                  "With Read only, it only reads them. iCloud and Gmail do not offer this."),
                  checked=_checked(values, "sieve"))
        + '<div class="sieve-server">'
        + _server_line("sieve", tr("ManageSieve server"), "server", values, port="4190",
                       security="starttls", choices=[("starttls", "STARTTLS"), ("ssl", "SSL/TLS")],
                       required=False, placeholder=tr("The IMAP server"),
                       tip=tr("Empty: the IMAP server."))
        + "</div>"
    )

    identity = f"""
    <label class="field" for="from_name">{_named(tr("Display name"), tr("Shown in the From header."))}<input id="from_name" name="from_name" autocomplete="off"
      placeholder="{tr('Ada Lovelace')}" value="{_value(values, 'from_name')}"></label>
    <label class="field" for="from_address">{_named(tr("Send from"), tr("The address mail goes out as, if it is not the one above: an iCloud+ custom domain, for instance."))}
      <input id="from_address" name="from_address" type="email" autocomplete="off"
      placeholder="{tr('you@your-domain.com')}" value="{_value(values, 'from_address')}"></label>
    <label class="field" for="aliases">{_named(tr("Other sending addresses"), tr("Separated by commas. The agent may send only as one of these."))}
      <input id="aliases" name="aliases" autocomplete="off"
      placeholder="{tr('contact@your-domain.com, billing@your-domain.com')}"
      value="{_value(values, 'aliases')}"></label>"""

    advanced = f"""
    <div class="grid">
      <label class="field" for="imap_username">{_named(tr("IMAP username"), tr("Defaults to the address."))}<input id="imap_username" name="imap_username" autocomplete="off"
        value="{_value(values, 'imap_username')}"></label>
      <label class="field" for="smtp_username">{_named(tr("SMTP username"), tr("Defaults to the address."))}<input id="smtp_username" name="smtp_username" autocomplete="off"
        value="{_value(values, 'smtp_username')}"></label>
    </div>
    <label class="field" for="auth">{tr('Authentication')}<select id="auth" name="auth">
      <option value="password"{" selected" if (values or {}).get("auth") != "xoauth2" else ""}>
        {tr('Password')}</option>
      <option value="xoauth2"{" selected" if (values or {}).get("auth") == "xoauth2" else ""}>
        {tr('OAuth 2 (XOAUTH2)')}</option>
    </select></label>
    <div id="oauth_fields" data-js-hidden="1">
      <label class="field" for="oauth_provider">{tr('OAuth provider')}<select id="oauth_provider" name="oauth_provider">
        {_option_list([("google", "Google"), ("microsoft", "Microsoft")],
                      (values or {}).get("oauth_provider", "google"))}</select></label>
      <div class="grid">
        <label class="field" for="oauth_client_id">{tr('OAuth client ID')}<input id="oauth_client_id"
          name="oauth_client_id" autocomplete="off"
          value="{_value(values, 'oauth_client_id')}"></label>
        <label class="field" for="oauth_client_secret">{tr("OAuth client secret")}{secret_hint}<input
          id="oauth_client_secret" name="oauth_client_secret" type="password"
          autocomplete="off"></label>
      </div>
      <label class="field" for="oauth_tenant">{_named(tr("Microsoft tenant"), tr("Defaults to common."))}<input id="oauth_tenant" name="oauth_tenant"
        value="{_value(values, 'oauth_tenant', 'common')}"></label>
    </div>
    {_switch("verify_ssl", tr("Verify TLS certificates"), tr("Turn this off only for a local bridge such as Proton Mail Bridge."), checked=_checked(values, "verify_ssl", True))}"""

    def fold(inner: str, title: str, name: str, ident: str, opened: bool) -> str:
        return (
            f'<details class="tile fold span-6" id="{ident}"{" open" if opened else ""}>'
            f'<summary>{_ico(name, "", "sm")}<span>{esc(title)}</span></summary>{inner}</details>'
        )

    cid = connection["connection_id"]
    if wizard:
        head = _stepper(2) + _header(title, name="mail")
    elif editing:
        head = _object_head(
            cid, connection["label"], str((values or {}).get("address") or title),
            chips=access_badge(bool(_checked(values, "read_only")),
                               bool(_checked(values, "drafts_only"))),
            tabs=_object_tabs("mail", cid, editing), current="setup",
            aside=_object_menu("mail", cid, editing),
        )
    else:
        head = _object_head(cid, connection["label"], title)
    skip = (
        f'<a class="btn secondary quiet" href="/connections/{esc(connection["connection_id"])}'
        f'/credentials?fresh=1">{tr("Skip")}{icon("arrow-right")}</a>'
        if wizard
        else ""
    )
    cancel = (f'<a class="btn secondary quiet" href="/connectors/{esc(cid)}">{tr("Cancel")}</a>'
              if editing else "")
    actions = (
        f'<button type="submit" data-busy="{tr("Checking and saving")}">{submit}</button>'
        f'<button type="button" class="secondary" data-action="test-mailbox">{icon("zap")}'
        f'{tr("Test connection")}</button>{cancel}{skip}{_tip(saved_note)}'
    )
    tiles = (
        _tile(account, title=tr("Account"), name="at-sign", span="span-6", ident="f-account")
        + _tile(servers, title=tr("Servers"), name="server", span="span-6", ident="f-servers")
        + _tile(_access_choices(values, connector_sends=connection.get("can_send", True)),
                title=tr("Rights"), name="shield", span="span-12",
                ident="f-access")
        + _tile(limits, title=tr("Sending limits"), name="gauge", span="span-6", ident="f-limits")
        + _tile(index, title=tr("Mail indexing"), name="database", span="span-6",
                ident="f-index")
        + _tile(guard, title=tr("DLP"), name="shield-alert", span="span-12", ident="f-dlp")
        + _tile(sorting, title=tr("Rules and filters"), name="filter", span="span-12",
                ident="f-rules")
        + fold(identity, tr("Identity"), "user", "identity", identity_set)
        + fold(advanced, tr("Advanced"), "sliders-horizontal", "advanced", advanced_set)
    )
    sections = [
        ("f-account", tr("Account")), ("f-servers", tr("Servers")),
        ("f-access", tr("Rights")), ("f-limits", tr("Sending limits")),
        ("f-index", tr("Mail indexing")), ("f-dlp", tr("DLP")),
        ("f-rules", tr("Rules and filters")),
        ("identity", tr("Identity")), ("advanced", tr("Advanced")),
    ]
    # Changing a mailbox: one section at a time. Adding one: the whole form,
    # since every field of it is needed at once.
    if editing:
        inside = _section_form(sections, tiles, actions)
        layout = "tiles-form section-form"
    else:
        inside = f'<div class="bento">{tiles}</div>{_form_side(sections, actions)}'
        layout = "tiles-form side-form"
    body = f"""
{head}
{_notice(error, "error")}{lost_password}
<form method="post" action="{esc(action)}" class="{layout}"{" data-sections" if editing else ""}>
  {ids}
  {inside}
</form>
"""
    if not wizard:
        body = _workspace(body, editing or cid)
    return page(body, title=title, email=connection.get("email", ""), wide=not wizard,
                current="connectors")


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
    tip = (
        tr("{address} is the connector's default mailbox. This account uses that mailbox's "
           "password and follows it when you change it there.", address=lender["address"])
        if lender.get("is_default") else
        tr("{address} is a mailbox of this connector. This account uses that mailbox's "
           "password and follows it when you change it there.", address=lender["address"])
    )
    return _switch(
        "password_from",
        esc(tr("Same password as {address}", address=lender["address"])),
        tip,
        name="password_from", value=lender["account_id"],
        checked=" checked" if borrowing else "",
    )


def _dav_form(
    connection: dict[str, Any], error: str, values: dict[str, Any] | None, *,
    editing: str, kind: str,
) -> str:
    """The calendar and the address book forms: an account on a DAV server."""
    calendar = kind == "calendar"
    if calendar:
        title = tr("Edit a calendar") if editing else tr("Add a calendar")
    else:
        title = tr("Edit an address book") if editing else tr("Add an address book")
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
        secret_hint = f'<span class="hint">{tr("Leave empty to keep the current one.")}</span>'
        secret_required = ""
        submit = tr("Save changes")
        saved_note = tr("Saved only once the server has answered with the new settings. "
                        "The agent uses them from its next call.")
    else:
        lost_password = (
            _notice(tr("Your password was not kept, so type it again. Everything else is "
                    "as you left it."), "info")
            if error and values
            else ""
        )
        action = (f"/connections/{connection['connection_id']}/"
                  f"{'calendars' if calendar else 'contacts'}")
        ids = connection_field
        secret_hint = ""
        secret_required = "" if borrowing else " required"
        submit = tr("Add calendar") if calendar else tr("Add address book")
        saved_note = (
            tr("The calendar is saved only once the server has answered.") if calendar
            else tr("The address book is saved only once the server has answered.")
        )
    providers = (
        tr("Apple iCloud needs an app-specific password (appleid.apple.com, Sign-In and "
           "Security), not your Apple ID password.") + " "
        + (tr("The server address is known for iCloud, Fastmail and Google.") if calendar else
           tr("The server address is known for iCloud and Fastmail. Infomaniak: "
              "https://sync.infomaniak.com, with the username shown on config.infomaniak.com."))
    )
    belong = (tr("The account the calendars belong to.") if calendar
              else tr("The account the address books belong to."))
    account = f"""
    <label class="field" for="address">{_named(tr("Account address"), belong)}
      <input id="address" name="address" type="email" required autocomplete="email"
        placeholder="{tr('you@icloud.com')}" value="{_value(values, 'address')}"></label>
    {_password_choice(lender, borrowing)}
    <label class="field" for="secret" id="secret_label"{" data-inactive" if borrowing else ""}>{_named(tr("Password"), providers)}{secret_hint}<input id="secret" name="secret"
      type="password"{secret_required}{"" if editing else ' data-required="1"'} autocomplete="off"></label>
    <p class="note">{icon("info")}<span>{tr("iCloud: an <strong>app-specific password</strong>.")}</span></p>
    <p id="probe" class="status" role="status" aria-live="polite"></p>"""
    dav = "CalDAV" if calendar else "CardDAV"
    server = f"""
    <label class="field" for="url">{_named(tr("{protocol} URL", protocol=dav), tr("Optional for known providers. Must start with https://."))}<input id="url" name="url"
      type="url" autocomplete="off"
      placeholder="https://{'caldav' if calendar else 'carddav'}.example.com" value="{_value(values, 'url')}"></label>
    <label class="field" for="username">{_named(tr("Username"), tr("Defaults to the address."))}<input id="username" name="username" autocomplete="off"
      value="{_value(values, 'username')}"></label>"""
    tiles = [
        _tile(account, title=tr("Account"), name="at-sign", span="span-6", ident="f-account"),
    ]
    if calendar:
        server += f"""
    <label class="field" for="timezone">{_named(tr("Timezone"), tr("How times written without an offset are read. Use your own, e.g. Europe/Paris or America/Chicago."))}
      <input id="timezone" name="timezone" required placeholder="Europe/Paris"
      value="{_value(values, 'timezone')}"></label>"""
        tiles.append(_tile(server, title=tr("Server"), name="server", span="span-6",
                           ident="f-server"))
        defaults = f"""
    <div class="grid">
      <label class="field" for="default_calendar">{_named(tr("Default calendar"), tr("Optional; the first one is used otherwise."))}
        <input id="default_calendar" name="default_calendar" autocomplete="off"
        placeholder="{tr('Personal')}" value="{_value(values, 'default_calendar')}"></label>
      <label class="field" for="default_task_list">{_named(tr("Default task list"), tr("Optional; otherwise the first list that holds only tasks."))}
        <input id="default_task_list" name="default_task_list" autocomplete="off"
        placeholder="{tr('Tasks')}" value="{_value(values, 'default_task_list')}"></label>
    </div>
    <label class="field" for="default_calendar_pick" id="default_calendar_pick_label" data-js-hidden="1">
      {_named(tr("Calendars found"), tr("Pick one to use as the default."))}
      <select id="default_calendar_pick"></select></label>
    <label class="field" for="default_task_list_pick" id="default_task_list_pick_label" data-js-hidden="1">
      {_named(tr("Task lists found"), tr("Pick one to use as the default."))}
      <select id="default_task_list_pick"></select></label>"""
        rights = _switch(
            "read_only", tr("Read only"),
            tr("The agent can read events and tasks and find free time, but never create, "
            "change or delete them, nor answer invitations."),
            checked=_checked(values, "read_only"),
        )
        index = (
            _switch("index", tr("Index events and tasks"),
                    tr("The agent searches all of them at once, whatever their dates. Kept on "
                    "this server, encrypted on disk."),
                    checked=_checked(values, "index"))
            + _switch("index_semantic", tr("Natural-language search"),
                      tr("The agent also finds events and tasks by what they are about, not only "
                      "by their words. Computed on this server. Nothing is sent elsewhere."),
                      checked=_checked(values, "index_semantic"),
                      line_id="index_semantic_label", inactive=not _checked(values, "index"))
        )
        tiles += [
            _tile(defaults, title=tr("Defaults"), name="calendar-days", span="span-6",
                  ident="f-defaults"),
            _tile(rights + index, title=tr("Rights"), name="shield", span="span-6",
                  ident="f-access"),
        ]
        sections = [("f-account", tr("Account")), ("f-server", tr("Server")),
                    ("f-defaults", tr("Defaults")), ("f-access", tr("Rights"))]
    else:
        tiles.append(_tile(server, title=tr("Server"), name="server", span="span-6",
                           ident="f-server"))
        sections = [("f-account", tr("Account")), ("f-server", tr("Server")),
                    ("f-access", tr("Rights"))]
        tiles.append(_tile(
            f'<div class="fact-line">{_ico("eye", "good", "sm")}<span><strong>{tr("Read only.")}</strong> '
            + tr("The agent finds people and reads their cards with search_contacts and "
                 "get_contact. It cannot add, change or delete a contact.") + "</span></div>",
            title=tr("Rights"), name="shield", span="span-12", ident="f-access",
        ))
    cid = connection["connection_id"]
    cancel = (f'<a class="btn secondary quiet" href="/connectors/{esc(cid)}">{tr("Cancel")}</a>'
              if editing else "")
    test = "test-calendar" if calendar else "test-contacts"
    actions = (
        f'<button type="submit" data-busy="{tr("Checking and saving")}">{submit}</button>'
        f'<button type="button" class="secondary" data-action="{test}">{icon("zap")}'
        f'{tr("Test connection")}</button>{cancel}{_tip(saved_note)}'
    )
    kind_key = "calendar" if calendar else "contacts"
    if editing:
        head = _object_head(
            cid, connection["label"], str((values or {}).get("address") or title),
            chips=calendar_badge(bool(_checked(values, "read_only"))) if calendar
            else _badge(tr("Read only"), "read"),
            tabs=_object_tabs(kind_key, cid, editing), current="setup",
            aside=_object_menu(kind_key, cid, editing),
        )
    else:
        head = _object_head(cid, connection["label"], title)
    if editing:
        inside = _section_form(sections, "".join(tiles), actions)
        layout = "tiles-form section-form"
    else:
        inside = f'<div class="bento">{"".join(tiles)}</div>{_form_side([], actions)}'
        layout = "tiles-form side-form"
    body = f"""
{head}
{_notice(error, "error")}{lost_password}
<form method="post" action="{esc(action)}" class="{layout}"{" data-sections" if editing else ""}>
  {ids}
  {inside}
</form>
"""
    return page(_workspace(body, editing or cid), title=title, email=connection.get("email", ""),
                wide=True, current="connectors")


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


def share_form_page(
    connection: dict[str, Any],
    error: str = "",
    values: dict[str, Any] | None = None,
    *,
    editing: str = "",
) -> str:
    """Attach a share of a file server, or change one (``editing`` is its id).

    SMB or WebDAV. The SMB servers are those the administrator listed
    (``smb_hosts``): a choice, not a free field, and no SMB at all when there
    is none. Everything typed survives a failed attempt but the password, and
    when editing an empty password field keeps the stored one.
    """
    title = tr("Edit a share") if editing else tr("Add a share")
    cid = connection["connection_id"]
    hosts = list(connection.get("smb_hosts") or [])
    protocol = str((values or {}).get("protocol") or ("smb" if hosts else "webdav"))
    chosen = str((values or {}).get("host") or (hosts[0] if hosts else ""))
    if protocol == "smb" and chosen and chosen not in hosts:
        hosts.append(chosen)  # a server no longer listed: shown, refused on saving
    offered = (["smb"] if hosts else []) + ["webdav"]
    ids = f'<input type="hidden" id="connection_id" name="connection_id" value="{esc(cid)}">'
    if editing:
        action = "/shares/update"
        ids += f'<input type="hidden" id="share_id" name="share_id" value="{esc(editing)}">'
        secret_hint = f'<span class="hint">{tr("Leave empty to keep the current one.")}</span>'
        secret_required = ""
        submit = tr("Save changes")
        lost_password = ""
    else:
        action = f"/connections/{cid}/shares"
        secret_hint = ""
        secret_required = " required"
        submit = tr("Add share")
        lost_password = (
            _notice(tr("Your password was not kept, so type it again. Everything else is "
                    "as you left it."), "info")
            if error and values else ""
        )
    names = {"smb": "SMB", "webdav": "WebDAV"}
    picks = "".join(
        f'<label class="check card" for="protocol_{value}">'
        f'<input type="radio" id="protocol_{value}" name="protocol" value="{value}"'
        f'{" checked" if value == protocol else ""}>'
        f'<span class="card-body">{_ico("hard-drive" if value == "smb" else "globe", "", "sm")}'
        f"<strong>{names[value]}</strong></span></label>"
        for value in offered
    )
    choice = (
        f'<div class="field">{_named(tr("Protocol"))}<div class="choices protocols">{picks}</div></div>'
        if len(offered) > 1
        else f'<input type="hidden" name="protocol" value="{esc(offered[0])}">'
    )
    smb_fields = f"""
    <label class="field smb-only" for="host">{_named(tr("Server"))}<select id="host" name="host">
      {_option_list([(h, h) for h in hosts], chosen)}</select></label>
    <label class="field smb-only" for="share">{_named(tr("Name"))}<input id="share" name="share"
      autocomplete="off" value="{_value(values, 'share')}"></label>""" if hosts else ""
    server = f"""{choice}{smb_fields}
    <label class="field webdav-only" for="url">{_named(tr("Address"))}<input id="url" name="url"
      type="url" inputmode="url" autocomplete="off" spellcheck="false" dir="ltr"
      placeholder="https://cloud.example.com/remote.php/dav/files/me/"
      value="{_value(values, 'url')}"></label>
    <label class="field" for="folder">{_named(tr("Folder"))}<input id="folder" name="folder"
      autocomplete="off" placeholder="/" value="{_value(values, 'folder')}"></label>"""
    account = f"""
    <label class="field" for="username">{_named(tr("Username"))}<input id="username" name="username"
      required autocomplete="off" value="{_value(values, 'username')}"></label>
    <label class="field" for="secret" id="secret_label">{_named(tr("Password"))}{secret_hint}<input id="secret" name="secret"
      type="password"{secret_required} autocomplete="off"></label>
    <p id="probe" class="status" role="status" aria-live="polite"></p>"""
    rights = _switch(
        "read_only", tr("Read only"),
        tr("The agent finds and reads files, and never saves one."),
        checked=_checked(values, "read_only", default=True),
    )
    excluded = (values or {}).get("exclude")
    if excluded is None:
        excluded = "\n".join(DEFAULT_EXCLUDE)
    rights += (
        f'<label class="field" for="exclude">'
        f'{_named(tr("Exclusions"), tr("One pattern a line, with * and ?. Without /: a file or folder name anywhere in the share. With /: a path from the folder of the share. A folder that holds a file named {marker} is excluded too. Never indexed, never shown to the agent.", marker=MARKER))}'
        f'<textarea id="exclude" class="short" name="exclude" rows="6" '
        f'dir="ltr" spellcheck="false" autocomplete="off">'
        f'{esc(str(excluded))}</textarea></label>'
    )
    indexed = _checked(values, "index")
    index = (
        _switch("index", tr("Index this share"),
                tr("The gateway keeps an encrypted copy of the names and text of every file, "
                "so the agent searches the whole share at once. Turning this off deletes "
                "the copy."),
                checked=indexed)
        + _switch("index_ocr", tr("OCR"),
                  tr("PNG, JPEG and TIFF pictures from 20 KB, and the first 5 pages without "
                  "text of a PDF, read in French and English on this server. Slow on an older "
                  "processor. Changing this reads the share again."),
                  checked=_checked(values, "index_ocr"), line_id="index_ocr_label",
                  inactive=not indexed)
        + _switch("index_semantic", tr("Natural-language search"),
                  tr("The agent also finds files by what they are about, not only by their "
                  "words. Computed on this server, newest files first. Nothing is sent "
                  "elsewhere."),
                  checked=_checked(values, "index_semantic"), line_id="index_semantic_label",
                  inactive=not indexed)
    )
    tiles = [
        _tile(server, title=tr("Share"), name="hard-drive", span="span-6", ident="f-server"),
        _tile(account, title=tr("Account"), name="at-sign", span="span-6", ident="f-account"),
        _tile(rights, title=tr("Rights"), name="shield", span="span-6", ident="f-access"),
        _tile(index, title=tr("File indexing"), name="files", span="span-6", ident="f-index"),
    ]
    sections = [("f-server", tr("Share")), ("f-account", tr("Account")),
                ("f-access", tr("Rights")), ("f-index", tr("File indexing"))]
    cancel = (f'<a class="btn secondary quiet" href="/connectors/{esc(cid)}">{tr("Cancel")}</a>'
              if editing else "")
    actions = (
        f'<button type="submit" data-busy="{tr("Checking and saving")}">{submit}</button>'
        f'<button type="button" class="secondary" data-action="test-share">{icon("zap")}'
        f'{tr("Test connection")}</button>{cancel}'
    )
    if editing:
        label = str((values or {}).get("label") or title)
        head = _object_head(
            cid, connection["label"], label,
            chips=share_badge(bool(_checked(values, "read_only"))),
            tabs=_object_tabs("share", cid, editing), current="setup",
            aside=_object_menu("share", cid, editing),
        )
        inside = _section_form(sections, "".join(tiles), actions)
        layout = "tiles-form section-form"
    else:
        head = _object_head(cid, connection["label"], title)
        inside = f'<div class="bento">{"".join(tiles)}</div>{_form_side([], actions)}'
        layout = "tiles-form side-form"
    body = f"""
{head}
{_notice(error, "error")}{lost_password}
<form method="post" action="{esc(action)}" class="{layout}"{" data-sections" if editing else ""}>
  {ids}
  {inside}
</form>
"""
    return page(_workspace(body, editing or cid), title=title, email=connection.get("email", ""),
                wide=True, current="connectors")


def feed_form_page(
    connection: dict[str, Any],
    error: str = "",
    values: dict[str, Any] | None = None,
    *,
    editing: str = "",
) -> str:
    """Attach a FreshRSS account, or change one (``editing`` is its id).

    Everything typed survives a failed attempt but the password, and when
    editing an empty password field keeps the stored one.
    """
    title = tr("Add FreshRSS")
    cid = connection["connection_id"]
    ids = f'<input type="hidden" id="connection_id" name="connection_id" value="{esc(cid)}">'
    if editing:
        action = "/feeds/update"
        ids += f'<input type="hidden" id="feed_id" name="feed_id" value="{esc(editing)}">'
        secret_hint = f'<span class="hint">{tr("Leave empty to keep the current one.")}</span>'
        secret_required = ""
        submit = tr("Save changes")
        lost_password = ""
    else:
        action = f"/connections/{cid}/feeds"
        secret_hint = ""
        secret_required = " required"
        submit = tr("Add FreshRSS")
        lost_password = (
            _notice(tr("Your password was not kept, so type it again. Everything else is "
                    "as you left it."), "info")
            if error and values else ""
        )
    server = f"""
    <label class="field" for="url">{_named(tr("Address"))}<input id="url" name="url"
      type="url" inputmode="url" required autocomplete="off" spellcheck="false" dir="ltr"
      placeholder="https://rss.example.com" value="{_value(values, 'url')}"></label>"""
    account = f"""
    <label class="field" for="username">{_named(tr("Username"))}<input id="username" name="username"
      required autocomplete="off" value="{_value(values, 'username')}"></label>
    <label class="field" for="secret" id="secret_label">{_named(tr("API password"))}{secret_hint}<input id="secret" name="secret"
      type="password"{secret_required} autocomplete="off"></label>
    <p id="probe" class="status" role="status" aria-live="polite"></p>"""
    rights = _switch(
        "read_only", tr("Read only"),
        tr("The agent reads the articles, never marks them and adds no feed."),
        checked=_checked(values, "read_only", default=True),
    )
    content = _switch(
        "full_text", tr("Full articles"),
        tr("Where a feed gives an excerpt, the gateway reads the article's page."),
        checked=_checked(values, "full_text"),
    )
    indexed = _checked(values, "index")
    index = (
        _switch("index", tr("Index the articles"),
                tr("The gateway keeps an encrypted copy of every article FreshRSS keeps, so "
                   "the agent searches all of them at once. Turning this off deletes the copy."),
                checked=indexed)
        + _switch("index_semantic", tr("Natural-language search"),
                  tr("The agent also finds articles by what they are about, not only by their "
                     "words. Computed on this server, newest articles first. Nothing is sent "
                     "elsewhere."),
                  checked=_checked(values, "index_semantic"), line_id="index_semantic_label",
                  inactive=not indexed)
    )
    tiles = [
        _tile(server, title="FreshRSS", name="rss", span="span-6", ident="f-server"),
        _tile(account, title=tr("Account"), name="at-sign", span="span-6", ident="f-account"),
        _tile(rights, title=tr("Rights"), name="shield", span="span-6", ident="f-access"),
        _tile(content, title=tr("Contents"), name="newspaper", span="span-6",
              ident="f-content"),
        _tile(index, title=tr("Article indexing"), name="newspaper", span="span-6",
              ident="f-index"),
    ]
    sections = [("f-server", "FreshRSS"), ("f-account", tr("Account")),
                ("f-access", tr("Rights")), ("f-content", tr("Contents")),
                ("f-index", tr("Article indexing"))]
    cancel = (f'<a class="btn secondary quiet" href="/connectors/{esc(cid)}">{tr("Cancel")}</a>'
              if editing else "")
    actions = (
        f'<button type="submit" data-busy="{tr("Checking and saving")}">{submit}</button>'
        f'<button type="button" class="secondary" data-action="test-feed">{icon("zap")}'
        f'{tr("Test connection")}</button>{cancel}'
    )
    if editing:
        label = str((values or {}).get("label") or "FreshRSS")
        head = _object_head(
            cid, connection["label"], label,
            chips=feed_badge(bool(_checked(values, "read_only"))),
            tabs=_object_tabs("feed", cid, editing), current="setup",
            aside=_object_menu("feed", cid, editing),
        )
        inside = _section_form(sections, "".join(tiles), actions)
        layout = "tiles-form section-form"
        title = label
    else:
        head = _object_head(cid, connection["label"], title)
        inside = f'<div class="bento">{"".join(tiles)}</div>{_form_side([], actions)}'
        layout = "tiles-form side-form"
    body = f"""
{head}
{_notice(error, "error")}{lost_password}
<form method="post" action="{esc(action)}" class="{layout}"{" data-sections" if editing else ""}>
  {ids}
  {inside}
</form>
"""
    return page(_workspace(body, editing or cid), title=title, email=connection.get("email", ""),
                wide=True, current="connectors")



# ---------------------------------------------------------------------------
# Activity log
# ---------------------------------------------------------------------------


PERIOD_OPTIONS = [
    ("24h", N_("Last 24 hours")),
    ("7d", N_("Last 7 days")),
    ("30d", N_("Last 30 days")),
    ("90d", N_("Last 90 days")),
    ("1y", N_("Last year")),
    ("all", N_("Everything recorded")),
    ("custom", N_("Custom")),
]


def _ms(value: int) -> str:
    return f"{num(value / 1000, 1)} s" if value >= 10_000 else f"{num(value)} ms"


def _timings_table(timings: list[dict[str, Any]]) -> str:
    """How long each tool took: one row a tool, its figures as small chips."""
    if not timings:
        return ""
    rows = "".join(
        f"""<li>{_ico(_tool_icon(row["tool"]), "", "sm")}
  <div class="row-main"><span class="row-title"><code>{esc(row["tool"])}</code></span>
  <span class="row-sub minis"><span class="mini" title="{tr('Calls')}">{icon("activity")}{num(row["calls"])}</span></span></div>
  <div class="row-end timing"><span title="{tr('Median')}"><small>{tr("median")}</small>{esc(_ms(row["median_ms"]))}</span>
  <span title="{tr('95th percentile')}"><small>p95</small>{esc(_ms(row["p95_ms"]))}</span>
  <span title="{tr('Slowest')}"><small>max</small>{esc(_ms(row["max_ms"]))}</span></div>
</li>"""
        for row in timings
    )
    return _tile(f'<ul class="rows">{rows}</ul>', title=tr("Time per tool"), name="timer",
                 span="span-6", ident="timings")


def _findings_list(findings: list[dict[str, str]]) -> str:
    """The sensitive data a call sent or tried to send (DLP), masked."""
    if not findings:
        return ""
    rows = "".join(
        f"<div><dt>{esc(tr(dlp.LABELS.get(item.get('category', ''), item.get('category', ''))))}"
        f"</dt><dd><code>{esc(item.get('sample') or '-')}</code> "
        f"{esc(tr(dlp.ACTION_LABELS.get(item.get('action', ''), item.get('action', ''))))}</dd></div>"
        for item in findings
    )
    return f'<h3>{tr("DLP")}</h3><dl class="args">{rows}</dl>'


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
      <div><dt>{icon("clock")}{tr("When")}</dt><dd><span data-ts="{esc(entry["ts"])}">{esc(entry["when"])}</span></dd></div>
      <div><dt>{icon("timer")}{tr("Took")}</dt><dd>{num(entry["duration_ms"])} ms</dd></div>
      <div><dt>{icon("at-sign")}{tr("Account")}</dt><dd>{esc(entry["account"] or "-")}</dd></div>
      <div><dt>{icon("plug")}{tr("Connector")}</dt><dd>{who}</dd></div>
    </dl>
    <h3>{tr('Arguments')}</h3>
    {f'<dl class="args">{listed}</dl>' if listed else f'<p class="muted">{tr("None.")}</p>'}
    {f'<h3>{tr("Error") if tone == "bad" else tr("Refused") if tone == "warn" else tr("Detail")}</h3><pre class="call-text">{esc(entry["detail"])}</pre>' if entry["detail"] else ""}
    {_findings_list(entry.get("findings") or [])}
    {f'<h3>{tr("Masking")}</h3><p>{num(entry["masked"])}</p>' if entry.get("masked") else ""}
    {_response_slot(entry.get("id", ""))}
  </div>"""
    return f"""<li><details class="call"><summary>{_ico(_tool_icon(entry["tool"]), "", "sm")}
  <div class="row-main"><span class="row-title"><code>{esc(entry["tool"])}</code></span>{sub}</div>
  <div class="row-end call-end"><span class="mini call-account" title="{tr('Account')}">{icon("at-sign")}{esc(entry["account"] or "-")}</span>
  <span class="mini call-connector" title="{tr('Connector')}">{icon("plug")}{who}</span>
  <span class="mini call-took" title="{tr('Took')}">{icon("timer")}{num(entry["duration_ms"])} ms</span>
  <span class="call-when" data-ts="{esc(entry["ts"])}">{esc(entry["when"])}</span>{_outcome_dot(status)}</div>
  </summary>{detail}</details></li>"""


def _response_slot(call_id: str) -> str:
    """Where the answer of a call goes: fetched when the call opens, a link
    to it without scripting. Nothing for calls logged before answers were kept."""
    if not call_id:
        return ""
    href = f"/logs/response?id={esc(call_id)}"
    return (
        f'<h3>{tr("Response")}</h3>'
        f'<div class="call-response" data-response="{href}">'
        f'<a class="btn small secondary" href="{href}">{icon("eye")}{tr("Show")}</a></div>'
    )


def response_block(response: Any) -> str:
    """The kept answer of a call: its text, then what was left out."""
    if response is None:
        return f'<p class="call-note">{icon("circle-dashed")}{tr("Response not kept.")}</p>'
    text = (
        f'<pre class="call-text">{esc(response.text)}</pre>'
        if response.text
        else f'<p class="muted">{tr("Empty response.")}</p>'
    )
    notes = []
    if response.cut:
        notes.append((
            "info",
            tr("Cut at {kept} of {total} characters.",
               kept=num(len(response.text)), total=num(response.total)),
        ))
    if response.file_left_out:
        notes.append(("paperclip", tr("File content not kept.")))
    for what in response.withheld:
        notes.append(("image", tr("Not kept: {what}.", what=what)))
    return text + "".join(
        f'<p class="call-note">{icon(name)}{esc(note)}</p>' for name, note in notes
    )


def response_page(email: str, response: Any) -> str:
    """The answer of one call on its own page (the log without scripting)."""
    body = f"""
{_activity_head("live", "")}
<section class="tile" aria-labelledby="response-title">
  <div class="tile-head">{_ico("reply", "", "sm")}<h2 id="response-title">{tr("Response")}</h2></div>
  {response_block(response)}
  <p><a class="btn small secondary" href="/logs">{icon("arrow-left")}{tr("Back to the calls")}</a></p>
</section>
"""
    return page(body, title=tr("Response"), wide=True, email=email, current="logs")


LIVE_OUTCOMES = [
    ("ok", N_("Succeeded")),
    ("error", N_("Failed")),
    ("denied", N_("Refused")),
]


def _activity_head(view: str, sub: str) -> str:
    def tab(key: str, label: str, href: str, name: str) -> str:
        mark = ' aria-current="page"' if key == view else ""
        return f'<a href="{href}"{mark}>{icon(name)}{esc(label)}</a>'

    tabs = (
        f'<nav class="tabs" aria-label="{tr("Activity")}">'
        + tab("live", tr("Live"), "/logs", "radio")
        + tab("stats", tr("Statistics"), "/logs?view=stats", "chart-column")
        + "</nav>"
    )
    return f"""<div class="hero">
  <div><h1>{tr('Activity')}</h1>{f'<p class="hero-sub">{esc(sub)}</p>' if sub else ""}</div>
  {tabs}
</div>"""


def call_rows(entries: list[dict[str, Any]]) -> str:
    """The rows of the live log, also sent alone to the page as calls arrive."""
    return "".join(_call_row(entry) for entry in entries)


def _call_drawer(*, docked: bool = False) -> str:
    """The side panel a call opens in (the script fills it). ``docked``: a
    column of the page on a wide screen, beside the list."""
    return (
        f'<dialog id="call-panel" class="drawer{" docked" if docked else ""}" '
        'aria-labelledby="call-panel-title">'
        f'<div class="drawer-head"><h2 id="call-panel-title">{tr("Call")}</h2>'
        f'<button type="button" class="icon-btn" data-close title="{tr("Close")}">{icon("x")}'
        f'<span class="sr-only">{tr("Close")}</span></button></div>'
        '<div class="drawer-body"></div></dialog>'
    )


def object_calls_page(
    email: str, view: dict[str, Any], entries: list[dict[str, Any]], *, kind: str, more: bool,
) -> str:
    """The latest calls an agent made on one mailbox, calendar or address book,
    newest first; the Activity page has them all, with its filters."""
    cid, oid = view["connection_id"], view["object_id"]
    head = _object_head(
        cid, view["connector"], view["address"], tabs=_object_tabs(kind, cid, oid),
        current="calls", aside=_object_menu(kind, cid, oid),
    )
    everything = f"/logs?{urlencode({'connection_id': cid, 'account': view['address']})}"
    more_link = (
        f'<div class="live-foot"><a class="btn secondary small" href="{esc(everything)}">'
        f'{icon("chevrons-down")}{tr("Older calls")}</a></div>'
        if more else ""
    )
    calls = (
        f'<ul class="rows calls obj-calls">{call_rows(entries)}</ul>{more_link}'
        if entries
        else _empty("radio", tr("No call yet."))
    )
    body = f"""{head}
<section class="tile live-tile" aria-label="{tr('Calls')}">{calls}</section>
{_call_drawer()}"""
    return page(_workspace(body, oid), title=view["address"], wide=True, email=email,
                current="connectors")


FACET_KEYS = ("connection_id", "account", "tool", "status")
FACET_SHOWN = 8  # values of a filter shown before "Show all"


def _facet(
    name: str, legend: str, choices: list[tuple[str, str]], filters: dict[str, Any],
    counts: dict[str, dict[str, int]] | None, *, ranked: bool = True,
) -> str:
    """One filter of the activity page: a box per value, with the number of
    calls it would show (the other filters applied), the biggest first."""
    picked = set(filters.get(name) or [])
    counted = (counts or {}).get(name, {})
    if ranked:
        choices = sorted(choices, key=lambda pair: (-counted.get(pair[0], 0), pair[1].casefold()))
    if not choices:
        return ""

    def item(value: str, label: str) -> str:
        count = counted.get(value, 0)
        return (
            f'<label class="facet-item{"" if count or value in picked else " is-zero"}">'
            f'<input type="checkbox" name="{name}" value="{esc(value)}"'
            f'{" checked" if value in picked else ""}>'
            f'<span class="facet-name" title="{esc(label)}">{esc(label)}</span>'
            f'<span class="facet-count">{num(count)}</span></label>'
        )

    shown, rest = choices[:FACET_SHOWN], choices[FACET_SHOWN:]
    more = ""
    if rest:
        opened = " open" if picked & {value for value, _ in rest} else ""
        more = (f'<details class="facet-more"{opened}><summary>{tr("Show all")}</summary>'
                + "".join(item(value, label) for value, label in rest) + "</details>")
    return (f'<fieldset class="facet"><legend>{esc(legend)}</legend>'
            + "".join(item(value, label) for value, label in shown) + more + "</fieldset>")


def live_log_page(
    email: str,
    entries: list[dict[str, Any]],
    *,
    connections: list[tuple[str, str]],
    tools: list[str],
    accounts: list[str],
    counts: dict[str, dict[str, int]] | None = None,
    filters: dict[str, Any],
    limit: int,
    cursor: str,
    more: bool,
    last_24h: int,
    recorded: int,
) -> str:
    """Every call as it happens, newest first. The page asks the gateway for
    the new ones by itself (:func:`web.logs_feed`); the filters apply at once.
    Without scripting it is a list with a form."""
    outcomes = [(value, tr(label)) for value, label in LIVE_OUTCOMES]
    filtered = bool(filters.get("q")) or any(filters.get(key) for key in FACET_KEYS)
    picked = sum(len(filters.get(key) or []) for key in FACET_KEYS)
    facets = "".join([
        _facet("connection_id", tr("Connector"), connections, filters, counts),
        _facet("tool", tr("Tool"), [(t, t) for t in tools], filters, counts),
        _facet("account", tr("Account"), [(a, a) for a in accounts], filters, counts),
        _facet("status", tr("Outcome"), outcomes, filters, counts, ranked=False),
    ])
    form = f"""<form method="get" action="/logs" class="tile act-filters live-filters" id="live-filters"
  aria-label="{tr('Filter the calls')}">
  <label class="search" for="f_q">{icon("search")}<span class="sr-only">{tr('Search')}</span><input
    id="f_q" type="search" name="q" value="{esc(filters.get("q", ""))}" placeholder="{tr('Search')}"
    autocomplete="off"></label>
  <details class="act-facets" open><summary>{icon("filter")}{tr("Filters")}<span class="facet-picked"{"" if picked else " hidden"}>{picked}</span></summary>
  {facets}
  </details>
  <div class="act-foot"><button type="submit" class="small apply">{icon("filter")}{tr("Apply")}</button>
  <a class="btn small secondary quiet{"" if filtered else " is-hidden"}" href="/logs" id="live-reset">{icon("x")}{tr("Reset")}</a></div>
</form>"""
    if recorded:
        empty_text = tr("No call matches these filters.") if filtered else tr("No call yet.")
    else:
        empty_text = tr("Nothing recorded yet. Every call an agent makes shows up here, live.")
    empty = (
        f'<div class="empty" id="live-empty"{" hidden" if entries else ""}>'
        f'{_ico("filter" if filtered else "radio")}<span>{esc(empty_text)}</span></div>'
    )
    query = esc(urlencode([("limit", limit + 100), *(
        (key, value) for key, values in filters.items() if values
        for value in ([values] if isinstance(values, str) else values)
    )]))
    older = (
        f'<a class="btn secondary small" id="live-more" href="/logs?{query}"'
        f'{"" if more else " hidden"}>'
        f'{icon("chevrons-down")}{tr("Older calls")}</a>'
    )
    toggle = (
        '<button type="button" class="live-chip" id="live-toggle" data-state="live" '
        f'aria-pressed="false" hidden title="{tr("Pause or resume")}"><span class="live-dot"></span>'
        f'<span class="live-text">{tr("Live")}</span></button>'
    )
    privacy = _tip(tr("The log keeps each call and the first {count} characters of its "
                      "response, encrypted. It never keeps attachments or passwords.",
                      count=num(RESPONSE_CHARS)))
    body = f"""
{_activity_head("live", trn("{count} call in 24 hours", "{count} calls in 24 hours", last_24h))}
<div class="act">
{form}
<section class="tile live-tile act-list" aria-labelledby="live-title">
  <div class="tile-head"><h2 id="live-title">{tr('Calls')}</h2>
    <div class="tile-actions">{toggle}{privacy}</div></div>
  <ul class="rows calls" id="live-list" data-cursor="{esc(cursor)}" data-limit="{limit}"
    aria-live="polite" aria-relevant="additions">{call_rows(entries)}</ul>
  {empty}
  <div class="live-foot">{older}</div>
</section>
{_call_drawer(docked=True)}
</div>
"""
    return page(body, title=tr("Activity"), wide=True, email=email, current="logs")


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
        tr("Kept for {period}", period=tr(retention_label).lower())
        if retention_label and retention_label != "Forever"
        else tr("Every call kept")
    ) + (tr(", since {date}", date=_date(oldest)) if oldest else "")

    since_value = period.since or _dt.date.fromtimestamp(period.start).isoformat()
    until_value = period.until or _dt.date.fromtimestamp(
        max(period.start, period.end - 1)).isoformat()
    short = {"24h": tr("24 h"), "7d": tr("7 days"), "30d": tr("30 days"), "90d": tr("90 days"),
             "1y": tr("1 year"), "all": tr("All"), "custom": tr("Dates")}
    period_options = [(value, tr(label)) for value, label in PERIOD_OPTIONS]
    period_form = f"""
<form method="get" action="/logs" class="period-bar" aria-label="{tr('Period shown')}" data-auto>
  <input type="hidden" name="view" value="stats">
  {_segmented("period", tr("Period"), period_options, period.key, short)}
  <span class="dates"><label class="sr-only" for="f_since">{tr('From')}</label><input id="f_since" type="date" name="since"
    value="{esc(since_value)}"><span aria-hidden="true">{icon("arrow-right")}</span><label class="sr-only" for="f_until">{tr('To')}</label><input id="f_until" type="date" name="until"
    value="{esc(until_value)}"></span>
  <button type="submit" class="small">{tr('Show')}</button>
</form>
{_notice(period.problem, "error")}"""

    if not total:
        listing = (
            _empty("history", trn("No call in this period. The log keeps {count} call: "
                                  "pick a longer period.",
                                  "No call in this period. The log keeps {count} calls: "
                                  "pick a longer period.", recorded))
            if recorded
            else _empty("activity", tr("Nothing recorded yet."))
        )
        body = f"""
{_activity_head("stats", kept)}
{period_form}
{_tile(listing)}
"""
        return page(body, title=tr("Activity statistics"), wide=True, email=email, current="logs")

    median = stats.get("median_ms")
    kpis = (
        '<div class="bento">'
        + _stat("activity", tr("Calls"), _number(total), f"<span>{esc(span)}</span>", span="span-4")
        + _stat("timer", tr("Median duration"), _ms(median) if median is not None else tr("None"),
                f"<span>p95 {esc(_ms(stats.get('p95_ms', 0)))}</span>", span="span-4")
        + _stat("at-sign", tr("Accounts used"), _number(len(stats.get("accounts", []))),
                f"<span>{esc(trn('{count} tool', '{count} tools', len(stats.get('tools', []))))}</span>",
                span="span-4")
        + "</div>"
    )
    points = [
        charts.DayPoint(label=b.label, full=b.full, ok=b.ok, failed=b.failed)
        for b in (buckets or [])
    ]
    trend = charts.daily_activity_chart(
        points, title={"hour": tr("Calls per hour"), "day": tr("Calls per day"),
                       "week": tr("Calls per week")}.get(unit, tr("Calls per month")),
        unit=unit, sub=span, stacked=False
    )
    used = list(tools or [])[:6]
    tools_chart = charts.tool_usage_chart(
        used, title=tr("Tools"), sub=span,
        marks=[_ico(_tool_icon(name), "", "sm") for name, _ in used],
    )
    heat = (
        charts.week_heatmap(grid, title=tr("Call times"), unit="calls", zone=zone)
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
    return page(body, title=tr("Activity statistics"), wide=True, email=email, current="logs")


# ---------------------------------------------------------------------------
# Administration
# ---------------------------------------------------------------------------


def not_found_page(email: str = "") -> str:
    body = _focus("search", tr("Page not found"), tr("Nothing here, or not for your account."),
                  f'<a class="btn big" href="/">{icon("layout-dashboard")}{tr("Back to the dashboard")}</a>',
                  tone="idle")
    return page(body, title=tr("Page not found"), email=email)


def _number(value: int | None) -> str:
    return num(value)


def _size(octets: int | None) -> str:
    """A size in binary units: IMAP quotas count in blocks of 1,024 bytes."""
    if octets is None:
        return ""
    value = float(octets)
    for unit in (N_("bytes"), N_("KiB"), N_("MiB"), N_("GiB"), N_("TiB")):
        if value < 1024 or unit == "TiB":
            return f"{num(value)} {tr(unit)}" if unit == "bytes" else f"{num(value, 1)} {tr(unit)}"
        value /= 1024
    return ""  # pragma: no cover


def _ago(stamp: float, now: float, never: str = "") -> str:
    """How long ago, with the exact UTC time on hover."""
    from mail_mcp.activity import humanise_age

    if not stamp:
        return esc(never or tr("Never"))
    return f'<time title="{esc(_utc(stamp))}">{esc(humanise_age(stamp, now))}</time>'


def _duration(seconds: float) -> str:
    if seconds < 60:
        return f"{num(seconds)} s"
    minutes = seconds / 60
    if minutes < 60:
        return f"{num(minutes)} min"
    if minutes < 48 * 60:
        return f"{num(minutes / 60, 1)} h"
    return trn("{count} day", "{count} days", round(minutes / 1440))


def _date(stamp: float) -> str:
    import time as _time

    return _time.strftime("%Y-%m-%d", _time.gmtime(stamp)) if stamp else ""


def _long_date(stamp: float) -> str:
    """"3 Mar 2026", in the language of the page (UTC)."""
    import time as _time

    day = _time.gmtime(stamp)
    return i18n.day_month_year(day.tm_mday, day.tm_mon, day.tm_year)


SIGNUP_STATES = {
    "closed": (
        N_("Closed"),
        "good",
        N_("Only the users listed here can sign in."),
    ),
    "invite": (
        N_("Open with an invite code"),
        "attn",
        N_("Anyone with the code in MAIL_ONBOARD_CODE can sign up. Remove "
           "MAIL_OPEN_REGISTRATION to close it."),
    ),
    "open": (
        N_("Open to anyone"),
        "bad",
        N_("Anyone who reaches this gateway can sign up. Set MAIL_ONBOARD_CODE to "
           "require a code, or remove MAIL_OPEN_REGISTRATION."),
    ),
}


def _env_names(text: str) -> str:
    """Escape a sentence, then set the environment variables it names as code."""
    return re.sub(r"(MAIL_[A-Z_]+(?:=1)?)", r"<code>\1</code>", esc(text))


def _user_badges(user: dict[str, Any], me: str, now: float) -> str:
    """Owner or Administrator, You, and where an invited account stands."""
    out = ""
    if user["is_owner"]:
        out += _badge(tr("Owner"), "default")
    elif user.get("admin"):
        out += _badge(tr("Administrator"), "default")
    if user["user_id"] == me:
        out += _badge(tr("You"), "idle")
    if not user["passkeys"]:
        expires = user.get("invite_expires_at", 0)
        if expires and expires > now:
            out += _badge(tr("Invited"), "attn")
        elif expires:
            out += _badge(tr("Invitation expired"), "bad")
        else:
            out += _badge(tr("No passkey"), "bad")
    return out


ADMIN_SECTIONS = [
    ("users", N_("Users")),
    ("index", N_("Mail indexing")),
    ("calendars", N_("Calendar indexing")),
    ("files", N_("File indexing")),
    ("articles", N_("Article indexing")),
    ("log", N_("Activity log")),
    ("signup", N_("Sign-up")),
    ("system", N_("System")),
]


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
    section: str = "users",
) -> str:
    """Every account on the gateway, the mail they hold, the index, the log:
    the key figures, then one section at a time, picked in the menu beside it."""
    mailboxes = sum(len(user["mailboxes"]) for user in users)
    calendars = sum(len(user["calendars"]) for user in users)
    counted = [user["messages"] for user in users if user["messages"] is not None]
    counted_boxes = sum(user["counted"] for user in users)
    counting = any(user["counting"] for user in users)
    calls = sum(user["calls_7d"] for user in users)
    failed = sum(user["failed_7d"] for user in users)
    signup_label, signup_kind, signup_text = SIGNUP_STATES[signup]
    signup_label, signup_text = tr(signup_label), tr(signup_text)

    # --- key figures, as tiles
    faces = "".join(_avatar(user.get("name") or user["email"], "sm") for user in users[:5])
    more_faces = f'<span class="faces-more">+{len(users) - 5}</span>' if len(users) > 5 else ""
    users_tile = _stat(
        "users", tr("Users"), _number(len(users)),
        f'<span class="faces">{faces}{more_faces}</span>',
    )
    boxes_tile = _stat(
        "mail", tr("Mailboxes"), _number(mailboxes),
        _chip(esc(trn("{count} calendar", "{count} calendars", calendars)), "calendar"),
    )
    if counted:
        messages_tile = _stat(
            "mails", tr("Messages"), _number(sum(counted)),
            f"<span>{esc(trn('in {done} of {count} mailbox', 'in {done} of {count} mailboxes', mailboxes, done=num(counted_boxes)))}</span>",
        )
    elif counting:
        messages_tile = _stat("mails", tr("Messages"), tr("Counting"))
    else:
        messages_tile = _stat("mails", tr("Messages"), tr("None"),
                              f"<span>{tr('no mailbox counted')}</span>")
    active = sum(1 for user in users if user["calls_7d"])
    calls_tile = _stat(
        "activity", tr("Calls, 7 days"), _number(calls),
        f'<span title="{esc(trn("{count} failed call", "{count} failed calls", failed))}">'
        f'{esc(trn("{count} user active", "{count} users active", active))}</span>',
    )

    # --- users
    rows = "".join(_user_row(user, me, now) for user in users)
    count_again = (
        f'{_tip(tr("The messages are counted on the mail servers once an hour."))}'
        '<form method="post" action="/admin/count">'
        f'<button class="small secondary" data-busy="{tr("Starting")}">{icon("refresh-cw")}'
        f'{tr("Count again")}</button></form>'
    )
    users_html = (
        f'<ul class="rows user-rows">{rows}</ul>{_counting_status(counting)}'
        if rows
        else _empty("users", tr("No user yet."))
    )

    typed = new_user or {}
    add_user = f"""{_notice(error, "error")}
<form method="post" action="/admin/users/new" class="stack-form">
  <label class="field" for="new_name">{tr('Name')}<input id="new_name" name="name" type="text"
    maxlength="{NAME_MAX}" autocomplete="off" value="{esc(typed.get('name', ''))}"></label>
  <label class="field" for="new_email">{tr('Email')}<input id="new_email" name="email" type="email"
    required autocomplete="off" placeholder="{tr('someone@example.com')}"
    value="{esc(typed.get('email', ''))}"></label>
  <div class="check-line"><label class="check" for="new_admin">
    <input type="checkbox" id="new_admin" name="admin" value="1"{" checked" if typed.get("admin") else ""}>
    <span>{tr('Administrator')}</span></label>
    {_tip(tr("Sees every account, and adds, changes and deletes users."))}</div>
  <button type="submit" data-busy="{tr('Creating')}">{icon("user-plus")}{tr("Create user")}</button>
  <p class="note">{tr('You get a link for them, valid 7 days.')}</p>
</form>"""

    shown = [key for key, _ in ADMIN_SECTIONS if (
        key in ("users", "signup")
        or (key == "index" and index.get("enabled"))
        or (key == "calendars" and (index.get("calendars") or {}).get("enabled"))
        or (key == "files" and (index.get("file_index") or {}).get("enabled"))
        or (key == "articles" and (index.get("feed_index") or {}).get("enabled"))
        or (key in ("log", "system") and system)
    )]
    if section not in shown:
        section = "users"
    menu = "".join(
        f'<a href="/admin{"" if key == "users" else "?section=" + key}"'
        f'{_CURRENT if key == section else ""}>{tr(label)}</a>'
        for key, label in ADMIN_SECTIONS if key in shown
    )
    if section == "users":
        pane = (f'<div class="bento">'
                f'{_tile(users_html, title=tr("Users"), name="users", ident="users", action=count_again)}'
                f'{_tile(add_user, title=tr("Add a user"), name="user-plus", ident="add-user")}</div>')
    elif section in ("index", "calendars", "files", "articles"):
        pane = index_sections(index, now, busy=index_busy,
                              only={"index": "mail"}.get(section, section))
    elif section == "log":
        pane = f'<div class="bento">{_activity_log_section(system, now)}</div>'
    elif section == "system":
        pane = f'<div class="bento">{_system_section(system, now)}</div>'
    else:
        signup_icon = {"closed": "lock", "invite": "key-round"}.get(signup, "globe")
        signup_tone = _TONES.get(signup_kind, "")
        pane = '<div class="bento">' + _tile(
            f'<div class="fact-line">{_ico(signup_icon, signup_tone, "sm")}<span>'
            f"<strong>{esc(signup_label)}</strong> {_env_names(signup_text)}</span></div>",
            title=tr("Sign-up"), name="user-plus", ident="signup",
        ) + "</div>"
    # The version and the uptime are in the System section, the form to add
    # a user under the list: the head is the title alone.
    body = f"""
<div class="hero">
  <div><h1>{tr('Administration')}</h1></div>
</div>
{_notice(notice, "ok")}
<div class="bento">{users_tile}{boxes_tile}{messages_tile}{calls_tile}</div>
<div class="section-split admin-split">
  <nav class="section-nav" aria-label="{tr('Sections')}">{menu}</nav>
  <div class="section-body admin-pane">{pane}</div>
</div>
"""
    return page(body, title=tr("Administration"), wide=True, email=email, current="admin")


def _user_row(user: dict[str, Any], me: str, now: float) -> str:
    """One account: its face, its address and roles, then what it holds."""
    href = f"/admin/users/{esc(user['user_id'])}"
    last = user["last_sign_in"]
    signed = (
        f'<span class="mini" title="{esc(tr("Last sign-in: {time}", time=_utc(last)))}">{icon("clock")}'
        f"{esc(_short_age(last, now))}</span>"
        if last
        else f'<span class="mini" title="{tr("Never signed in")}">{icon("clock")}{tr("Never")}</span>'
    )
    calls_title = (
        trn("Calls in 7 days, {count} failed", "Calls in 7 days, {count} failed", user["failed_7d"])
        if user["failed_7d"] else tr("Calls in 7 days")
    )
    calls = (
        f'<span class="mini" title="{esc(calls_title)}">{icon("activity")}'
        f'{esc(_number(user["calls_7d"]))}</span>'
    )
    minis = (
        f'<span class="mini" title="{esc(trn("{count} connector", "{count} connectors", len(user["connectors"])))}">'
        f'{icon("plug")}{num(len(user["connectors"]))}</span>'
        f'<span class="mini" title="{esc(trn("{count} mailbox", "{count} mailboxes", len(user["mailboxes"])))}">'
        f'{icon("mail")}{num(len(user["mailboxes"]))}</span>'
        f"{_user_messages(user)}{calls}{signed}"
    )
    who = user.get("name") or user["email"]
    return f"""<li>{_avatar(who)}
  <div class="row-main"><div class="row-line"><a class="row-title" href="{href}">{esc(who)}</a>{_user_badges(user, me, now)}</div>
  <span class="row-sub minis">{minis}</span></div>
  <div class="row-end"><a class="btn small secondary" href="{href}">{tr('Manage')}</a></div>
</li>"""


def _user_messages(user: dict[str, Any]) -> str:
    """The messages of a user: a figure, or why there is none yet."""
    if user["messages"] is not None:
        boxes = len(user["mailboxes"])
        partial = user["counted"] < boxes
        title = (trn("Messages, {done} of {count} mailbox counted",
                     "Messages, {done} of {count} mailboxes counted", boxes,
                     done=num(user["counted"])) if partial else tr("Messages"))
        return (
            f'<span class="mini" title="{esc(title)}">{icon("mails")}'
            f'{esc(_number(user["messages"]))}'
            + (f"<small>{user['counted']}/{boxes}</small>" if partial else "")
            + "</span>"
        )
    if not user["mailboxes"]:
        return ""
    if user["counting"]:
        return _badge(tr("Counting"), "idle")
    return _badge(tr("Not counted"), "attn")


def _counting_status(counting: bool) -> str:
    """What reloads the page once the counts are in. The Messages tile and
    the chip of each user already say it counts: read out, not shown."""
    if not counting:
        return ""
    return (
        '<p class="sr-only" role="status" data-poll="/admin/counts">'
        f'{tr("Counting the messages on the mail servers.")}</p>'
    )


RETENTION_OPTIONS = [
    ("off", N_("None")),
    ("24h", N_("24 hours")),
    ("7d", N_("7 days")),
    ("30d", N_("30 days")),
    ("90d", N_("90 days")),
    ("1y", N_("1 year")),
    ("forever", N_("Forever")),
]
# The same choices, as short as a segmented control needs them.
_RETENTION_SHORT = {"off": N_("None"), "24h": N_("24 h"), "7d": N_("7 d"), "30d": N_("30 d"),
                    "90d": N_("90 d"), "1y": N_("1 year"), "forever": N_("Forever")}


def _segmented(name: str, legend: str, options: list[tuple[str, str]], current: str,
               short: dict[str, str] | None = None, *, ident: str = "",
               labelled_by: str = "") -> str:
    """A choice among a few, as a row of buttons: radio buttons underneath.

    ``ident`` names the group, so a script reads it as one field;
    ``labelled_by`` points at a visible name instead of ``legend``."""
    items = "".join(
        f'<label title="{esc(label)}"><input type="radio" name="{esc(name)}" '
        f'value="{esc(value)}"{" checked" if value == current else ""}>'
        f"<span>{esc((short or {}).get(value, label))}</span></label>"
        for value, label in options
    )
    named = (f' aria-labelledby="{esc(labelled_by)}"' if labelled_by
             else f' aria-label="{esc(legend)}"')
    mark = f' id="{esc(ident)}"' if ident else ""
    return f'<div class="choice" role="radiogroup"{mark}{named}>{items}</div>'


def _activity_log_section(system: dict[str, Any], now: float) -> str:
    retention = system["retention"]
    if retention == "off":
        state = _badge(tr("Not recording"), "idle")
    else:
        state = _badge(tr("Keeps {period}", period=tr(system["retention_label"]).lower())
                       if retention != "forever" else tr("Keeps every call"), "default")
    oldest = system["log_oldest"]
    facts = _strip(
        _fact(_ico("activity", "", "sm"), _number(system["log_calls"]), tr("calls kept")),
        _fact(_ico("history", "", "sm"), _short_age(oldest, now) if oldest else tr("None"),
              tr("oldest call")),
        _fact(_ico("hard-drive", "", "sm"), _size(system["log_bytes"] or 0), tr("on disk")),
    )
    form = f"""<form method="post" action="/admin/activity" class="choice-form">
  <span class="choice-label">{tr('Duration')}</span>
  <div class="choice-row">
  {_segmented("retention", tr("Retention"), [(v, tr(t)) for v, t in RETENTION_OPTIONS], retention, {k: tr(t) for k, t in _RETENTION_SHORT.items()})}
  <button type="submit" class="small" data-busy="{tr('Saving')}">{tr('Save')}</button>
  {_tip(tr("A shorter duration deletes the older calls once you confirm. None deletes the log and records nothing."))}
  </div>
</form>"""
    return _tile(f"{facts}{form}", title=tr("Activity log"), name="scroll-text",
                 span="span-8 xl-span-4", ident="activity-log", action=state)


def _system_section(system: dict[str, Any], now: float) -> str:
    tokens = system["tokens"]
    facts = [
        ("tag", tr("Version"), esc(system["version"])),
        ("cpu", "Python", esc(system["python"])),
        ("database", "SQLite", esc(system["sqlite"])),
        ("power", tr("Running for"), f'<time title="{esc(_utc(system["started_at"]))}">'
                                 f'{esc(_duration(system["uptime"]))}</time>'),
        ("memory-stick", tr("Memory in use"), esc(_size(system["memory_bytes"]))
         if system["memory_bytes"] else tr("Not reported")),
        ("hard-drive", tr("Connection store"), esc(_size(system["store_bytes"] or 0))),
        ("history", tr("Message count history"), esc(_size(system["history_bytes"] or 0))),
        ("bot", tr("MCP tools"), esc(system["tools"])),
        ("key", tr("Valid access tokens"), esc(_number(tokens["access"]))),
        ("refresh-cw", tr("Valid refresh tokens"), esc(_number(tokens["refresh"]))),
        ("fingerprint", tr("Passkeys"), esc(_number(system["passkeys"]))),
        ("plug", tr("Connectors"), esc(_number(system["connectors"]))),
    ]
    facts_html = "".join(
        f"<div><dt>{icon(name)}{esc(label)}</dt><dd>{value}</dd></div>"
        for name, label, value in facts
    )
    return _tile(f'<dl class="facts">{facts_html}</dl>', title=tr("System"), name="server",
                 span="span-12 xl-span-5", ident="system")


def _gauge(label: str, share: float | None, value: str, *, tone: str = "",
           title: str = "", count: str = "") -> str:
    """A small bar with its word under it, for a row of figures; ``count``
    adds what was done out of the whole, under the bar."""
    hover = f' title="{esc(title)}"' if title else ""
    done = f'<small class="gauge-count">{esc(count)}</small>' if count else ""
    return (
        f'<div class="gauge"{hover}>{_level(share, value, label, tone=tone, size="sm")}'
        f"{done}<span>{esc(label)}</span></div>"
    )


def _out_of(done: int, total: int) -> str:
    """"3 120 / 13 000": how many were done out of how many."""
    return f"{_number(done)} / {_number(total)}"


def _reading_gauge(label: str, pair: tuple[int, int] | None, *, on: bool = True,
                   stopped: bool = False) -> str:
    """How far one reading has gone, as a gauge: off, stopped, waiting, or a share."""
    if not on:
        return _gauge(label, None, tr("Off"), tone="idle")
    if stopped:
        return _gauge(label, None, tr("Stop"), tone="bad",
                      title=tr("{name}: stopped", name=label))
    if pair is None:
        return _gauge(label, None, tr("Wait"), tone="idle",
                      title=tr("{name}: waiting", name=label))
    done, total = pair
    if total <= 0:
        return _gauge(label, None, "0", tone="idle", title=tr("{name}: nothing to read", name=label))
    if done >= total:
        return _gauge(label, 1.0, pct(1), tone="good", count=_out_of(total, total),
                      title=tr("{name}: all {total}", name=label, total=_number(total)))
    share = done * 100 // total  # never 100% before the end
    return _gauge(label, done / total, pct(share / 100), count=_out_of(done, total),
                  title=tr("{name}: {done} of {total}, {share}", name=label, done=_number(done),
                           total=_number(total), share=pct(share / 100)))


def _files_words(figures: dict[str, Any], ocr: bool, backlog: int = 0) -> list[str]:
    """What reading the attached files of a mailbox gave, a sentence a line:
    files, then OCR, then how many messages the counts cover."""
    lines = [tr("{read} read, {failed} failed", read=_number(figures["files"]),
                failed=_number(figures["failed"]))]
    if ocr:
        line = tr("OCR: {text} with text, {blank} without, {failed} failed",
                  text=_number(figures["ocr"]), blank=_number(figures["ocr_blank"]),
                  failed=_number(figures["ocr_failed"]))
        if backlog:
            line += ", " + trn("{count} message left", "{count} messages left", backlog)
        lines.append(line)
    return lines


def _state_badge(status: dict[str, Any] | None, reading: bool) -> tuple[str, str]:
    """The state of one indexed account, as a badge, and what went wrong."""
    if status is None:
        return _badge(tr("Waiting"), "idle"), ""
    if status["error"]:
        return _badge(tr("Failed"), "bad"), tr("Last round failed: {error}", error=status["error"])
    if reading:
        return _badge(tr("Reading"), "attn"), ""
    return _badge(tr("Up to date"), "good"), ""


def _index_section(index: dict[str, Any], now: float, live: str = "") -> str:
    if not index.get("enabled"):
        return ""
    boxes = index["mailboxes"]
    meaning = index.get("meaning") or {}
    files = index.get("files") or {}
    if not index["available"]:
        state = _badge(tr("Unavailable"), "bad")
    elif not boxes:
        state = _badge(tr("No mailbox indexed"), "idle")
    elif index["failing"]:
        state = _badge(trn("{count} failing", "{count} failing", index["failing"]), "bad")
    elif index["backlog"] or index["waiting"] or index["meaning_left"]:
        state = _badge(tr("Reading"), "attn")
    elif index["running"]:
        state = _badge(tr("Updating"), "default")
    else:
        state = _badge(tr("Up to date"), "good")
    stopped = bool(meaning.get("enabled") and not meaning.get("available"))

    # --- the whole index, at a glance: what it read, the files, the themes,
    # what it takes. The detail of each figure is in its tooltip.
    total = index["messages"] + index["backlog"]
    if index["backlog"]:
        text_tip = trn("{count} message left to read", "{count} messages left to read",
                       index["backlog"])
    else:
        text_tip = tr("Every message read")
    reading = [
        _fact(_level(index["messages"] / total if total else None,
                    pct(index["messages"] * 100 // total / 100) if total else "-",
                    tone="good" if not index["backlog"] else "", size="sm"),
              _out_of(index["messages"], total), tr("Text"), title=text_tip),
    ]
    if meaning.get("enabled"):
        if not meaning["available"]:
            reading.append(_fact(_ico("brain", "bad", "sm"), tr("Stopped"), tr("Natural language"),
                                 title=meaning["problem"] or tr("no model")))
        elif meaning["mailboxes"] and meaning["total"]:
            done, whole = meaning["done"], meaning["total"]
            reading.append(_fact(
                _level(done / whole, pct(done * 100 // whole / 100),
                      tone="good" if done >= whole else "", size="sm"),
                _out_of(done, whole), tr("Natural language"),
                title=tr("{name}: {done} of {total}, {share}", name=tr("Natural language"),
                         done=_number(done), total=_number(whole),
                         share=pct(done * 100 // whole / 100))))
    if index["round_finished_at"]:
        took = _duration(index["round_seconds"])
        reading.append(_fact(
            _ico("clock", "", "sm"), _short_age(index["round_finished_at"], now),
            tr("last round"),
            title=tr("last round, {took}, every {interval}", took=took,
                     interval=_duration(index["interval"]))
            if index["interval"] else tr("last round, {took}", took=took)))
    attached = []
    if files.get("mailboxes"):
        attached.append(_fact(_ico("paperclip", "", "sm"), _number(files["files"]), tr("Files"),
                              title=tr("files read, {failed} failed",
                                       failed=_number(files["failed"]))))
    if files.get("ocr_mailboxes"):
        attached.append(_fact(_ico("scan-text", "", "sm"), _number(files["ocr"]),
                              tr("scans with text")))
    naming = index.get("naming") or {}
    named = [_naming_fact(naming, now)] if naming.get("enabled") else []
    storage = [_fact(_ico("memory-stick", "", "sm"), _size(index["memory_bytes"]),
                     tr("in memory"))]
    if index["snapshot_bytes"] is not None:
        storage.append(_fact(_ico("lock", "", "sm"), _size(index["snapshot_bytes"]),
                             tr("on disk")))
    else:
        storage.append(_fact(_ico("lock", "idle", "sm"), tr("No file"), tr("Not written yet")))
    strip = _fact_groups(
        (tr("Messages"), reading), (tr("Attachments"), attached), (tr("Themes"), named),
        (tr("Storage"), storage),
        tip=tr(
            "Text: messages read, with their attachments as each mailbox asks. "
            "Natural language: newest first. Files: messages whose attached files are read.")
        + (" " + tr("Themes: a language model names the themes of the home page, apart "
                    "from the index and at low priority, on {threads} threads.",
                    threads=num(naming["threads"]))
           if naming.get("enabled") else ""),
    )

    # --- each mailbox; whose it is only when they are not all one person's
    owners = len({box["owner"] for box in boxes}) > 1
    rows = []
    for box in boxes:
        status, detail = box["status"], box["detail"]
        left = 0
        if box["vectors"]:
            done, whole = box["vectors"]
            left = whole - done
        badge, note = _state_badge(status, bool(status and status["backlog"]) or bool(left))
        if status is None:
            note = tr("Waiting for its first round.")
        reads = (tr("Attachments and OCR") if box["ocr"] else tr("Attachments")
                 if box["attachments"] else tr("Messages only"))
        if detail:
            reads += f", {trn('{count} folder', '{count} folders', detail['folders'])}"
        chips = ([f'<span class="mini">{icon("user")}{esc(box["owner"])}</span>'] if owners else [])
        chips.append(f'<span class="mini">{icon("folder")}{esc(reads)}</span>')
        if detail and detail["oldest"] and detail["newest"]:
            span = tr("{start} to {end}", start=_long_date(detail["oldest"]),
                      end=_long_date(detail["newest"]))
            chips.append(f'<span class="mini">{icon("calendar-days")}{esc(span)}</span>')
        text = _reading_gauge(
            tr("Text"), (status["messages"], status["messages"] + status["backlog"]) if status
            else None)
        by_meaning = _reading_gauge(tr("Natural language"), box["vectors"], on=bool(box["semantic"]),
                                    stopped=stopped)
        if not box["attachments"]:
            attached = _gauge(tr("Files"), None, tr("Off"), tone="idle")
        elif not box.get("files"):
            attached = _gauge(tr("Files"), None, tr("Wait"), tone="idle",
                              title=tr("{name}: waiting", name=tr("Files")))
        else:
            # How many messages had their files read, of those whose files
            # are read: the ones indexed before the counts are read again.
            figures = box["files"]
            tip = " ".join(f"{line}." if not line.endswith(".") else line
                           for line in _files_words(figures, box["ocr"],
                                                    status["backlog"] if status else 0))
            done, whole = min(figures["counted"], figures["readable"]), figures["readable"]
            if whole <= 0:
                attached = _gauge(tr("Files"), None, "0", tone="idle", title=tip)
            else:
                finished = done >= whole
                attached = _gauge(
                    tr("Files"), done / whole, pct(1 if finished else done * 100 // whole / 100),
                    count=_out_of(done, whole),
                    tone=("warn" if figures["failed"] else "good") if finished else "",
                    title=tip,
                )
            chips.append(f'<span class="mini" title="{esc(tip)}">{icon("paperclip")}'
                         f'{esc(trn("{count} file", "{count} files", figures["files"]))}</span>')
        updated = (
            f'<time class="row-age" title="{esc(_utc(status["synced_at"]))}">'
            f'{esc(_short_age(status["synced_at"], now))}</time>'
            if status and status["synced_at"] else ""
        )
        # The normal state needs no badge: then the cell says when it last read.
        status_cell = updated if badge == _badge(tr("Up to date"), "good") else f"{badge}{updated}"
        rows.append(
            f"""<tr>
  <td class="index-what"><a class="row-title" href="/admin/mailboxes/{esc(box["account_id"])}">{esc(box["address"])}</a>
  <span class="row-sub minis">{"".join(chips)}</span>{f'<span class="row-note">{esc(note)}</span>' if note else ""}</td>
  <td class="index-gauge"><span class="label">{tr("Text")}</span>{text}</td>
  <td class="index-gauge"><span class="label">{tr("Natural language")}</span>{by_meaning}</td>
  <td class="index-gauge"><span class="label">{tr("Files")}</span>{attached}</td>
  <td class="index-state"><span class="label">{tr("Status")}</span>{status_cell}</td>
</tr>"""
        )
    listing = (
        f'<div class="table-wrap"><table class="index-table stack"><thead><tr>'
        f'<th scope="col">{tr("Mailbox")}</th><th scope="col">{tr("Text")}</th>'
        f'<th scope="col">{tr("Natural language")}</th><th scope="col">{tr("Files")}</th>'
        f'<th scope="col" class="num">{tr("Status")}</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table></div>'
        if rows
        else _empty("database", tr("No mailbox indexed. Turn it on in the settings of a mailbox."))
    )
    problem = _notice(tr("The index cannot run: {problem}.", problem=index["problem"]), "error") if (
        not index["available"]
    ) else ""
    action = (
        '<form method="post" action="/admin/index/round">'
        f'<button class="small secondary" data-busy="{tr("Starting")}">{icon("refresh-cw")}'
        f'{tr("Update now")}</button></form>'
        if index["available"] and boxes
        else ""
    )
    return _tile(
        f"{problem}{strip if index['available'] and boxes else ''}{listing}",
        title=tr("Mail indexing"), name="database", span="span-12", ident="index",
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
        state = _badge(tr("Unavailable"), "bad")
    elif not rows_data:
        state = _badge(tr("No calendar indexed"), "idle")
    elif calendars["failing"]:
        state = _badge(trn("{count} failing", "{count} failing", calendars["failing"]), "bad")
    elif calendars["waiting"] or calendars["meaning_left"]:
        state = _badge(tr("Reading"), "attn")
    else:
        state = _badge(tr("Up to date"), "good")
    owners = len({row["owner"] for row in rows_data}) > 1
    rows = []
    for row in rows_data:
        status = row["status"]
        left = 0
        if row["vectors"]:
            done, total = row["vectors"]
            left = total - done
        badge, note = _state_badge(status, bool(left))
        if status is None:
            note = tr("Waiting for its first round.")
            counts = ""
        else:
            counts = (
                f'<span class="mini" title="{tr("Events")}">{icon("calendar")}'
                f'{esc(trn("{count} event", "{count} events", status["events"]))}</span>'
                f'<span class="mini" title="{tr("Tasks")}">{icon("list-checks")}'
                f'{esc(trn("{count} task", "{count} tasks", status["tasks"]))}</span>'
            )
        by_meaning = _reading_gauge(tr("Natural language"), row["vectors"], on=bool(row["semantic"]),
                                    stopped=stopped)
        updated = (
            f'<time class="row-age" title="{esc(_utc(status["synced_at"]))}">'
            f'{esc(_short_age(status["synced_at"], now))}</time>'
            if status and status["synced_at"] else ""
        )
        status_cell = updated if badge == _badge(tr("Up to date"), "good") else f"{badge}{updated}"
        rows.append(
            f"""<tr>
  <td class="index-what"><span class="row-title">{esc(row["address"])}</span>
  <span class="row-sub minis">{f'<span class="mini">{icon("user")}{esc(row["owner"])}</span>' if owners else ""}{counts}</span>{f'<span class="row-note">{esc(note)}</span>' if note else ""}</td>
  <td class="index-gauge"><span class="label">{tr("Natural language")}</span>{by_meaning}</td>
  <td class="index-state"><span class="label">{tr("Status")}</span>{status_cell}</td>
</tr>"""
        )
    listing = (
        f'<div class="table-wrap"><table class="index-table stack"><thead><tr>'
        f'<th scope="col">{tr("Account")}</th><th scope="col">{tr("Natural language")}</th>'
        f'<th scope="col" class="num">{tr("Status")}</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table></div>'
        if rows
        else _empty("calendar-days",
                    tr("No calendar account indexed. Turn it on in the settings of a calendar account."))
    )
    problem = _notice(tr("The calendar index cannot run: {problem}.", problem=calendars["problem"]),
                      "error") if (
        not calendars["available"]
    ) else ""
    tip = _tip(tr("Every event and task is read again every 15 minutes, and right after the "
               "agent changes one."))
    return _tile(f"{problem}{listing}", title=tr("Calendar indexing"), name="calendar-days",
                 span="span-12", ident="calendar-index", action=f"{live}{tip}{state}")


def _article_index_section(
    articles: dict[str, Any], stopped: bool, now: float, live: str = ""
) -> str:
    """Where the index of the articles stands, for each FreshRSS account."""
    if not articles.get("enabled"):
        return ""
    rows_data = articles["accounts"]
    if not articles["available"]:
        state = _badge(tr("Unavailable"), "bad")
    elif not rows_data:
        state = _badge(tr("No FreshRSS indexed"), "idle")
    elif articles["failing"]:
        state = _badge(trn("{count} failing", "{count} failing", articles["failing"]), "bad")
    elif articles["waiting"] or articles["meaning_left"]:
        state = _badge(tr("Reading"), "attn")
    else:
        state = _badge(tr("Up to date"), "good")
    owners = len({row["owner"] for row in rows_data}) > 1
    rows = []
    for row in rows_data:
        status = row["status"]
        left = 0
        if row["vectors"] and not stopped:
            done, total = row["vectors"]
            left = total - done
        badge, note = _state_badge(status, bool(left))
        if status is None:
            note = tr("Waiting for its first round.")
            counts = ""
        else:
            counts = (
                f'<span class="mini" title="{tr("Articles")}">{icon("newspaper")}'
                f'{esc(trn("{count} article", "{count} articles", status["articles"]))}</span>'
                f'<span class="mini" title="{tr("Unread")}">{icon("circle-dot")}'
                f'{esc(trn("{count} unread", "{count} unread", status["unread"]))}</span>'
            )
        by_meaning = _reading_gauge(tr("Natural language"), row["vectors"],
                                    on=bool(row["semantic"]), stopped=stopped)
        updated = (
            f'<time class="row-age" title="{esc(_utc(status["synced_at"]))}">'
            f'{esc(_short_age(status["synced_at"], now))}</time>'
            if status and status["synced_at"] else ""
        )
        status_cell = updated if badge == _badge(tr("Up to date"), "good") else f"{badge}{updated}"
        rows.append(
            f"""<tr>
  <td class="index-what"><span class="row-title">{esc(row["address"])}</span>
  <span class="row-sub minis">{f'<span class="mini">{icon("user")}{esc(row["owner"])}</span>' if owners else ""}{counts}</span>{f'<span class="row-note">{esc(note)}</span>' if note else ""}</td>
  <td class="index-gauge"><span class="label">{tr("Natural language")}</span>{by_meaning}</td>
  <td class="index-state"><span class="label">{tr("Status")}</span>{status_cell}</td>
</tr>"""
        )
    listing = (
        f'<div class="table-wrap"><table class="index-table stack"><thead><tr>'
        f'<th scope="col">{tr("Account")}</th><th scope="col">{tr("Natural language")}</th>'
        f'<th scope="col" class="num">{tr("Status")}</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table></div>'
        if rows
        else _empty("newspaper",
                    tr("No FreshRSS account indexed. Turn it on in the settings of a FreshRSS "
                       "account."))
    )
    problem = _notice(tr("The article index cannot run: {problem}.", problem=articles["problem"]),
                      "error") if not articles["available"] else ""
    tip = _tip(tr("New and changed articles are read every 15 minutes, and the states right "
                  "after the agent marks articles."))
    return _tile(f"{problem}{listing}", title=tr("Article indexing"), name="newspaper",
                 span="span-12", ident="article-index", action=f"{live}{tip}{state}")


def _file_index_section(
    files: dict[str, Any], stopped: bool, now: float, live: str = ""
) -> str:
    """Where the index of the files stands, for each share."""
    if not files.get("enabled"):
        return ""
    rows_data = files["shares"]
    if not files["available"]:
        state = _badge(tr("Unavailable"), "bad")
    elif not rows_data:
        state = _badge(tr("No share indexed"), "idle")
    elif files["failing"]:
        state = _badge(trn("{count} failing", "{count} failing", files["failing"]), "bad")
    elif files["waiting"] or files["pending"] or files["meaning_left"]:
        state = _badge(tr("Reading"), "attn")
    else:
        state = _badge(tr("Up to date"), "good")
    owners = len({row["owner"] for row in rows_data}) > 1
    rows = []
    for row in rows_data:
        status = row["status"]
        left = status["pending"] if status else 0
        if row["vectors"] and not stopped:
            done, total = row["vectors"]
            left += total - done
        badge, note = _state_badge(status, bool(left))
        if status is None:
            note = tr("Waiting for its first round.")
            counts = ""
        else:
            counts = (
                f'<span class="mini" title="{tr("Files")}">{icon("files")}'
                f'{esc(trn("{count} file", "{count} files", status["files"]))}</span>'
                f'<span class="mini" title="{tr("Folders")}">{icon("folder")}'
                f'{esc(trn("{count} folder", "{count} folders", status["folders"]))}</span>'
            )
        text = _reading_gauge(tr("Text"), row["text"])
        by_meaning = _reading_gauge(tr("Natural language"), row["vectors"],
                                    on=bool(row["semantic"]), stopped=stopped)
        updated = (
            f'<time class="row-age" title="{esc(_utc(status["synced_at"]))}">'
            f'{esc(_short_age(status["synced_at"], now))}</time>'
            if status and status["synced_at"] else ""
        )
        status_cell = updated if badge == _badge(tr("Up to date"), "good") else f"{badge}{updated}"
        rows.append(
            f"""<tr>
  <td class="index-what"><span class="row-title">{esc(row["address"])}</span>
  <span class="row-sub minis">{f'<span class="mini">{icon("user")}{esc(row["owner"])}</span>' if owners else ""}{counts}</span>{f'<span class="row-note">{esc(note)}</span>' if note else ""}</td>
  <td class="index-gauge"><span class="label">{tr("Text")}</span>{text}</td>
  <td class="index-gauge"><span class="label">{tr("Natural language")}</span>{by_meaning}</td>
  <td class="index-state"><span class="label">{tr("Status")}</span>{status_cell}</td>
</tr>"""
        )
    listing = (
        f'<div class="table-wrap"><table class="index-table stack"><thead><tr>'
        f'<th scope="col">{tr("Share")}</th><th scope="col">{tr("Text")}</th>'
        f'<th scope="col">{tr("Natural language")}</th>'
        f'<th scope="col" class="num">{tr("Status")}</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table></div>'
        if rows
        else _empty("files", tr("No share indexed. Turn it on in the settings of a share."))
    )
    problem = _notice(tr("The file index cannot run: {problem}.", problem=files["problem"]),
                      "error") if not files["available"] else ""
    tip = _tip(tr("Every folder is listed again every hour, and right after the agent changes "
                  "a file. Only new and changed files are read."))
    return _tile(f"{problem}{listing}", title=tr("File indexing"), name="files",
                 span="span-12", ident="file-index", action=f"{live}{tip}{state}")


def _naming_fact(naming: dict[str, Any], now: float) -> str:
    """The language model of the theme names: the batch it is naming, or
    the last one, or why it stopped."""
    if naming["running"]:
        return _fact(
            _ico("sparkles", "", "sm"),
            trn("{count} theme to name", "{count} themes to name", naming["groups"]),
            tr("naming for {took}, at low priority", took=_duration(now - naming["since"])),
        )
    if not naming["available"]:
        return _fact(_ico("sparkles", "bad", "sm"), tr("Stopped"),
                     naming["problem"] or tr("no model"))
    if naming["last_at"]:
        return _fact(
            _ico("sparkles", "", "sm"), _short_age(naming["last_at"], now), tr("last naming"),
            title=trn("last naming: {count} theme in {took}",
                      "last naming: {count} themes in {took}",
                      naming["last_groups"], took=_duration(naming["last_seconds"])),
        )
    return _fact(_ico("sparkles", "idle", "sm"), tr("Idle"), tr("theme naming"))


def admin_indexes_fragment(
    index: dict[str, Any], now: float, *, busy: bool, only: str = ""
) -> str:
    """The index sections alone, for the admin page to put in place of its own."""
    return _with_csrf(index_sections(index, now, busy=busy, only=only))


def index_sections(index: dict[str, Any], now: float, *, busy: bool, only: str = "") -> str:
    """The mail and calendar index sections of the admin page (``only``:
    "mail" or "calendars", one of them); while an index is still reading,
    the page fetches them again every 10 seconds."""
    meaning = index.get("meaning") or {}
    stopped = bool(meaning.get("enabled") and not meaning.get("available"))
    source = "/admin/indexes" + (f"?only={only}" if only else "")
    refresh = f' data-refresh="{source}"' if busy else ""
    live = (
        f'<span class="chip live" title="{tr("Updates by itself every 10 seconds while reading.")}">'
        f'{icon("refresh-cw")}{tr("Live")}</span>'
        if busy
        else ""
    )
    on_mail = bool(index.get("enabled")) and only in ("", "mail")
    on_calendars = not on_mail and only in ("", "calendars")
    return (
        f'<div id="indexes" class="bento"{refresh}>'
        + (_index_section(index, now, live if on_mail else "") if only in ("", "mail") else "")
        + (_calendar_index_section(
            index.get("calendars") or {}, stopped, now, live if on_calendars else ""
        ) if only in ("", "calendars") else "")
        + (_file_index_section(
            index.get("file_index") or {}, stopped, now, live if only == "files" else ""
        ) if only in ("", "files") else "")
        + (_article_index_section(
            index.get("feed_index") or {}, stopped, now, live if only == "articles" else ""
        ) if only in ("", "articles") else "")
        + "</div>"
    )


def _storage(count: Any) -> str:
    if count is None or count.used_kb is None:
        return f'<span class="muted">{tr("Not reported")}</span>'
    used = _size(count.used_kb * 1024)
    if not count.limit_kb:
        return esc(used)
    share = count.used_kb * 100 / count.limit_kb
    return esc(tr("{used} of {limit}", used=used, limit=_size(count.limit_kb * 1024))) + (
        f'<span class="block muted small-text">{esc(tr("{share} used", share=pct(share / 100)))}</span>'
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
    who = user.get("name") or user["email"]
    user_id = esc(user["user_id"])
    boxes = user["mailboxes"]
    indexed = sum(1 for box in boxes if box["indexed"])
    messages = (
        _number(user["messages"]) if user["messages"] is not None
        else (tr("Counting") if user["counting"] else tr("None"))
    )
    kpis = (
        '<div class="bento">'
        + _stat("fingerprint", tr("Passkeys"), num(len(user["passkeys"])),
                f"<span>{esc(tr('last sign-in {age}', age=_plain_ago(user['last_sign_in'], now)))}</span>")
        + _stat("mail", tr("Mailboxes"), num(len(boxes)),
                f"<span>{esc(trn('{count} indexed', '{count} indexed', indexed))}</span>")
        + _stat("mails", tr("Messages"), messages,
                f"<span>{esc(tr('in {done} of {total}', done=num(user['counted']), total=num(len(boxes))))}</span>"
                if boxes else "")
        + _stat("activity", tr("Calls, 7 days"), _number(user["calls_7d"]))
        + "</div>"
    )

    box_rows = []
    for box in boxes:
        count = box["count"]
        chips = []
        if box["counting"] and count is None:
            chips.append(_chip(tr("Counting"), "loader"))
        elif count is None:
            chips.append(_chip(tr("Not counted"), "circle-dashed"))
        elif count.error:
            chips.append(_chip(tr("Not read"), "circle-alert", title=count.error))
        else:
            chips.append(_chip(_number(count.total), "mails",
                               title=trn("{count} folder, counted {age}", "{count} folders, counted {age}",
                                         count.folders, age=_plain_ago(count.counted_at, now))))
            chips.append(_chip(esc(trn("{count} unread", "{count} unread", count.unseen)), "mail"))
            if count.used_kb is not None:
                used = _size(count.used_kb * 1024)
                text = (tr("{used} of {limit}", used=used, limit=_size(count.limit_kb * 1024))
                        if count.limit_kb else used)
                chips.append(_chip(esc(text), "hard-drive"))
        if box["indexed"]:
            status = box["index_status"]
            chips.append(_chip(
                esc(trn("{count} indexed", "{count} indexed", status["messages"])) if status
                else tr("Index waiting"),
                "database", title=tr("With attachments") if box["attachments"] else "",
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
        if box_rows else _empty("mail", tr("No mailbox."))
    )
    calendar_rows = "".join(
        f"""<li>{_ico("calendar", "", "sm")}
  <div class="row-main"><span class="row-title">{esc(c["address"])}</span>
  <span class="row-sub mono">{esc(c["url"])}</span></div>
  <div class="row-end">{_chip(esc(c["connector"]), "plug")}{calendar_badge(c["read_only"])}</div></li>"""
        for c in user["calendars"]
    )
    connector_rows = "".join(
        f"""<li>{_avatar(c["label"] or tr("Connector"))}
  <div class="row-main"><span class="row-title">{esc(c["label"] or tr("Connector"))}</span>
  <span class="row-sub">{esc(_date(c["created_at"]))}</span></div>
  <div class="row-end">{_chip(num(c["mailboxes"]), "mail", title=tr("Mailboxes"))}{_chip(num(c["calendars"]), "calendar", title=tr("Calendars"))}</div></li>"""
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
            f'{icon("trash-2")}{tr("Delete")}</a>'
        )
    rights = (
        tr("Sees every account and manages users.")
        if user["is_owner"] or user.get("admin")
        else tr("Sees and manages only their own connectors.")
    )
    if invite_link:
        invitation = _tile(
            f'<ul class="rows">{_copy_row("invite-link", tr("Invitation link"), invite_link, "link")}</ul>'
            '<p id="copy-status" class="status" role="status" aria-live="polite"></p>',
            title=tr("Link"), name="send", span="span-12",
            action=_tip(tr("Opening it lets {email} create their passkey. It works once, "
                           "for 7 days, and is not shown again.", email=who)),
        )
    elif not user["passkeys"]:
        expires = user.get("invite_expires_at", 0)
        if expires and expires > now:
            state = tr("Waiting for their passkey. The link works until {date}.",
                       date=_date(expires))
        elif expires:
            state = tr("The link expired before they created their passkey.")
        else:
            state = tr("No passkey: nobody can sign in to this account.")
        invitation = _tile(
            f'<div class="fact-line">{_ico("hourglass", "warn", "sm")}<span>{esc(state)}</span>'
            f'<form method="post" action="/admin/users/{user_id}/invite">'
            f'<button class="secondary small" data-busy="{tr("Creating")}">{icon("refresh-cw")}{tr("New link")}'
            "</button></form></div>",
            title=tr("Invitation"), name="send", span="span-12",
            action=_tip(tr("A new link replaces the previous one, which stops working.")),
        )
    else:
        invitation = ""
    actions = (
        f'<div class="hero-actions"><a class="btn secondary" href="/admin/users/{user_id}/edit">'
        f'{icon("pencil")}{tr("Edit")}</a>'
        f'<a class="btn secondary" href="/admin/users/{user_id}/signout" '
        f'title="{tr("Closes every browser session of this account. Its agents keep working.")}">'
        f'{icon("log-out")}{tr("Sign out everywhere")}</a>{delete}</div>'
    )
    body = f"""
{_crumbs([(tr("Administration"), "/admin")], who)}
<div class="hero">
  {_avatar(who, "lg")}
  <div><h1>{esc(who)}</h1>
  <p class="hero-sub">{badges} {esc(rights)} {esc(tr("Added {date}.", date=_date(user["created_at"])))}</p></div>
  {actions}
</div>
{_notice(notice, "ok")}
<div class="bento">{invitation}</div>
{kpis}
<div class="bento">
  {_tile(mailboxes, title=tr("Mailboxes"), name="mail", span="span-12", ident="mailboxes")}
  {_tile(f'<ul class="rows">{calendar_rows}</ul>', title=tr("Calendars"), name="calendar", span="span-12", ident="calendars") if calendar_rows else ""}
  {_tile(f'<ul class="rows">{connector_rows}</ul>' if connector_rows else _empty("plug", tr("No connector.")), title=tr("Connectors"), name="plug", span="span-6", ident="connectors")}
  {_tile(f'<ul class="rows">{passkey_rows}</ul>' if passkey_rows else _empty("fingerprint", tr("No passkey: this account cannot sign in.")), title=tr("Passkeys"), name="fingerprint", span="span-6", ident="passkeys")}
</div>
"""
    return page(body, title=who, wide=True, email=email, current="admin")


def _plain_ago(stamp: float, now: float) -> str:
    from mail_mcp.activity import humanise_age

    return humanise_age(stamp, now) if stamp else tr("never")


def admin_user_form_page(
    email: str,
    *,
    user_id: str,
    values: dict[str, Any],
    rights_locked: str = "",
    error: str = "",
    current_email: str = "",
) -> str:
    """Change an account's name, address and whether it is an administrator.

    ``current_email`` is what the pages call the account now (its name, else
    its address), for the way back: ``values`` holds what was typed.
    """
    checked = " checked" if values.get("admin") else ""
    if rights_locked:
        rights = (
            '<label class="check" for="admin">'
            f'<input type="checkbox" id="admin" name="admin" value="1"{checked} disabled>'
            f"<span><strong>{tr('Administrator.')}</strong> {esc(rights_locked)}</span></label>"
        )
    else:
        rights = (
            '<label class="check" for="admin">'
            f'<input type="checkbox" id="admin" name="admin" value="1"{checked}>'
            f"<span><strong>{tr('Administrator.')}</strong> "
            + tr("Can see every account on the admin page, and create, change and delete users.")
            + "</span></label>"
        )
    body = f"""
{_header(tr("Change a user"), trail=[
    (tr("Administration"), "/admin"),
    (current_email or values.get("email", "") or tr("User"), f"/admin/users/{user_id}"),
])}
{_notice(error, "error")}
<form method="post" action="/admin/users/{esc(user_id)}/edit">
  <div class="sheet">
    <label class="field" for="name">{tr('Name')}<input id="name" name="name" type="text"
      maxlength="{NAME_MAX}" autocomplete="off" value="{esc(values.get("name", ""))}"></label>
    <label class="field" for="email">{tr('Email')}<span class="hint">{tr('The address they sign in with. Their passkey keeps working; the name their device shows for it does not change.')}</span><input id="email" name="email" type="email" required
      autocomplete="off" value="{esc(values.get("email", ""))}"></label>
  </div>
  <fieldset class="scope">
    <legend>{tr('Rights')}</legend>
    {rights}
  </fieldset>
  <div class="form-foot">
    <div class="actions">
      <button type="submit" data-busy="{tr('Saving')}">{tr('Save changes')}</button>
      <a class="btn secondary" href="/admin/users/{esc(user_id)}">{tr('Cancel')}</a>
    </div>
  </div>
</form>
"""
    return page(body, title=tr("Change a user"), email=email, current="admin")


ROLE_NAMES = {
    "inbox": N_("Inbox"),
    "sent": N_("Sent"),
    "archive": N_("Archive"),
    "drafts": N_("Drafts"),
    "junk": N_("Junk"),
    "trash": N_("Trash"),
    "all": N_("All Mail"),
    "flagged": N_("Starred"),
    "other": N_("Other folders"),
}


def _month_points(months: list[tuple[str, int]]) -> tuple[str, list[Any]]:
    """Mail received (or events) per month, or per year past three years of it."""

    def index(key: str) -> int:
        year, month = (int(part) for part in key.split("-"))
        return year * 12 + month

    if months and index(months[-1][0]) - index(months[0][0]) >= 36:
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
                i18n.short_month(month) if month in (4, 7, 10) else ""
            )
            points.append(charts.Point(label, key, counts.get(key, 0)))
            if key >= last:
                break
            year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return "Month", points


def _signed(value: int | None) -> str:
    """+1,204 or \u2212320, with a real minus sign."""
    if value is None:
        return tr("None yet")
    return ("+" if value >= 0 else "\u2212") + num(abs(value))


# ---------------------------------------------------------------------------
# Statistics shared by the mailbox, calendar and dashboard pages
# ---------------------------------------------------------------------------


def _share(part: int, whole: int) -> str:
    return pct(part / whole) if whole else tr("None")


def _panel(inner: str, *, wide: bool = False) -> str:
    return f'<div class="panel{" wide" if wide else ""}">{inner}</div>' if inner else ""


def _panels(*items: str) -> str:
    inner = "".join(item for item in items if item)
    return f'<div class="panels">{inner}</div>' if inner else ""


def _block(ident: str, title: str, inner: str, *, aside: str = "", level: int = 2,
           name: str = "", cls: str = "") -> str:
    """A part of a long page: a heading, an optional link beside it, the content.
    (``name``, an icon, is no longer drawn: the heading says it.)"""
    mark = ""
    return (
        f'<section class="part{" " + cls if cls else ""}" aria-labelledby="{esc(ident)}">'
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
    shown: list[str] | None = None, top: int | None = None,
) -> str:
    """A ranking; ``faces`` puts each name's initials before it, ``icons`` an
    icon by name; ``top``, the value of a full bar."""
    marks = None
    if faces:
        marks = [_avatar(name, "sm") for name, _ in items]
    elif icons is not None:
        marks = [_ico(icons.get(name, "file"), "", "sm") for name, _ in items]
    chart = charts.tool_usage_chart(items, title=title, unit=unit, sub=sub, notes=notes,
                                    marks=marks, shown=shown, top=top)
    if chart:
        return chart
    return _empty_chart(title, empty, sub) if empty else ""


# The buttons of a switched panel: which ranking it shows.
_SWITCHES = {
    "by": [("address", N_("Addresses")), ("domain", N_("Domains"))],
    "p": [("30", N_("30 days")), ("all", N_("All"))],
}


def _switcher(ident: str, title: str, views: list[tuple[dict[str, str], str]], *,
              bare: bool = False) -> str:
    """Several rankings of the same people in one panel: a row of buttons picks
    the one shown, by address or by domain, over 30 days or over all the
    indexed mail. The stylesheet hides the others, with no script; each keeps
    its caption for a screen reader. ``bare`` leaves out the panel and the
    title, for a panel that already has them."""
    views = [(keys, html) for keys, html in views if html]
    if not views:
        return ""
    groups = []
    for dim, options in _SWITCHES.items():
        present = [(key, label) for key, label in options
                   if any(keys.get(dim) == key for keys, _ in views)]
        if len(present) < 2:
            continue
        items = "".join(
            f'<label><input type="radio" class="sw-{dim}-{key}" name="{esc(ident)}-{dim}" '
            f'value="{key}"{" checked" if not number else ""}><span>{esc(tr(label))}</span></label>'
            for number, (key, label) in enumerate(present)
        )
        named = tr("Period") if dim == "p" else title
        groups.append(f'<div class="choice" role="radiogroup" aria-label="{esc(named)}">{items}</div>')
    shown = "".join(
        f'<div class="sw-view {" ".join(f"v-{dim}-{key}" for dim, key in keys.items())}">{html}</div>'
        for keys, html in views
    )
    controls = f'<div class="sw-controls">{"".join(groups)}</div>' if groups else ""
    if bare:
        return f'<div class="switcher">{controls}{shown}</div>'
    return (
        f'<div class="panel switcher"><div class="sw-head"><h3 class="panel-title">{esc(title)}</h3>'
        f"{controls}</div>{shown}</div>"
    )


# Attached files by kind, as icons.
KIND_ICONS = {
    "PDF": "file-text", N_("Images"): "image", N_("Documents"): "file-text",
    N_("Spreadsheets"): "chart-column", N_("Presentations"): "layers", N_("Archives"): "archive",
    N_("Calendar invitations"): "calendar", N_("Attached messages"): "mail",
    N_("Audio and video"): "file", N_("Other"): "file",
}
# Folders by role, as icons.
ROLE_ICONS = {
    "Inbox": "inbox", "Sent": "send", "Archive": "archive", "Drafts": "square-pen",
    "Junk": "shield-alert", "Trash": "trash-2", "All Mail": "mails", "Starred": "tag",
    "Other folders": "folder",
}


def _fact(visual: str, value: str, label: str, *, title: str = "") -> str:
    """One fact of a strip: a picture (a bar, an icon), a figure, a word;
    ``title`` gives the detail on hover. An icon is kept only when its tone
    says something needs attention: otherwise it only decorates."""
    hover = f' title="{esc(title)}"' if title else ""
    if visual.startswith('<span class="ico') and not any(
            f"tone-{tone}" in visual.split(">", 1)[0] for tone in _ALERT):
        visual = ""
    return (
        f'<div class="fact"{hover}>{visual}<div><strong>{esc(value)}</strong>'
        f"<span>{esc(label)}</span></div></div>"
    )


def _fact_groups(*groups: tuple[str, list[str]], tip: str = "") -> str:
    """Facts sorted under short headings, a column each: read by group
    rather than as one long line."""
    shown = "".join(
        f'<div class="facts-group"><p class="facts-title">{esc(title)}</p>{"".join(facts)}</div>'
        for title, facts in groups
        if any(facts)
    )
    if not shown:
        return ""
    return f'<div class="facts-groups">{shown}{_tip(tip) if tip else ""}</div>'


def _strip(*facts: str, tip: str = "") -> str:
    """Facts in a row, read at a glance; ``tip`` explains, out of the way."""
    shown = "".join(fact for fact in facts if fact)
    if not shown:
        return ""
    return f'<div class="strip">{shown}{_tip(tip) if tip else ""}</div>'


def _pct_level(part: int, whole: int, tone: str = "") -> str:
    """A bar for a share whose figure stands beside it."""
    return _level(part / whole if whole else None, "", tone=tone, size="sm")


def _sentence(*parts: str) -> str:
    """Short facts as one line of text rather than a grid of boxes."""
    text = " ".join(part for part in parts if part)
    return f'<p class="lead">{esc(text)}</p>' if text else ""


# The chart of the mail received, by the period shown (admin.RECEIVED_PERIODS).
_RECEIVED_TITLES = {
    "hour": N_("Mail received per hour"),
    "day": N_("Mail received per day"),
    "week": N_("Mail received per week"),
    "month": N_("Mail received per month"),
    "year": N_("Mail received per year"),
}
_RECEIVED_OPTIONS = [
    ("24h", N_("Last 24 hours"), N_("24 h")),
    ("7d", N_("Last 7 days"), N_("7 days")),
    ("30d", N_("Last 30 days"), N_("30 days")),
    ("90d", N_("Last 90 days"), N_("90 days")),
    ("1y", N_("Last year"), N_("1 year")),
    ("all", N_("All indexed mail"), N_("All")),
]


def received_period_form(action: str, hidden: dict[str, str], current: str) -> str:
    """The period of the chart of the mail received: a row of buttons that
    loads the page again on the chart."""
    fields = "".join(
        f'<input type="hidden" name="{esc(name)}" value="{esc(value)}">'
        for name, value in hidden.items()
    )
    options = [(key, tr(label)) for key, label, _ in _RECEIVED_OPTIONS]
    short = {key: tr(label) for key, _, label in _RECEIVED_OPTIONS}
    return (
        f'<form method="get" action="{esc(action)}#volume" class="period-bar" '
        f'aria-label="{tr("Period shown")}" data-auto>{fields}'
        + _segmented("received", tr("Period"), options, current, short)
        + f'<button type="submit" class="small">{tr("Show")}</button></form>'
    )


def _received_chart(received: dict[str, Any]) -> str:
    """The mail received and its spam over a period read from the index."""
    points = [
        charts.DayPoint(label=bucket.label, full=bucket.full, ok=bucket.ok, failed=bucket.failed)
        for bucket in received["buckets"]
    ]
    sub = next((tr(label) for key, label, _ in _RECEIVED_OPTIONS if key == received["key"]),
               received["label"])
    chart = charts.daily_activity_chart(
        points, title=tr(_RECEIVED_TITLES[received["unit"]]),
        names=(tr("Received"), tr("Spam")), sub=sub,
        empty=tr("No mail arrived in this period."),
    )
    if received["key"] in ("90d", "1y", "all"):
        chart += (f'<p class="chart-note">'
                  f'{esc(tr("Spam: only what Junk still holds. Servers empty it after a while."))}'
                  "</p>")
    return chart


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
    totals: Any = None,
    state: str = "",
    received: dict[str, Any] | None = None,
    period_form: str = "",
) -> list[tuple[str, str, str]]:
    """The statistics of one mailbox or of several, as ``(id, label, html)``.

    The mail received, read and answered in 30 days are key figures of the
    page (:func:`_reading_kpis`), not a line of the Volume section.

    ``people`` shows who writes and who is written to: only to the mailbox's
    own user. ``index`` and ``senders`` come from the full-text index, for
    the mailboxes it reads. ``state`` says why the last 30 days are missing.

    ``totals`` (mailstats.AllMail, from the index) puts the people written
    to, the spam and the files over all the indexed mail instead of the last
    30 days.
    """
    from mail_mcp import mailstats

    blocks: list[tuple[str, str, str]] = []
    month = tr("Last 30 days")

    # --- volume: what arrives day by day first, across; then two by two the
    # mail sent and the hours, the months and the folders; the long curve last.
    volume = []
    if received is not None:  # another period than the last 30 days, from the index
        volume.append(_panel(period_form + _received_chart(received), wide=True))
    elif recent is None:
        volume.append(_panel(
            period_form + f'<p class="panel-empty">{esc(state or tr("Not read yet."))}</p>',
            wide=True))
    else:
        days = [
            charts.DayPoint(label=str(int(day[8:])), full=day, ok=recent.received[index_],
                            failed=recent.spam[index_])
            for index_, day in enumerate(recent.days)
        ]
        volume.append(_panel(period_form + charts.daily_activity_chart(
            days, title=tr("Mail received per day"), names=(tr("Received"), tr("Spam")), sub=month,
            empty=tr("No mail arrived in the last 30 days."),
        ), wide=True))
    if recent is not None and recent.has_sent:
        sent_points = [
            charts.Point(str(int(day[8:])), day, recent.sent[index_])
            for index_, day in enumerate(recent.days)
        ]
        volume.append(_panel(charts.column_chart(
            sent_points, title=tr("Mail sent per day"), value_name="Messages",
            unit="messages", column="Day", sub=month,
        ) or _empty_chart(tr("Mail sent per day"), tr("No mail sent in the last 30 days."), month)))
    if index:
        volume.append(_panel(charts.week_heatmap(
            index["week_grid"], title=tr("Arrival times"), unit="messages", zone=zone,
            sub=tr("All indexed mail, hours in {zone}", zone=zone),
        )))
    elif recent is not None:
        volume.append(_panel(charts.week_heatmap(
            recent.grid, title=tr("Arrival times"), unit="messages", zone=zone,
            sub=tr("Last 30 days, hours in {zone}", zone=zone),
        )))
    if index:
        column, month_points = _month_points(index["months"])
        volume.append(_panel(charts.column_chart(
            month_points,
            title=tr("Mail received per month") if column == "Month"
            else tr("Mail received per year"), value_name="Messages",
            unit="messages", column=column, label_every=1 if column == "Month" else None,
            sub=tr("All indexed mail"),
        )))
        volume.append(_panel(_ranked(
            [(tr(ROLE_NAMES[role]) if role in ROLE_NAMES else role, value)
             for role, value in index["roles"]],
            title=tr("Folders"), unit="messages", sub=tr("All indexed mail"),
            empty=tr("No indexed mail."), icons={tr(name): mark for name, mark in ROLE_ICONS.items()},
        )))
    # Two by two below the first: a lone panel at the end goes across.
    halves = len(volume) - 1
    volume.append(_panel(curve, wide=halves % 2 == 0))
    blocks.append(("volume", tr("Volume"), _block("volume", tr("Volume"), _panels(*volume),
                                              name="chart-column")))

    # --- who writes, who is written to: one panel each, its buttons pick the
    # addresses or the domains, the last 30 days or all the indexed mail.
    if people:
        few = 6
        received_views: list[tuple[dict[str, str], str]] = []
        if recent is not None:
            received_views += [
                ({"by": "address", "p": "30"}, _ranked(
                    mailstats.top(recent.senders, few), title=tr("Senders"), unit="messages",
                    sub=month, empty=tr("No mail received in 30 days."), faces=True)),
                ({"by": "domain", "p": "30"}, _ranked(
                    mailstats.top(recent.domains, few), title=tr("Sender domains"),
                    unit="messages", sub=month, empty=tr("No mail received in 30 days."),
                    faces=True)),
            ]
        if senders and senders[0]:
            by_address, by_domain = senders
            received_views += [
                ({"by": "address", "p": "all"}, _ranked(
                    mailstats.top(by_address, few), title=tr("Senders"), unit="messages",
                    sub=tr("All indexed mail"), empty="", faces=True)),
                ({"by": "domain", "p": "all"}, _ranked(
                    mailstats.top(by_domain, few), title=tr("Sender domains"),
                    unit="messages", sub=tr("All indexed mail"), empty="", faces=True)),
            ]
        written: list[tuple[dict[str, str], str]] = []
        if recent is not None and recent.has_sent:
            written += [
                ({"by": "address", "p": "30"}, _ranked(
                    mailstats.top(recent.recipients, few), title=tr("Recipients"),
                    unit="messages", sub=month, empty="", faces=True)),
                ({"by": "domain", "p": "30"}, _ranked(
                    mailstats.top(recent.recipient_domains, few),
                    title=tr("Recipient domains"), unit="messages", sub=month,
                    empty="", faces=True)),
            ]
        sent_anywhere = bool(written) or bool(totals is not None and totals.has_sent)
        if totals is not None and totals.has_sent:
            written += [
                ({"by": "address", "p": "all"}, _ranked(
                    mailstats.top(totals.recipients, few), title=tr("Recipients"),
                    unit="messages", sub=tr("All indexed mail"), empty="", faces=True)),
                ({"by": "domain", "p": "all"}, _ranked(
                    mailstats.top(totals.recipient_domains, few),
                    title=tr("Recipient domains"), unit="messages",
                    sub=tr("All indexed mail"), empty="", faces=True)),
            ]
        writers = _switcher("senders", tr("Senders"), received_views)
        readers = _switcher("recipients", tr("Recipients"), written)
        if not readers and sent_anywhere:
            # Sent mail, but nobody in it the index could name: one line.
            readers = (f'<div class="panel"><h3 class="panel-title">{tr("Recipients")}</h3>'
                       f'<p class="panel-empty">{tr("No sent mail indexed.")}</p></div>')
        if writers or readers:
            blocks.append(("people", tr("Correspondents"), _block(
                "people", tr("Correspondents"), _panels(writers, readers), name="users",
                cls="full part-people",
            )))

    if totals is not None:
        blocks.append(_spam_block(totals, junk=junk, junk_unseen=junk_unseen, people=people))
        files = _files_block(
            totals.files_in, totals.files_out, sent=totals.has_sent, sub=tr("All indexed mail"),
            received=tr("files received"), empty=tr("No file in the indexed mail."),
            tip=tr("Files counted in {done} of {total} messages so far.",
                   done=num(totals.counted), total=num(totals.messages))
            if totals.counted < totals.messages else "",
        )
        if files:
            blocks.append(files)
        return blocks
    if recent is None:
        return blocks

    # --- spam: what Junk holds now, then who sends it
    if recent.has_junk:
        lead = _strip(
            _fact(_ico("shield-alert", "bad"), _number(junk), tr("in Junk now"))
            if junk is not None else "",
            _fact(_ico("mail", "warn"), _number(junk_unseen), tr("unread in Junk"))
            if junk_unseen is not None else "",
        )
        tops = _switcher("spam-people", tr("Senders"), [
            ({"by": "address"}, _ranked(
                mailstats.top(recent.spam_senders, 6), title=tr("Senders"),
                unit="messages", sub=month, empty=tr("No spam in 30 days."), faces=True)),
            ({"by": "domain"}, _ranked(
                mailstats.top(recent.spam_domains, 6), title=tr("Domains"),
                unit="messages", sub=month, empty=tr("No spam in 30 days."), faces=True)),
        ], bare=True) if people else ""
        spam = _panel(lead + tops)
    else:
        spam = _empty("shield-alert", tr("No Junk folder found."))
    blocks.append(("spam", tr("Spam"), _block("spam", tr("Spam"), spam, name="shield-alert")))

    # --- attachments, when there are any
    files = _files_block(
        recent.files_in, recent.files_out, sent=recent.has_sent, sub=month,
        received=tr("files received, 30 days"), empty=tr("None in 30 days."),
    )
    if files:
        blocks.append(files)
    return blocks


def _parts(blocks: list[tuple[str, str, str]]) -> str:
    """The sections of a statistics page: from a laptop on two by two, the
    first (the volume) and the people across; a section left alone at the end
    goes across too, rather than beside a gap."""
    shown = [html for _, _, html in blocks]
    halves = [n for n, html in enumerate(shown)
              if n and not html.startswith('<section class="part full')]
    if len(halves) % 2:
        last = halves[-1]
        shown[last] = shown[last].replace('<section class="part"', '<section class="part full"', 1)
    return f'<div class="parts">{"".join(shown)}</div>'


def _spam_block(
    totals: Any, *, junk: int | None, junk_unseen: int | None, people: bool
) -> tuple[str, str, str]:
    """The spam kept in Junk, whatever its age: the servers keep no other."""
    from mail_mcp import mailstats

    if not totals.has_junk:
        spam = _empty("shield-alert", tr("No Junk folder found."))
    else:
        kept = tr("Junk")
        lead = _strip(
            _fact(_ico("shield-alert", "bad"), _number(junk if junk is not None else totals.spam),
                  tr("in Junk now")),
            _fact(_ico("mail", "warn"), _number(junk_unseen), tr("unread in Junk"))
            if junk_unseen is not None else "",
        )
        tops = _switcher("spam-people", tr("Senders"), [
            ({"by": "address"}, _ranked(
                mailstats.top(totals.spam_senders, 6), title=tr("Senders"),
                unit="messages", sub=kept, empty=tr("No spam in Junk."), faces=True)),
            ({"by": "domain"}, _ranked(
                mailstats.top(totals.spam_domains, 6), title=tr("Domains"),
                unit="messages", sub=kept, empty=tr("No spam in Junk."), faces=True)),
        ], bare=True) if people else ""
        spam = _panel(lead + tops)
    return ("spam", tr("Spam"), _block("spam", tr("Spam"), spam, name="shield-alert"))


def _files_block(
    files_in: Any, files_out: Any, *, sent: bool, sub: str, received: str, empty: str,
    tip: str = "",
) -> tuple[str, str, str] | None:
    """The files received and sent: how many, how heavy, of which kind; no
    section at all when there is none and every message is counted."""
    if not files_in.files and not (sent and files_out.files) and not tip:
        return None
    lead = _strip(
        _fact(_ico("paperclip"), _number(files_in.files), received),
        _fact(_ico("hard-drive"), _size(files_in.bytes),
              trn("in {count} message", "in {count} messages", files_in.messages))
        if files_in.files else "",
        _fact(_ico("file"), _size(files_in.largest), tr("largest")) if files_in.files else "",
        _fact(_ico("send"), _number(files_out.files),
              tr("sent, {size}", size=_size(files_out.bytes)))
        if sent and files_out.files else "",
        tip=tip,
    )
    kinds_in = files_in.by_kind()
    kinds_out = files_out.by_kind()
    kind_icons = {tr(name): mark for name, mark in KIND_ICONS.items()}
    files = _panels(
        _panel(_ranked([(tr(kind), count) for kind, count, _ in kinds_in],
                       title=tr("Files received"),
                       unit="files", sub=sub, empty=empty,
                       notes=[_size(size) for _, _, size in kinds_in], icons=kind_icons))
        if kinds_in else "",
        _panel(_ranked([(tr(kind), count) for kind, count, _ in kinds_out],
                       title=tr("Files sent"),
                       unit="files", sub=sub, empty=empty,
                       notes=[_size(size) for _, _, size in kinds_out], icons=kind_icons))
        if sent and kinds_out else "",
    )
    return ("files", tr("Attachments"), _block("files", tr("Attachments"), lead + files,
                                               name="paperclip"))


def _hours(value: float) -> str:
    return f"{num(value)} h" if value >= 10 else f"{num(value, 1)} h"


def calendar_figures(stats: Any) -> str:
    """The four figures of a calendar account, or of several."""
    return "".join([
        _kpi(tr("Next 7 days"), _number(stats.next_7),
             trn("event, {hours} booked", "events, {hours} booked", stats.next_7,
                 hours=_hours(stats.hours_next_7)), name="calendar-clock"),
        _kpi(tr("Next 30 days"), _number(stats.next_30),
             trn("event", "events", stats.next_30), name="calendar-days"),
        _kpi(tr("Past 30 days"), _number(stats.past_30),
             trn("event, {hours} booked", "events, {hours} booked", stats.past_30,
                 hours=_hours(stats.hours_past_30)), name="history"),
        _kpi(tr("Invitations"), _number(stats.invitations), name="users"),
    ])


def calendar_panels(stats: Any, *, now: float, people: bool = True) -> str:
    """Events of one calendar account or of several: every past one, the next 90 days."""
    import datetime as _dt

    from mail_mcp import mailstats

    today = _dt.date.fromtimestamp(now)
    # Every month since the first event, this one and three ahead (per year
    # past three years of them), as on the mailbox page.
    counts = dict(stats.months)
    year, month = today.year, today.month
    for _ in range(4):
        counts.setdefault(f"{year:04d}-{month:02d}", 0)
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    column, months = _month_points(sorted(counts.items()))
    monday = today - _dt.timedelta(days=today.weekday())
    weeks = []
    for offset in range(-11, 5):
        start = monday + _dt.timedelta(weeks=offset)
        weeks.append(charts.Point(
            i18n.day_month(start.day, start.month), tr("Week of {date}", date=start.isoformat()),
            round(stats.weeks.get(start.isoformat(), 0.0)),
        ))
    span = tr("Since the first event, and the next 3 months")
    title = tr("Events per month") if column == "Month" else tr("Events per year")
    per_month = charts.column_chart(
        months, title=title, value_name="Events", unit="events", column=column,
        label_every=1 if column == "Month" else None, sub=span,
    ) or _empty_chart(title, tr("No event in this period."), span)
    per_week = charts.column_chart(
        weeks, title=tr("Hours booked per week"), value_name="Hours", unit="hours",
        column="Week", label_every=2, sub=tr("Past 12 weeks and next 4"),
    )
    heat = charts.week_heatmap(
        stats.grid, title=tr("Start times"), unit="events", zone=stats.zone,
        sub=tr("All past events, hours in {zone}", zone=stats.zone),
    )
    by_calendar = _ranked(
        mailstats.top(stats.by_calendar), title=tr("Events by calendar"), unit="events",
        sub=span, empty=tr("No event in this period."),
        icons={name: "calendar" for name, _ in stats.by_calendar.items()},
    )
    met = _ranked(
        mailstats.top(stats.people, 8), title=tr("Participants"), unit="events",
        sub=tr("All past events"), empty="", faces=True,
    ) if people else ""
    unreadable = (
        _notice(tr("Could not be read: {names}.", names=", ".join(stats.unreadable)), "warn")
        if stats.unreadable else ""
    )
    # Nobody met yet: no empty panel, the calendars take the width.
    return unreadable + _panels(
        _panel(per_month, wide=True), _panel(per_week), _panel(heat),
        _panel(by_calendar, wide=not met), _panel(met),
    )


def _growth_chart(days: dict[int, int] | None, now: float, *, title: str, waiting: str) -> str:
    """How many messages there were, day by day, from the date of each message."""
    import datetime as _dt

    from mail_mcp import growth

    points = growth.curve(days, _dt.date.fromtimestamp(now)) if days else []
    chart = charts.line_chart(
        [charts.Point(day, day, value) for day, value in points],
        title=title, value_name="Messages", unit="messages",
    )
    if chart:
        return chart
    return _empty_chart(title, tr("No message yet.") if days is not None else waiting)


def _box_address(box: dict[str, Any], current: str) -> tuple[str, dict[str, str]]:
    """Where the page of a mailbox is: its path and its query string."""
    if current == "admin":
        return f"/admin/mailboxes/{box['account_id']}", {}
    return "/mailboxes/stats", {"connection_id": box["connection_id"],
                                "account_id": box["account_id"]}


def admin_mailbox_page(
    email: str, box: dict[str, Any], *, owner_id: str, now: float, zone: str
) -> str:
    """A mailbox of any user, from the admin pages: back to its user."""
    trail = [(tr("Administration"), "/admin"), (box["owner"], f"/admin/users/{owner_id}")]
    return mailbox_stats_page(email, box, now=now, zone=zone, trail=trail, current="admin")


def mailbox_stats_page(
    email: str, box: dict[str, Any], *, now: float, zone: str,
    trail: list[tuple[str, str]] | None = None, current: str = "connectors",
) -> str:
    """One mailbox in detail: how it grew, what arrives, who sends it."""
    own = trail is None  # the mailbox's user, in the Connectors section
    count = box["count"]
    good = count is not None and not count.error
    recent = count.recent if good else None
    if good:
        change = box["change_7d"]
        quota = (
            _meter([(tr("Used"), count.used_kb, "accent"),
                    (tr("Free"), max(0, count.limit_kb - count.used_kb), "idle")],
                   label=tr("Storage"), key=False, thin=True)
            if count.used_kb is not None and count.limit_kb else ""
        )
        kpis = [
            _kpi(tr("Messages"), _number(count.total),
                 tr("{change} in 7 days", change=_signed(change)) if change is not None
                 else trn("{count} folder", "{count} folders", count.folders), name="mails"),
            _kpi(tr("Unread"), _number(count.unseen),
                 tr("of {count} in the inbox", count=_number(count.inbox)), name="mail"),
            _kpi(tr("Received in 30 days"), _number(recent.total_received), (
                tr("{share} spam", share=pct(recent.spam_share))
                if recent.spam_share is not None else ""
            ), name="inbox") if recent is not None else "",
            *_reading_kpis(recent),
            # A figure the server does not give is left out, not shown as a gap.
            _kpi(
                tr("Storage"), _size(count.used_kb * 1024),
                tr("of {size}", size=_size(count.limit_kb * 1024)) if count.limit_kb else "",
                name="hard-drive", extra=quota,
            ) if count.used_kb is not None else "",
        ]
    else:
        state = tr("Counting") if box["counting"] else (tr("Failed") if count else tr("Not counted"))
        change = box["change_7d"]
        kpis = [_kpi(tr("Messages"), state, count.error if count else (
            tr("{change} in 7 days", change=_signed(change)) if change is not None else ""),
            name="mails",
            alert=bool(count and count.error))]
    if recent is None:
        if box["counting"]:
            reading = tr("Reading the last 30 days on the mail server.")
        elif count is not None and count.error:
            reading = tr("The mail server could not be read: {error}", error=count.error)
        elif count is not None and count.recent_error:
            reading = tr("The last 30 days could not be read: {error}", error=count.recent_error)
        else:
            reading = tr("The last 30 days have not been read yet.")
    else:
        reading = ""

    days = count.days if good else None
    if count is not None and count.days_error and days is None:
        waiting = tr("The dates of the messages could not all be read: {error}.",
                     error=count.days_error)
    elif box["counting"]:
        waiting = tr("Reading the date of every message.")
    else:
        waiting = tr("The dates of the messages have not been read yet.")
    curve = _growth_chart(days, now, title=tr("Messages"), waiting=waiting)

    figures = box["figures"]
    detail = box["index_detail"]
    index = figures if figures and detail else None
    blocks = mail_blocks(
        recent,
        junk=count.junk if count is not None else None,
        junk_unseen=count.junk_unseen if count is not None else None,
        people=bool(box.get("people")), zone=zone, curve=curve, index=index,
        senders=box.get("indexed_senders") if index else None,
        totals=box.get("indexed_totals") if index else None, state=reading,
        received=box.get("received") if index else None,
        period_form=received_period_form(*_box_address(box, current),
                                         box.get("received_key", "30d")) if index else "",
    )
    if index is None and box["indexed"]:
        index_note = _notice(tr("The index has not read this mailbox yet."), "info")
    elif index is None and current == "admin":
        index_note = _notice(tr("The index is off for this mailbox."), "info")
    elif index is None:
        index_note = _notice(tr("Index this mailbox in its settings to see its mail by month "
                             "and by folder."), "info")
    else:
        index_note = ""
    poll = (
        f'<p class="status status-busy" role="status" '
        f'data-poll="{"/admin/counts" if current == "admin" else "/stats/pending"}">'
        f'{tr("Reading this mailbox.")}</p>'
        if box["counting"] and recent is None
        else ""
    )
    # Under the tabs of a mailbox, a second row of links would be one too many.
    jump = (_jump([(label, ident) for ident, label, _ in blocks])
            if len(blocks) > 2 and not own else "")
    server_chip = _chip(f'<span class="mono">{esc(box["imap_host"])}</span>', "server",
                        title=tr("Mail server"))
    content = f"""
{poll}
<dl class="figures" aria-label="{tr('Key figures')}">{"".join(kpis)}</dl>
{jump}
{_parts(blocks)}
{index_note}
"""
    if own:
        head = _mailbox_head(box, "summary",
                             chips=access_badge(box["read_only"], box.get("drafts_only", False))
                             + server_chip)
        body = _workspace(head + content, box["account_id"])
    else:
        body = f"""
{_header(box["address"], trail=trail, face=box["address"])}
<div class="chips page-chips">{access_badge(box["read_only"], box.get("drafts_only", False))}
  {_chip(esc(box["connector"]), "plug", title=tr("Connector"))}
  {server_chip}</div>
{content}"""
    return page(body, title=box["address"], wide=True, email=email, current=current)


def _mailbox_head(view: dict[str, Any], tab: str, *, chips: str = "") -> str:
    """The head of every page of one mailbox: its connector, its address, its tabs."""
    cid, aid = view["connection_id"], view["account_id"]
    return _object_head(
        cid, view["connector"], view["address"], chips=chips,
        tabs=_object_tabs("mail", cid, aid), current=tab,
        aside=_object_menu("mail", cid, aid),
    )


def calendar_stats_page(email: str, view: dict[str, Any], *, now: float) -> str:
    """One calendar account in detail: what is coming, how busy the year was."""
    stats = view["stats"]
    if stats is not None and stats.error:
        state, stats = tr("The calendar server could not be read: {error}", error=stats.error), None
    elif stats is None and view["counting"]:
        state = tr("Reading the calendars on the server.")
    else:
        state = tr("The calendars have not been read yet.")
    poll = (
        '<p class="status status-busy" role="status" data-poll="/stats/pending">'
        f'{tr("Reading the calendars.")}</p>'
        if stats is None and view["counting"]
        else ""
    )
    content = (
        f'<dl class="figures" aria-label="{tr("Key figures")}">{calendar_figures(stats)}</dl>'
        + calendar_panels(stats, now=now)
        if stats is not None
        else _empty("calendar", state)
    )
    chips = (
        calendar_badge(view["read_only"])
        + _chip(f'<span class="mono">{esc(view["url"])}</span>', "server",
                title=tr("Calendar server"))
        + _chip(esc(view["timezone"]), "globe", title=tr("Time zone"))
    )
    head = _calendar_head(view, "summary", chips=chips)
    body = _workspace(f"{head}{poll}{content}", view.get("calendar_id", ""))
    return page(body, title=view["address"], wide=True, email=email, current="connectors")


def _calendar_head(view: dict[str, Any], tab: str, *, chips: str = "") -> str:
    """The head of every page of one calendar account."""
    cid, oid = view["connection_id"], view.get("calendar_id", "")
    return _object_head(
        cid, view["connector"], view["address"], chips=chips,
        tabs=_object_tabs("calendar", cid, oid), current=tab,
        aside=_object_menu("calendar", cid, oid),
    )


RULES_EXAMPLE = """require ["fileinto", "imap4flags"];
if header :contains "list-id" "newsletter.example.com" {
    addflag "\\Seen";
    fileinto "Newsletters";
    stop;
}"""


def mailbox_filters_page(email: str, view: dict[str, Any]) -> str:
    """A mailbox's rules: those the gateway runs, and the scripts on its server."""
    body = f"""
{_mailbox_head(view, "filters")}
{_block("blocklists", tr("Blocklists"), _blocklists(view), aside=_tip(tr("Each new message of the inbox is checked as it arrives: the domain of its sender and those of its links. A domain on a list catches its subdomains too.")))}
{_block("gateway", tr("Rules"), _gateway_rules(view))}
{_block("server", tr("Server filters"), _server_filters(view))}
"""
    return page(_workspace(body, view["account_id"]),
                title=tr("Filters of {address}", address=view["address"]), email=email,
                wide=True, current="connectors")


def _rules_editor(view: dict[str, Any], name: str, form_mode: bool, *, scope: str) -> str:
    """The rules as a form, or as Sieve text in a box."""
    if form_mode:
        return rule_sheet(view["sheet"], folders=view.get("folders") or [], scope=scope)
    return (
        f'<label class="field" for="{name}">{tr("Rules (Sieve)")}'
        f'<textarea id="{name}" name="{name}" class="mono" dir="ltr" rows="12" spellcheck="false" '
        f'autocomplete="off" placeholder="{esc(RULES_EXAMPLE)}">{esc(view.get(name, ""))}'
        "</textarea></label>"
    )


def _mode_switch(form_mode: bool) -> str:
    if form_mode:
        return (f'<button name="do" value="text" class="secondary quiet push">'
                f'{tr("Edit as Sieve text")}</button>')
    return (f'<button name="do" value="form" class="secondary quiet push">'
            f'{tr("Open in the form")}</button>')


def mailbox_script_page(email: str, view: dict[str, Any]) -> str:
    """One filter script of the mail server, to change in the form or as text."""
    ids = {"connection_id": view["connection_id"], "account_id": view["account_id"]}
    back = f"/mailboxes/filters?{_query(ids)}"
    new = bool(view.get("new"))
    title = tr("New filter script") if new else tr("Filter script {name}", name=view["name"])
    parts = []
    if view.get("active"):
        parts.append('<p class="lead">' + tr("It is the active script: it runs on every message "
                                             "that arrives.") + "</p>")
    elif not new:
        parts.append('<p class="lead">' + tr("This script is not active, so it does not run.")
                     + "</p>")
    if view.get("sheet_error"):
        parts.append(_notice(tr("The form cannot open this script: {error}",
                                error=view["sheet_error"]), "warn"))
    if view.get("error"):
        parts.append(_notice(view["error"], "error"))
    form_mode = view.get("sheet") is not None and view.get("mode") != "text"
    name = (
        f'<label class="field" for="script-name">{tr("Name of the script")}'
        f'<input id="script-name" name="name" dir="auto" value="{esc(view.get("name", ""))}" required '
        f'maxlength="128" autocomplete="off" spellcheck="false"></label>'
        if new else f'<input type="hidden" name="name" value="{esc(view["name"])}">'
    )
    activate = (
        f'<label class="check"><input type="checkbox" name="activate"'
        f'{" checked" if view.get("activate") else ""}> {tr("Activate")}</label>'
        if not view.get("active") else ""
    )
    parts.append(f"""<form method="post" action="/mailboxes/filters/script" class="rules-form">
  {_hidden(ids)}<input type="hidden" name="mode" value="{"form" if form_mode else "text"}">
  {'<input type="hidden" name="new" value="1">' if new else ""}
  {name}
  {_rules_editor(view, "script", form_mode, scope="server")}
  {activate}
  <div class="actions">
    <button name="do" value="save" data-busy="{tr('Saving')}">{tr('Save')}</button>
    <a class="btn secondary" href="{back}">{tr('Cancel')}</a>
    {_mode_switch(form_mode)}
  </div>
</form>""")
    if view.get("extensions"):
        parts.append(f'<p class="muted">{tr("Extensions this server knows:")} '
                     f'<span class="mono">{esc(view["extensions"])}</span></p>')
    body = f"""
{_mailbox_head(view, "filters")}
<h2 class="sub-title">{esc(title)}</h2>
<div class="panel">{"".join(parts)}</div>
"""
    return page(_workspace(body, view["account_id"]), title=title, email=email, wide=True,
                current="connectors")


_LIST_ACTIONS = (
    ("junk", N_("Move to Junk")),
    ("rules", N_("Leave in the inbox")),
)


_LIST_ACTION_ICONS = {"junk": "shield-alert", "rules": "list-filter"}


def _list_status(item: dict[str, Any], now: float) -> str:
    """Where one list stands: its size and how old it is, as two chips with
    the sentence on hover, or why it could not be downloaded."""
    if item.get("error"):
        failed = esc(tr("Download failed: {error}.", error=item["error"]))
        kept = " " + esc(tr("The last copy stays in use.")) if item.get("count") else ""
        return f'<span class="list-error">{icon("triangle-alert")}{failed}{kept}</span>'
    if item.get("fetched_at"):
        from mail_mcp.activity import humanise_age

        said = trn("{count} entry, downloaded {age}.", "{count} entries, downloaded {age}.",
                   item["count"], age=humanise_age(item["fetched_at"], now))
        return (
            f'<span class="mini" title="{esc(said)}">{icon("database")}{esc(_number(item["count"]))}</span>'
            f'<span class="mini" title="{esc(said)}">{icon("clock")}'
            f'{esc(_short_age(item["fetched_at"], now))}</span>'
        )
    return ""  # downloaded once a mailbox turns it on: nothing to show before


def _list_card(item: dict[str, Any], chosen: set[str], now: float) -> str:
    """One list: what it catches, the switch and its name, what it holds in
    two lines at most, then its size, its age and its licence."""
    ident = f"list-{item['key']}"
    what = tr(item["what"])
    licence = tr(item["licence"])
    kind = item.get("category_name") or ""
    return (
        '<div class="list-card">'
        + (f'<p class="facts-title">{esc(tr(kind))}</p>' if kind else "")
        + f'<label class="check" for="{esc(ident)}"><input type="checkbox" id="{esc(ident)}" '
        f'name="list" value="{esc(item["key"])}"{" checked" if item["key"] in chosen else ""}>'
        f'<span class="list-name">{esc(item["name"])}</span></label>'
        f'<p class="list-what" title="{esc(what)}">{esc(what)}</p>'
        f'<div class="list-meta">{_list_status(item, now)}'
        f'<a class="mini list-licence" href="{esc(item["home"])}" rel="noopener noreferrer" '
        f'target="_blank" title="{esc(tr("Licence: {licence}", licence=licence))}">'
        f'{icon("external-link")}{esc(licence)}</a></div></div>'
    )


def _blocklists(view: dict[str, Any]) -> str:
    """The community lists of fraudulent domains a mailbox's new mail is checked against."""
    if view.get("read_only"):
        return (
            '<div class="panel">' + _notice(view.get("lists_error", ""), "error")
            + '<p class="panel-empty">'
            + tr("Read only: the lists cannot move or mark the mail of this mailbox. Choose "
                 "another access in the mailbox settings to use them.")
            + "</p></div>"
        )
    now = view.get("now") or 0
    chosen = set(view.get("blocklists") or [])
    parts = []
    if view.get("lists_notice"):
        parts.append(_notice(view["lists_notice"], "ok"))
    if view.get("lists_error"):
        parts.append(_notice(view["lists_error"], "error"))
    # One grid of cards, in the order given (by category): each card says
    # what its list catches, so no row is left half empty.
    choices = (
        '<div class="list-cards">'
        + "".join(_list_card(item, chosen, now) for item in view.get("lists") or [])
        + "</div>"
    )
    action = view.get("blocklist_action") or "junk"
    # What the phishing lists add to a message, for whoever writes rules: in
    # the tip of the choice, as plain text.
    note = tr("The phishing lists also give the message the {keyword} keyword. Your rules see "
              "which list caught it in the header {header}, for example {example}.",
              keyword="$Phishing", header="X-Gateway-Blocklist",
              example='header :is "X-Gateway-Blocklist" "openphish"')
    warning = ""
    if action == "rules" and not view.get("rules_on"):
        warning = (
            f'<p class="inactive-note">{icon("triangle-alert")}'
            + tr("Turn on <strong>Gateway rules</strong> in the mailbox "
                 "settings for your rules to see it.")
            + "</p>"
        )
    cards = "".join(
        f'<label class="check card" for="list-action-{key}">'
        f'<input type="radio" id="list-action-{key}" name="action" value="{key}"'
        f'{" checked" if key == action else ""}>'
        f'<span class="card-body">{_ico(_LIST_ACTION_ICONS[key], "", "sm")}'
        f"<strong>{esc(tr(label))}</strong></span></label>"
        for key, label in _LIST_ACTIONS
    )
    hidden = _hidden({"connection_id": view["connection_id"], "account_id": view["account_id"]})
    allow = "\n".join(view.get("blocklist_allow") or [])
    parts.append(f"""<form method="post" action="/mailboxes/blocklists" class="lists-form">
  {hidden}
  <fieldset class="list-choices"><legend class="sr-only">{tr("Blocklists")}</legend>{choices}</fieldset>
  <div class="lists-settings">
    <fieldset class="list-action"><legend>{_named(tr("Action"), note)}</legend>
      <div class="choices">{cards}</div>{warning}
    </fieldset>
    <label class="field" for="list-allow">{_named(tr("Ignored domains"), tr("One a line. A domain covers its subdomains."))}
      <textarea id="list-allow" class="short" name="allow" rows="3" dir="ltr" spellcheck="false" autocomplete="off" placeholder="example.com">{esc(allow)}</textarea>
    </label>
  </div>
  <div class="actions lists-foot">
    <button name="do" value="save" data-busy="{tr('Saving')}">{tr('Save')}</button>
  </div>
</form>""")
    caught = (view.get("watch") or {}).get("caught") or []
    return (
        '<div class="panel">' + "\n".join(parts) + "</div>"
        + _panels(
            _panel(scan_panel(view)),
            _panel(_rules_table("caught", tr("Caught"), caught,
                                empty=tr("Nothing caught since the gateway started."), when=True)),
        )
    )


_SCAN_PROBLEMS = {
    "the lists are not downloaded yet": N_("the lists are not downloaded yet"),
    "the inbox was renumbered since the scan: scan it again":
        N_("the inbox was renumbered since the scan: scan it again"),
    "stopped": N_("stopped"),
    "the server refused the keywords": N_("the server refused the keywords"),
}


def _scan_problem(text: str) -> str:
    return "; ".join(tr(_SCAN_PROBLEMS[part]) if part in _SCAN_PROBLEMS else part
                     for part in text.split("; "))


def scan_panel(view: dict[str, Any]) -> str:
    """The mail already in the inbox, checked with the lists on demand: the
    button, the reading as it goes, then what was caught, ticked, to move."""
    ids = {"connection_id": view["connection_id"], "account_id": view["account_id"]}
    hidden = _hidden(ids)
    scan = view.get("scan")
    now = view.get("now") or 0
    heading = (
        f'<h3 class="panel-title">{_ico("search", "", "sm")}{tr("Scan")}'
        f'{_tip(tr("The lists check new mail as it arrives. Scan the inbox to find what is already there: nothing moves until you choose."))}</h3>'
    )
    attrs = 'class="scan" id="scan" aria-live="polite"'
    if scan and scan["running"]:
        attrs += f' data-refresh="/mailboxes/blocklists/scan?{_query(ids)}" data-every="3000"'

    def button(label: str, busy: str, cls: str = "secondary") -> str:
        return (f'<form method="post" action="/mailboxes/blocklists/scan">{hidden}'
                f'<button name="do" value="scan" class="{cls}" data-busy="{busy}">'
                f'{icon("search")}{label}</button></form>')

    parts = [heading]
    if not view.get("blocklists"):
        parts.append(f'<p class="hint">{tr("Turn a list on and save to scan the inbox.")}</p>')
    elif not scan:
        parts.append(button(tr("Scan the inbox"), tr("Scanning")))
    elif scan["running"]:
        total = scan["total"]
        said = (trn("Scanning the inbox: {done} of {count} message read.",
                    "Scanning the inbox: {done} of {count} messages read.", total,
                    done=num(scan["done"])) if total else tr("Scanning the inbox."))
        parts.append(f'<p class="lead">{esc(said)}</p>'
                     f'<progress max="{max(total, 1)}" value="{scan["done"]}">{esc(said)}</progress>')
    else:
        if scan["error"]:
            parts.append(_notice(tr("The scan stopped: {error}",
                                    error=_scan_problem(scan["error"])), "error"))
        read = trn("Scanned {count} message {age}.", "Scanned {count} messages {age}.",
                   scan["done"], age=_ago(scan["finished_at"], now))
        found = scan["found"]
        if found:
            read += " " + esc(trn(
                "{count} message caught. Untick those to keep, then move the others to Junk.",
                "{count} messages caught. Untick those to keep, then move the others to Junk.",
                len(found)))
        elif scan["moved"]:
            read += " " + esc(trn("{count} message moved to Junk.",
                                  "{count} messages moved to Junk.", scan["moved"]))
        elif not scan["error"]:
            read += " " + esc(tr("Nothing caught."))
        parts.append(f'<p class="lead">{read}</p>')
        if scan["problem"]:
            parts.append(_notice(_scan_problem(scan["problem"]), "warn"))
        if found:
            rows = []
            for item in found:
                when = (f'<span data-ts="{esc(item["date"])}">{esc(_utc(item["date"]))}</span>'
                        if item["date"] else "")
                rows.append(
                    f'<tr><td class="tick"><input type="checkbox" name="uid" value="{item["uid"]}"'
                    f' checked aria-label="{esc(tr("Move this message"))}"></td>'
                    f'<td><span class="label">{tr("Date")}</span>{when}</td>'
                    f'<td><span class="label">{tr("From")}</span>{esc(item["from"] or tr("Unknown"))}</td>'
                    f'<td><span class="label">{tr("Subject")}</span>{esc(item["subject"] or tr("(no subject)"))}</td>'
                    f'<td><span class="label">{tr("Why")}</span>{esc(_rule_result(item["said"]))}</td></tr>'
                )
            parts.append(
                f'<form method="post" action="/mailboxes/blocklists/scan">{hidden}'
                f'<div class="table-wrap"><table class="stack scan-found"><thead><tr>'
                f'<th scope="col"><span class="sr-only">{tr("Move")}</span></th>'
                f'<th scope="col">{tr("Date")}</th><th scope="col">{tr("From")}</th>'
                f'<th scope="col">{tr("Subject")}</th><th scope="col">{tr("Why")}</th>'
                f'</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
                f'<div class="actions"><button name="do" value="move" data-busy="{tr("Moving")}">'
                f'{tr("Move to Junk")}</button>'
                f'<button name="do" value="scan" class="secondary" data-busy="{tr("Scanning")}">'
                f'{tr("Scan again")}</button></div></form>'
            )
        else:
            parts.append(button(tr("Scan again"), tr("Scanning")))
    return f"<div {attrs}>" + "".join(parts) + "</div>"


def _gateway_rules(view: dict[str, Any]) -> str:
    if not view.get("rules_on"):
        return (
            '<div class="panel"><p class="panel-empty">'
            + tr("Off. Turn on <strong>Gateway rules</strong> in the mailbox "
                 "settings to sort new mail here, on any mail service.")
            + "</p></div>"
        )
    watch = view.get("watch") or {}
    now = view.get("now") or 0
    if watch.get("mode") == "idle":
        state = tr("The gateway waits for new mail and sorts it as soon as it arrives.")
    elif watch.get("mode") == "poll":
        state = tr("This server cannot announce new mail: the gateway checks the inbox every "
                   "{minutes} min at this time of day, more often when mail usually comes in.",
                   minutes=num(max(1, round(watch.get("poll_seconds", 120) / 60))))
    else:
        state = tr("The gateway is starting to watch the inbox.")
    parts = [f'<p class="lead">{esc(state)}'
             + (" " + tr("Last check {age}.", age=_ago(watch["checked_at"], now))
                if watch.get("checked_at") else "")
             + "</p>"]
    if watch.get("problem"):
        parts.append(_notice(tr("Paused: {problem}", problem=watch["problem"]), "error"))
    if view.get("rules_notice"):
        parts.append(_notice(view["rules_notice"], "ok"))
    if view.get("rules_error"):
        parts.append(_notice(view["rules_error"], "error"))
    hidden = _hidden({"connection_id": view["connection_id"], "account_id": view["account_id"]})
    sheet = view.get("sheet")
    if view.get("sheet_error"):
        parts.append(_notice(tr("The form cannot open these rules: {error}",
                                error=view["sheet_error"]), "warn"))
    form_mode = sheet is not None and view.get("rules_mode") != "text"
    parts.append(f"""<form method="post" action="/mailboxes/rules" class="rules-form">
  {hidden}<input type="hidden" name="mode" value="{"form" if form_mode else "text"}">
  {_rules_editor(view, "rules", form_mode, scope="gateway")}
  <p class="hint">{tr('They apply to mail that arrives after you save, never to mail already in the inbox.')}</p>
  <div class="actions">
    <button name="do" value="save" data-busy="{tr('Saving')}">{tr('Save')}</button>
    <button name="do" value="preview" class="secondary" data-busy="{tr('Trying')}">{tr('Try on the whole inbox')}</button>
    {_mode_switch(form_mode)}
  </div>
</form>""")
    if not form_mode:
        parts.append(f"""<details class="rules-help">
  <summary>{tr('Help')}</summary>
  <p>{tr("Rules use Sieve (RFC 5228), with what IMAP allows. Actions: <code>fileinto</code> (with <code>:copy</code> to keep the message in the inbox too, <code>:create</code> to make the folder, <code>:flags</code>), <code>keep</code>, <code>stop</code>, <code>addflag</code>, <code>setflag</code>, <code>removeflag</code>. Tests: <code>header</code>, <code>address</code>, <code>exists</code>, <code>size</code>, <code>allof</code>, <code>anyof</code>, <code>not</code>. Rules cannot forward, answer, bounce or delete mail: file it into Trash instead.")}</p>
  <pre class="script" dir="ltr"><code>{esc(RULES_EXAMPLE)}</code></pre>
</details>""")
    if view.get("trial") is not None:
        parts.append(trial_panel(view))
    recent = watch.get("recent") or []
    parts.append(_rules_table(
        "recent", tr("Sorted"), recent,
        empty=tr("Nothing sorted since the gateway started."), when=True,
    ))
    return '<div class="panel">' + "\n".join(parts) + "</div>"


_RULE_PROBLEMS = {
    "the server refused the keywords": N_("the server refused the keywords"),
}
_RULE_FLAGS = {
    "marked read": N_("marked read"),
    "marked answered": N_("marked answered"),
    "flagged": N_("flagged"),
    "marked draft": N_("marked draft"),
}


def _rule_result(text: str) -> str:
    """What the rules did to a message, as :meth:`rules.Decision.describe`
    writes it in English, in the language of the page."""
    def flags(note: str) -> str:
        if not note:
            return ""
        words = []
        for word in note[2:-1].split(", "):
            if word in _RULE_FLAGS:
                words.append(tr(_RULE_FLAGS[word]))
            elif word.startswith("tagged "):
                words.append(tr("tagged {flag}", flag=word[7:]))
            else:
                words.append(word)
        return " (" + ", ".join(words) + ")"

    parts = []
    for part in text.split("; "):
        listed = re.fullmatch(r"on (.+?) \((.+)\)", part)
        if listed:
            parts.append(tr("on {list} ({domains})", list=listed.group(1),
                            domains=listed.group(2)))
            continue
        found = re.fullmatch(r"(copied to|moved to|kept in the inbox) ?(.*?)"
                             r"( \((?:[^()]*)\))?", part)
        if part == "left in the inbox":
            parts.append(tr("left in the inbox"))
        elif found and found.group(1) == "kept in the inbox" and not found.group(2):
            parts.append(tr("kept in the inbox") + flags(found.group(3) or ""))
        elif found and found.group(1) == "copied to" and found.group(2):
            parts.append(tr("copied to {folder}", folder=found.group(2)) + flags(found.group(3) or ""))
        elif found and found.group(1) == "moved to" and found.group(2):
            parts.append(tr("moved to {folder}", folder=found.group(2)) + flags(found.group(3) or ""))
        else:
            missing = re.fullmatch(r"the folder (.+) does not exist", part)
            parts.append(tr("the folder {folder} does not exist", folder=missing.group(1))
                         if missing else part)
    out = parts[0] if parts else ""
    for part in parts[1:]:
        out = tr("{before}; {after}", before=out, after=part)
    return out


def trial_panel(view: dict[str, Any]) -> str:
    """The rules tried on the whole inbox: the reading as it goes, then what
    they would do to each message they act on. Nothing changes."""
    ids = {"connection_id": view["connection_id"], "account_id": view["account_id"]}
    trial = view.get("trial")
    now = view.get("now") or 0
    attrs = 'class="rules-list" id="preview" aria-live="polite"'
    if not trial:
        return f"<div {attrs}></div>"
    if trial["running"]:
        attrs += f' data-refresh="/mailboxes/rules/trial?{_query(ids)}" data-every="3000"'
    parts = [f'<h3 class="panel-title">{tr("Result")}</h3>']
    if trial["running"]:
        total = trial["total"]
        said = (trn("Trying the rules: {done} of {count} message read.",
                    "Trying the rules: {done} of {count} messages read.", total,
                    done=num(trial["done"])) if total else tr("Trying the rules on the inbox."))
        parts.append(f'<p class="lead">{esc(said)}</p>'
                     f'<progress max="{max(total, 1)}" value="{trial["done"]}">{esc(said)}</progress>')
    else:
        if trial["error"]:
            parts.append(_notice(tr("The try stopped: {error}",
                                    error=_scan_problem(trial["error"])), "error"))
        found = trial["found"]
        if not trial["total"] and not trial["error"]:
            parts.append(f'<p class="panel-empty">'
                         f'{esc(tr("The inbox is empty: nothing to try the rules on."))}</p>')
        elif trial["done"]:
            read = trn("Tried on {count} message {age}.", "Tried on {count} messages {age}.",
                       trial["done"], age=_ago(trial["finished_at"], now))
            read += " " + esc(trn("The rules would act on {count} of them.",
                                  "The rules would act on {count} of them.", len(found))
                              if found else tr("The rules would act on none of them."))
            parts.append(f'<p class="lead">{read}</p>')
        if found:
            parts.append(_rules_rows(found, when=False))
    return f"<div {attrs}>" + "".join(parts) + "</div>"


def _rules_table(ident: str, title: str, rows: list[dict[str, Any]], *, empty: str,
                 when: bool) -> str:
    heading = f'<h3 class="panel-title" id="{esc(ident)}">{esc(title)}</h3>'
    if not rows:
        return f'<div class="rules-list">{heading}<p class="panel-empty">{esc(empty)}</p></div>'
    return f'<div class="rules-list">{heading}{_rules_rows(rows, when=when)}</div>'


def _rules_rows(rows: list[dict[str, Any]], *, when: bool) -> str:
    """What the rules did, or would do, to each message: a table."""
    lines = []
    for row in rows:
        result = _rule_result(row["did"])
        if row.get("missing"):
            result += " " + tr("(no folder {names}: it would stay in the inbox)",
                               names=", ".join(row["missing"]))
        if row.get("problem"):
            problem = "; ".join(tr(_RULE_PROBLEMS.get(p, p)) for p in row["problem"].split("; "))
            result += f" ({problem})"
        cells = ""
        if when:
            cells += (f'<td><span class="label">{tr("When")}</span><span data-ts="{esc(row["at"])}">'
                      f'{esc(_utc(row["at"]))}</span></td>')
        cells += (
            f'<td><span class="label">{tr("From")}</span>{esc(row["from"] or tr("Unknown"))}</td>'
            f'<td><span class="label">{tr("Subject")}</span>{esc(row["subject"] or tr("(no subject)"))}</td>'
            f'<td><span class="label">{tr("Result")}</span>{esc(result)}</td>'
        )
        lines.append(f"<tr>{cells}</tr>")
    head = (f'<th scope="col">{tr("When")}</th>' if when else "") + (
        f'<th scope="col">{tr("From")}</th><th scope="col">{tr("Subject")}</th><th scope="col">{tr("Result")}</th>'
    )
    return (
        f'<div class="table-wrap"><table class="stack">'
        f'<thead><tr>{head}</tr></thead><tbody>{"".join(lines)}</tbody></table></div>'
    )


# ---------------------------------------------------------------------------
# Rules as a form
# ---------------------------------------------------------------------------

_FIELD_LABELS = {
    "from": N_("Sender (From)"),
    "to": N_("Recipient (To)"),
    "cc": N_("Copy (Cc)"),
    "tocc": N_("Recipient or copy (To, Cc)"),
    "subject": N_("Subject"),
    "list": N_("Mailing list (List-Id)"),
    "header": N_("Another header"),
    "size": N_("Size"),
    "sieve": N_("Sieve test"),
}
_OP_LABELS = {
    "contains": N_("contains"),
    "not_contains": N_("does not contain"),
    "is": N_("is"),
    "not_is": N_("is not"),
    "domain": N_("has the domain"),
    "not_domain": N_("does not have the domain"),
    "starts": N_("starts with"),
    "ends": N_("ends with"),
    "matches": N_("matches (* and ?)"),
    "not_matches": N_("does not match (* and ?)"),
    "exists": N_("is present"),
    "not_exists": N_("is absent"),
    "over": N_("is over"),
    "under": N_("is under"),
}
_ACTION_LABELS = {
    "move": N_("Move to the folder"),
    "copy": N_("Copy to the folder"),
    "read": N_("Mark as read"),
    "flag": N_("Flag"),
    "tag": N_("Add the tag"),
    "keep": N_("Keep in the inbox"),
    "sieve": N_("Sieve command"),
}
_MATCH_LABELS = (
    ("all", N_("All the conditions are met")),
    ("any", N_("Any of the conditions is met")),
    ("always", N_("For every message")),
)
_UNIT_LABELS = (("", N_("bytes")), ("K", N_("KB")), ("M", N_("MB")), ("G", N_("GB")))
_RULE_NAME_RE = re.compile(r"#[ \t]*rule:\[(.*)\]")


def _choices(pairs: list[tuple[str, str]], current: str) -> str:
    return "".join(
        f'<option value="{esc(value)}"{" selected" if value == current else ""}>{esc(label)}</option>'
        for value, label in pairs
    )


def _remove_button(label: str) -> str:
    return (f'<button type="button" class="icon-btn danger" data-remove title="{esc(label)}">'
            f'{icon("x")}<span class="sr-only">{esc(label)}</span></button>')


def _hide_unless(shown: bool) -> str:
    return "" if shown else " hidden"


def _sieve_box(name: str, text: str, label: str, css: str, shown: bool) -> str:
    """Sieve the form does not know, as written, in its place in a rule."""
    rows = min(12, text.count("\n") + 1)
    return (f'<textarea name="{name}" class="mono {css}" dir="ltr" rows="{rows}" '
            f'spellcheck="false" autocomplete="off" aria-label="{esc(label)}" data-show="sieve"'
            f'{_hide_unless(shown)}>{esc(text)}</textarea>')


def _value_box(name: str, value: str) -> str:
    """One value of a condition; the condition is met when one of them is."""
    return (f'<span class="cond-v" data-value data-or="{esc(tr("or"))}">'
            f'<input name="{name}" class="cond-value" dir="auto" value="{esc(value)}" '
            f'aria-label="{esc(tr("Value"))}" autocomplete="off" spellcheck="false">'
            f'{_remove_button(tr("Remove this value"))}</span>')


def _cond_row(key: str, cond: str, condition: rulebuilder.Condition | None) -> str:
    """One condition of a rule: what it reads, how it compares, with what
    values, or a test in Sieve."""
    condition = condition or rulebuilder.Condition("from", "contains")
    part = f"{key}.{cond}"
    field = condition.field
    sieve = field == rulebuilder.SIEVE
    fields = _choices([(name, tr(label)) for name, label in _FIELD_LABELS.items()], field)
    ops = "".join(
        f'<option value="{op}" data-fields="'
        f'{" ".join(name for name in rulebuilder.FIELDS if op in rulebuilder.OPS[name])}"'
        f'{" selected" if op == condition.op else ""}>{esc(tr(label))}</option>'
        for op, label in _OP_LABELS.items()
    )
    values, unit = list(condition.values) or [""], "K"
    if sieve:
        values = [""]
    elif field == "size":
        found = re.fullmatch(r"(\d+)([KMG]?)", values[0].upper())
        if found:
            values[0], unit = found.group(1), found.group(2)
    units = _choices([(code, tr(label)) for code, label in _UNIT_LABELS], unit)
    boxes = "".join(_value_box(f"{part}.value", value) for value in values)
    add = tr("Add a value")
    plain = not sieve and not condition.op.endswith("exists")
    text = condition.values[0] if sieve and condition.values else ""
    return f"""<li class="cond" data-cond>
  <input type="hidden" name="{key}.cond" value="{cond}">
  <select name="{part}.field" data-field aria-label="{tr('Field')}">{fields}</select>
  <input name="{part}.header" class="cond-header" dir="ltr" value="{esc(condition.header)}" placeholder="{tr('Header name')}" aria-label="{tr('Header name')}" autocomplete="off" spellcheck="false" data-show="header"{_hide_unless(field == "header")}>
  <select name="{part}.op" data-op aria-label="{tr('Comparison')}"{_hide_unless(not sieve)}>{ops}</select>
  <span class="cond-values" data-values{_hide_unless(plain)}>{boxes}<button type="button" class="icon-btn" data-add="value" title="{esc(add)}"{_hide_unless(field != "size")}>{icon("plus")}<span class="sr-only">{esc(add)}</span></button></span>
  <select name="{part}.unit" class="cond-unit" aria-label="{tr('Unit')}" data-show="size"{_hide_unless(field == "size")}>{units}</select>
  {_sieve_box(f"{part}.sieve", text, tr("Sieve test"), "cond-sieve", sieve)}
  {_remove_button(tr("Remove this condition"))}
</li>"""


def _act_row(key: str, act: str, action: rulebuilder.Action | None, folders: str) -> str:
    """One action of a rule, with its folder or tag, or a command in Sieve."""
    action = action or rulebuilder.Action("move")
    part = f"{key}.{act}"
    sieve = action.kind == rulebuilder.SIEVE
    kinds = _choices([(kind, tr(label)) for kind, label in _ACTION_LABELS.items()], action.kind)
    value = "" if sieve else action.value
    shown = action.kind in ("move", "copy", "tag")
    return f"""<li class="act" data-act>
  <input type="hidden" name="{key}.act" value="{act}">
  <select name="{part}.kind" data-kind aria-label="{tr('Action')}">{kinds}</select>
  <input name="{part}.value" class="act-value" dir="auto" value="{esc(value)}" list="{folders}" data-list="{folders}" placeholder="{tr('Folder')}" data-folder="{tr('Folder')}" data-tag="{tr('Tag')}" aria-label="{tr('Folder or tag')}" autocomplete="off" spellcheck="false"{_hide_unless(shown)}>
  {_sieve_box(f"{part}.sieve", action.value if sieve else "", tr("Sieve command"), "act-sieve", sieve)}
  {_remove_button(tr("Remove this action"))}
</li>"""


def _item_tools() -> str:
    up, down = tr("Move up"), tr("Move down")
    return (
        '<div class="rule-tools">'
        f'<button type="button" class="icon-btn" data-move="up" title="{esc(up)}">'
        f'{icon("arrow-up")}<span class="sr-only">{esc(up)}</span></button>'
        f'<button type="button" class="icon-btn" data-move="down" title="{esc(down)}">'
        f'{icon("arrow-down")}<span class="sr-only">{esc(down)}</span></button>'
        f'{_remove_button(tr("Remove this rule"))}</div>'
    )


def _branch_box(item: str, key: str, kind: str, branch: rulebuilder.Branch, folders: str) -> str:
    """One branch of a rule: the if, an elsif or the else, with its
    conditions and actions; ``key`` names its boxes."""
    word = {"if": tr("If"), "elsif": tr("Else if"), "else": tr("Otherwise")}[kind]
    always = branch.match == "always"
    head = f'<span class="rule-word">{word}</span>'
    marks = ""
    if kind != "if":
        marks = (f'<input type="hidden" name="{item}.branch" value="{key.rsplit(".", 1)[1]}">'
                 f'<input type="hidden" name="{key}.kind" value="{kind}">')
    if kind != "else":
        options = _choices([(value, tr(label)) for value, label in _MATCH_LABELS], branch.match)
        head += (f'<select name="{key}.match" class="rule-match" data-match '
                 f'aria-label="{esc(word)}">{options}</select>')
    if kind != "if":
        head += _remove_button(tr("Remove this branch"))
    conds = ""
    if kind != "else":
        rows = "".join(_cond_row(key, f"c{n}", c) for n, c in enumerate(branch.conditions))
        conds = (
            f'<ul class="rule-rows" data-rows="cond"{_hide_unless(not always)}>{rows}</ul>'
            f'<button type="button" class="linklike rule-add" data-add="cond"{_hide_unless(not always)}>'
            f'{icon("plus")}{tr("Add a condition")}</button>'
            f'<div class="rule-part"><span class="rule-word">{tr("Then")}</span></div>'
        )
    acts = "".join(_act_row(key, f"a{n}", a, folders) for n, a in enumerate(branch.actions))
    orelse = " data-orelse" if kind != "if" else ""
    return f"""<div class="rule-branch" data-branch data-key="{key}" data-kind="{kind}"{orelse}>{marks}
  <div class="rule-part">{head}</div>
  {conds}
  <ul class="rule-rows" data-rows="act">{acts}</ul>
  <button type="button" class="linklike rule-add" data-add="act">{icon('plus')}{tr('Add an action')}</button>
  <label class="check"><input type="checkbox" name="{key}.stop"{" checked" if branch.stop else ""}> {tr('Stop here')}</label>
</div>"""


def _rule_card(item: str, rule: rulebuilder.Rule, folders: str) -> str:
    lead = f'<textarea hidden name="{item}.lead">{esc(rule.lead)}</textarea>' if rule.lead else ""
    bare = f'<input type="hidden" name="{item}.bare" value="1">' if rule.bare else ""
    note = ""
    if rule.note:
        rows = min(6, rule.note.count("\n") + 1)
        note = (f'<textarea name="{item}.note" class="rule-comment" dir="auto" rows="{rows}" '
                f'aria-label="{tr("Comment")}" placeholder="{tr("Comment")}">{esc(rule.note)}</textarea>')
    top = rulebuilder.Branch("elsif", rule.match, rule.conditions, rule.actions, rule.stop)
    branches = _branch_box(item, item, "if", top, folders) + "".join(
        _branch_box(item, f"{item}.b{n}", branch.kind, branch, folders)
        for n, branch in enumerate(rule.branches)
    )
    return f"""<li class="rule-card" data-item>
  <input type="hidden" name="item" value="{item}"><input type="hidden" name="{item}.kind" value="rule">{lead}{bare}
  <div class="rule-top">
    <input name="{item}.name" class="rule-name" dir="auto" value="{esc(rule.name)}" placeholder="{tr('Name of the rule (optional)')}" aria-label="{tr('Name of the rule')}" autocomplete="off">
    {_item_tools()}
  </div>
  {note}
  <div class="rule-branches" data-branches>{branches}</div>
  <div class="rule-more">
    <button type="button" class="linklike rule-add" data-add="elsif">{icon('plus')}{tr('Add “Else if”')}</button>
    <button type="button" class="linklike rule-add" data-add="else">{icon('plus')}{tr('Add “Otherwise”')}</button>
  </div>
</li>"""


def _raw_card(item: str, raw: rulebuilder.Raw) -> str:
    named = _RULE_NAME_RE.search(raw.lead)
    title = named.group(1).strip() if named and named.group(1).strip() else tr("Sieve kept as written")
    rows = min(14, raw.text.count("\n") + 2)
    return f"""<li class="rule-card rule-raw" data-item>
  <input type="hidden" name="item" value="{item}"><input type="hidden" name="{item}.kind" value="raw">
  <textarea hidden name="{item}.lead">{esc(raw.lead)}</textarea>
  <div class="rule-top"><p class="rule-title">{esc(title)}</p>{_item_tools()}</div>
  <p class="hint">{tr('The form cannot show this part: it stays as written. You can change its text.')}</p>
  <textarea name="{item}.raw" class="mono" dir="ltr" rows="{rows}" spellcheck="false" autocomplete="off" aria-label="{esc(title)}">{esc(raw.text)}</textarea>
</li>"""


def rule_sheet(sheet: rulebuilder.Sheet, *, folders: list[str], scope: str) -> str:
    """The rules of a script as a form: each rule a card of conditions and
    actions, with its elsif and else branches; Sieve the form does not know
    stays as text in its place."""
    listed = f"folders-{scope}"
    items = "".join(
        _rule_card(f"i{n}", item, listed) if isinstance(item, rulebuilder.Rule)
        else _raw_card(f"i{n}", item)
        for n, item in enumerate(sheet.items)
    )
    blank = rulebuilder.Rule(conditions=[rulebuilder.Condition("from", "contains")],
                             actions=[rulebuilder.Action("move")])
    elsif = rulebuilder.Branch("elsif", "all", [rulebuilder.Condition("from", "contains")],
                               [rulebuilder.Action("move")])
    otherwise = rulebuilder.Branch("else", "all", [], [rulebuilder.Action("move")])
    options = "".join(f'<option value="{esc(name)}"></option>' for name in folders)
    return f"""<div class="rule-sheet" data-rule-sheet>
  <textarea hidden name="head">{esc(sheet.head)}</textarea>
  <textarea hidden name="tail">{esc(sheet.tail)}</textarea>
  <input type="hidden" name="requires" value="{esc(" ".join(sheet.requires))}">
  <ol class="rule-list" data-items>{items}</ol>
  <p class="panel-empty rule-empty">{tr('No rule yet.')}</p>
  <button type="button" class="secondary small" data-add="rule">{icon('plus')}{tr('Add a rule')}</button>
  <p class="hint rule-note">{tr('On the sender and the recipients, contains and matches read the name and the address; the other comparisons read the address alone.')}</p>
  <template data-template="rule">{_rule_card("__I__", blank, listed)}</template>
  <template data-template="elsif">{_branch_box("__I__", "__I__.__B__", "elsif", elsif, listed)}</template>
  <template data-template="else">{_branch_box("__I__", "__I__.__B__", "else", otherwise, listed)}</template>
  <template data-template="cond">{_cond_row("__I__", "__C__", None)}</template>
  <template data-template="act">{_act_row("__I__", "__A__", None, listed)}</template>
  <datalist id="{listed}">{options}</datalist>
</div>"""


def _server_filters(view: dict[str, Any]) -> str:
    if not view["enabled"]:
        return (
            '<div class="panel"><p class="panel-empty">'
            + tr("Off. Turn on <strong>Sieve filters</strong> "
                 "in the mailbox settings. iCloud and Gmail do not offer them.")
            + "</p></div>"
        )
    server = (
        f'<span class="mono">{esc(view["server"])}</span>'
        + (f", {esc(view['implementation'])}" if view.get("implementation") else "")
    )
    lead = ('<p class="lead">'
            + tr("Scripts on {server}. Only the active script runs, on every message that "
                 "arrives.", server=server) + "</p>")
    if view["error"]:
        return lead + (
            '<div class="panel"><p class="status status-error" role="alert">'
            f'{esc(view["error"])}</p></div>'
        )
    ids = {"connection_id": view["connection_id"], "account_id": view["account_id"]}
    writable = not view.get("read_only")
    if view.get("script_notice"):
        lead += _notice(view["script_notice"], "ok")
    if not view["scripts"]:
        create = (
            f'<div class="actions"><a class="btn small" href="/mailboxes/filters/script?'
            f'{_query({**ids, "new": "1"})}">{icon("plus")}{tr("Create a script")}</a></div>'
            if writable else ""
        )
        return lead + (f'<div class="panel"><p class="panel-empty">{tr("No script on the server.")}</p>'
                       f"{create}</div>")
    blocks = []
    if not any(script["active"] for script in view["scripts"]):
        blocks.append(
            f'<p class="notice notice-warn">{tr("No script is active, so none of them runs.")}</p>'
        )
    for index, script in enumerate(view["scripts"], start=1):
        badge = (
            _badge(tr("Active"), "good") if script["active"] else _badge(tr("Not active"), "idle")
        )
        text = script["text"].rstrip("\n") or tr("(empty)")
        edit = (
            f'<a class="btn secondary small" href="/mailboxes/filters/script?'
            f'{_query({**ids, "name": script["name"]})}">{icon("pencil")}{tr("Edit")}</a>'
            if writable else ""
        )
        blocks.append(
            f'<section class="sheet" aria-labelledby="script-{index}">'
            f'<div class="sheet-head"><h3 id="script-{index}" class="mono">'
            f'{esc(script["name"])}</h3><div class="sheet-tools">{badge}{edit}</div></div>'
            f'<pre class="script" dir="ltr"><code>{esc(text)}</code></pre></section>'
        )
    extensions = (
        f'<p class="muted">{tr("Extensions this server knows:")} '
        f'<span class="mono">{esc(view["extensions"])}</span></p>'
        if view.get("extensions")
        else ""
    )
    return lead + "\n".join(blocks) + extensions


# ---------------------------------------------------------------------------
# Tasks: what the gateway does in the background
# ---------------------------------------------------------------------------

JOB_KINDS: dict[str, tuple[str, str]] = {
    jobs.INDEX: (N_("Mail indexing"), "database"),
    jobs.MEANING: (N_("Natural-language search"), "brain"),
    jobs.CALENDAR_INDEX: (N_("Calendar indexing"), "calendar-days"),
    jobs.FILE_INDEX: (N_("File indexing"), "files"),
    jobs.FEED_INDEX: (N_("Article indexing"), "newspaper"),
    jobs.WATCH: (N_("Inbox watch"), "eye"),
    jobs.SCAN: (N_("Inbox scan"), "shield-check"),
    jobs.TRIAL: (N_("Rules trial"), "list-filter"),
    jobs.THEMES: (N_("Themes"), "tag"),
    jobs.COUNT: (N_("Mail count"), "hash"),
    jobs.CALENDAR_COUNT: (N_("Calendar count"), "calendar-clock"),
    jobs.SHARE_COUNT: (N_("File count"), "files"),
    jobs.FEED_COUNT: (N_("Article count"), "rss"),
    jobs.CHECK: (N_("Server check"), "server"),
    jobs.BLOCKLIST: (N_("List download"), "shield"),
    jobs.HOUSEKEEPING: (N_("Housekeeping"), "settings"),
}

# The sections of the page: key -> (title, icon, tone).
JOB_SECTIONS: dict[str, tuple[str, str, str]] = {
    "running": (N_("Running"), "loader", ""),
    "queued": (N_("Queued"), "hourglass", "idle"),
    "failed": (N_("Failed"), "triangle-alert", "warn"),
    "scheduled": (N_("Scheduled"), "clock", "idle"),
    "finished": (N_("Finished"), "circle-check", "good"),
}
_JOB_TONES = {
    jobs.RUNNING: "", jobs.QUEUED: "idle", jobs.FAILED: "warn", jobs.SCHEDULED: "idle",
    jobs.DONE: "good", jobs.STOPPED: "idle",
}


def _clock(stamp: float, now: float) -> str:
    """A moment to come, in the reader's time: the hour within the day, the
    day of the week and the hour within a week, the date and hour beyond."""
    ahead = abs(stamp - now)
    part = "time" if ahead < 20 * 3600 else "weekday-time" if ahead < 6 * 86400 else ""
    mark = f' data-ts-part="{part}"' if part else ""
    return f'<span data-ts="{esc(stamp)}"{mark}>{esc(_utc(stamp))}</span>'


def _job_trigger(row: dict[str, Any]) -> str:
    """When a recurring task with no set time runs again."""
    kind = row["kind"]
    if kind == jobs.MEANING:
        return tr("Waits for new mail")
    if kind == jobs.WATCH and row["phase"] == "listening":
        return tr("Listening for new mail")
    if kind == jobs.THEMES:
        return tr("When the dashboard is opened, at most once an hour")
    if kind in (jobs.COUNT, jobs.CALENDAR_COUNT, jobs.SHARE_COUNT, jobs.FEED_COUNT):
        return tr("When a page shows its figures, at most once an hour")
    if kind == jobs.CHECK and not row["finished_at"]:
        return tr("Not checked")
    return ""


def _job_figures(row: dict[str, Any]) -> str:
    """What the last run did, in words."""
    figures, kind = row["figures"], row["kind"]
    said: list[str] = []
    if kind == jobs.INDEX and "read" in figures:
        if figures["read"]:
            said.append(trn("{count} new message indexed", "{count} new messages indexed",
                            figures["read"]))
        if figures.get("left"):
            said.append(trn("{count} message left to read", "{count} messages left to read",
                            figures["left"]))
        if not said:
            said.append(tr("Up to date"))
    elif kind == jobs.CALENDAR_INDEX and "read" in figures:
        said.append(trn("{count} event or task read", "{count} events or tasks read",
                        figures["read"]) if figures["read"] else tr("Up to date"))
    elif kind == jobs.FILE_INDEX and "read" in figures:
        said.append(trn("{count} file read", "{count} files read", figures["read"])
                    if figures["read"] else tr("Up to date"))
        said.append(trn("{count} file", "{count} files", figures.get("files", 0)))
    elif kind == jobs.FEED_INDEX and "read" in figures:
        said.append(trn("{count} article read", "{count} articles read", figures["read"])
                    if figures["read"] else tr("Up to date"))
        said.append(trn("{count} article", "{count} articles", figures.get("articles", 0)))
    elif kind == jobs.COUNT and "messages" in figures:
        said.append(trn("{count} message", "{count} messages", figures["messages"]))
    elif kind == jobs.CALENDAR_COUNT and "calendars" in figures:
        said.append(trn("{count} calendar", "{count} calendars", figures["calendars"]))
    elif kind == jobs.SHARE_COUNT and "files" in figures:
        said.append(trn("{count} file", "{count} files", figures["files"]))
    elif kind == jobs.FEED_COUNT and "articles" in figures:
        said.append(trn("{count} article", "{count} articles", figures["articles"]))
    elif kind == jobs.BLOCKLIST and "entries" in figures:
        said.append(trn("{count} entry", "{count} entries", figures["entries"]))
        if not figures.get("changed"):
            said.append(tr("unchanged since the last download"))
    elif kind == jobs.THEMES and "themes" in figures:
        said.append(trn("{count} theme", "{count} themes", figures["themes"]))
    elif kind in (jobs.SCAN, jobs.TRIAL) and "read" in figures:
        said.append(trn("{count} message read", "{count} messages read", figures["read"]))
        if kind == jobs.SCAN:
            said.append(trn("{count} caught", "{count} caught", figures.get("found", 0)))
            if figures.get("moved"):
                said.append(trn("{count} moved to Junk", "{count} moved to Junk",
                                figures["moved"]))
        else:
            said.append(trn("{count} the rules act on", "{count} the rules act on",
                            figures.get("found", 0)))
    elif kind == jobs.WATCH and "sorted" in figures:
        said.append(trn("{count} message sorted since the gateway started",
                        "{count} messages sorted since the gateway started", figures["sorted"]))
    return esc(tr("{before}; {after}", before=said[0], after="; ".join(said[1:]))
               if len(said) > 1 else (said[0] if said else ""))


def _job_row(row: dict[str, Any], now: float, everyone: bool) -> str:
    """One task: what it is, on what, where it stands."""
    label, name = JOB_KINDS.get(row["kind"], (row["kind"], "layers"))
    state = row["state"]
    title = esc(tr(label))
    subject = row["subject"]
    if row["kind"] == jobs.CHECK:
        kind = SERVICE_KINDS.get(row["name"], (N_("Server"), "server"))[0]
        title += f' <span class="job-of">{esc(tr(kind))}</span>'
    sub = [esc(subject)] if subject else []
    if everyone and row["gateway"]:
        sub.append(esc(tr("System")))
    elif everyone and not row["mine"] and row["owner"]:
        sub.append(f'{icon("user")}{esc(row["owner"])}')
    detail: list[str] = []
    end = ""
    if state == jobs.RUNNING:
        total, done = row["total"], row["done"]
        if total:
            share = max(0, min(100, round(done * 100 / total)))
            detail.append(
                f'<span class="progress" role="progressbar" aria-valuemin="0" '
                f'aria-valuemax="{total}" aria-valuenow="{done}">'
                f'<span class="bar w{share}"></span></span>'
            )
        words = []
        if row["phase"] == "naming":
            words.append(trn("Naming {count} group", "Naming {count} groups", total))
        elif total:
            words.append(tr("{done} of {total}", done=num(done), total=num(total)))
        if row["step"]:
            words.append(row["step"])
        if words:
            detail.append(f'<span class="job-now">{esc(" · ".join(words))}</span>')
        if row["started_at"]:
            end = tr("Started {age}", age=_ago(row["started_at"], now))
    elif state == jobs.QUEUED:
        end = esc(tr("Queued"))
        if row["since"]:
            end = esc(tr("Waiting for {duration}",
                         duration=_duration(max(0, now - row["since"]))))
    elif state == jobs.FAILED:
        detail.append(f'<span class="job-error">{esc(row["error"])}</span>')
        moment = row["since"] or row["finished_at"]
        if row["next_at"] and row["next_at"] > now:
            end = tr("Next try at {time}", time=_clock(row["next_at"], now))
        elif moment:
            end = _ago(moment, now)
    elif state == jobs.SCHEDULED:
        if row["next_at"]:
            end = (tr("Next run at {time}", time=_clock(row["next_at"], now))
                   if row["next_at"] > now else esc(tr("Due now")))
        else:
            end = esc(_job_trigger(row))
        said = _job_figures(row)
        if row["finished_at"]:
            last = tr("Last run {age}", age=_ago(row["finished_at"], now))
            if row["last_seconds"] >= 1:
                last = tr("{before}; {after}", before=last,
                          after=tr("took {duration}", duration=_duration(row["last_seconds"])))
            detail.append(f'<span class="job-last">{last}</span>')
        if said:
            detail.append(f'<span class="job-last">{said}</span>')
    else:  # done or stopped: a task that runs once
        moment = row["finished_at"] or row["since"]
        end = tr("Stopped {age}", age=_ago(moment, now)) if state == jobs.STOPPED else tr(
            "Finished {age}", age=_ago(moment, now))
        said = _job_figures(row)
        if said:
            detail.append(f'<span class="job-last">{said}</span>')
        if row["last_seconds"] >= 1:
            detail.append(f'<span class="job-last">'
                          f'{esc(tr("took {duration}", duration=_duration(row["last_seconds"])))}'
                          f"</span>")
    if row["link"]:
        detail.append(f'<a class="job-link" href="{esc(row["link"])}">{tr("See the result")}'
                      f'{icon("chevron-right")}</a>')
    tone = _JOB_TONES.get(state, "idle")
    more = f'<div class="job-detail">{"".join(detail)}</div>' if detail else ""
    return (
        f'<tr class="job job-{esc(state)}">'
        f'<td class="job-what"><span class="job-name">{_ico(name, tone, "sm")}'
        f'<span class="row-title">{title}</span></span></td>'
        f'<td class="job-on"><span class="label">{tr("Account")}</span>{" · ".join(sub)}</td>'
        f'<td class="job-more"><span class="label">{tr("Detail")}</span>{more}</td>'
        f'<td class="job-when"><span class="label">{tr("When")}</span>{end}</td></tr>'
    )


def jobs_list(view: dict[str, Any]) -> str:
    """The tasks, by where they stand, with the tabs that pick one state.
    The page asks for it again by itself every few seconds."""
    chosen, counts, now = view["chosen"], view["counts"], view["now"]
    query = f"?state={chosen}" if chosen else ""
    here = "" if chosen else ' aria-current="page"'
    tabs = [f'<a href="/jobs"{here}>{tr("All")} <strong>{num(len(view["rows"]))}</strong></a>']
    for key in view["sections"]:
        title, name, _ = JOB_SECTIONS[key]
        mark = ' aria-current="page"' if key == chosen else ""
        tabs.append(f'<a href="/jobs?state={key}"{mark}>{icon(name)}{esc(tr(title))} '
                    f'<strong>{num(counts[key])}</strong></a>')
    parts = [f'<nav class="tabs" aria-label="{tr("Background tasks")}">{"".join(tabs)}</nav>']
    shown = 0
    for key in view["sections"]:
        if chosen and key != chosen:
            continue
        states = view["section_states"][key]
        rows = [row for row in view["rows"] if row["state"] in states]
        if not rows:
            continue
        shown += len(rows)
        title, name, tone = JOB_SECTIONS[key]
        items = "".join(_job_row(row, now, view["everyone"]) for row in rows)
        table = (
            f'<div class="table-wrap"><table class="jobs stack">'
            f'<thead><tr><th scope="col">{tr("Tasks")}</th><th scope="col">{tr("Account")}</th>'
            f'<th scope="col">{tr("Detail")}</th><th scope="col" class="num">{tr("When")}</th>'
            f"</tr></thead><tbody>{items}</tbody></table></div>"
        )
        # The count of each state is already on its tab.
        parts.append(_tile(table, title=tr(title), name=name, tone=tone, ident=f"jobs-{key}"))
    if not shown:
        parts.append(f'<div class="panel"><p class="panel-empty">'
                     f'{tr("No task here right now.")}</p></div>')
    return (f'<div id="jobs" class="jobs-board" aria-live="polite" '
            f'data-refresh="/jobs/list{esc(query)}" data-every="5000">{"".join(parts)}</div>')


def jobs_page(email: str, view: dict[str, Any]) -> str:
    """What the gateway does in the background: everything for an
    administrator, the tasks of one's own mailboxes and calendars for anyone else."""
    note = _tip(tr("The gateway keeps this list in memory: it starts again empty when the gateway restarts."))
    lede = (tr("Everything the gateway does in the background, for every user.")
            if view["everyone"] else
            tr("What the gateway does in the background for your mailboxes and calendars."))
    body = f"""{_header(tr("Background tasks"), note, name="layers")}
<p class="lede">{esc(lede)}</p>
{jobs_list(view)}"""
    return page(body, title=tr("Background tasks"), wide=True, email=email, current="jobs")
