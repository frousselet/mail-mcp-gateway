"""Multi-user onboarding web app plus the OAuth-protected MCP endpoint.

``mail-mcp-web`` serves everything on a single port. It needs one setting,
``MAIL_PUBLIC_URL``, the address people and agents reach it at:

- ``/register`` / ``/login``      passwordless accounts (WebAuthn passkeys)
- ``/``                           the signed-in user's connectors
- ``/connectors/new``             name a new connector (step 1 of 3)
- ``/connections/new``            create a connector (one MCP connection)
- ``/logs``                       every tool call the connectors served, live
- ``/logs/feed``                  the calls since the page last asked (JSON)
- ``/logs/response``              what the gateway answered one call
- ``/connections/{id}``           attach a mailbox to a connector
- ``/connections/{id}/calendar``  attach a CalDAV calendar account
- ``/account``                    the signed-in user's passkeys
- ``/discover`` / ``/test``       look up provider settings, probe IMAP+SMTP
- ``/assets/app.css`` ``.js``     the stylesheet and script, so no HTML is inline
- ``/assets/fonts/<name>``        the two typefaces the stylesheet loads
- ``/favicon.svg`` ``.ico``       the favicon, and ``/apple-touch-icon.png``
- ``/mcp/{id}``                   one connector's OAuth-protected MCP endpoint
- ``/mcp``                        the shared one, kept for connectors added before
- ``/authorize`` ``/token`` ``/.well-known/oauth-*``   the OAuth 2.1 server

The first visitor creates the owner account (gated by ``MAIL_ONBOARD_CODE``
when it is set); after that sign-up is closed unless ``MAIL_OPEN_REGISTRATION``
opens it to others. Each user owns as many connectors as they like, each
connector serves as many mailboxes as they like, and both can be revoked at any
time. The encryption key is generated on first run, in ``MAIL_SECRET_KEY_FILE``
when it is set.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import hmac
import json as jsonlib
import logging
import os
import re
import secrets
import threading
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, urlencode, urlparse

# The web app is inherently multi-user; the server module reads this at import.
os.environ.setdefault("MAIL_MULTITENANT", "1")


from mcp.server.auth.middleware.bearer_auth import (
    AuthenticatedUser,
    RequireAuthMiddleware,
)
from mcp.server.streamable_http_manager import StreamableHTTPASGIApp
from starlette.middleware.sessions import SessionMiddleware
from starlette.requests import Request
from starlette.responses import (
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
)
from starlette.routing import Route
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from mail_mcp import (
    activity,
    admin,
    assets,
    blocklists,
    calstats,
    discovery,
    dlp,
    feedstats,
    growth,
    health,
    i18n,
    jobs,
    mailstats,
    netguard,
    rulebuilder,
    sealed,
    server,
    sharestats,
    smtp_client,
    stalls,
    themes,
    ui,
)
from mail_mcp import rules as rulebook
from mail_mcp.accounts import AUTH_PASSWORD, AccountConfigError, MailAccount
from mail_mcp.caldav_client import CalDavClient, CalDavError
from mail_mcp.calendars import CalendarAccount, CalendarConfigError
from mail_mcp.carddav_client import CardDavClient, CardDavError
from mail_mcp.config import public_url
from mail_mcp.contacts import ContactsAccount, ContactsConfigError
from mail_mcp.feeds import FeedAccount, FeedConfigError
from mail_mcp.freshrss_client import FreshRssClient, FreshRssError
from mail_mcp.i18n import N_, num, tr, trn
from mail_mcp.imap_client import ImapClient, ImapError
from mail_mcp.oauth import SCOPE, _redirect_uris
from mail_mcp.shares import DEFAULT_EXCLUDE, ShareAccount, ShareConfigError
from mail_mcp.sieve import (
    ACTION_MEANINGS,
    SieveClient,
    SieveError,
    check_name,
    refused_actions,
)
from mail_mcp.smb_client import SmbClient, SmbError
from mail_mcp.smtp_client import SmtpError
from mail_mcp.store import Connection, clean_name
from mail_mcp.xoauth2 import TokenError

logger = logging.getLogger("mail-mcp.web")

mcp = server.mcp

def _session_secret() -> str:
    """The cookie-signing key, stable across restarts.

    A key regenerated on every boot signs everyone out whenever the container
    restarts, which reads as data loss. The store already persists an
    encryption key, so derive from that; a random per-process key is only the
    last resort when there is no store at all.
    """
    if server.STORE is not None:
        # Derived from the encryption key, never the key itself (even when it
        # comes from MAIL_SECRET_KEY): signing cookies and sealing passwords
        # are different jobs.
        return server.STORE.session_secret()
    return secrets.token_urlsafe(32)


def _secure_cookies() -> bool:
    """Whether to mark the session cookie Secure.

    On by default: the documented deployment terminates TLS at a reverse proxy
    and forwards plain HTTP, so keying this off MAIL_PUBLIC_URL left the
    cookie unprotected exactly where it mattered. Browsers treat localhost as
    a secure origin, so development still works; MAIL_INSECURE_COOKIE=1 is the
    escape hatch for a plain-HTTP LAN address.
    """
    return os.environ.get("MAIL_INSECURE_COOKIE", "").strip().lower() not in (
        "1",
        "true",
        "yes",
    )


def _store():
    return server.STORE


def _forget(client_id: str) -> None:
    if server.REGISTRY is not None:
        server.REGISTRY.forget(client_id)


def _reindex() -> None:
    """A mailbox changed: the index and the rules catch up now, not later."""
    if server.INDEXER is not None:
        server.INDEXER.wake()
    if server.SEMANTIC is not None:
        server.SEMANTIC.wake()
    if server.CAL_INDEXER is not None:
        server.CAL_INDEXER.wake()
    if server.FILE_INDEXER is not None:
        server.FILE_INDEXER.wake()
    if server.FEED_INDEXER is not None:
        server.FEED_INDEXER.wake()
    if server.WATCHER is not None:
        server.WATCHER.reconcile()


def _index_view(account: MailAccount) -> str:
    """One line on where the full-text index of a mailbox stands."""
    if not account.index or server.INDEX is None:
        return ""
    if not server.INDEX.available:
        return tr("Mail indexing unavailable: {problem}.", problem=server.INDEX.problem)
    status = server.INDEX.status(account.account_id)
    if status is None:
        return tr("Mail indexing: waiting for its first round.")
    if not account.index_attachments:
        text = trn("Mail indexing: {count} message", "Mail indexing: {count} messages",
                   status["messages"])
    elif account.index_ocr:
        text = trn("Mail indexing with attachments and OCR: {count} message",
                   "Mail indexing with attachments and OCR: {count} messages",
                   status["messages"])
    else:
        text = trn("Mail indexing with attachments: {count} message",
                   "Mail indexing with attachments: {count} messages", status["messages"])
    if status["backlog"]:
        text += ", " + tr("{count} still to read", count=num(status["backlog"]))
    if status["synced_at"]:
        text += ", " + tr("updated {age}",
                          age=activity.humanise_age(status["synced_at"], time.time()))
    text += _pace_view(account)
    if status["error"]:
        text += ". " + tr("Last round failed: {error}", error=status["error"])
    return text + "." + _files_view(account) + _meaning_view(account)


def _files_view(account: MailAccount) -> str:
    """What reading the attached files of a mailbox gave, as a second sentence."""
    if not account.index_attachments or server.INDEX is None:
        return ""
    figures = server.INDEX.file_figures(account.account_id)
    if not figures["counted"]:
        return ""
    text = " " + tr("Attached files: {read} read, {failed} failed",
                    read=num(figures["files"]), failed=num(figures["failed"]))
    if account.index_ocr:
        text += "; " + tr("OCR: {text} pictures and scans with text, {blank} without, "
                          "{failed} failed", text=num(figures["ocr"]),
                          blank=num(figures["ocr_blank"]), failed=num(figures["ocr_failed"]))
    if figures["counted"] < figures["readable"]:
        text += " " + tr("(counted on {done} of {total} messages)",
                         done=num(figures["counted"]), total=num(figures["readable"]))
    return text + "."


def _meaning_view(account: MailAccount) -> str:
    """Where the search by meaning of a mailbox stands, as a second sentence."""
    if not account.index_semantic or server.SEMANTIC is None or server.INDEX is None:
        return ""
    embedder = server.SEMANTIC.embedder
    if not embedder.available:
        return " " + tr("Natural-language search stopped: {problem}.",
                        problem=embedder.problem or tr("no model"))
    done, total = server.INDEX.vector_status(account.account_id)
    if not total:
        return ""
    if done >= total:
        return " " + trn("Natural-language search: all {count} message.",
                         "Natural-language search: all {count} messages.", total)
    return " " + trn("Natural-language search: {done} of {count} message, newest first.",
                     "Natural-language search: {done} of {count} messages, newest first.", total,
                     done=num(done))


def _refile() -> None:
    """A share changed: its index catches up now (or is dropped)."""
    if server.FILE_INDEXER is not None:
        server.FILE_INDEXER.wake()


def _refeed() -> None:
    """A FreshRSS account changed: its index catches up now (or is dropped)."""
    if server.FEED_INDEXER is not None:
        server.FEED_INDEXER.wake()


def _recalendar() -> None:
    """A calendar account changed: its index catches up now (or is dropped)."""
    if server.CAL_INDEXER is not None:
        server.CAL_INDEXER.wake()


def _calendar_index_view(calendar: CalendarAccount) -> str:
    """Where the index of a calendar account stands, in one or two sentences."""
    index = server.CAL_INDEX
    if not calendar.index or index is None:
        return ""
    if not index.available:
        return tr("Index unavailable: {problem}.", problem=index.problem)
    status = index.status(calendar.account_id)
    if status is None:
        return tr("Index: waiting for its first round.")
    text = tr("Index: {events} and {tasks}",
              events=trn("{count} event", "{count} events", status["events"]),
              tasks=trn("{count} task", "{count} tasks", status["tasks"]))
    if status["synced_at"]:
        text += ", " + tr("read {age}", age=activity.humanise_age(status["synced_at"], time.time()))
    if status["error"]:
        text += ". " + tr("Last round failed: {error}", error=status["error"])
    text += "."
    if calendar.index_semantic and server.SEMANTIC is not None:
        embedder = server.SEMANTIC.embedder
        done, total = index.vector_status(calendar.account_id)
        if not embedder.available:
            text += " " + tr("Natural-language search stopped: {problem}.",
                             problem=embedder.problem or tr("no model"))
        elif total and done >= total:
            text += " " + tr("Natural-language search: all {count}.", count=num(total))
        elif total:
            text += " " + tr("Natural-language search: {done} of {count}.", done=num(done),
                             count=num(total))
    return text


def _share_index_view(share: ShareAccount) -> str:
    """Where the index of a share stands, in one or two sentences."""
    index = server.FILE_INDEX
    if not share.index or index is None:
        return ""
    if not index.available:
        return tr("Index unavailable: {problem}.", problem=index.problem)
    status = index.status(share.account_id)
    if status is None:
        return tr("Index: waiting for its first round.")
    text = tr("Index: {files} in {folders}",
              files=trn("{count} file", "{count} files", status["files"]),
              folders=trn("{count} folder", "{count} folders", status["folders"]))
    if status["pending"]:
        text += ", " + tr("{count} still to read", count=num(status["pending"]))
    if status["synced_at"]:
        text += ", " + tr("read {age}", age=activity.humanise_age(status["synced_at"], time.time()))
    if status["error"]:
        text += ". " + tr("Last round failed: {error}", error=status["error"])
    text += "."
    if share.index_semantic and server.SEMANTIC is not None:
        embedder = server.SEMANTIC.embedder
        done, total = index.vector_status(share.account_id)
        if not embedder.available:
            text += " " + tr("Natural-language search stopped: {problem}.",
                             problem=embedder.problem or tr("no model"))
        elif total and done >= total:
            text += " " + tr("Natural-language search: all {count}.", count=num(total))
        elif total:
            text += " " + tr("Natural-language search: {done} of {count}.", done=num(done),
                             count=num(total))
    return text


def _feed_index_view(feed: FeedAccount) -> str:
    """Where the index of a FreshRSS account stands, in one or two sentences."""
    index = server.FEED_INDEX
    if not feed.index or index is None:
        return ""
    if not index.available:
        return tr("Index unavailable: {problem}.", problem=index.problem)
    status = index.status(feed.account_id)
    if status is None:
        return tr("Index: waiting for its first round.")
    text = tr("Index: {articles}", articles=trn("{count} article", "{count} articles",
                                                  status["articles"]))
    if status["synced_at"]:
        text += ", " + tr("read {age}", age=activity.humanise_age(status["synced_at"], time.time()))
    if status["error"]:
        text += ". " + tr("Last round failed: {error}", error=status["error"])
    text += "."
    if feed.index_semantic and server.SEMANTIC is not None:
        embedder = server.SEMANTIC.embedder
        done, total = index.vector_status(feed.account_id)
        if not embedder.available:
            text += " " + tr("Natural-language search stopped: {problem}.",
                             problem=embedder.problem or tr("no model"))
        elif total and done >= total:
            text += " " + tr("Natural-language search: all {count}.", count=num(total))
        elif total:
            text += " " + tr("Natural-language search: {done} of {count}.", done=num(done),
                             count=num(total))
    return text


def _pace_view(account: MailAccount) -> str:
    """How soon new mail reaches the index of a mailbox, at this time of day."""
    if server.INDEXER is None:
        return ""
    minutes = max(1, round(server.INDEXER.cadence(account) / 60))
    watch = server.WATCHER.state(account.account_id) if server.WATCHER is not None else None
    if watch is not None and watch.mode == "idle":
        return ", " + tr("inbox at once, other folders every {minutes} min", minutes=num(minutes))
    return ", " + tr("checked every {minutes} min", minutes=num(minutes))


def _base_url(request: Request) -> str:
    """The public base URL, from ``MAIL_PUBLIC_URL`` alone; ``request`` is ignored."""
    return public_url()


def _rp_id(request: Request) -> str:
    return urlparse(_base_url(request)).hostname or "localhost"


# ---------------------------------------------------------------------------
# Cross-site request forgery
# ---------------------------------------------------------------------------

# Paths machines post to (the MCP client, the OAuth token endpoint): they carry
# their own credentials and no browser cookie, so the browser checks below do
# not apply.
_MACHINE_PATHS = ("/mcp", "/token", "/revoke")
_BODY_TYPES = (
    "application/x-www-form-urlencoded",
    "multipart/form-data",
    "application/json",
)


class BrowserGuard:
    """Refuse state-changing requests that a browser did not send from here.

    Three layers, cheapest first: a request a browser marks as coming from
    another site (``Sec-Fetch-Site``) or another origin (``Origin``) is
    refused; a body type other than the two form encodings and JSON is
    refused (so a JSON endpoint cannot be reached with a ``text/plain`` form,
    which needs no preflight); and every HTML form carries a per-session
    token that its handler checks (see :func:`_form`). SameSite=Lax alone
    lets a sibling subdomain through, which is why.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        session = scope.get("session")
        if isinstance(session, dict):
            token = session.get("csrf")
            if not token:
                token = session["csrf"] = secrets.token_urlsafe(24)
            ui.CSRF_TOKEN.set(token)
        ui.IS_ADMIN.set(False)  # until _uid says otherwise for this request
        # The Connectors pages draw the signed-in user's connectors beside
        # what is open: read only by the pages that show them.
        ui.TREE.set(lambda: _tree_of(_uid(Request(scope)) or ""))
        path = scope.get("path", "")
        machine = path.startswith(_MACHINE_PATHS)
        # The browser's language until _uid finds the person's own setting.
        # What an agent reads stays in English.
        i18n.LANGUAGE.set(
            i18n.DEFAULT if machine else i18n.choose(None, _header(scope, b"accept-language"))
        )
        if scope["method"] in ("POST", "PUT", "PATCH", "DELETE") and not machine:
            problem, values = self._problem(Request(scope))
            if problem:
                logger.warning("Refused %s %s: %s", scope["method"], path,
                               problem.format(**values))
                response = HTMLResponse(ui.expired_page(tr(problem, **values)), status_code=403)
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)

    @staticmethod
    def _problem(request: Request) -> tuple[str, dict[str, str]]:
        """Why the request is refused, in English with its values apart; "" when it is not."""
        site = request.headers.get("sec-fetch-site", "")
        if site and site not in ("same-origin", "none"):
            return N_("the request came from another site ({site})"), {"site": site}
        origin = request.headers.get("origin", "")
        if origin and origin != "null" and origin.rstrip("/") != _base_url(request):
            return N_("the request came from another origin"), {}
        content_type = request.headers.get("content-type", "").split(";")[0].strip()
        if content_type and content_type.lower() not in _BODY_TYPES:
            return N_("unexpected body type {type}"), {"type": content_type}
        return "", {}


def _header(scope, name: bytes) -> str:
    for key, value in scope.get("headers") or []:
        if key == name:
            return value.decode("latin-1")
    return ""


async def _form(request: Request, *, max_fields: int = 1000):
    """The posted form, or None when its anti-forgery token is wrong."""
    form = await request.form(max_fields=max_fields)
    expected = request.session.get("csrf", "")
    supplied = str(form.get("csrf", ""))
    if not expected or not hmac.compare_digest(supplied, expected):
        logger.warning(
            "Refused a form post to %s: bad or missing token", request.url.path
        )
        return None
    return form


def _expired() -> HTMLResponse:
    return HTMLResponse(ui.expired_page(tr("the form was out of date")), status_code=403)


def _uid(request: Request) -> str | None:
    """The signed-in user, or None when the cookie is stale.

    A cookie issued before the user last signed out is refused, which is what
    makes signing out mean something for a cookie that was copied.
    """
    uid = request.session.get("uid")
    if not uid:
        return None
    store = _store()
    if store is not None:
        user = store.get_user(uid)
        if user is None:
            return None
        if request.session.get("epoch", 0) < user.get("session_epoch", 0):
            return None
        # An administrator may have changed this user's address since sign-in.
        if user.get("email") and request.session.get("email") != user["email"]:
            request.session["email"] = user["email"]
        # The masthead shows the Admin link to administrators only.
        ui.IS_ADMIN.set(store.is_admin(uid))
        # ...and the person's name in place of their address, when they gave one.
        ui.USER_NAME.set(user.get("name", ""))
        # The pages speak the language the person chose, else their browser's.
        if user.get("language") in i18n.LANGUAGES:
            i18n.LANGUAGE.set(user["language"])
    return uid


def _tree_of(uid: str) -> list[dict[str, Any]]:
    """A user's connectors and what each holds, for the tree of the Connectors
    pages: ``(kind, id, address, default)`` for each, ``default`` being None
    when the connector has nothing else of that kind to choose between."""
    store = _store()
    tree = []
    for connection in store.list_connections(owner_id=uid) if store and uid else []:
        mailboxes, calendars = connection.accounts, connection.calendars
        items = [
            ("mail", box.account_id, box.address,
             box.account_id == connection.default_account_id if len(mailboxes) > 1 else None)
            for box in mailboxes
        ] + [
            ("calendar", calendar.account_id, calendar.address,
             calendar.account_id == connection.default_calendar_id
             if len(calendars) > 1 else None)
            for calendar in calendars
        ] + [("contacts", book.account_id, book.address, None)
             for book in connection.address_books
        ] + [("share", share.account_id, share.label, None) for share in connection.shares
        ] + [("feed", feed.account_id, feed.label, None) for feed in connection.feeds]
        tree.append({"connection_id": connection.connection_id, "label": connection.label,
                     "items": items})
    return tree


def _json_options(options) -> dict:
    return jsonlib.loads(options_to_json(options))


async def _index_lines(accounts: list[MailAccount]) -> dict[str, str]:
    """:func:`_index_view` of each mailbox, read off the event loop."""
    index = server.INDEX
    if index is None or not any(account.index for account in accounts):
        return {}
    return await index.reading(
        lambda: {account.account_id: _index_view(account) for account in accounts}
    )


async def _read_mailbox_stats(account: MailAccount, *args: Any, **kwargs: Any) -> dict[str, Any]:
    """:func:`mail_mcp.admin.mailbox_stats`, its reads of the index off the event loop."""
    if server.INDEX is None:
        return admin.mailbox_stats(account, *args, **kwargs)
    return await server.INDEX.reading(admin.mailbox_stats, account, *args, **kwargs)


def _connection_view(
    connection, base_url: str, *, activity_summary: dict[str, Any] | None = None,
    email: str = "", index_lines: dict[str, str] | None = None,
) -> dict[str, Any]:
    summary = (activity_summary or {}).get(connection.connection_id, {})
    lines = index_lines or {}
    return {
        "email": email,
        "activity": {
            "last_used": activity.humanise_age(summary.get("last_ts", 0), time.time()),
            "calls_7d": summary.get("calls_7d", 0),
            "errors_7d": summary.get("errors_7d", 0),
            "series": summary.get("series", []),
        },
        "connection_id": connection.connection_id,
        "client_id": connection.client_id,
        "label": connection.label,
        "can_send": connection.can_send,
        "masking": connection.masking,
        "mcp_url": connector_mcp_url(base_url, connection.connection_id),
        "redirect_uris": _redirect_uris(),
        "accounts": [
            {
                "account_id": account.account_id,
                "address": account.address,
                "imap": f"{account.imap_host}:{account.imap_port} "
                f"({account.imap_security})",
                "smtp": f"{account.smtp_host}:{account.smtp_port} "
                f"({account.smtp_security})",
                "auth": account.auth,
                "sieve": (
                    f"{account.sieve_host or account.imap_host}:{account.sieve_port} "
                    f"({account.sieve_security})"
                    if account.sieve
                    else ""
                ),
                "rules": account.rules_on,
                "sends_as": account.sending_identities(),
                "read_only": account.read_only,
                "drafts_only": account.drafts_only,
                "index": lines[account.account_id] if account.account_id in lines
                else _index_view(account),
                "is_default": account.account_id == connection.default_account_id,
            }
            for account in connection.accounts
        ],
        "calendars": [
            {
                "account_id": calendar.account_id,
                "address": calendar.address,
                "url": calendar.entry_point(),
                "timezone": calendar.timezone,
                "read_only": calendar.read_only,
                "index": _calendar_index_view(calendar),
                "is_default": calendar.account_id == connection.default_calendar_id,
            }
            for calendar in connection.calendars
        ],
        "contacts": [
            {
                "account_id": book.account_id,
                "address": book.address,
                "url": book.entry_point(),
            }
            for book in connection.address_books
        ],
        "shares": [
            {
                "account_id": share.account_id,
                "address": share.address,
                "label": share.label,
                "host": share.host,
                "read_only": share.read_only,
                "protocol": share.protocol,
                "index": _share_index_view(share),
            }
            for share in connection.shares
        ],
        "feeds": [
            {
                "account_id": feed.account_id,
                "address": feed.address,
                "label": feed.label,
                "url": feed.url,
                "read_only": feed.read_only,
                "index": _feed_index_view(feed),
            }
            for feed in connection.feeds
        ],
        # The servers shares may come from; none: shares are not offered.
        "smb_hosts": netguard.smb_hosts(),
    }


NOTICES = {
    "mailbox_added": N_("Mailbox added. The agent can use it right away."),
    "calendar_added": N_("Calendar added. The agent can use it right away."),
    "mailbox_removed": N_("Mailbox removed from that connector."),
    "calendar_removed": N_("Calendar removed from that connector."),
    "contacts_added": N_("Address book added. The agent can search it right away."),
    "contacts_updated": N_("Address book settings saved."),
    "contacts_removed": N_("Address book removed from that connector."),
    "share_added": N_("Share added. The agent can use it right away."),
    "share_updated": N_("Share settings saved."),
    "share_removed": N_("Share removed from that connector."),
    "feed_added": N_("FreshRSS added."),
    "feed_updated": N_("FreshRSS saved."),
    "feed_removed": N_("FreshRSS removed."),
    "connector_deleted": N_("Connector deleted. Any agent using it has lost access."),
    "connector_renamed": N_("Connector renamed. The agent keeps its access."),
    "default_changed": N_("Default account changed."),
    "sending_allowed": N_("This connector may now send mail, within each mailbox's limits."),
    "sending_stopped": N_("This connector may no longer send mail. Drafts still work."),
    "masking_on": N_("Masking on."),
    "masking_off": N_("Masking off."),
    "mailbox_updated": N_("Mailbox updated. The agent uses the new settings from its next call."),
    "calendar_updated": N_("Calendar updated. The agent uses the new settings from its next call."),
    "passkey_removed": N_("Passkey removed."),
    "language_saved": N_("Language saved."),
    "name_saved": N_("Name saved."),
}


def _notice_text(key: str, table: dict[str, str] | None = None) -> str:
    """The message a redirect asked for, in the language of the page."""
    text = (NOTICES if table is None else table).get(key, "")
    return tr(text) if text else ""


async def _views(request: Request):
    """The signed-in user's connectors, with their activity, from one log read."""
    store = _store()
    uid = _uid(request) or ""
    base_url = _base_url(request)
    overview = (
        await asyncio.to_thread(activity.overview, server.ACTIVITY, uid) if uid else None
    )
    summary = overview.by_connection if overview else {}
    email = request.session.get("email", "")
    owned = store.list_connections(owner_id=uid) if store else []
    lines = await _index_lines([account for connection in owned for account in connection.accounts])
    connections = [
        _connection_view(
            connection, base_url, activity_summary=summary, email=email, index_lines=lines
        )
        for connection in owned
    ]
    return email, connections, overview


async def _dashboard(
    request: Request, error: str = "", notice: str = "", *, selected: str = "",
) -> HTMLResponse:
    """The connectors page (named for what it used to be: the home page),
    ``selected`` open, else the newest connector."""
    email, connections, _ = await _views(request)
    if not notice:
        notice = _notice_text(request.query_params.get("notice", ""))
    return HTMLResponse(
        ui.connectors_page(
            email,
            connections,
            error=error,
            notice=notice,
            open_registration=_signup_open_to_anyone(_store()),
            selected=selected,
        ),
        status_code=400 if error else 200,
    )


def _connector_path(connection_id: str) -> str:
    """The page of one connector, open beside the others."""
    return f"/connectors/{quote(connection_id, safe='')}"


def _redirect(path: str, notice: str = "") -> RedirectResponse:
    """POST then redirect: a refresh must not re-run what just happened."""
    target = f"{path}{'&' if '?' in path else '?'}notice={notice}" if notice else path
    return RedirectResponse(target, status_code=303)


# ---------------------------------------------------------------------------
# Who may create an account
# ---------------------------------------------------------------------------

# Wrong invite codes allowed per source before it has to wait.
# A rules form sends a dozen fields or more for each rule.
FORM_FIELDS = 20_000
# What sieve.ACTION_MEANINGS says, for the pages.
_ACTION_MEANING_TEXTS = (
    N_("forwards mail"),
    N_("sends automatic replies"),
    N_("sends notifications"),
    N_("sends reports"),
    N_("bounces mail to the sender"),
    N_("deletes mail for good"),
    N_("hands mail to a program"),
    N_("runs a program"),
)
INVITE_FAILURES_ALLOWED = 5
INVITE_WINDOW_SECONDS = 15 * 60
_invite_failures: dict[str, list[float]] = {}


def _open_registration() -> bool:
    """``MAIL_OPEN_REGISTRATION``: let people other than the owner sign up."""
    return os.environ.get("MAIL_OPEN_REGISTRATION", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def _signup_open(store) -> bool:
    """Whether someone who is not signed in may create an account now.

    The first account is the owner's. After it, sign-up stays closed unless
    the operator opens it, so a gateway reachable from the internet does not
    hand an account (and outgoing connections from its address) to anyone.
    """
    return store is not None and (not store.has_user() or _open_registration())


def _signup_open_to_anyone(store) -> bool:
    """Open sign-up with no invite code: what the dashboard warns about."""
    return _signup_open(store) and not os.environ.get("MAIL_ONBOARD_CODE")


def _invite_check(source: str, supplied: str) -> str:
    """"" when the invite code is right or none is set, else "invalid" or "locked".

    The comparison takes the same time whatever the guess, and a source that
    keeps guessing wrong is made to wait, so the code cannot be found by trying.
    """
    gate = os.environ.get("MAIL_ONBOARD_CODE", "")
    if not gate:
        return ""
    now = time.monotonic()
    if len(_invite_failures) > 1000:
        for key in [k for k, v in _invite_failures.items() if now - v[-1] >= INVITE_WINDOW_SECONDS]:
            del _invite_failures[key]
    recent = [t for t in _invite_failures.get(source, []) if now - t < INVITE_WINDOW_SECONDS]
    if len(recent) >= INVITE_FAILURES_ALLOWED:
        _invite_failures[source] = recent
        return "locked"
    if hmac.compare_digest(supplied.encode(), gate.encode()):
        return ""
    recent.append(now)
    _invite_failures[source] = recent
    return "invalid"


INVITE_LOCKED = N_("Too many wrong invite codes. Wait 15 minutes, then try again.")
SIGNUP_CLOSED = (
    N_("Sign-up is closed: this gateway does not take new accounts. Sign in "
    "with your passkey, or ask its administrator for an invitation link.")
)


def _client_source(request: Request) -> str:
    return "ip:" + (request.client.host if request.client else "")


# ---------------------------------------------------------------------------
# Accounts (passkeys)
# ---------------------------------------------------------------------------


@mcp.custom_route("/register", methods=["GET"])
async def register_get(request: Request) -> Response:
    """Create an account, or add a passkey to the one you are signed in to."""
    signed_in = bool(_uid(request))
    if not signed_in and not _signup_open(_store()):
        return HTMLResponse(ui.signup_closed_page(), status_code=403)
    return HTMLResponse(
        ui.register_page(
            invite_required=bool(os.environ.get("MAIL_ONBOARD_CODE")),
            signed_in=signed_in,
        )
    )


INVITE_GONE = (
    N_("This invitation link no longer works: it was used already, it expired, or "
    "a newer one replaced it. Ask an administrator for a new one.")
)


@mcp.custom_route("/invite/{token}", methods=["GET"])
async def invite_get(request: Request) -> Response:
    """Where a link an administrator sent leads: create the passkey of that account."""
    store = _store()
    token = request.path_params["token"]
    user_id = store.user_for_invite(token) if store else None
    if user_id is None:
        return HTMLResponse(ui.invite_gone_page(tr(INVITE_GONE)), status_code=404)
    return HTMLResponse(
        ui.register_page(invited_email=store.get_user(user_id)["email"], invite=token)
    )


@mcp.custom_route("/webauthn/register/begin", methods=["POST"])
async def register_begin(request: Request) -> JSONResponse:
    store = _store()
    if store is None:
        return JSONResponse({"error": tr("server misconfigured")}, status_code=500)
    body = await request.json()

    invite = str(body.get("invite", ""))
    if invite:
        # An administrator created the account: the link is the permission,
        # in place of open sign-up and the invite code.
        invited = store.user_for_invite(invite)
        if invited is None:
            return JSONResponse({"error": tr(INVITE_GONE)}, status_code=403)
        email = store.get_user(invited)["email"]
        request.session["wa_reg_invite"] = invite
        return _registration_options(request, store, email, invited)
    request.session.pop("wa_reg_invite", None)

    uid = _uid(request)
    if uid is None and not _signup_open(store):
        return JSONResponse({"error": tr(SIGNUP_CLOSED)}, status_code=403)

    problem = _invite_check(_client_source(request), str(body.get("code", "")))
    if problem == "locked":
        return JSONResponse({"error": tr(INVITE_LOCKED)}, status_code=429)
    if problem:
        return JSONResponse({"error": tr("invalid invite code")}, status_code=403)

    email = str(body.get("email", "")).strip() or request.session.get("email", "")
    if not email:
        return JSONResponse({"error": tr("email required")}, status_code=400)

    existing = store.find_user_by_email(email)
    if uid is None and existing is not None:
        # Registering the same email again used to mint a second, empty account
        # and leave the user staring at a dashboard with none of their work on
        # it. Adding a passkey to an existing account requires proving you hold
        # one already, so it happens while signed in, never here.
        return JSONResponse(
            {
                "error": tr("An account already exists for this email. Sign in with "
                "your passkey, then add another one from the Passkeys page.")
            },
            status_code=409,
        )

    return _registration_options(request, store, email, uid or existing)


def _registration_options(request: Request, store, email: str, owner: str | None):
    """The passkey creation challenge, remembered in the session."""
    known = (
        [
            PublicKeyCredentialDescriptor(id=base64url_to_bytes(record["credential_id"]))
            for record in store.list_credentials(owner)
        ]
        if owner
        else []
    )
    options = generate_registration_options(
        rp_id=_rp_id(request),
        rp_name=os.environ.get("MAIL_RP_NAME", "Mail MCP Gateway"),
        user_name=email,
        user_id=(owner or secrets.token_hex(16)).encode(),
        exclude_credentials=known,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.PREFERRED,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
    )
    request.session["wa_challenge"] = bytes_to_base64url(options.challenge)
    request.session["wa_reg_email"] = email
    return JSONResponse(_json_options(options))


@mcp.custom_route("/webauthn/register/complete", methods=["POST"])
async def register_complete(request: Request) -> JSONResponse:
    store = _store()
    if store is None:
        return JSONResponse({"error": tr("server misconfigured")}, status_code=500)
    challenge = request.session.pop("wa_challenge", None)
    email = request.session.pop("wa_reg_email", None)
    if not challenge or not email:
        return JSONResponse({"error": tr("no registration in progress")}, status_code=400)

    invite = request.session.pop("wa_reg_invite", None)
    invited = store.user_for_invite(invite) if invite else None
    if invite and invited is None:
        return JSONResponse({"error": tr(INVITE_GONE)}, status_code=403)
    if not invited and _uid(request) is None and not _signup_open(store):
        # Begun while sign-up was open, finished after the owner signed up.
        return JSONResponse({"error": tr(SIGNUP_CLOSED)}, status_code=403)

    body = await request.json()
    try:
        verification = verify_registration_response(
            credential=body["credential"],
            expected_challenge=base64url_to_bytes(challenge),
            expected_rp_id=_rp_id(request),
            expected_origin=_base_url(request),
            # The passkey must have checked the person (PIN, fingerprint,
            # face), not only that a device was present.
            require_user_verification=True,
        )
    except Exception as e:
        logger.warning("Passkey registration failed: %s", e)
        return JSONResponse({"error": tr("verification failed")}, status_code=400)

    # An invitation gives its account its passkey; a new passkey while signed
    # in adds a credential; otherwise it creates an account.
    if invited:
        uid = invited
        await store.finish_invite(invited)
    else:
        uid = _uid(request) or await store.create_user(email)
    await store.add_credential(
        user_id=uid,
        credential_id=bytes_to_base64url(verification.credential_id),
        public_key=bytes_to_base64url(verification.credential_public_key),
        sign_count=verification.sign_count,
    )
    request.session["uid"] = uid
    request.session["email"] = email
    request.session["epoch"] = (store.get_user(uid) or {}).get("session_epoch", 0)
    logger.info("Registered a passkey for %s", email)
    return JSONResponse({"ok": True})


@mcp.custom_route("/login", methods=["GET"])
async def login_get(request: Request) -> Response:
    if _uid(request):
        return RedirectResponse("/", status_code=303)
    store = _store()
    if store is None or not store.has_user():
        return RedirectResponse("/register", status_code=303)
    return HTMLResponse(ui.login_page(signup_open=_signup_open(store)))


@mcp.custom_route("/webauthn/login/begin", methods=["POST"])
async def login_begin(request: Request) -> JSONResponse:
    store = _store()
    if store is None or not store.has_user():
        return JSONResponse({"error": tr("no accounts yet")}, status_code=400)
    # Usernameless: let the authenticator offer any resident passkey for this RP.
    options = generate_authentication_options(
        rp_id=_rp_id(request),
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    request.session["wa_challenge"] = bytes_to_base64url(options.challenge)
    return JSONResponse(_json_options(options))


@mcp.custom_route("/webauthn/login/complete", methods=["POST"])
async def login_complete(request: Request) -> JSONResponse:
    store = _store()
    if store is None:
        return JSONResponse({"error": tr("server misconfigured")}, status_code=500)
    challenge = request.session.pop("wa_challenge", None)
    if not challenge:
        return JSONResponse({"error": tr("no login in progress")}, status_code=400)

    credential = (await request.json())["credential"]
    record = store.get_credential(credential.get("id", ""))
    if record is None:
        return JSONResponse({"error": tr("unknown passkey")}, status_code=400)
    try:
        verification = verify_authentication_response(
            credential=credential,
            expected_challenge=base64url_to_bytes(challenge),
            expected_rp_id=_rp_id(request),
            expected_origin=_base_url(request),
            credential_public_key=base64url_to_bytes(record["public_key"]),
            credential_current_sign_count=record.get("sign_count", 0),
            require_user_verification=True,
        )
    except Exception as e:
        logger.warning("Passkey login failed: %s", e)
        return JSONResponse({"error": tr("verification failed")}, status_code=400)

    await store.update_sign_count(credential["id"], verification.new_sign_count)
    user = store.get_user(record["user_id"])
    request.session["uid"] = record["user_id"]
    request.session["email"] = user["email"] if user else ""
    request.session["epoch"] = (user or {}).get("session_epoch", 0)
    return JSONResponse({"ok": True})


@mcp.custom_route("/account", methods=["GET"])
async def account(request: Request) -> Response:
    """Passkeys: see them, add one, remove one that is not the last."""
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    store = _store()
    now = time.time()
    credentials = [
        {
            "credential_id": record["credential_id"],
            "short_id": record["credential_id"][:12] + "...",
            "created_at": record.get("created_at", 0),
            "added": datetime.fromtimestamp(
                record.get("created_at", 0) or now, tz=UTC
            ).strftime("%Y-%m-%d %H:%M UTC"),
            "last_used": activity.humanise_age(record.get("last_used", 0), now)
            or "never",
        }
        for record in (store.list_credentials(uid) if store else [])
    ]
    user = store.get_user(uid) if store else None
    return HTMLResponse(
        ui.account_page(
            request.session.get("email", ""),
            credentials,
            open_registration=_signup_open_to_anyone(_store()),
            language=(user or {}).get("language", ""),
            notice=_notice_text(request.query_params.get("notice", "")),
            name=(user or {}).get("name", ""),
        )
    )


@mcp.custom_route("/account/language", methods=["POST"])
async def account_language(request: Request) -> Response:
    """The language of the pages: one of them, or the browser's."""
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    store = _store()
    form = await _form(request)
    if form is None:
        return _expired()
    choice = str(form.get("language", ""))
    if store is not None and (choice in i18n.LANGUAGES or choice == i18n.AUTOMATIC):
        await store.set_user_language(uid, None if choice == i18n.AUTOMATIC else choice)
    return _redirect("/account", "language_saved")


@mcp.custom_route("/account/name", methods=["POST"])
async def account_name(request: Request) -> Response:
    """The name the pages show in place of the address; empty shows the address."""
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    store = _store()
    form = await _form(request)
    if form is None:
        return _expired()
    if store is not None:
        await store.set_user_name(uid, clean_name(form.get("name")))
    return _redirect("/account", "name_saved")


@mcp.custom_route("/account/passkeys/delete", methods=["POST"])
async def passkey_delete(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    store = _store()
    form = await _form(request)
    if form is None:
        return _expired()
    credential_id = str(form.get("credential_id", ""))
    if store and credential_id:
        await store.delete_credential(uid, credential_id)
    return _redirect("/account", "passkey_removed")


@mcp.custom_route("/logout", methods=["GET"])
async def logout_page(request: Request) -> Response:
    """Signing out changes state, so a link only leads to the button."""
    if not _uid(request):
        return RedirectResponse("/login", status_code=303)
    return HTMLResponse(ui.logout_page(request.session.get("email", "")))


@mcp.custom_route("/logout", methods=["POST"])
async def logout(request: Request) -> Response:
    """Sign out, and make the cookie that was just dropped useless.

    Clearing the session only tells this browser to forget it. The cookie is
    self-contained and signed, so a copy taken beforehand would keep working
    for its full lifetime; bumping the user's epoch retires every cookie
    issued before now.
    """
    if await _form(request) is None:
        return _expired()
    store = _store()
    uid = _uid(request)
    if store and uid:
        await store.bump_session_epoch(uid)
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


# ---------------------------------------------------------------------------
# Connectors
# ---------------------------------------------------------------------------


@mcp.custom_route("/", methods=["GET"])
async def home(request: Request) -> Response:
    """The dashboard: is everything fine, and what have the agents done?"""
    if not _uid(request):
        return RedirectResponse("/login", status_code=303)
    email, connections, overview = await _views(request)
    return HTMLResponse(
        ui.home_page(
            email,
            connections=connections,
            overview=overview,
            now=time.time(),
            open_registration=_signup_open_to_anyone(_store()),
            notice=_notice_text(request.query_params.get("notice", "")),
            figures=await _personal_figures(
                _uid(request) or "", received=request.query_params.get("received", "")
            ),
            services=_health_view(_uid(request) or ""),
            zone=_zone(),
            view=request.query_params.get("view", "")
            if request.query_params.get("view") in ("mail", "calendars", "files", "articles")
            else "",
        )
    )


@mcp.custom_route("/themes", methods=["GET"])
async def themes_form(request: Request) -> Response:
    """The list of themes the mail is sorted into first."""
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    user = _store().get_user(uid) or {}
    custom = user.get("themes")
    return HTMLResponse(ui.themes_page(
        request.session.get("email", ""),
        themes.DEFAULT_LIST if custom is None else custom,
        custom=custom is not None,
        notice=tr("Themes saved. The cloud follows in a minute or two.")
        if request.query_params.get("notice") == "themes_saved" else "",
    ))


@mcp.custom_route("/themes", methods=["POST"])
async def themes_save(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    form = await _form(request)
    if form is None:
        return _expired()
    if form.get("action") == "default":
        text = None
    else:
        text = str(form.get("themes", "")).replace("\r\n", "\n")
        if text.strip() == themes.DEFAULT_LIST.strip():
            text = None  # the default list, which follows the gateway's
    await _store().set_user_themes(uid, text)
    logger.info("User %s saved their list of themes", uid)
    return _redirect("/themes", "themes_saved")


def _zone() -> str:
    return time.strftime("%Z") or tr("the server's time zone")


def _read_index_figures(
    index: Any, indexed: list[str], by_meaning: list[str], received: str
) -> dict[str, Any]:
    """What the dashboard reads from the full-text index: the long reads,
    run in a worker thread by :meth:`mail_mcp.fulltext.MailIndex.reading`."""
    return {
        "index": admin.combine_figures([index.mailbox_figures(i) for i in indexed])
        if indexed else None,
        "senders": index.senders(indexed) if indexed else None,
        "totals": index.totals(indexed) if indexed else None,
        "received": admin.received_chart(index, indexed, received) if indexed else None,
        "themes_reading": any(
            done < total for done, total in map(index.vector_status, by_meaning)
        ),
    }


class IndexFigures:
    """The dashboard's figures read from the full-text index, kept between pages.

    Read off the event loop (they take seconds on a large index). Kept as
    long as nothing was written to the index; once it changed, the page shows
    the figures it has while new ones are read in the background, at most
    every :attr:`FRESH` seconds, so a running indexer does not make every
    page read them again.
    """

    FRESH = 60.0
    KEPT = 64  # sets of mailboxes and periods

    def __init__(self) -> None:
        self._kept: dict[tuple, tuple[int, float, dict[str, Any]]] = {}
        self._tasks: dict[tuple, asyncio.Task] = {}

    def clear(self) -> None:
        self._kept.clear()

    async def get(
        self, index: Any, indexed: list[str], by_meaning: list[str], received: str,
        *, wait: float = 0.0,
    ) -> dict[str, Any] | None:
        """The figures, or None while they are read for the first time: the
        page then says so and asks again (``/stats/pending``). ``wait``:
        seconds to wait for a first read before that."""
        key = (tuple(indexed), tuple(by_meaning), admin.received_period(received))
        kept = self._kept.get(key)
        if kept is None:
            task = self._start(index, key, indexed, by_meaning, received)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(asyncio.shield(task), timeout=wait)
            kept = self._kept.get(key)
            return kept[2] if kept is not None else None
        changes, made_at, value = kept
        if changes != index.changes and time.monotonic() - made_at >= self.FRESH:
            self._start(index, key, indexed, by_meaning, received)
        return value

    def busy(self) -> bool:
        """A first read is running: a page waits for it."""
        return any(key not in self._kept for key in self._tasks)

    def _start(
        self, index: Any, key: tuple, indexed: list[str], by_meaning: list[str], received: str
    ) -> asyncio.Task:
        task = self._tasks.get(key)
        if task is None:
            task = asyncio.get_running_loop().create_task(
                self._read(index, key, indexed, by_meaning, received)
            )
            self._tasks[key] = task
            task.add_done_callback(lambda done: self._done(key, done))
        return task

    def _done(self, key: tuple, task: asyncio.Task) -> None:
        self._tasks.pop(key, None)
        if not task.cancelled() and task.exception() is not None:
            logger.warning("The figures of the dashboard could not be read: %s",
                           task.exception())

    async def _read(
        self, index: Any, key: tuple, indexed: list[str], by_meaning: list[str], received: str
    ) -> dict[str, Any]:
        changes = index.changes  # what is written during the read makes them stale
        value = await index.reading(_read_index_figures, index, indexed, by_meaning, received)
        self._kept.pop(key, None)
        self._kept[key] = (changes, time.monotonic(), value)
        while len(self._kept) > self.KEPT:
            self._kept.pop(next(iter(self._kept)))
        return value


INDEX_FIGURES = IndexFigures()
FIGURES_WAIT = 1.0  # seconds a page waits for a first read before it says it is reading


async def _personal_figures(uid: str, *, received: str = "") -> dict[str, Any]:
    """Every mailbox and calendar of one user, added up for the dashboard.

    Reading them starts in the background when a figure is missing or more
    than an hour old; the page shows what is already there.
    """
    store = _store()
    connections = store.list_connections(owner_id=uid) if store else []
    mailboxes = [account for connection in connections for account in connection.accounts]
    calendars = [calendar for connection in connections for calendar in connection.calendars]
    shares = [share for connection in connections for share in connection.shares]
    feeds = [feed for connection in connections for feed in connection.feeds]
    COUNTER.refresh(mailboxes)
    CAL_COUNTER.refresh(calendars)
    SHARE_COUNTER.refresh(shares)
    FEED_COUNTER.refresh(feeds)
    counts = [COUNTER.result(account) for account in mailboxes]
    good = [count for count in counts if count is not None and not count.error]
    index = server.INDEX
    indexed = [
        account.account_id
        for account in mailboxes
        if account.index and index is not None and index.available
        and index.status(account.account_id) is not None
    ]
    cal_results = [CAL_COUNTER.result(calendar) for calendar in calendars]
    share_results = [SHARE_COUNTER.result(share) for share in shares]
    feed_results = [FEED_COUNTER.result(feed) for feed in feeds]
    by_meaning = _theme_accounts(mailboxes)
    if by_meaning:
        user = store.get_user(uid) if store else None
        THEMES.refresh(
            index, by_meaning,
            listed=(user or {}).get("themes"),
            embedder=server.SEMANTIC.embedder if server.SEMANTIC is not None else None,
            namer=server.NAMER,
            owner_id=uid,
        )
    found = THEMES.result(by_meaning) if by_meaning else None
    read = (
        await INDEX_FIGURES.get(index, indexed, by_meaning, received, wait=FIGURES_WAIT)
        if indexed or by_meaning else {}
    )
    figures_reading = read is None
    read = read or {}
    themes_pending = bool(by_meaning) and found is None and THEMES.pending(by_meaning)
    themes_naming = found is not None and THEMES.pending(by_meaning)

    def junk(name: str) -> int | None:
        values = [getattr(count, name) for count in good if getattr(count, name) is not None]
        return sum(values) if values else None

    return {
        "mailboxes": len(mailboxes),
        "boxes": [
            (account.address, connection.connection_id, account.account_id)
            for connection in connections for account in connection.accounts
        ],
        "calendars": len(calendars),
        "counted": len(good),
        "failed": sum(1 for count in counts if count is not None and count.error),
        "total": sum(count.total for count in good) if good else None,
        "inbox": sum(count.inbox for count in good),
        "unseen": sum(count.unseen for count in good),
        "junk": junk("junk"),
        "junk_unseen": junk("junk_unseen"),
        "recent": mailstats.combine(count.recent for count in good),
        "days": growth.combine(count.days for count in good),
        "days_missing": sum(1 for count in good if count.days is None),
        "index": read.get("index"),
        "senders": read.get("senders"),
        "totals": read.get("totals"),
        "received": read.get("received"),
        "received_key": admin.received_period(received),
        "calendar": calstats.combine(cal_results),
        "themes": found,
        "themes_naming": themes_naming,
        "themes_wanted": bool(by_meaning),
        "themes_reading": bool(by_meaning) and bool(read.get("themes_reading")),
        "calendars_failed": [
            calendar.address
            for calendar, result in zip(calendars, cal_results, strict=True)
            if result is not None and result.error
        ],
        "shares": len(shares),
        "files": sharestats.combine(share_results),
        "shares_failed": [
            share.label
            for share, result in zip(shares, share_results, strict=True)
            if result is not None and result.error
        ],
        "shares_reading": any(SHARE_COUNTER.pending(share.account_id) for share in shares),
        "feed_accounts": len(feeds),
        "news": feedstats.combine(feed_results),
        "feeds_failed": [
            feed.label
            for feed, result in zip(feeds, feed_results, strict=True)
            if result is not None and result.error
        ],
        "feeds_reading": any(FEED_COUNTER.pending(feed.account_id) for feed in feeds),
        "pending": themes_pending or figures_reading or any(
            COUNTER.pending(account.account_id) and count is None
            for account, count in zip(mailboxes, counts, strict=True)
        ) or any(
            CAL_COUNTER.pending(calendar.account_id) and result is None
            for calendar, result in zip(calendars, cal_results, strict=True)
        ) or any(
            SHARE_COUNTER.pending(share.account_id) and result is None
            for share, result in zip(shares, share_results, strict=True)
        ) or any(
            FEED_COUNTER.pending(feed.account_id) and result is None
            for feed, result in zip(feeds, feed_results, strict=True)
        ),
        "reading": any(COUNTER.pending(account.account_id) for account in mailboxes)
        or any(CAL_COUNTER.pending(calendar.account_id) for calendar in calendars),
    }


def _theme_accounts(mailboxes: list[MailAccount]) -> list[str]:
    """The mailboxes whose mail has vectors: indexed, and searched by meaning."""
    index = server.INDEX
    if index is None or not index.available:
        return []
    return [
        account.account_id
        for account in mailboxes
        if account.index and account.index_semantic
        and index.status(account.account_id) is not None
    ]


@mcp.custom_route("/stats/pending", methods=["GET"])
async def stats_pending(request: Request) -> JSONResponse:
    """How many of your mailboxes, calendars and shares are still being read."""
    uid = _uid(request)
    if not uid:
        return JSONResponse({"error": tr("not signed in")}, status_code=401)
    connections = _store().list_connections(owner_id=uid)
    pending = sum(
        1 for connection in connections for account in connection.accounts
        if COUNTER.pending(account.account_id)
    ) + sum(
        1 for connection in connections for calendar in connection.calendars
        if CAL_COUNTER.pending(calendar.account_id)
    ) + sum(
        1 for connection in connections for share in connection.shares
        if SHARE_COUNTER.pending(share.account_id)
    ) + sum(
        1 for connection in connections for feed in connection.feeds
        if FEED_COUNTER.pending(feed.account_id)
    )
    by_meaning = _theme_accounts(
        [account for connection in connections for account in connection.accounts]
    )
    if by_meaning and THEMES.pending(by_meaning):
        pending += 1
    if INDEX_FIGURES.busy():
        pending += 1
    return JSONResponse({"pending": pending})


@mcp.custom_route("/connectors", methods=["GET"])
async def connectors(request: Request) -> Response:
    if not _uid(request):
        return RedirectResponse("/login", status_code=303)
    return await _dashboard(request)


@mcp.custom_route("/connectors/new", methods=["GET"])
async def connector_new_form(request: Request) -> Response:
    """Step 1 of a new connector: its name. Then a mailbox, then what to paste."""
    if not _uid(request):
        return RedirectResponse("/login", status_code=303)
    return HTMLResponse(ui.new_connector_page(request.session.get("email", "")))


@mcp.custom_route("/connectors/{connection_id}", methods=["GET"])
async def connector_open(request: Request) -> Response:
    """One connector open beside the others."""
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    store = _store()
    connection_id = request.path_params["connection_id"]
    connection = store.get_connection(connection_id) if store else None
    if connection is None or connection.owner_id != uid:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    return await _dashboard(request, selected=connection_id)


@mcp.custom_route("/connections/new", methods=["POST"])
async def connection_new(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    store = _store()
    if store is None:
        return HTMLResponse(ui.page(tr("Server misconfigured.")), status_code=500)

    form = await _form(request)
    if form is None:
        return _expired()
    # No invite code here: it guards the creation of an account, and whoever
    # is signed in already has one.
    label = str(form.get("label", "")).strip()
    if not label:
        return HTMLResponse(
            ui.new_connector_page(
                request.session.get("email", ""), error=tr("Give the connector a name.")
            ),
            status_code=400,
        )

    connection = await store.create_connection(owner_id=uid, label=label)
    logger.info("User %s created connector %s (%r)", uid, connection.connection_id, label)
    _allow_secret_once(request, connection.connection_id)
    return RedirectResponse(f"/connections/{connection.connection_id}?step=2", status_code=303)


def _owned_connection(uid: str, connection_id: str):
    store = _store()
    connection = store.get_connection(connection_id) if store else None
    if connection is None or connection.owner_id != uid:
        return None
    return connection


@mcp.custom_route("/connections/{connection_id}/rename", methods=["GET"])
async def connection_rename_form(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    connection = _owned_connection(uid, request.path_params["connection_id"])
    if connection is None:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    view = _connection_view(
        connection, _base_url(request), email=request.session.get("email", "")
    )
    return HTMLResponse(ui.rename_connector_page(view))


@mcp.custom_route("/connections/{connection_id}/rename", methods=["POST"])
async def connection_rename(request: Request) -> Response:
    """A new name only: the agent keeps its credentials and its access."""
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    form = await _form(request)
    if form is None:
        return _expired()
    connection = _owned_connection(uid, request.path_params["connection_id"])
    if connection is None:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    label = str(form.get("label", "")).strip()
    if not label:
        view = _connection_view(
            connection, _base_url(request), email=request.session.get("email", "")
        )
        return HTMLResponse(
            ui.rename_connector_page(view, error=tr("Give the connector a name.")),
            status_code=400,
        )
    if not await _store().rename_connection(connection.connection_id, label, owner_id=uid):
        return await _dashboard(request, error=tr("That connector no longer exists."))
    logger.info("User %s renamed connector %s to %r", uid, connection.connection_id, label)
    return _redirect(_connector_path(connection.connection_id), "connector_renamed")


# The client secret is shown once, right after it is made (a new connector, a
# new secret), then only to someone who has just confirmed with a passkey: a
# session left open on a shared computer is not enough to copy it.
_SHOW_SECRET = "show_secret"
_REAUTH_AT = "reauth_at"
REAUTH_SECONDS = 300
# A new connector's secret waits this long for its last step: long enough to
# attach a mailbox (or to skip it) first.
SHOW_SECRET_SECONDS = 1800


def _allow_secret_once(request: Request, connection_id: str) -> None:
    request.session[_SHOW_SECRET] = {"id": connection_id, "at": time.time()}


def _may_see_secret(request: Request, connection_id: str) -> bool:
    allowed = request.session.get(_SHOW_SECRET)
    if isinstance(allowed, dict):
        fresh = 0 <= time.time() - float(allowed.get("at", 0)) < SHOW_SECRET_SECONDS
        allowed = allowed.get("id") if fresh else None
    if allowed == connection_id:
        request.session.pop(_SHOW_SECRET, None)  # once
        return True
    confirmed = request.session.get(_REAUTH_AT, 0)
    return 0 <= time.time() - confirmed < REAUTH_SECONDS


@mcp.custom_route("/connections/{connection_id}/credentials", methods=["GET"])
async def connection_credentials(request: Request) -> Response:
    """What to paste into the agent.

    The secret is stored encrypted, not hashed, so it can be shown again, but
    only after a passkey confirmation (see :func:`_may_see_secret`).
    """
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    store = _store()
    connection = store.get_connection(request.path_params["connection_id"]) if store else None
    if connection is None or connection.owner_id != uid:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    base_url = _base_url(request)
    shown = _may_see_secret(request, connection.connection_id)
    return HTMLResponse(
        ui.credentials_page(
            base_url,
            _connection_view(connection, base_url, email=request.session.get("email", "")),
            connection.client_secret if shown else None,
            fresh=request.query_params.get("fresh") == "1",
        )
    )


@mcp.custom_route("/webauthn/reauth/begin", methods=["POST"])
async def reauth_begin(request: Request) -> JSONResponse:
    """Ask the signed-in person to confirm with one of their own passkeys."""
    uid = _uid(request)
    store = _store()
    if not uid or store is None:
        return JSONResponse({"error": tr("sign in first")}, status_code=401)
    options = generate_authentication_options(
        rp_id=_rp_id(request),
        allow_credentials=[
            PublicKeyCredentialDescriptor(id=base64url_to_bytes(record["credential_id"]))
            for record in store.list_credentials(uid)
        ],
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    request.session["wa_reauth_challenge"] = bytes_to_base64url(options.challenge)
    return JSONResponse(_json_options(options))


@mcp.custom_route("/webauthn/reauth/complete", methods=["POST"])
async def reauth_complete(request: Request) -> JSONResponse:
    uid = _uid(request)
    store = _store()
    if not uid or store is None:
        return JSONResponse({"error": tr("sign in first")}, status_code=401)
    challenge = request.session.pop("wa_reauth_challenge", None)
    if not challenge:
        return JSONResponse({"error": tr("no confirmation in progress")}, status_code=400)
    credential = (await request.json()).get("credential") or {}
    record = store.get_credential(str(credential.get("id", "")))
    # Only a passkey of the person signed in counts.
    if record is None or record.get("user_id") != uid:
        return JSONResponse({"error": tr("that passkey is not yours")}, status_code=400)
    try:
        verification = verify_authentication_response(
            credential=credential,
            expected_challenge=base64url_to_bytes(challenge),
            expected_rp_id=_rp_id(request),
            expected_origin=_base_url(request),
            credential_public_key=base64url_to_bytes(record["public_key"]),
            credential_current_sign_count=record.get("sign_count", 0),
            require_user_verification=True,
        )
    except Exception as e:
        logger.warning("Passkey confirmation failed for %s: %s", uid, e)
        return JSONResponse({"error": tr("verification failed")}, status_code=400)
    await store.update_sign_count(credential["id"], verification.new_sign_count)
    request.session[_REAUTH_AT] = time.time()
    return JSONResponse({"ok": True})


@mcp.custom_route("/connections/remove", methods=["GET"])
async def connection_remove_confirm(request: Request) -> Response:
    """Ask before deleting, server-side, so the guard does not need scripting."""
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    store = _store()
    connection_id = request.query_params.get("connection_id", "")
    connection = store.get_connection(connection_id) if store else None
    if connection is None or connection.owner_id != uid:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    return HTMLResponse(
        ui.confirm_page(
            title=tr("Delete this connector"),
            question=tr("Delete the connector {name}?", name=repr(connection.label)),
            detail=tr(
                "Any agent connected through it loses access immediately. Its {mailboxes} and "
                "{calendars} are detached; the mail itself is untouched. This cannot be undone.",
                mailboxes=trn("{count} mailbox", "{count} mailboxes", len(connection.accounts)),
                calendars=trn("{count} calendar", "{count} calendars", len(connection.calendars)),
            ),
            action="/connections/delete",
            fields={"connection_id": connection_id},
            confirm_label=tr("Delete connector"),
            email=request.session.get("email", ""),
        )
    )


@mcp.custom_route("/connections/delete", methods=["POST"])
async def connection_delete(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    store = _store()
    form = await _form(request)
    if form is None:
        return _expired()
    if str(form.get("confirm", "")) != "yes":
        return await _dashboard(request, error=tr("That delete was not confirmed."))
    connection_id = str(form.get("connection_id", ""))
    if store and connection_id:
        existing = store.get_connection(connection_id)
        ok = await store.delete_connection(connection_id, owner_id=uid)
        if ok and existing is not None:
            # Close its open IMAP and CalDAV sessions now, not at restart.
            _forget(existing.client_id)
            _reindex()
        logger.info("User %s deleted connector %s (ok=%s)", uid, connection_id, ok)
    return _redirect("/connectors", "connector_deleted")


@mcp.custom_route("/connections/rotate", methods=["GET"])
async def connection_rotate_confirm(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    store = _store()
    connection_id = request.query_params.get("connection_id", "")
    connection = store.get_connection(connection_id) if store else None
    if connection is None or connection.owner_id != uid:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    return HTMLResponse(
        ui.confirm_page(
            title=tr("New secret"),
            question=tr("Issue a new client secret for {name}?", name=repr(connection.label)),
            detail=(
                tr("The current secret stops working at once, and the agent will "
                "refuse to connect until you paste the new one into it.")
            ),
            action="/connections/rotate",
            fields={"connection_id": connection_id},
            confirm_label=tr("New secret"),
            email=request.session.get("email", ""),
        )
    )


@mcp.custom_route("/connections/rotate", methods=["POST"])
async def connection_rotate(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    store = _store()
    form = await _form(request)
    if form is None:
        return _expired()
    if str(form.get("confirm", "")) != "yes":
        return await _dashboard(request, error=tr("That rotation was not confirmed."))
    connection_id = str(form.get("connection_id", ""))
    if store is None or not connection_id:
        return RedirectResponse("/connectors", status_code=303)
    secret = await store.rotate_client_secret(connection_id, owner_id=uid)
    if secret is None:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    existing = store.get_connection(connection_id)
    if existing is not None:
        _forget(existing.client_id)
    _allow_secret_once(request, connection_id)
    return RedirectResponse(
        f"/connections/{connection_id}/credentials", status_code=303
    )


@mcp.custom_route("/connections/{connection_id}", methods=["GET"])
async def connection_detail(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    store = _store()
    connection_id = request.path_params["connection_id"]
    connection = store.get_connection(connection_id) if store else None
    if connection is None or connection.owner_id != uid:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    return HTMLResponse(
        ui.mailbox_form_page(
            _connection_view(
                connection, _base_url(request), email=request.session.get("email", "")
            ),
            wizard=request.query_params.get("step") == "2",
        )
    )


# ---------------------------------------------------------------------------
# Mailboxes
# ---------------------------------------------------------------------------


def _account_from_form(form: Any) -> MailAccount:
    """Build a MailAccount from the add-mailbox form (without validating)."""

    def field(name: str, default: str = "") -> str:
        return str(form.get(name, default) or "").strip()

    def port(name: str, default: int) -> int:
        try:
            return int(field(name) or default)
        except ValueError:
            return default

    def count(name: str) -> int:
        try:
            return max(0, int(field(name) or 0))
        except ValueError:
            return 0

    # One choice in the form; the two checkboxes it replaced still work.
    access = ui.mailbox_access(dict(form))

    return MailAccount(
        address=field("address"),
        from_name=field("from_name"),
        from_address=field("from_address"),
        aliases=field("aliases"),
        imap_host=field("imap_host"),
        imap_port=port("imap_port", 993),
        imap_security=field("imap_security", "ssl").lower(),
        imap_username=field("imap_username"),
        smtp_host=field("smtp_host"),
        smtp_port=port("smtp_port", 587),
        smtp_security=field("smtp_security", "starttls").lower(),
        smtp_username=field("smtp_username"),
        auth=field("auth", "password").lower(),
        secret=str(form.get("secret", "") or ""),
        oauth_provider=field("oauth_provider").lower(),
        oauth_client_id=field("oauth_client_id"),
        oauth_client_secret=field("oauth_client_secret"),
        oauth_tenant=field("oauth_tenant", "common"),
        verify_ssl=bool(form.get("verify_ssl")),
        read_only=access == "read",
        drafts_only=access == "drafts",
        allowed_recipients=field("allowed_recipients"),
        send_limit_day=count("send_limit_day"),
        send_limit_minute=count("send_limit_minute"),
        dlp={category: field(f"dlp_{category}") for category in dlp.CATEGORIES},
        protected_folders=field("protected_folders"),
        index=bool(form.get("index")),
        index_attachments=bool(form.get("index_attachments")),
        index_ocr=bool(form.get("index_ocr")),
        index_semantic=bool(form.get("index_semantic")),
        sieve=bool(form.get("sieve")),
        sieve_host=field("sieve_host"),
        sieve_port=port("sieve_port", 4190),
        sieve_security=field("sieve_security", "starttls").lower(),
        rules_on=bool(form.get("rules_on")),
    )


@mcp.custom_route("/connections/{connection_id}/mailboxes", methods=["POST"])
async def mailbox_add(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    store = _store()
    connection_id = request.path_params["connection_id"]
    connection = store.get_connection(connection_id) if store else None
    if connection is None or connection.owner_id != uid:
        return await _dashboard(request, error=tr("That connector no longer exists."))

    view = _connection_view(
        connection, _base_url(request), email=request.session.get("email", "")
    )
    form = await _form(request)
    if form is None:
        return _expired()
    # Everything but the password is handed back, so a wrong app password costs
    # one field, not the whole form (WCAG 3.3.7).
    typed = {key: value for key, value in form.items() if key != "secret"}
    wizard = str(form.get("wizard", "")) == "1"
    account = _account_from_form(form)
    try:
        account.validate()
    except AccountConfigError as e:
        return HTMLResponse(
            ui.mailbox_form_page(view, error=str(e), values=typed, wizard=wizard),
            status_code=400,
        )

    probe = await _probe(account)
    if not probe["ok"]:
        return HTMLResponse(
            ui.mailbox_form_page(
                view,
                error=probe["message"] + " " + tr("The mailbox was not saved."),
                values=typed,
                wizard=wizard,
            ),
            status_code=400,
        )

    account.settings_source = "manual"
    saved = await store.add_account(connection_id, account, owner_id=uid)
    if saved is None:
        return await _dashboard(request, error=tr("Could not attach that mailbox."))
    logger.info("User %s attached %s to %s", uid, account.address, connection_id)
    await _allow_sending_from_form(form, connection, uid)
    _reindex()
    if wizard:
        return RedirectResponse(f"/connections/{connection_id}/credentials?fresh=1",
                                status_code=303)
    return _redirect(_connector_path(connection_id), "mailbox_added")


async def _allow_sending_from_form(form: Any, connection, uid: str) -> None:
    """The mailbox form's "Allow sending": sending for the whole connector."""
    if str(form.get("allow_sending", "")) != "1" or connection.can_send:
        return
    if await _store().set_can_send(connection.connection_id, True, owner_id=uid):
        logger.info("User %s allowed sending for connector %s", uid, connection.connection_id)


def _owned_mailbox(uid: str, connection_id: str, account_id: str):
    """``(connection, mailbox)`` when both exist and belong to this user."""
    store = _store()
    connection = store.get_connection(connection_id) if store else None
    if connection is None or connection.owner_id != uid:
        return None, None
    box = next((a for a in connection.accounts if a.account_id == account_id), None)
    return connection, box


def _mailbox_values(box: MailAccount) -> dict[str, Any]:
    """A stored mailbox as the form shows it (never its secrets)."""
    return {
        "address": box.address,
        "from_name": box.from_name,
        "from_address": box.from_address,
        "aliases": ", ".join(box.aliases),
        "imap_host": box.imap_host,
        "imap_port": box.imap_port,
        "imap_security": box.imap_security,
        # A username equal to the address is the default: show the field empty.
        "imap_username": "" if box.imap_username == box.address else box.imap_username,
        "smtp_host": box.smtp_host,
        "smtp_port": box.smtp_port,
        "smtp_security": box.smtp_security,
        "smtp_username": "" if box.smtp_username == box.address else box.smtp_username,
        "auth": box.auth,
        "oauth_provider": box.oauth_provider,
        "oauth_client_id": box.oauth_client_id,
        "oauth_tenant": box.oauth_tenant or "common",
        "verify_ssl": box.verify_ssl,
        "read_only": box.read_only,
        "drafts_only": box.drafts_only,
        "allowed_recipients": ", ".join(box.allowed_recipients),
        "send_limit_day": box.send_limit_day,
        "send_limit_minute": box.send_limit_minute,
        **{f"dlp_{category}": dlp.action_of(box.dlp, category) for category in dlp.CATEGORIES},
        "protected_folders": "\n".join(box.protected_folders),
        "index": box.index,
        "index_attachments": box.index_attachments,
        "index_ocr": box.index_ocr,
        "index_semantic": box.index_semantic,
        "sieve": box.sieve,
        "sieve_host": box.sieve_host,
        "sieve_port": box.sieve_port,
        "sieve_security": box.sieve_security,
        "rules_on": box.rules_on,
    }


def _keep_secrets(account: MailAccount, current: MailAccount) -> None:
    """Empty secret fields mean "unchanged": take them from the stored mailbox."""
    if not account.secret:
        account.secret = current.secret
    if not account.oauth_client_secret and account.auth == current.auth:
        account.oauth_client_secret = current.oauth_client_secret


@mcp.custom_route("/mailboxes/stats", methods=["GET"])
async def mailbox_stats(request: Request) -> Response:
    """One of your mailboxes in detail, the same page an administrator sees."""
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    connection, box = _owned_mailbox(
        uid,
        request.query_params.get("connection_id", ""),
        request.query_params.get("account_id", ""),
    )
    if connection is None:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    if box is None:
        return await _dashboard(request, error=tr("That mailbox is no longer there."))
    COUNTER.refresh([box])
    view = await _read_mailbox_stats(
        box, connection, _email_of(uid),
        counter=COUNTER, history=COUNTER.history, index=server.INDEX, people=True,
        received=request.query_params.get("received", ""),
    )
    return HTMLResponse(
        ui.mailbox_stats_page(
            _email_of(uid), view, now=time.time(),
            zone=time.strftime("%Z") or tr("the server's time zone"),
        )
    )


# Calls shown on the Calls tab of a mailbox, a calendar or an address book.
OBJECT_CALLS = 100


async def _object_calls(request: Request, kind: str) -> Response:
    """The latest calls on one thing a connector holds (its Calls tab)."""
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    params = request.query_params
    connection_id = params.get("connection_id", "")
    if kind == "mail":
        connection, held = _owned_mailbox(uid, connection_id, params.get("account_id", ""))
        gone = tr("That mailbox is no longer there.")
    elif kind == "calendar":
        connection, held = _owned_calendar(uid, connection_id, params.get("calendar_id", ""))
        gone = tr("That calendar is no longer there.")
    elif kind == "share":
        connection, held = _owned_share(uid, connection_id, params.get("share_id", ""))
        gone = tr("That share is no longer there.")
    elif kind == "feed":
        connection, held = _owned_feed(uid, connection_id, params.get("feed_id", ""))
        gone = tr("That FreshRSS account is no longer there.")
    else:
        connection, held = _owned_contacts(uid, connection_id, params.get("contacts_id", ""))
        gone = tr("That address book is no longer there.")
    if connection is None:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    if held is None:
        return await _dashboard(request, error=gone)
    everything, _cursor = await asyncio.to_thread(server.ACTIVITY.snapshot, owner_id=uid)
    shown = activity.select(everything, connection_id=connection.connection_id,
                            account=held.address, limit=OBJECT_CALLS + 1)
    view = {"connection_id": connection.connection_id, "connector": connection.label,
            "object_id": held.account_id, "address": held.address}
    return HTMLResponse(ui.object_calls_page(
        _email_of(uid), view, [_entry_view(entry) for entry in shown[:OBJECT_CALLS]],
        kind=kind, more=len(shown) > OBJECT_CALLS,
    ))


@mcp.custom_route("/mailboxes/calls", methods=["GET"])
async def mailbox_calls(request: Request) -> Response:
    return await _object_calls(request, "mail")


@mcp.custom_route("/calendars/calls", methods=["GET"])
async def calendar_calls(request: Request) -> Response:
    return await _object_calls(request, "calendar")


@mcp.custom_route("/contacts/calls", methods=["GET"])
async def contacts_calls(request: Request) -> Response:
    return await _object_calls(request, "contacts")


@mcp.custom_route("/mailboxes/filters", methods=["GET"])
async def mailbox_filters(request: Request) -> Response:
    """A mailbox's rules: those the gateway runs, and the scripts on its server."""
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    connection, box = _owned_mailbox(
        uid,
        request.query_params.get("connection_id", ""),
        request.query_params.get("account_id", ""),
    )
    if connection is None:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    if box is None:
        return await _dashboard(request, error=tr("That mailbox is no longer there."))
    saved = request.query_params.get("saved")
    notice = tr("Rules saved. They apply to mail that arrives from now on.") if (
        saved == "rules"
    ) else ""
    script_notice = tr("Saved {name} on the server.",
                       name=request.query_params.get("name", "")) if saved == "script" else ""
    lists_notice = tr("Blocklists saved. They check mail that arrives from now on.") if (
        saved == "blocklists"
    ) else ""
    if saved == "moved":
        count = request.query_params.get("count", "")
        moved = int(count) if count.isdigit() else 0
        lists_notice = trn("{count} message moved to Junk.", "{count} messages moved to Junk.",
                           moved)
    view = await _filters_view(connection, box, rules_notice=notice, script_notice=script_notice,
                               lists_notice=lists_notice)
    _open_sheet(view, "rules", view["rules"])
    return HTMLResponse(ui.mailbox_filters_page(_email_of(uid), view))


def _open_sheet(view: dict[str, Any], key: str, script: str) -> None:
    """Show a script in the form when the form can read it, else as text."""
    view[key] = script
    try:
        view["sheet"] = rulebuilder.parse(script)
    except rulebook.RuleError as e:
        view["sheet"] = None
        view["sheet_error"] = str(e)


def _sheet_script(form: Any, key: str) -> tuple[str, rulebuilder.Sheet | None]:
    """The script a rules form holds: the text box in text mode, else the
    rules of the form written as Sieve. :class:`rulebuilder.FormError` when a
    rule of the form is not complete."""
    if str(form.get("mode", "")) != "form":
        return str(form.get(key, "") or "").replace("\r\n", "\n"), None
    sheet = rulebuilder.from_form(form)
    rulebuilder.check(sheet)
    return rulebuilder.write(sheet), sheet


async def _folder_names(box: MailAccount) -> list[str]:
    """The folders of a mailbox, to offer in the rules form; none when the
    server cannot be reached."""
    client = ImapClient(box)
    try:
        folders = await asyncio.wait_for(client.list_folders(), timeout=15)
        return sorted((f.name for f in folders if f.selectable), key=str.lower)
    except (ImapError, OSError, TimeoutError) as e:
        logger.info("Listing the folders of %s for the rules form failed: %s", box.address, e)
        return []
    finally:
        await client.close()


async def _filters_view(connection: Any, box: MailAccount, **extra: Any) -> dict[str, Any]:
    view: dict[str, Any] = {
        "connection_id": connection.connection_id,
        "account_id": box.account_id,
        "connector": connection.label,
        "address": box.address,
        "now": time.time(),
        "rules_on": box.rules_on,
        "rules": box.rules,
        "read_only": box.read_only,
        "watch": _watch_view(box),
        "scan": _scan_view(box),
        "trial": _trial_view(box),
        "blocklists": list(box.blocklists),
        "blocklist_action": box.blocklist_action,
        "blocklist_allow": list(box.blocklist_allow),
        "lists": _lists_view(),
        "enabled": box.sieve,
        "server": f"{box.sieve_host or box.imap_host}:{box.sieve_port}",
        "scripts": [],
        "implementation": "",
        "extensions": "",
        "error": "",
    }
    view.update(extra)
    if box.sieve:
        try:
            view.update(await asyncio.to_thread(_read_filters, box))
        except SieveError as e:
            logger.info("Reading the filters of %s failed: %s %s", box.address, e.message, e.detail)
            view["error"] = e.message
    if box.rules_on:
        view["folders"] = await _folder_names(box)
    return view


def _lists_view() -> list[dict[str, Any]]:
    """The blocklists the gateway offers, and where each stands."""
    keeper = server.BLOCKLISTS
    out = []
    for source in blocklists.SOURCES:
        state = keeper.state(source.key) if keeper is not None else blocklists.ListState()
        out.append({
            "key": source.key,
            "name": source.name,
            "home": source.home,
            "licence": source.licence,
            "what": source.what,
            "phishing": source.phishing,
            "category": source.category,
            "category_name": blocklists.CATEGORIES[source.category],
            "count": state.count,
            "fetched_at": state.fetched_at,
            "error": state.error,
        })
    return out


def _scan_view(box: MailAccount) -> dict[str, Any] | None:
    """The last scan of a mailbox's inbox with the lists, for its Filters page."""
    watcher = server.WATCHER
    scan = watcher.scan(box.account_id) if watcher is not None else None
    if scan is None:
        return None
    return {
        "running": scan.running,
        "started_at": scan.started_at,
        "finished_at": scan.finished_at,
        "total": scan.total,
        "done": scan.done,
        "error": scan.error,
        "problem": scan.problem,
        "moved": scan.moved,
        "found": [dict(found) for found in scan.found],
    }


def _trial_view(box: MailAccount) -> dict[str, Any] | None:
    """The last trial of rules on a mailbox's whole inbox, for its Filters page."""
    watcher = server.WATCHER
    trial = watcher.trial(box.account_id) if watcher is not None else None
    if trial is None:
        return None
    return {
        "running": trial.running,
        "started_at": trial.started_at,
        "finished_at": trial.finished_at,
        "total": trial.total,
        "done": trial.done,
        "error": trial.error,
        "found": [dict(found) for found in trial.found],
    }


def _watch_view(box: MailAccount) -> dict[str, Any]:
    """How the gateway's watch of a mailbox goes, for its Filters page."""
    watcher = server.WATCHER
    state = watcher.state(box.account_id) if watcher is not None else None
    if state is None:
        return {}

    def rows(actions) -> list[dict[str, Any]]:
        return [
            {
                "at": action.at,
                "from": action.sender,
                "subject": action.subject,
                "did": action.did,
                "problem": action.problem,
            }
            for action in actions
        ]

    return {
        "mode": state.mode,
        "poll_seconds": state.pace or watcher.poll_seconds,
        "checked_at": state.checked_at,
        "problem": state.problem,
        "recent": rows(state.recent),
        "caught": rows(state.caught),
    }


@mcp.custom_route("/mailboxes/blocklists", methods=["POST"])
async def mailbox_blocklists(request: Request) -> Response:
    """Choose the blocklists a mailbox's new mail is checked against."""
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    form = await _form(request)
    if form is None:
        return _expired()
    connection, box = _owned_mailbox(
        uid, str(form.get("connection_id", "")), str(form.get("account_id", ""))
    )
    if connection is None:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    if box is None:
        return await _dashboard(request, error=tr("That mailbox is no longer there."))
    chosen = {str(value) for value in form.getlist("list")}
    keys = [source.key for source in blocklists.SOURCES if source.key in chosen]
    action = str(form.get("action", "junk"))
    allow = []
    for line in str(form.get("allow", "") or "").replace(",", "\n").splitlines():
        name = line.strip().lstrip("@*.").strip()
        if "://" in name:  # a link pasted whole: its host
            name = urlparse(name).hostname or name
        if name:
            allow.append(blocklists.host_of(name) or name)
    allow = list(dict.fromkeys(allow))
    candidate = dataclasses.replace(
        box, blocklists=keys, blocklist_action=action, blocklist_allow=allow
    )
    problem = ""
    if box.read_only and keys:
        problem = tr("The lists cannot act on a read-only mailbox: they move and mark mail.")
    else:
        try:
            candidate.validate()
        except AccountConfigError as e:
            problem = str(e)
    if problem:
        view = await _filters_view(connection, box, lists_error=problem)
        view.update(blocklists=keys, blocklist_action=action, blocklist_allow=allow)
        _open_sheet(view, "rules", view["rules"])
        return HTMLResponse(ui.mailbox_filters_page(_email_of(uid), view), status_code=400)
    saved = await _store().set_blocklists(
        connection.connection_id, box.account_id, keys, action, allow, owner_id=uid
    )
    if not saved:
        return await _dashboard(request, error=tr("That mailbox is no longer there."))
    logger.info("User %s chose the blocklists of %s: %s", uid, box.address, ", ".join(keys))
    if server.WATCHER is not None:
        server.WATCHER.reconcile()
    if server.BLOCKLISTS is not None and keys:
        server.BLOCKLISTS.nudge(keys)
    return RedirectResponse(
        f"/mailboxes/filters?connection_id={connection.connection_id}"
        f"&account_id={box.account_id}&saved=blocklists#blocklists",
        status_code=303,
    )


@mcp.custom_route("/mailboxes/blocklists/scan", methods=["GET", "POST"])
async def mailbox_blocklists_scan(request: Request) -> Response:
    """Scan the mail already in an inbox with its lists (POST do=scan), move
    what the person kept ticked to Junk (POST do=move), or, by GET, the scan's
    part of the page alone, which the page puts in place while it runs."""
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    if request.method == "GET":
        connection, box = _owned_mailbox(
            uid, request.query_params.get("connection_id", ""),
            request.query_params.get("account_id", ""),
        )
        if connection is None or box is None:
            return HTMLResponse("", status_code=404)
        view = {"connection_id": connection.connection_id, "account_id": box.account_id,
                "now": time.time(), "blocklists": list(box.blocklists), "scan": _scan_view(box)}
        return HTMLResponse(ui.scan_panel(view))
    form = await _form(request)
    if form is None:
        return _expired()
    connection, box = _owned_mailbox(
        uid, str(form.get("connection_id", "")), str(form.get("account_id", ""))
    )
    if connection is None:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    if box is None:
        return await _dashboard(request, error=tr("That mailbox is no longer there."))
    back = (f"/mailboxes/filters?connection_id={connection.connection_id}"
            f"&account_id={box.account_id}")
    watcher = server.WATCHER
    if watcher is None:
        return RedirectResponse(back + "#scan", status_code=303)
    if str(form.get("do", "scan")) == "move":
        uids = [int(value) for value in form.getlist("uid") if str(value).isdigit()]
        try:
            moved = await watcher.move_scanned(box, uids) if uids else 0
        except (ImapError, TokenError) as e:
            logger.info("Moving the scanned mail of %s failed: %s", box.address, e)
            view = await _filters_view(
                connection, box,
                lists_error=tr("Nothing was moved: {error}", error=getattr(e, "message", str(e))),
            )
            _open_sheet(view, "rules", view["rules"])
            return HTMLResponse(ui.mailbox_filters_page(_email_of(uid), view), status_code=502)
        logger.info("User %s moved %d scanned message(s) of %s to Junk", uid, moved, box.address)
        if moved:
            return RedirectResponse(back + f"&saved=moved&count={moved}#scan", status_code=303)
        return RedirectResponse(back + "#scan", status_code=303)
    if watcher.start_scan(box):
        logger.info("User %s scans the inbox of %s with the lists", uid, box.address)
    return RedirectResponse(back + "#scan", status_code=303)


@mcp.custom_route("/mailboxes/rules", methods=["POST"])
async def mailbox_rules(request: Request) -> Response:
    """Save the gateway's rules of a mailbox, or try them on its whole inbox."""
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    form = await _form(request, max_fields=FORM_FIELDS)
    if form is None:
        return _expired()
    connection, box = _owned_mailbox(
        uid, str(form.get("connection_id", "")), str(form.get("account_id", ""))
    )
    if connection is None:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    if box is None:
        return await _dashboard(request, error=tr("That mailbox is no longer there."))
    email = _email_of(uid)
    do = str(form.get("do", "save"))
    text_mode = str(form.get("mode", "")) != "form"  # the box of text, without scripting too
    sheet: rulebuilder.Sheet | None = None
    script = str(form.get("rules", "") or "").replace("\r\n", "\n")

    async def again(status: int = 200, **extra: Any) -> HTMLResponse:
        view = await _filters_view(connection, box, rules=script, **extra)
        if "sheet" not in view:
            view["sheet"] = sheet
        view["rules_mode"] = "text" if view["sheet"] is None else extra.get(
            "rules_mode", "text" if text_mode else "form")
        return HTMLResponse(ui.mailbox_filters_page(email, view), status_code=status)

    if not text_mode:
        sheet = rulebuilder.from_form(form)
    if not box.rules_on:
        return await again(400, rules_error=tr("Rules in the gateway are off for this mailbox."))
    if not text_mode:
        try:
            rulebuilder.check(sheet)
        except rulebuilder.FormError as e:
            return await again(400, rules_error=tr("Not saved. {error}",
                                                   error=tr(e.message, **e.values)))
        script = rulebuilder.write(sheet)
    if do == "text":
        return await again(rules_mode="text")
    if do == "form":
        try:
            sheet = rulebuilder.parse(script)
        except rulebook.RuleError as e:
            return await again(400, sheet=None, sheet_error=str(e))
        return await again(rules_mode="form")
    try:
        compiled = rulebook.compile_rules(script)
    except rulebook.RuleError as e:
        return await again(400, rules_error=tr("Not saved. {error}", error=str(e)))
    if str(form.get("do", "save")) == "preview":
        if server.WATCHER is not None:
            server.WATCHER.start_trial(box, compiled)
            logger.info("User %s tries rules on the inbox of %s", uid, box.address)
        return await again()
    saved = await _store().set_rules(
        connection.connection_id, box.account_id, script, owner_id=uid
    )
    if not saved:
        return await _dashboard(request, error=tr("That mailbox is no longer there."))
    logger.info("User %s changed the rules of %s", uid, box.address)
    return RedirectResponse(
        f"/mailboxes/filters?connection_id={connection.connection_id}"
        f"&account_id={box.account_id}&saved=rules",
        status_code=303,
    )


@mcp.custom_route("/mailboxes/rules/trial", methods=["GET"])
async def mailbox_rules_trial(request: Request) -> Response:
    """The trial of rules on the whole inbox, alone: the page puts it in
    place while it runs."""
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    connection, box = _owned_mailbox(
        uid, request.query_params.get("connection_id", ""),
        request.query_params.get("account_id", ""),
    )
    if connection is None or box is None:
        return HTMLResponse("", status_code=404)
    view = {"connection_id": connection.connection_id, "account_id": box.account_id,
            "now": time.time(), "trial": _trial_view(box)}
    return HTMLResponse(ui.trial_panel(view))


@mcp.custom_route("/mailboxes/filters/script", methods=["GET", "POST"])
async def mailbox_script(request: Request) -> Response:
    """One filter script on the mail server: open it in the form, save it."""
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    form: Any = None
    if request.method == "POST":
        form = await _form(request, max_fields=FORM_FIELDS)
        if form is None:
            return _expired()
    source = form if form is not None else request.query_params
    connection, box = _owned_mailbox(
        uid, str(source.get("connection_id", "")), str(source.get("account_id", ""))
    )
    if connection is None:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    if box is None:
        return await _dashboard(request, error=tr("That mailbox is no longer there."))
    filters = (f"/mailboxes/filters?connection_id={connection.connection_id}"
               f"&account_id={box.account_id}")
    if not box.sieve or box.read_only:
        return RedirectResponse(filters, status_code=303)
    email = _email_of(uid)
    new = str(source.get("new", "")) == "1"
    name = str(source.get("name", "") or "").strip()
    view: dict[str, Any] = {
        "connection_id": connection.connection_id,
        "account_id": box.account_id,
        "connector": connection.label,
        "address": box.address,
        "name": name,
        "new": new,
        "active": False,
        "activate": False,
        "folders": await _folder_names(box),
    }

    def show(status: int = 200) -> HTMLResponse:
        return HTMLResponse(ui.mailbox_script_page(email, view), status_code=status)

    def read() -> tuple[str, bool, bool, str]:
        with SieveClient(box) as client:
            scripts = client.list_scripts()
            found = next((s for s in scripts if s.name == name), None)
            text = client.get_script(name) if found is not None else ""
            return (text, found is not None and found.active, any(s.active for s in scripts),
                    client.capabilities.get("SIEVE", ""))

    try:
        previous, active, any_active, extensions = (
            await asyncio.to_thread(read) if name else ("", False, False, "")
        )
    except SieveError as e:
        logger.info("Reading the filter %r of %s failed: %s %s", name, box.address, e.message,
                    e.detail)
        return await _filters_redirect_error(request, connection, box, e.message)
    view.update(active=active, extensions=extensions)
    if form is None:
        if not new and not name:
            return RedirectResponse(filters, status_code=303)
        if not new and not previous and not active:
            view["error"] = tr("No filter script named {name} on the server.", name=name)
        view["activate"] = new and not any_active
        _open_sheet(view, "script", previous)
        return show()

    view["activate"] = bool(form.get("activate"))
    do = str(form.get("do", "save"))
    try:
        script, sheet = _sheet_script(form, "script")
    except rulebuilder.FormError as e:
        view.update(sheet=rulebuilder.from_form(form), script="", mode="form",
                    error=tr("Not saved. {error}", error=tr(e.message, **e.values)))
        return show(400)
    view.update(script=script, sheet=sheet, mode="form" if sheet is not None else "text")
    if do == "text":
        view["mode"] = "text"
        return show()
    if do == "form" or (sheet is None and do != "save"):
        _open_sheet(view, "script", script)
        view["mode"] = "form"
        return show(200 if view["sheet"] is not None else 400)
    problem = await _save_script(box, name, script, previous=previous, new=new,
                                 activate=bool(form.get("activate")) and not active)
    if problem:
        view["error"] = problem
        return show(400)
    logger.info("User %s changed the filter script %r of %s", uid, name, box.address)
    return RedirectResponse(f"{filters}&saved=script&name={quote(name)}", status_code=303)


async def _save_script(box: MailAccount, name: str, script: str, *, previous: str, new: bool,
                       activate: bool) -> str:
    """Write a filter script on the server; what went wrong, else ""."""
    try:
        name = check_name(name)
    except SieveError:
        return tr("A filter script needs a name of 1 to 128 characters, without quotes, "
                  "slashes or control characters.")
    if not script.strip():
        return tr("The script is empty: add a rule.")
    refused = refused_actions(script, previous)
    if refused:
        return tr(
            "Nothing was saved: the gateway does not set up rules that use {actions}. "
            "Such a rule could send mail away or lose it unseen; write it in your webmail. "
            "Those already in the script may stay, unchanged.",
            actions=", ".join(f"{action} ({tr(ACTION_MEANINGS[action])})" for action in refused),
        )

    def work() -> str:
        with SieveClient(box) as client:
            if new and any(s.name == name for s in client.list_scripts()):
                return tr("A script named {name} is already on the server.", name=name)
            problem = client.check_script(script)
            if problem:
                return tr("The server refused the script, and nothing was saved: {problem}",
                          problem=problem)
            client.put_script(name, script)
            if activate:
                client.set_active(name)
            return ""

    try:
        return await asyncio.to_thread(work)
    except SieveError as e:
        logger.info("Saving the filter %r of %s failed: %s %s", name, box.address, e.message,
                    e.detail)
        return e.message


async def _filters_redirect_error(request: Request, connection: Any, box: MailAccount,
                                  message: str) -> HTMLResponse:
    view = await _filters_view(connection, box)
    view["error"] = message
    _open_sheet(view, "rules", view["rules"])
    return HTMLResponse(ui.mailbox_filters_page(_email_of(_uid(request)), view), status_code=502)


def _read_filters(box: MailAccount) -> dict[str, Any]:
    """Every script on the ManageSieve server, in one session."""
    with SieveClient(box) as client:
        scripts = [
            {"name": script.name, "active": script.active, "text": client.get_script(script.name)}
            for script in client.list_scripts()
        ]
        return {
            "scripts": sorted(scripts, key=lambda s: (not s["active"], s["name"].lower())),
            "implementation": client.capabilities.get("IMPLEMENTATION", ""),
            "extensions": client.capabilities.get("SIEVE", ""),
        }


@mcp.custom_route("/mailboxes/edit", methods=["GET"])
async def mailbox_edit(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    connection, box = _owned_mailbox(
        uid,
        request.query_params.get("connection_id", ""),
        request.query_params.get("account_id", ""),
    )
    if connection is None:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    if box is None:
        return await _dashboard(request, error=tr("That mailbox is no longer there."))
    view = _connection_view(
        connection, _base_url(request), email=request.session.get("email", "")
    )
    return HTMLResponse(
        ui.mailbox_form_page(view, values=_mailbox_values(box), editing=box.account_id)
    )


@mcp.custom_route("/mailboxes/update", methods=["POST"])
async def mailbox_update(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    form = await _form(request)
    if form is None:
        return _expired()
    connection, box = _owned_mailbox(
        uid, str(form.get("connection_id", "")), str(form.get("account_id", ""))
    )
    if connection is None:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    if box is None:
        return await _dashboard(request, error=tr("That mailbox is no longer there."))

    view = _connection_view(
        connection, _base_url(request), email=request.session.get("email", "")
    )
    typed = {
        key: value
        for key, value in form.items()
        if key not in ("secret", "oauth_client_secret", "csrf")
    }

    def refused(message: str) -> HTMLResponse:
        return HTMLResponse(
            ui.mailbox_form_page(view, error=message, values=typed, editing=box.account_id),
            status_code=400,
        )

    account = _account_from_form(form)
    account.account_id = box.account_id
    account.rules = box.rules  # written on the Filters page, not in this form
    account.blocklists = list(box.blocklists)  # chosen on the Filters page too
    account.blocklist_action = box.blocklist_action
    account.blocklist_allow = list(box.blocklist_allow)
    _keep_secrets(account, box)
    try:
        account.validate()
    except AccountConfigError as e:
        return refused(str(e))

    probe = await _probe(account)
    if not probe["ok"]:
        return refused(probe["message"] + " " + tr("Nothing was changed."))

    account.settings_source = "manual"
    saved = await _store().update_account(connection.connection_id, account, owner_id=uid)
    if saved is None:
        return await _dashboard(request, error=tr("That mailbox is no longer there."))
    logger.info("User %s updated %s on %s", uid, account.address, connection.connection_id)
    await _allow_sending_from_form(form, connection, uid)
    _reindex()
    HEALTH.forget(account.account_id)
    return _redirect(_connector_path(connection.connection_id), "mailbox_updated")


@mcp.custom_route("/mailboxes/remove", methods=["GET"])
async def mailbox_remove_confirm(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    store = _store()
    connection_id = request.query_params.get("connection_id", "")
    account_id = request.query_params.get("account_id", "")
    connection = store.get_connection(connection_id) if store else None
    if connection is None or connection.owner_id != uid:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    box = next((a for a in connection.accounts if a.account_id == account_id), None)
    if box is None:
        return await _dashboard(request, error=tr("That mailbox is already gone."))
    return HTMLResponse(
        ui.confirm_page(
            title=tr("Remove this mailbox"),
            question=tr("Remove {address} from {name}?", address=box.address,
                        name=repr(connection.label)),
            detail=(
                tr("The agent loses access to it. Nothing in the mailbox itself is "
                "touched, and you can attach it again later.")
            ),
            action="/mailboxes/delete",
            fields={"connection_id": connection_id, "account_id": account_id},
            confirm_label=tr("Remove mailbox"),
            email=request.session.get("email", ""),
        )
    )


@mcp.custom_route("/mailboxes/delete", methods=["POST"])
async def mailbox_delete(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    store = _store()
    form = await _form(request)
    if form is None:
        return _expired()
    if str(form.get("confirm", "")) != "yes":
        return await _dashboard(request, error=tr("That removal was not confirmed."))
    connection_id = str(form.get("connection_id", ""))
    account_id = str(form.get("account_id", ""))
    if store and connection_id and account_id:
        await store.remove_account(connection_id, account_id, owner_id=uid)
        _reindex()
    return _redirect(_connector_path(connection_id), "mailbox_removed")


@mcp.custom_route("/mailboxes/default", methods=["POST"])
async def mailbox_default(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    store = _store()
    form = await _form(request)
    if form is None:
        return _expired()
    connection_id = str(form.get("connection_id", ""))
    account_id = str(form.get("account_id", ""))
    if store and connection_id and account_id:
        await store.set_default_account(connection_id, account_id, owner_id=uid)
    return _redirect(_connector_path(connection_id), "default_changed")


@mcp.custom_route("/connections/{connection_id}/sending", methods=["POST"])
async def connection_sending(request: Request) -> Response:
    """Allow or stop sending for a whole connector."""
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    store = _store()
    form = await _form(request)
    if form is None:
        return _expired()
    connection_id = request.path_params["connection_id"]
    allowed = str(form.get("allow", "")) == "1"
    if store is None or not await store.set_can_send(connection_id, allowed, owner_id=uid):
        return await _dashboard(request, error=tr("That connector no longer exists."))
    logger.info(
        "User %s %s sending for connector %s",
        uid,
        "allowed" if allowed else "stopped",
        connection_id,
    )
    return _redirect(_connector_path(connection_id),
                     "sending_allowed" if allowed else "sending_stopped")


@mcp.custom_route("/connections/{connection_id}/masking", methods=["POST"])
async def connection_masking(request: Request) -> Response:
    """Mask, or stop masking, the codes, links, cards and IBAN the agent reads."""
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    store = _store()
    form = await _form(request)
    if form is None:
        return _expired()
    connection_id = request.path_params["connection_id"]
    on = str(form.get("on", "")) == "1"
    if store is None or not await store.set_masking(connection_id, on, owner_id=uid):
        return await _dashboard(request, error=tr("That connector no longer exists."))
    logger.info("User %s %s masking for connector %s", uid, "turned on" if on else "turned off",
                connection_id)
    return _redirect(_connector_path(connection_id), "masking_on" if on else "masking_off")


@mcp.custom_route("/calendars/default", methods=["POST"])
async def calendar_default(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    store = _store()
    form = await _form(request)
    if form is None:
        return _expired()
    connection_id = str(form.get("connection_id", ""))
    calendar_id = str(form.get("calendar_id", ""))
    if store and connection_id and calendar_id:
        await store.set_default_calendar(connection_id, calendar_id, owner_id=uid)
    return _redirect(_connector_path(connection_id), "default_changed")


# ---------------------------------------------------------------------------
# Calendars
# ---------------------------------------------------------------------------


def _calendar_from_form(form: Any) -> CalendarAccount:
    """Build a CalendarAccount from the add-calendar form (without validating)."""

    def field(name: str, default: str = "") -> str:
        return str(form.get(name, default) or "").strip()

    return CalendarAccount(
        address=field("address"),
        url=field("url"),
        username=field("username"),
        secret=str(form.get("secret", "") or ""),
        password_from=field("password_from"),
        timezone=field("timezone", "UTC") or "UTC",
        default_calendar=field("default_calendar"),
        default_task_list=field("default_task_list"),
        read_only=bool(form.get("read_only")),
        index=bool(form.get("index")),
        index_semantic=bool(form.get("index_semantic")),
    )


def _borrow_password(
    calendar: CalendarAccount | ContactsAccount,
    connection: Connection,
    error: type[ValueError] = CalendarConfigError,
) -> None:
    """Use the password of the mailbox the form names, if it may lend it.

    Only a mailbox of this same connection that signs in with a password can:
    anything else is refused rather than ignored, so the account is never
    saved with a password the person did not choose.
    """
    if not calendar.password_from:
        return
    mailbox = next(
        (box for box in connection.accounts if box.account_id == calendar.password_from), None
    )
    if mailbox is None or mailbox.auth != AUTH_PASSWORD:
        raise error(
            tr("That mailbox is not in this connector any more, or it signs in without a "
            "password. Type the password instead.")
        )
    calendar.secret = mailbox.secret


async def _probe_calendar(account: CalendarAccount) -> dict[str, Any]:
    """Try the CalDAV server with these settings; never raises."""
    try:
        client = CalDavClient(account)
    except CalDavError as e:
        return {"ok": False, "message": e.message}
    try:
        report = await client.check()
    except CalDavError as e:
        # The detail can carry the remote server's own response body, which is
        # how a connection test turns into a way to read internal pages. It
        # goes to the log; the browser gets the reason only.
        logger.info("CalDAV probe for %s failed: %s %s", account.address, e.message, e.detail)
        return {"ok": False, "message": e.message}
    finally:
        await client.close()

    names = ", ".join(c["name"] for c in report["calendars"]) or tr("none")
    lists = ", ".join(c["name"] for c in report["task_lists"]) or tr("none")
    return {
        "ok": True,
        "message": tr("Connected. Calendars found: {names}. Task lists found: {lists}.",
                      names=names, lists=lists),
        "calendars": report["calendars"],
        "task_lists": report["task_lists"],
    }


@mcp.custom_route("/connections/{connection_id}/calendar", methods=["GET"])
async def calendar_form(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    store = _store()
    connection_id = request.path_params["connection_id"]
    connection = store.get_connection(connection_id) if store else None
    if connection is None or connection.owner_id != uid:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    return HTMLResponse(
        ui.calendar_form_page(
            _connection_view(
                connection, _base_url(request), email=request.session.get("email", "")
            )
        )
    )


@mcp.custom_route("/connections/{connection_id}/calendars", methods=["POST"])
async def calendar_add(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    store = _store()
    connection_id = request.path_params["connection_id"]
    connection = store.get_connection(connection_id) if store else None
    if connection is None or connection.owner_id != uid:
        return await _dashboard(request, error=tr("That connector no longer exists."))

    view = _connection_view(
        connection, _base_url(request), email=request.session.get("email", "")
    )
    form = await _form(request)
    if form is None:
        return _expired()
    typed = {key: value for key, value in form.items() if key != "secret"}
    calendar = _calendar_from_form(form)
    try:
        _borrow_password(calendar, connection)
        calendar.validate()
    except CalendarConfigError as e:
        return HTMLResponse(
            ui.calendar_form_page(view, error=str(e), values=typed), status_code=400
        )

    probe = await _probe_calendar(calendar)
    if not probe["ok"]:
        return HTMLResponse(
            ui.calendar_form_page(
                view,
                error=probe["message"] + " " + tr("The calendar was not saved."),
                values=typed,
            ),
            status_code=400,
        )

    saved = await store.add_calendar(connection_id, calendar, owner_id=uid)
    if saved is None:
        return await _dashboard(request, error=tr("Could not attach that calendar."))
    logger.info("User %s attached calendar %s to %s", uid, calendar.address, connection_id)
    _recalendar()
    return _redirect(_connector_path(connection_id), "calendar_added")


def _owned_calendar(uid: str, connection_id: str, calendar_id: str):
    """``(connection, calendar)`` when both exist and belong to this user."""
    store = _store()
    connection = store.get_connection(connection_id) if store else None
    if connection is None or connection.owner_id != uid:
        return None, None
    calendar = next((c for c in connection.calendars if c.account_id == calendar_id), None)
    return connection, calendar


def _calendar_values(calendar: CalendarAccount) -> dict[str, Any]:
    """A stored calendar account as the form shows it (never its password)."""
    return {
        "address": calendar.address,
        "url": calendar.url,
        # A username equal to the address is the default: show the field empty.
        "username": "" if calendar.username == calendar.address else calendar.username,
        "timezone": calendar.timezone,
        "default_calendar": calendar.default_calendar,
        "default_task_list": calendar.default_task_list,
        "read_only": calendar.read_only,
        "password_from": calendar.password_from,
        "index": calendar.index,
        "index_semantic": calendar.index_semantic,
    }


def _keep_calendar_settings(calendar: CalendarAccount, current: CalendarAccount) -> None:
    """What the form does not show stays as stored; an empty password too.

    A calendar that stops using a mailbox's password, with no new one typed,
    keeps that password as its own.
    """
    if not calendar.secret and not calendar.password_from:
        calendar.secret = current.secret
    calendar.verify_ssl = current.verify_ssl
    calendar.timeout = current.timeout
    # A label the form never set follows the address; any other one is kept.
    if current.label != current.address:
        calendar.label = current.label


@mcp.custom_route("/calendars/stats", methods=["GET"])
async def calendar_stats(request: Request) -> Response:
    """One of your calendar accounts in detail."""
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    connection, calendar = _owned_calendar(
        uid,
        request.query_params.get("connection_id", ""),
        request.query_params.get("calendar_id", ""),
    )
    if connection is None:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    if calendar is None:
        return await _dashboard(request, error=tr("That calendar is no longer there."))
    CAL_COUNTER.refresh([calendar])
    view = {
        "address": calendar.address,
        "connector": connection.label,
        "connection_id": connection.connection_id,
        "calendar_id": calendar.account_id,
        "url": calendar.entry_point(),
        "timezone": calendar.timezone,
        "read_only": calendar.read_only,
        "stats": CAL_COUNTER.result(calendar),
        "counting": CAL_COUNTER.pending(calendar.account_id),
    }
    return HTMLResponse(ui.calendar_stats_page(_email_of(uid), view, now=time.time()))


@mcp.custom_route("/calendars/edit", methods=["GET"])
async def calendar_edit(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    connection, calendar = _owned_calendar(
        uid,
        request.query_params.get("connection_id", ""),
        request.query_params.get("calendar_id", ""),
    )
    if connection is None:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    if calendar is None:
        return await _dashboard(request, error=tr("That calendar is no longer there."))
    view = _connection_view(
        connection, _base_url(request), email=request.session.get("email", "")
    )
    return HTMLResponse(
        ui.calendar_form_page(
            view, values=_calendar_values(calendar), editing=calendar.account_id
        )
    )


@mcp.custom_route("/calendars/update", methods=["POST"])
async def calendar_update(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    form = await _form(request)
    if form is None:
        return _expired()
    connection, current = _owned_calendar(
        uid, str(form.get("connection_id", "")), str(form.get("calendar_id", ""))
    )
    if connection is None:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    if current is None:
        return await _dashboard(request, error=tr("That calendar is no longer there."))

    view = _connection_view(
        connection, _base_url(request), email=request.session.get("email", "")
    )
    typed = {key: value for key, value in form.items() if key not in ("secret", "csrf")}

    def refused(message: str) -> HTMLResponse:
        return HTMLResponse(
            ui.calendar_form_page(
                view, error=message, values=typed, editing=current.account_id
            ),
            status_code=400,
        )

    calendar = _calendar_from_form(form)
    calendar.account_id = current.account_id
    _keep_calendar_settings(calendar, current)
    try:
        _borrow_password(calendar, connection)
        calendar.validate()
    except CalendarConfigError as e:
        return refused(str(e))

    probe = await _probe_calendar(calendar)
    if not probe["ok"]:
        return refused(probe["message"] + " " + tr("Nothing was changed."))

    saved = await _store().update_calendar(connection.connection_id, calendar, owner_id=uid)
    if saved is None:
        return await _dashboard(request, error=tr("That calendar is no longer there."))
    logger.info(
        "User %s updated calendar %s on %s", uid, calendar.address, connection.connection_id
    )
    HEALTH.forget(calendar.account_id)
    _recalendar()
    return _redirect(_connector_path(connection.connection_id), "calendar_updated")


@mcp.custom_route("/calendars/remove", methods=["GET"])
async def calendar_remove_confirm(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    store = _store()
    connection_id = request.query_params.get("connection_id", "")
    calendar_id = request.query_params.get("calendar_id", "")
    connection = store.get_connection(connection_id) if store else None
    if connection is None or connection.owner_id != uid:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    calendar = next(
        (c for c in connection.calendars if c.account_id == calendar_id), None
    )
    if calendar is None:
        return await _dashboard(request, error=tr("That calendar is already gone."))
    return HTMLResponse(
        ui.confirm_page(
            title=tr("Remove this calendar"),
            question=tr("Remove {address} from {name}?", address=calendar.address,
                        name=repr(connection.label)),
            detail=(
                tr("The agent loses access to those calendars. No event is changed, "
                "and you can attach the account again later.")
            ),
            action="/calendars/delete",
            fields={"connection_id": connection_id, "calendar_id": calendar_id},
            confirm_label=tr("Remove calendar"),
            email=request.session.get("email", ""),
        )
    )


@mcp.custom_route("/calendars/delete", methods=["POST"])
async def calendar_delete(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    store = _store()
    form = await _form(request)
    if form is None:
        return _expired()
    if str(form.get("confirm", "")) != "yes":
        return await _dashboard(request, error=tr("That removal was not confirmed."))
    connection_id = str(form.get("connection_id", ""))
    calendar_id = str(form.get("calendar_id", ""))
    if store and connection_id and calendar_id:
        await store.remove_calendar(connection_id, calendar_id, owner_id=uid)
        _recalendar()
    return _redirect(_connector_path(connection_id), "calendar_removed")


# ---------------------------------------------------------------------------
# Address books (CardDAV)
# ---------------------------------------------------------------------------


def _contacts_from_form(form: Any) -> ContactsAccount:
    """Build a ContactsAccount from the address book form (without validating)."""

    def field(name: str) -> str:
        return str(form.get(name, "") or "").strip()

    return ContactsAccount(
        address=field("address"),
        url=field("url"),
        username=field("username"),
        secret=str(form.get("secret", "") or ""),
        password_from=field("password_from"),
    )


async def _probe_contacts(account: ContactsAccount) -> dict[str, Any]:
    """Try the CardDAV server with these settings; never raises."""
    try:
        client = CardDavClient(account)
    except CardDavError as e:
        return {"ok": False, "message": e.message}
    try:
        report = await client.check()
    except CardDavError as e:
        # As for calendars: the remote body goes to the log, never the browser.
        logger.info("CardDAV probe for %s failed: %s %s", account.address, e.message, e.detail)
        return {"ok": False, "message": e.message}
    finally:
        await client.close()
    names = ", ".join(report["books"]) or tr("none")
    return {"ok": True, "message": tr("Connected. Address books found: {names}.", names=names)}


def _owned_contacts(uid: str, connection_id: str, contacts_id: str):
    """``(connection, address book account)`` when both exist and belong to this user."""
    store = _store()
    connection = store.get_connection(connection_id) if store else None
    if connection is None or connection.owner_id != uid:
        return None, None
    book = next((b for b in connection.address_books if b.account_id == contacts_id), None)
    return connection, book


def _contacts_values(book: ContactsAccount) -> dict[str, Any]:
    """A stored address book account as the form shows it (never its password)."""
    return {
        "address": book.address,
        "url": book.url,
        "username": "" if book.username == book.address else book.username,
        "password_from": book.password_from,
    }


def _keep_contacts_settings(book: ContactsAccount, current: ContactsAccount) -> None:
    """What the form does not show stays as stored; an empty password too."""
    if not book.secret and not book.password_from:
        book.secret = current.secret
    book.verify_ssl = current.verify_ssl
    book.timeout = current.timeout
    if current.label != current.address:
        book.label = current.label


async def _checked_contacts(
    book: ContactsAccount, connection: Connection
) -> str:
    """Why these settings cannot be saved, or "" once the server answered."""
    try:
        _borrow_password(book, connection, ContactsConfigError)
        book.validate()
    except ContactsConfigError as e:
        return str(e)
    probe = await _probe_contacts(book)
    return "" if probe["ok"] else probe["message"]


@mcp.custom_route("/connections/{connection_id}/contacts", methods=["GET"])
async def contacts_form(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    store = _store()
    connection = store.get_connection(request.path_params["connection_id"]) if store else None
    if connection is None or connection.owner_id != uid:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    view = _connection_view(connection, _base_url(request), email=request.session.get("email", ""))
    return HTMLResponse(ui.contacts_form_page(view))


@mcp.custom_route("/connections/{connection_id}/contacts", methods=["POST"])
async def contacts_add(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    store = _store()
    connection_id = request.path_params["connection_id"]
    connection = store.get_connection(connection_id) if store else None
    if connection is None or connection.owner_id != uid:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    form = await _form(request)
    if form is None:
        return _expired()
    view = _connection_view(connection, _base_url(request), email=request.session.get("email", ""))
    typed = {key: value for key, value in form.items() if key not in ("secret", "csrf")}
    book = _contacts_from_form(form)
    problem = await _checked_contacts(book, connection)
    if problem:
        return HTMLResponse(
            ui.contacts_form_page(
                view, error=problem + " " + tr("The address book was not saved."), values=typed
            ),
            status_code=400,
        )
    if await store.add_contacts(connection_id, book, owner_id=uid) is None:
        return await _dashboard(request, error=tr("Could not attach that address book."))
    logger.info("User %s attached address book %s to %s", uid, book.address, connection_id)
    return _redirect(_connector_path(connection_id), "contacts_added")


@mcp.custom_route("/contacts/edit", methods=["GET"])
async def contacts_edit(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    connection, book = _owned_contacts(
        uid,
        request.query_params.get("connection_id", ""),
        request.query_params.get("contacts_id", ""),
    )
    if connection is None:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    if book is None:
        return await _dashboard(request, error=tr("That address book is no longer there."))
    view = _connection_view(connection, _base_url(request), email=request.session.get("email", ""))
    return HTMLResponse(
        ui.contacts_form_page(view, values=_contacts_values(book), editing=book.account_id)
    )


@mcp.custom_route("/contacts/update", methods=["POST"])
async def contacts_update(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    form = await _form(request)
    if form is None:
        return _expired()
    connection, current = _owned_contacts(
        uid, str(form.get("connection_id", "")), str(form.get("contacts_id", ""))
    )
    if connection is None:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    if current is None:
        return await _dashboard(request, error=tr("That address book is no longer there."))
    view = _connection_view(connection, _base_url(request), email=request.session.get("email", ""))
    typed = {key: value for key, value in form.items() if key not in ("secret", "csrf")}
    book = _contacts_from_form(form)
    book.account_id = current.account_id
    _keep_contacts_settings(book, current)
    problem = await _checked_contacts(book, connection)
    if problem:
        return HTMLResponse(
            ui.contacts_form_page(
                view, error=problem + " " + tr("Nothing was changed."), values=typed,
                editing=current.account_id,
            ),
            status_code=400,
        )
    saved = await _store().update_contacts(connection.connection_id, book, owner_id=uid)
    if saved is None:
        return await _dashboard(request, error=tr("That address book is no longer there."))
    logger.info("User %s updated address book %s", uid, book.address)
    HEALTH.forget(book.account_id)
    return _redirect(_connector_path(connection.connection_id), "contacts_updated")


@mcp.custom_route("/contacts/remove", methods=["GET"])
async def contacts_remove_confirm(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    connection_id = request.query_params.get("connection_id", "")
    contacts_id = request.query_params.get("contacts_id", "")
    connection, book = _owned_contacts(uid, connection_id, contacts_id)
    if connection is None:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    if book is None:
        return await _dashboard(request, error=tr("That address book is already gone."))
    return HTMLResponse(
        ui.confirm_page(
            title=tr("Remove this address book"),
            question=tr("Remove {address} from {name}?", address=book.address,
                        name=repr(connection.label)),
            detail=(
                tr("The agent can no longer find these contacts. Nothing changes on the "
                "server, and you can attach the account again later.")
            ),
            action="/contacts/delete",
            fields={"connection_id": connection_id, "contacts_id": contacts_id},
            confirm_label=tr("Remove address book"),
            email=request.session.get("email", ""),
        )
    )


@mcp.custom_route("/contacts/delete", methods=["POST"])
async def contacts_delete(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    store = _store()
    form = await _form(request)
    if form is None:
        return _expired()
    if str(form.get("confirm", "")) != "yes":
        return await _dashboard(request, error=tr("That removal was not confirmed."))
    connection_id = str(form.get("connection_id", ""))
    contacts_id = str(form.get("contacts_id", ""))
    if store and connection_id and contacts_id:
        await store.remove_contacts(connection_id, contacts_id, owner_id=uid)
    return _redirect(_connector_path(connection_id), "contacts_removed")


PROBES_PER_MINUTE = 10
_probe_log: dict[str, list[float]] = {}


def _probe_allowed(uid: str) -> bool:
    """At most a few connection tests a minute per user.

    A test connects wherever the form says; even with private addresses
    refused, an unlimited loop of them would make the gateway a scanner.
    """
    now = time.monotonic()
    recent = [t for t in _probe_log.get(uid, []) if now - t < 60]
    if len(recent) >= PROBES_PER_MINUTE:
        _probe_log[uid] = recent
        return False
    recent.append(now)
    _probe_log[uid] = recent
    return True


def _slow_down() -> JSONResponse:
    return JSONResponse(
        {"ok": False, "found": False, "error": tr("Too many tests in a row."),
         "message": tr("Too many tests in a row. Wait a minute, then try again.")},
        status_code=429,
    )


@mcp.custom_route("/test-calendar", methods=["POST"])
async def test_calendar(request: Request) -> JSONResponse:
    uid = _uid(request)
    if not uid:
        return JSONResponse({"error": tr("sign in first")}, status_code=401)
    if not _probe_allowed(uid):
        return _slow_down()
    payload = await request.json()
    try:
        calendar = _calendar_from_form(payload)
        # Testing the edit form: an empty password means the stored one.
        connection, current = _owned_calendar(
            uid, str(payload.get("connection_id", "")), str(payload.get("calendar_id", ""))
        )
        if current is not None:
            _keep_calendar_settings(calendar, current)
        if calendar.password_from:
            if connection is None:
                raise CalendarConfigError(tr("That connector no longer exists."))
            _borrow_password(calendar, connection)
        calendar.validate()
    except CalendarConfigError as e:
        return JSONResponse({"ok": False, "message": str(e)})
    return JSONResponse(await _probe_calendar(calendar))


@mcp.custom_route("/test-contacts", methods=["POST"])
async def test_contacts(request: Request) -> JSONResponse:
    uid = _uid(request)
    if not uid:
        return JSONResponse({"error": tr("sign in first")}, status_code=401)
    if not _probe_allowed(uid):
        return _slow_down()
    payload = await request.json()
    try:
        book = _contacts_from_form(payload)
        connection, current = _owned_contacts(
            uid, str(payload.get("connection_id", "")), str(payload.get("contacts_id", ""))
        )
        if current is not None:
            _keep_contacts_settings(book, current)
        if book.password_from:
            if connection is None:
                raise ContactsConfigError(tr("That connector no longer exists."))
            _borrow_password(book, connection, ContactsConfigError)
        book.validate()
    except ContactsConfigError as e:
        return JSONResponse({"ok": False, "message": str(e)})
    return JSONResponse(await _probe_contacts(book))


# ---------------------------------------------------------------------------
# File shares (SMB)
# ---------------------------------------------------------------------------


def _share_from_form(form: Any) -> ShareAccount:
    """Build a ShareAccount from the share form (without validating)."""

    def field(name: str) -> str:
        return str(form.get(name, "") or "").strip()

    return ShareAccount(
        host=field("host"),
        share=field("share"),
        folder=field("folder"),
        username=field("username"),
        secret=str(form.get("secret", "") or ""),
        read_only=bool(form.get("read_only")),
        protocol=field("protocol") or "smb",
        url=field("url"),
        index=bool(form.get("index")),
        index_ocr=bool(form.get("index")) and bool(form.get("index_ocr")),
        index_semantic=bool(form.get("index")) and bool(form.get("index_semantic")),
        # A form without the field keeps the exclusions of a new share.
        exclude=(str(form.get("exclude") or "") if form.get("exclude") is not None
                 else list(DEFAULT_EXCLUDE)),
    )


async def _probe_share(account: ShareAccount) -> dict[str, Any]:
    """Open the share with these settings and list its folder; never raises."""
    client = SmbClient(account)
    try:
        report = await client.check()
    except SmbError as e:
        # The library's own text goes to the log, never the browser.
        logger.info("SMB probe for %s failed: %s %s", account.address, e.message, e.detail)
        return {"ok": False, "message": e.message}
    finally:
        await client.close()
    return {"ok": True, "message": tr("Connected. Files and folders found: {count}.",
                                      count=num(report["items"]))}


def _owned_share(uid: str, connection_id: str, share_id: str):
    """``(connection, share)`` when both exist and belong to this user."""
    store = _store()
    connection = store.get_connection(connection_id) if store else None
    if connection is None or connection.owner_id != uid:
        return None, None
    share = next((s for s in connection.shares if s.account_id == share_id), None)
    return connection, share


def _share_values(share: ShareAccount) -> dict[str, Any]:
    """A stored share as the form shows it (never its password)."""
    return {
        "host": share.host, "share": share.share, "folder": share.folder,
        "username": share.username, "read_only": share.read_only, "label": share.label,
        "protocol": share.protocol, "url": share.url, "index": share.index,
        "index_ocr": share.index_ocr, "index_semantic": share.index_semantic,
        "exclude": "\n".join(share.exclude),
    }


def _keep_share_settings(share: ShareAccount, current: ShareAccount) -> None:
    """What the form does not show stays as stored; an empty password too."""
    if not share.secret:
        share.secret = current.secret
    share.port = current.port
    share.timeout = current.timeout
    if current.label != current.address:
        share.label = current.label


async def _checked_share(share: ShareAccount) -> str:
    """Why these settings cannot be saved, or "" once the share opened."""
    try:
        share.validate()
    except ShareConfigError as e:
        return str(e)
    if share.protocol == "smb" and share.host not in netguard.smb_hosts():
        return tr("Pick a server from the list.")
    probe = await _probe_share(share)
    return "" if probe["ok"] else probe["message"]


def _share_view(request: Request, connection: Connection) -> dict[str, Any]:
    return _connection_view(connection, _base_url(request), email=request.session.get("email", ""))


@mcp.custom_route("/connections/{connection_id}/shares", methods=["GET"])
async def share_form(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    store = _store()
    connection = store.get_connection(request.path_params["connection_id"]) if store else None
    if connection is None or connection.owner_id != uid:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    return HTMLResponse(ui.share_form_page(_share_view(request, connection)))


@mcp.custom_route("/connections/{connection_id}/shares", methods=["POST"])
async def share_add(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    store = _store()
    connection_id = request.path_params["connection_id"]
    connection = store.get_connection(connection_id) if store else None
    if connection is None or connection.owner_id != uid:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    form = await _form(request)
    if form is None:
        return _expired()
    typed = {key: value for key, value in form.items() if key not in ("secret", "csrf")}
    share = _share_from_form(form)
    problem = await _checked_share(share)
    if problem:
        return HTMLResponse(
            ui.share_form_page(
                _share_view(request, connection),
                error=problem + " " + tr("The share was not saved."), values=typed,
            ),
            status_code=400,
        )
    if await store.add_share(connection_id, share, owner_id=uid) is None:
        return await _dashboard(request, error=tr("Could not attach that share."))
    logger.info("User %s attached share %s to %s", uid, share.address, connection_id)
    _refile()
    return _redirect(_connector_path(connection_id), "share_added")


@mcp.custom_route("/shares/edit", methods=["GET"])
async def share_edit(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    connection, share = _owned_share(
        uid, request.query_params.get("connection_id", ""), request.query_params.get("share_id", "")
    )
    if connection is None:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    if share is None:
        return await _dashboard(request, error=tr("That share is no longer there."))
    return HTMLResponse(ui.share_form_page(
        _share_view(request, connection), values=_share_values(share), editing=share.account_id
    ))


@mcp.custom_route("/shares/update", methods=["POST"])
async def share_update(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    form = await _form(request)
    if form is None:
        return _expired()
    connection, current = _owned_share(
        uid, str(form.get("connection_id", "")), str(form.get("share_id", ""))
    )
    if connection is None:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    if current is None:
        return await _dashboard(request, error=tr("That share is no longer there."))
    typed = {key: value for key, value in form.items() if key not in ("secret", "csrf")}
    typed["label"] = current.label
    share = _share_from_form(form)
    share.account_id = current.account_id
    _keep_share_settings(share, current)
    problem = await _checked_share(share)
    if problem:
        return HTMLResponse(
            ui.share_form_page(
                _share_view(request, connection), error=problem + " " + tr("Nothing was changed."),
                values=typed, editing=current.account_id,
            ),
            status_code=400,
        )
    saved = await _store().update_share(connection.connection_id, share, owner_id=uid)
    if saved is None:
        return await _dashboard(request, error=tr("That share is no longer there."))
    logger.info("User %s updated share %s", uid, share.address)
    HEALTH.forget(share.account_id)
    _refile()
    return _redirect(_connector_path(connection.connection_id), "share_updated")


@mcp.custom_route("/shares/remove", methods=["GET"])
async def share_remove_confirm(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    connection_id = request.query_params.get("connection_id", "")
    share_id = request.query_params.get("share_id", "")
    connection, share = _owned_share(uid, connection_id, share_id)
    if connection is None:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    if share is None:
        return await _dashboard(request, error=tr("That share is already gone."))
    return HTMLResponse(
        ui.confirm_page(
            title=tr("Remove this share"),
            question=tr("Remove {address} from {name}?", address=share.label,
                        name=repr(connection.label)),
            detail=tr("The agent can no longer open these files. Nothing changes on the "
                      "server, and you can attach the share again later."),
            action="/shares/delete",
            fields={"connection_id": connection_id, "share_id": share_id},
            confirm_label=tr("Remove share"),
            email=request.session.get("email", ""),
        )
    )


@mcp.custom_route("/shares/delete", methods=["POST"])
async def share_delete(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    store = _store()
    form = await _form(request)
    if form is None:
        return _expired()
    if str(form.get("confirm", "")) != "yes":
        return await _dashboard(request, error=tr("That removal was not confirmed."))
    connection_id = str(form.get("connection_id", ""))
    share_id = str(form.get("share_id", ""))
    if store and connection_id and share_id:
        await store.remove_share(connection_id, share_id, owner_id=uid)
        SHARE_COUNTER.forget([share_id])
        _refile()
    return _redirect(_connector_path(connection_id), "share_removed")


@mcp.custom_route("/shares/calls", methods=["GET"])
async def share_calls(request: Request) -> Response:
    return await _object_calls(request, "share")


@mcp.custom_route("/test-share", methods=["POST"])
async def test_share(request: Request) -> JSONResponse:
    uid = _uid(request)
    if not uid:
        return JSONResponse({"error": tr("sign in first")}, status_code=401)
    if not _probe_allowed(uid):
        return _slow_down()
    payload = await request.json()
    share = _share_from_form(payload)
    _connection, current = _owned_share(
        uid, str(payload.get("connection_id", "")), str(payload.get("share_id", ""))
    )
    if current is not None:
        _keep_share_settings(share, current)
    try:
        share.validate()
    except ShareConfigError as e:
        return JSONResponse({"ok": False, "message": str(e)})
    if share.protocol == "smb" and share.host not in netguard.smb_hosts():
        return JSONResponse({"ok": False, "message": tr("Pick a server from the list.")})
    return JSONResponse(await _probe_share(share))


# ---------------------------------------------------------------------------
# News feeds (FreshRSS)
# ---------------------------------------------------------------------------


def _feed_from_form(form: Any) -> FeedAccount:
    """Build a FeedAccount from the FreshRSS form (without validating)."""

    def field(name: str) -> str:
        return str(form.get(name, "") or "").strip()

    def on(name: str) -> bool:
        return form.get(name) not in (None, "", False, "0", "off")

    return FeedAccount(
        url=field("url"),
        username=field("username"),
        secret=str(form.get("secret", "") or ""),
        read_only=on("read_only"),
        index=on("index"),
        index_semantic=on("index") and on("index_semantic"),
        full_text=on("full_text"),
    )


async def _probe_feed(account: FeedAccount) -> dict[str, Any]:
    """Sign in to FreshRSS with these settings and count its feeds; never raises."""
    client = FreshRssClient(account)
    try:
        report = await client.check()
    except FreshRssError as e:
        # The answer of the server goes to the log, never the browser.
        logger.info("FreshRSS probe for %s failed: %s %s", account.address, e.message, e.detail)
        message = e.message
        if e.detail and e.status in (401, 403):
            message += " " + e.detail
        return {"ok": False, "message": message}
    finally:
        await client.close()
    return {"ok": True, "message": tr("Connected. Feeds: {count}.", count=num(report["feeds"]))}


def _owned_feed(uid: str, connection_id: str, feed_id: str):
    """``(connection, FreshRSS account)`` when both exist and belong to this user."""
    store = _store()
    connection = store.get_connection(connection_id) if store else None
    if connection is None or connection.owner_id != uid:
        return None, None
    feed = next((f for f in connection.feeds if f.account_id == feed_id), None)
    return connection, feed


def _feed_values(feed: FeedAccount) -> dict[str, Any]:
    """A stored FreshRSS account as the form shows it (never its password)."""
    return {"url": feed.url, "username": feed.username, "read_only": feed.read_only,
            "index": feed.index, "index_semantic": feed.index_semantic,
            "full_text": feed.full_text, "label": feed.label}


def _keep_feed_settings(feed: FeedAccount, current: FeedAccount) -> None:
    """What the form does not show stays as stored; an empty password too."""
    if not feed.secret:
        feed.secret = current.secret
    feed.verify_ssl = current.verify_ssl
    feed.timeout = current.timeout
    if current.label != current.address:
        feed.label = current.label


async def _checked_feed(feed: FeedAccount) -> str:
    """Why these settings cannot be saved, or "" once FreshRSS answered."""
    try:
        feed.validate()
    except FeedConfigError as e:
        return str(e)
    probe = await _probe_feed(feed)
    return "" if probe["ok"] else probe["message"]


@mcp.custom_route("/connections/{connection_id}/feeds", methods=["GET"])
async def feed_form(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    store = _store()
    connection = store.get_connection(request.path_params["connection_id"]) if store else None
    if connection is None or connection.owner_id != uid:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    view = _connection_view(connection, _base_url(request), email=request.session.get("email", ""))
    return HTMLResponse(ui.feed_form_page(view))


@mcp.custom_route("/connections/{connection_id}/feeds", methods=["POST"])
async def feed_add(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    store = _store()
    connection_id = request.path_params["connection_id"]
    connection = store.get_connection(connection_id) if store else None
    if connection is None or connection.owner_id != uid:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    form = await _form(request)
    if form is None:
        return _expired()
    view = _connection_view(connection, _base_url(request), email=request.session.get("email", ""))
    typed = {key: value for key, value in form.items() if key not in ("secret", "csrf")}
    for name in ("read_only", "index", "index_semantic", "full_text"):
        typed.setdefault(name, "")
    feed = _feed_from_form(form)
    problem = await _checked_feed(feed)
    if problem:
        return HTMLResponse(ui.feed_form_page(view, error=problem, values=typed), status_code=400)
    if await store.add_feed(connection_id, feed, owner_id=uid) is None:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    logger.info("User %s attached FreshRSS %s to %s", uid, feed.address, connection_id)
    _refeed()
    return _redirect(_connector_path(connection_id), "feed_added")


@mcp.custom_route("/feeds/edit", methods=["GET"])
async def feed_edit(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    connection, feed = _owned_feed(
        uid, request.query_params.get("connection_id", ""), request.query_params.get("feed_id", "")
    )
    if connection is None:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    if feed is None:
        return await _dashboard(request, error=tr("That FreshRSS account is no longer there."))
    view = _connection_view(connection, _base_url(request), email=request.session.get("email", ""))
    return HTMLResponse(
        ui.feed_form_page(view, values=_feed_values(feed), editing=feed.account_id)
    )


@mcp.custom_route("/feeds/update", methods=["POST"])
async def feed_update(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    form = await _form(request)
    if form is None:
        return _expired()
    connection, current = _owned_feed(
        uid, str(form.get("connection_id", "")), str(form.get("feed_id", ""))
    )
    if connection is None:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    if current is None:
        return await _dashboard(request, error=tr("That FreshRSS account is no longer there."))
    view = _connection_view(connection, _base_url(request), email=request.session.get("email", ""))
    typed = {key: value for key, value in form.items() if key not in ("secret", "csrf")}
    for name in ("read_only", "index", "index_semantic", "full_text"):
        typed.setdefault(name, "")
    typed["label"] = current.label
    feed = _feed_from_form(form)
    feed.account_id = current.account_id
    _keep_feed_settings(feed, current)
    problem = await _checked_feed(feed)
    if problem:
        return HTMLResponse(
            ui.feed_form_page(view, error=problem, values=typed, editing=current.account_id),
            status_code=400,
        )
    saved = await _store().update_feed(connection.connection_id, feed, owner_id=uid)
    if saved is None:
        return await _dashboard(request, error=tr("That FreshRSS account is no longer there."))
    logger.info("User %s updated FreshRSS %s", uid, feed.address)
    HEALTH.forget(feed.account_id)
    _refeed()
    return _redirect(_connector_path(connection.connection_id), "feed_updated")


@mcp.custom_route("/feeds/remove", methods=["GET"])
async def feed_remove_confirm(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    connection_id = request.query_params.get("connection_id", "")
    feed_id = request.query_params.get("feed_id", "")
    connection, feed = _owned_feed(uid, connection_id, feed_id)
    if connection is None:
        return await _dashboard(request, error=tr("That connector no longer exists."))
    if feed is None:
        return await _dashboard(request, error=tr("That FreshRSS account is no longer there."))
    return HTMLResponse(
        ui.confirm_page(
            title=tr("Remove FreshRSS"),
            question=tr("Remove {address} from {name}?", address=feed.label,
                        name=repr(connection.label)),
            detail=tr("The agent can no longer read these feeds. Nothing changes in FreshRSS."),
            action="/feeds/delete",
            fields={"connection_id": connection_id, "feed_id": feed_id},
            confirm_label=tr("Remove FreshRSS"),
            email=request.session.get("email", ""),
        )
    )


@mcp.custom_route("/feeds/delete", methods=["POST"])
async def feed_delete(request: Request) -> Response:
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    store = _store()
    form = await _form(request)
    if form is None:
        return _expired()
    if str(form.get("confirm", "")) != "yes":
        return await _dashboard(request, error=tr("That removal was not confirmed."))
    connection_id = str(form.get("connection_id", ""))
    feed_id = str(form.get("feed_id", ""))
    if store and connection_id and feed_id:
        await store.remove_feed(connection_id, feed_id, owner_id=uid)
        HEALTH.forget(feed_id)
        FEED_COUNTER.forget([feed_id])
        server.ARTICLE_PAGES.forget(feed_id)
        _refeed()
    return _redirect(_connector_path(connection_id), "feed_removed")


@mcp.custom_route("/feeds/calls", methods=["GET"])
async def feed_calls(request: Request) -> Response:
    return await _object_calls(request, "feed")


@mcp.custom_route("/test-feed", methods=["POST"])
async def test_feed(request: Request) -> JSONResponse:
    uid = _uid(request)
    if not uid:
        return JSONResponse({"error": tr("sign in first")}, status_code=401)
    if not _probe_allowed(uid):
        return _slow_down()
    payload = await request.json()
    feed = _feed_from_form(payload)
    _connection, current = _owned_feed(
        uid, str(payload.get("connection_id", "")), str(payload.get("feed_id", ""))
    )
    if current is not None:
        _keep_feed_settings(feed, current)
    try:
        feed.validate()
    except FeedConfigError as e:
        return JSONResponse({"ok": False, "message": str(e)})
    return JSONResponse(await _probe_feed(feed))


# ---------------------------------------------------------------------------
# Activity log
# ---------------------------------------------------------------------------


def _entry_view(entry) -> dict[str, Any]:
    when = datetime.fromtimestamp(entry.ts, tz=UTC)
    return {
        "ts": entry.ts,
        "when": when.strftime("%Y-%m-%d %H:%M:%S UTC"),
        "tool": entry.tool,
        "status": entry.status if entry.status in ("ok", "error", "denied") else "error",
        "account": entry.account,
        "connection_id": entry.connection_id,
        "connection_label": entry.connection_label,
        "arguments": entry.arguments,
        "detail": entry.detail,
        "duration_ms": entry.duration_ms,
        "id": entry.id,
        "findings": list(getattr(entry, "findings", None) or []),
        "masked": int(getattr(entry, "masked", 0) or 0),
    }


LIVE_WAIT = 25.0  # seconds a request for new calls waits before answering "none"
LIVE_STEP = 0.5
# Set when the gateway is asked to stop: long requests answer at once, so the
# stop does not wait for them (and Docker does not kill the gateway before it
# wrote what it keeps).
STOPPING = threading.Event()


FILTER_VALUES = 200  # values of one filter read from an address, at most


def _log_filters(params) -> dict[str, Any]:
    """The words searched (``q``), and the values picked for each filter
    (a list each: a call matching any of them is shown)."""
    filters: dict[str, Any] = {"q": params.get("q", "").strip()[:200]}
    for key in activity.FACETS:
        picked = [value.strip()[:200] for value in params.getlist(key)[:FILTER_VALUES]]
        filters[key] = list(dict.fromkeys(value for value in picked if value))
    return filters


def _log_limit(params, default: int = 100) -> int:
    try:
        return max(1, min(1000, int(params.get("limit", str(default)))))
    except ValueError:
        return default


def _filtered(entries, filters: dict[str, Any], *, limit: int | None, before=None):
    return activity.select(
        entries, **{key: filters[key] for key in activity.FACETS},
        words=filters["q"] or None, before=before, limit=limit,
    )


def _facets(entries, filters: dict[str, Any]) -> dict[str, dict[str, int]]:
    return activity.facets(
        entries, **{key: filters[key] for key in activity.FACETS}, words=filters["q"] or None
    )


def _connection_choices(uid: str) -> list[tuple[str, str]]:
    store = _store()
    return [
        (connection.connection_id, connection.label or connection.connection_id)
        for connection in (store.list_connections(owner_id=uid) if store else [])
    ]


@mcp.custom_route("/logs", methods=["GET"])
async def logs(request: Request) -> Response:
    """Everything the agents did, scoped to the signed-in user's connectors:
    live (the default), or as statistics over a period (``view=stats``)."""
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    params = request.query_params
    if params.get("view") == "stats" or "period" in params or "since" in params:
        return await _log_statistics(request, uid)

    limit = _log_limit(params)
    filters = _log_filters(params)
    everything, cursor = await asyncio.to_thread(server.ACTIVITY.snapshot, owner_id=uid)
    shown = _filtered(everything, filters, limit=limit + 1)
    stats = activity.stats_of(everything)
    return HTMLResponse(
        ui.live_log_page(
            request.session.get("email", ""),
            [_entry_view(entry) for entry in shown[:limit]],
            connections=_connection_choices(uid),
            tools=stats["tools"],
            accounts=stats["accounts"],
            counts=_facets(everything, filters),
            filters=filters,
            limit=limit,
            cursor=cursor,
            more=len(shown) > limit,
            last_24h=stats["last_24h"],
            recorded=stats["total"],
        )
    )


@mcp.custom_route("/logs/feed", methods=["GET"])
async def logs_feed(request: Request) -> Response:
    """The live log's calls, as rows for the page to insert.

    - ``cursor`` (and ``wait=1``): the calls written since; the answer waits
      up to :data:`LIVE_WAIT` seconds for one to arrive. ``reset`` means the
      file was rewritten: ask again without a cursor.
    - ``before`` (a time): older calls, for "Older calls".
    - neither: the newest calls, after a change of filters.
    """
    uid = _uid(request)
    if not uid:
        return JSONResponse({"error": tr("sign in first")}, status_code=401)
    params = request.query_params
    filters = _log_filters(params)
    limit = _log_limit(params)
    log = server.ACTIVITY
    cursor = params.get("cursor", "")
    headers = {"Cache-Control": "no-store"}

    def rows(entries) -> str:
        return ui.call_rows([_entry_view(entry) for entry in entries])

    if cursor:
        if params.get("wait") == "1":
            waited = 0.0
            while log.cursor() == cursor and waited < LIVE_WAIT:
                if STOPPING.is_set() or await request.is_disconnected():
                    return Response(status_code=204)
                await asyncio.sleep(LIVE_STEP)
                waited += LIVE_STEP
        found, after = await asyncio.to_thread(log.read_after, cursor, owner_id=uid)
        if found is None:
            return JSONResponse({"reset": True}, headers=headers)
        added = _filtered(found, filters, limit=None)
        return JSONResponse(
            {"html": rows(added), "cursor": after, "added": len(added)}, headers=headers
        )

    everything, now_cursor = await asyncio.to_thread(log.snapshot, owner_id=uid)
    before = None
    if params.get("before"):
        try:
            before = float(params["before"])
        except ValueError:
            before = None
    shown = _filtered(everything, filters, limit=limit + 1, before=before)
    return JSONResponse(
        {
            "html": rows(shown[:limit]),
            "cursor": now_cursor,
            "more": len(shown) > limit,
            "count": min(len(shown), limit),
            "counts": _facets(everything, filters),
        },
        headers=headers,
    )


@mcp.custom_route("/logs/response", methods=["GET"])
async def logs_response(request: Request) -> Response:
    """What the gateway answered one call, for its owner only: the piece the
    page puts in the open call (``fragment=1``), or a page of its own."""
    uid = _uid(request)
    fragment = request.query_params.get("fragment") == "1"
    if not uid:
        if fragment:
            return JSONResponse({"error": tr("sign in first")}, status_code=401)
        return RedirectResponse("/login", status_code=303)
    call_id = request.query_params.get("id", "").strip()[:64]
    found = (
        await asyncio.to_thread(server.ACTIVITY.response, call_id, uid)
        if call_id and server.ACTIVITY is not None
        else None
    )
    headers = {"Cache-Control": "no-store"}
    status = 200 if found is not None else 404
    if fragment:
        return JSONResponse(
            {"html": ui.response_block(found)}, status_code=status, headers=headers
        )
    return HTMLResponse(
        ui.response_page(request.session.get("email", ""), found),
        status_code=status,
        headers=headers,
    )


async def _log_statistics(request: Request, uid: str) -> Response:
    params = request.query_params
    log = server.ACTIVITY

    def _gather():
        # One read of the file, off the event loop, for every figure.
        now = time.time()
        everything = log.read(owner_id=uid, limit=None)
        oldest = activity.oldest_kept(everything)
        period = activity.parse_period(
            params.get("period", ""), params.get("since", ""), params.get("until", ""),
            now=now, oldest=oldest,
        )
        shown = activity.within(everything, period)
        unit, buckets = activity.timeline(shown, period)
        stats = activity.stats_of(shown)
        durations = sorted(entry.duration_ms for entry in shown)
        stats["median_ms"] = activity.quantile(durations, 0.5)
        stats["p95_ms"] = activity.quantile(durations, 0.95)
        timings = activity.tool_timings(shown)
        return {
            "stats": stats,
            "period": period,
            "recorded": len(everything),
            "oldest": oldest,
            "unit": unit,
            "buckets": buckets,
            "timings": timings,
            "tools": [(row["tool"], row["calls"])
                      for row in sorted(timings, key=lambda row: -row["calls"])],
            "grid": activity.week_grid(shown),
        }

    view = await asyncio.to_thread(_gather)
    return HTMLResponse(
        ui.logs_page(
            request.session.get("email", ""),
            stats=view["stats"],
            period=view["period"],
            recorded=view["recorded"],
            retention_label=activity.RETENTION[log.retention][0],
            oldest=view["oldest"],
            unit=view["unit"],
            buckets=view["buckets"],
            timings=view["timings"],
            tools=view["tools"],
            grid=view["grid"],
            zone=_zone(),
        )
    )


# ---------------------------------------------------------------------------
# Provider lookup and connection test (used by the add-mailbox form)
# ---------------------------------------------------------------------------


@mcp.custom_route("/discover", methods=["POST"])
async def discover_settings(request: Request) -> JSONResponse:
    uid = _uid(request)
    if not uid:
        return JSONResponse({"error": tr("sign in first")}, status_code=401)
    if not _probe_allowed(uid):
        return _slow_down()
    address = str((await request.json()).get("address", "")).strip()
    if "@" not in address:
        return JSONResponse({"error": tr("enter a full email address")}, status_code=400)
    settings = await discovery.discover(address)
    if settings is None:
        return JSONResponse({"found": False})
    found = settings.as_dict()
    found["notes"] = [tr(note) for note in found["notes"]]
    return JSONResponse({"found": True, "settings": found})


_ANSWER_LIMIT = 300


def _failure(error: ImapError | SmtpError, account: MailAccount) -> str:
    """The failure, with the server's answer when it refused the login.

    That answer is what tells a wrong app password from an account that
    refuses this kind of sign-in. Nothing else the server sent is shown: a
    test pointed at something that is not a mail server would otherwise read
    its responses back (an internal page, say); those stay in the log. The
    answer is one line, cut short, with the password masked in case the
    server repeats it.
    """
    answer = " ".join(error.answer.split())
    if not answer:
        return error.message
    secret = account.secret
    if secret and len(secret) >= 4:
        answer = answer.replace(secret, "[password]")
    if len(answer) > _ANSWER_LIMIT:
        answer = answer[: _ANSWER_LIMIT - 1] + "…"
    return error.message + " " + tr("The server answered: {answer}", answer=answer)


async def _probe(account: MailAccount) -> dict[str, Any]:
    """Try IMAP then SMTP with these settings; never raises."""
    client = ImapClient(account)
    try:
        report = await client.check()
    except ImapError as e:
        logger.info("IMAP probe for %s failed: %s %s", account.address, e.message, e.detail)
        return {"ok": False, "message": f"IMAP: {_failure(e, account)}"}
    finally:
        await client.close()

    message = trn("IMAP OK ({count} folder).", "IMAP OK ({count} folders).", report["folders"])
    try:
        await smtp_client.check(account)
    except SmtpError as e:
        logger.info("SMTP probe for %s failed: %s %s", account.address, e.message, e.detail)
        return {"ok": False, "message": f"{message} SMTP: {_failure(e, account)}"}
    message += " " + tr("SMTP OK.")
    if account.sieve:
        try:
            count = await asyncio.to_thread(_sieve_check, account)
        except SieveError as e:
            logger.info(
                "ManageSieve probe for %s failed: %s %s", account.address, e.message, e.detail
            )
            return {
                "ok": False,
                "message": message + " " + tr(
                    "Filters (ManageSieve): {error} Turn server-side filters off to save the "
                    "mailbox without them.", error=e.message),
            }
        message += " " + trn("Filters OK ({count} script).", "Filters OK ({count} scripts).",
                             count)
    return {"ok": True, "message": message + " " + tr("These settings work.")}


def _sieve_check(account: MailAccount) -> int:
    with SieveClient(account) as client:
        return len(client.list_scripts())


@mcp.custom_route("/test", methods=["POST"])
async def test_settings(request: Request) -> JSONResponse:
    uid = _uid(request)
    if not uid:
        return JSONResponse({"error": tr("sign in first")}, status_code=401)
    if not _probe_allowed(uid):
        return _slow_down()
    payload = await request.json()
    try:
        account = _account_from_form(payload)
        # Testing the edit form: an empty password means the stored one.
        _, current = _owned_mailbox(
            uid, str(payload.get("connection_id", "")), str(payload.get("account_id", ""))
        )
        if current is not None:
            _keep_secrets(account, current)
        account.validate()
    except AccountConfigError as e:
        return JSONResponse({"ok": False, "message": str(e)})
    return JSONResponse(await _probe(account))


# ---------------------------------------------------------------------------
# Administration (the owner of the gateway only)
# ---------------------------------------------------------------------------

# Message counts per mailbox, read from the mail servers in the background,
# and one point a day of each kept next to the store.
COUNTER = admin.MailCounter(history=admin.MailHistory())
CAL_COUNTER = calstats.CalendarCounter()
# Through this module's SmbClient, so that the tests can stand a folder for a share.
SHARE_COUNTER = sharestats.ShareCounter(lambda account: SmbClient(account))
FEED_COUNTER = feedstats.FeedCounter(index=lambda: server.FEED_INDEX)
HEALTH = health.HealthMonitor()


def _imap_probe(account: MailAccount):
    async def probe() -> None:
        client = ImapClient(account)
        try:
            await client.check()
        finally:
            await client.close()

    return probe


def _dav_probe(factory, account):
    async def probe() -> None:
        client = factory(account)
        try:
            await client.check()
        finally:
            await client.close()

    return probe


def _services(connections) -> list[health.Service]:
    """Every server these connectors rely on, for :data:`HEALTH`.

    SMTP only where the agent may send: a read-only mailbox never uses it.
    """
    found: list[health.Service] = []

    def service(connection, account, kind: str, host: str, probe, *parts) -> health.Service:
        return health.Service(
            account_id=account.account_id, kind=kind, address=account.address, host=host,
            owner_id=connection.owner_id, connection_id=connection.connection_id,
            probe=probe, identity=health.fingerprint(kind, host, *parts),
        )

    for connection in connections:
        for box in connection.accounts:
            found.append(service(connection, box, "imap", f"{box.imap_host}:{box.imap_port}",
                                 _imap_probe(box), box.imap_username, box.auth))
            if connection.can_send and not box.read_only and not box.drafts_only:
                found.append(service(
                    connection, box, "smtp", f"{box.smtp_host}:{box.smtp_port}",
                    lambda box=box: smtp_client.check(box), box.smtp_username, box.auth,
                ))
        for calendar in connection.calendars:
            url = calendar.entry_point()
            found.append(service(connection, calendar, "caldav", health.url_host(url),
                                 _dav_probe(CalDavClient, calendar), url, calendar.username))
        for book in connection.address_books:
            url = book.entry_point()
            found.append(service(connection, book, "carddav", health.url_host(url),
                                 _dav_probe(CardDavClient, book), url, book.username))
        for feed in connection.feeds:
            found.append(service(connection, feed, "freshrss", feed.host,
                                 _dav_probe(FreshRssClient, feed), feed.url, feed.username))
        for share in connection.shares:
            found.append(service(connection, share, "smb", f"{share.host}:{share.port}",
                                 _dav_probe(SmbClient, share), share.share, share.folder,
                                 share.username))
    return found


def _every_service() -> list[health.Service]:
    store = _store()
    return _services(store.list_connections()) if store is not None else []


def _health_view(uid: str) -> dict[str, Any]:
    """The servers of one user's accounts, and how the last check of each went.

    One never checked (just attached, or its settings just changed) is
    checked now, in the background.
    """
    store = _store()
    services = _services(store.list_connections(owner_id=uid) if store else [])
    if HEALTH.enabled:
        HEALTH.check_soon(
            s for s in services if HEALTH.state(s) is None and not HEALTH.checking(s)
        )
    edit = {
        "imap": "/mailboxes/edit?connection_id={c}&account_id={a}",
        "smtp": "/mailboxes/edit?connection_id={c}&account_id={a}",
        "caldav": "/calendars/edit?connection_id={c}&calendar_id={a}",
        "carddav": "/contacts/edit?connection_id={c}&contacts_id={a}",
        "smb": "/shares/edit?connection_id={c}&share_id={a}",
        "freshrss": "/feeds/edit?connection_id={c}&feed_id={a}",
    }
    rows = []
    for service, state in HEALTH.report(services):
        rows.append({
            "kind": service.kind,
            "address": service.address,
            "host": service.host,
            "ok": state.ok if state is not None else None,
            "problem": state.problem if state is not None else "",
            "down_since": state.down_since if state is not None else 0.0,
            "checked_at": state.checked_at if state is not None else 0.0,
            "edit": edit[service.kind].format(c=service.connection_id, a=service.account_id),
        })
    return {"enabled": HEALTH.enabled, "services": rows, "interval": HEALTH.interval}
THEMES = themes.ThemeCache()

ADMIN_NOTICES = {
    "counting": N_("Counting the messages of every mailbox again."),
    "index_round": N_("The index is checking every indexed mailbox now."),
    "signed_out": N_("Every session of that user is closed. Their connectors keep working."),
    "user_deleted": N_("User deleted, with their passkeys, connectors and activity log."),
    "user_created": N_("User created. Send them the link below: it is shown only now."),
    "invite_renewed": N_(
        "New link created; the previous one no longer works. It is shown only now."
    ),
    "user_updated": N_("User updated."),
    "retention": N_("Activity log retention saved."),
}

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+$")


def _clean_email(value: Any) -> str:
    """The address typed in a form, or "" when it is not one."""
    email = str(value or "").strip()
    return email if len(email) <= 254 and EMAIL_PATTERN.match(email) else ""


def _invite_url(request: Request, token: str) -> str:
    return f"{_base_url(request)}/invite/{token}"


def _admin(request: Request) -> str | None:
    """The signed-in user when they are an administrator, else None."""
    uid = _uid(request)
    store = _store()
    if not uid or store is None or not store.is_admin(uid):
        return None
    ui.IS_ADMIN.set(True)
    return uid


# Paths read by programs (agents, OAuth clients, the browser fetching an
# asset): a missing one keeps the plain answer they expect.
_PROGRAM_PATHS = ("/mcp", "/.well-known/", "/assets/", "/authorize", "/token", "/revoke")


async def _page_not_found(request: Request, exc: Exception) -> Response:
    """An address that matches no page: the same "Page not found" page as an
    object that does not exist, in the shell, for a browser asking for a page."""
    detail = getattr(exc, "detail", "Not Found")
    wants_page = (
        request.method in ("GET", "HEAD")
        and "text/html" in request.headers.get("accept", "")
        and not request.url.path.startswith(_PROGRAM_PATHS)
    )
    if not wants_page:
        return Response(str(detail), status_code=404, media_type="text/plain")
    uid = _uid(request)
    return HTMLResponse(ui.not_found_page(_email_of(uid) if uid else ""), status_code=404)


async def _refused(request: Request) -> Response:
    """Not signed in: to the sign-in page. Signed in but not the owner: not found."""
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    return HTMLResponse(ui.not_found_page(_email_of(uid)), status_code=404)


def _email_of(uid: str) -> str:
    """The address of a signed-in user, from the store rather than the cookie."""
    user = _store().get_user(uid) or {}
    return user.get("email", "")


# ---------------------------------------------------------------------------
# Tasks: what the gateway does in the background
# ---------------------------------------------------------------------------

# The sections of the Tasks page, in order: key -> the states it shows.
JOB_SECTIONS: dict[str, tuple[str, ...]] = {
    "running": (jobs.RUNNING,),
    "queued": (jobs.QUEUED,),
    "failed": (jobs.FAILED,),
    "scheduled": (jobs.SCHEDULED,),
    "finished": (jobs.DONE, jobs.STOPPED),
}


def _worker_jobs(connections, now: float) -> list[jobs.Job]:
    """The tasks whose state their own worker keeps: the search by meaning,
    the watch of each inbox, a scan or a trial of rules, the server checks."""
    out: list[jobs.Job] = []
    mailboxes = [account for connection in connections for account in connection.accounts]
    semantic, index = server.SEMANTIC, server.INDEX
    if semantic is not None and index is not None and index.available:
        embedder = semantic.embedder
        for account in mailboxes:
            if not (account.index and account.index_semantic):
                continue
            have, of = index.vector_status(account.account_id)
            job = jobs.Job(jobs.MEANING, account.account_id, subject=account.address)
            if not embedder.available:
                job.state = jobs.FAILED
                job.error = embedder.problem or "the model is not available"
                job.next_at = embedder.retry_at or 0.0
            elif have < of:
                job.state, job.done, job.total = jobs.RUNNING, have, of
            else:
                job.figures = {"vectors": have}
            out.append(job)
    watcher = server.WATCHER
    if watcher is not None:
        wanted = watcher.wanted()
        for account in mailboxes:
            account_id = account.account_id
            state = watcher.state(account_id) if account_id in wanted else None
            if account_id in wanted and not (state is not None and state.mode == "index"):
                job = jobs.Job(jobs.WATCH, account_id, subject=account.address)
                if state is None or not state.mode:
                    job.state = jobs.QUEUED
                elif state.problem:
                    job.state, job.error, job.since = jobs.FAILED, state.problem, state.problem_at
                elif state.mode == "poll":
                    job.next_at = state.checked_at + state.pace
                else:
                    job.phase = "listening"
                if state is not None:
                    job.started_at, job.finished_at = state.started_at, state.checked_at
                    if watcher.sorts(account):
                        job.figures = {"sorted": state.sorted_count}
                out.append(job)
            for kind, run in ((jobs.SCAN, watcher.scan(account_id)),
                              (jobs.TRIAL, watcher.trial(account_id))):
                if run is None:
                    continue
                job = jobs.Job(kind, account_id, subject=account.address,
                               started_at=run.started_at, since=run.started_at)
                if run.running:
                    job.state, job.done, job.total = jobs.RUNNING, run.done, run.total
                else:
                    job.finished_at = job.since = run.finished_at
                    job.last_seconds = max(0.0, run.finished_at - run.started_at)
                    if run.error == "stopped":
                        job.state = jobs.STOPPED
                    elif run.error:
                        job.state, job.error = jobs.FAILED, run.error
                    else:
                        job.state = jobs.DONE
                    job.figures = {"read": run.done, "found": len(run.found)}
                    if kind == jobs.SCAN:
                        job.figures["moved"] = run.moved
                out.append(job)
    if HEALTH.enabled:
        for service in _services(connections):
            found = HEALTH.state(service)
            job = jobs.Job(jobs.CHECK, service.account_id, name=service.kind,
                           subject=service.host)
            if HEALTH.checking(service):
                job.state = jobs.RUNNING
            elif found is not None:
                job.finished_at = found.checked_at
                job.next_at = found.checked_at + HEALTH.interval
                if found.ok is False:
                    job.state, job.error, job.since = jobs.FAILED, found.problem, found.down_since
            out.append(job)
    return out


def _jobs_view(uid: str, chosen: str = "") -> dict[str, Any]:
    """The tasks one person may see: every task for an administrator, the
    tasks of their own mailboxes and calendars for anyone else."""
    store = _store()
    everyone = store is not None and store.is_admin(uid)
    connections = store.list_connections() if store is not None else []
    emails = store.display_names() if store else {}
    # account -> (owner, connector, address)
    accounts: dict[str, tuple[str, str, str]] = {}
    for connection in connections:
        for account in [*connection.accounts, *connection.calendars, *connection.address_books,
                        *connection.shares, *connection.feeds]:
            accounts[account.account_id] = (
                connection.owner_id, connection.connection_id, account.address
            )
    now = time.time()
    rows: list[dict[str, Any]] = []
    for job in [*jobs.BOARD.snapshot(), *_worker_jobs(connections, now)]:
        if job.account_id:
            if job.account_id not in accounts:
                continue  # its mailbox is gone: the worker forgets it soon
            owner_id, connection_id, _ = accounts[job.account_id]
        else:
            owner_id, connection_id = job.owner_id, ""
        if not everyone and owner_id != uid:
            continue
        link = ""
        if job.kind in (jobs.SCAN, jobs.TRIAL) and owner_id == uid:
            query = urlencode({"connection_id": connection_id, "account_id": job.account_id})
            link = f"/mailboxes/filters?{query}#{'scan' if job.kind == jobs.SCAN else 'preview'}"
        rows.append({
            "kind": job.kind, "name": job.name, "subject": job.subject, "state": job.state,
            "owner": emails.get(owner_id, "") if owner_id else "",
            "mine": owner_id == uid, "gateway": not owner_id,
            "since": job.since, "started_at": job.started_at, "finished_at": job.finished_at,
            "last_seconds": job.last_seconds, "next_at": job.next_at, "runs": job.runs,
            "done": job.done, "total": job.total, "step": job.step, "phase": job.phase,
            "error": job.error, "figures": dict(job.figures), "link": link,
        })
    order = {kind: number for number, kind in enumerate(jobs.KINDS)}
    rows.sort(key=lambda row: (order.get(row["kind"], len(order)), row["owner"],
                               row["subject"], row["name"]))
    counts = {key: sum(1 for row in rows if row["state"] in states)
              for key, states in JOB_SECTIONS.items()}
    chosen = chosen if chosen in JOB_SECTIONS else ""
    return {
        "rows": rows, "counts": counts, "chosen": chosen, "everyone": everyone,
        "now": now, "since": jobs.BOARD.started_at, "sections": list(JOB_SECTIONS),
        "section_states": JOB_SECTIONS,
    }


@mcp.custom_route("/jobs", methods=["GET"])
async def jobs_page(request: Request) -> Response:
    """What the gateway does in the background: what runs, what waits its
    turn, what failed, what comes next, what finished."""
    uid = _uid(request)
    if not uid:
        return RedirectResponse("/login", status_code=303)
    view = _jobs_view(uid, request.query_params.get("state", ""))
    return HTMLResponse(ui.jobs_page(request.session.get("email", ""), view))


@mcp.custom_route("/jobs/list", methods=["GET"])
async def jobs_list(request: Request) -> Response:
    """The tasks alone: the page puts them in place of its own as they move."""
    uid = _uid(request)
    if not uid:
        return Response(status_code=401)
    view = _jobs_view(uid, request.query_params.get("state", ""))
    return HTMLResponse(ui.jobs_list(view))


def _every_mailbox(store) -> list[tuple[MailAccount, str]]:
    """Every mailbox on the gateway, with the address of the user who added it."""
    emails = store.display_names()
    return [
        (account, emails.get(connection.owner_id, ""))
        for connection in store.list_connections()
        for account in connection.accounts
    ]


def _every_calendar(store) -> list[tuple[CalendarAccount, str]]:
    """Every calendar account on the gateway, with the address of its owner."""
    emails = store.display_names()
    return [
        (calendar, emails.get(connection.owner_id, ""))
        for connection in store.list_connections()
        for calendar in connection.calendars
    ]


async def _admin_indexes_view(
    store, mailboxes: list[tuple[MailAccount, str]]
) -> dict[str, Any]:
    """Every index, for the admin page, read off the event loop where it can
    be: the page asks for it again every 10 seconds while an index reads.
    The files in a worker thread (the file index has its own lock), the mail
    on the second connection of the full-text index; the calendars and the
    articles, small, here."""
    semantic = server.SEMANTIC
    views = {
        "calendars": admin.calendar_index_view(server.CAL_INDEX, _every_calendar(store), semantic),
        "feed_index": admin.feed_index_view(server.FEED_INDEX, _every_feed(store), semantic),
        "file_index": await asyncio.to_thread(
            admin.file_index_view, server.FILE_INDEX, _every_share(store), semantic
        ),
    }

    def read() -> dict[str, Any]:
        return admin.index_view(
            server.INDEX, server.INDEXER, mailboxes, semantic, namer=server.NAMER, views=views,
        )

    if server.INDEX is None:
        return read()
    return await server.INDEX.reading(read)


def _every_feed(store) -> list[tuple[Any, str]]:
    """Every FreshRSS account on the gateway, with the address of its owner."""
    emails = store.display_names()
    return [
        (feed, emails.get(connection.owner_id, ""))
        for connection in store.list_connections()
        for feed in connection.feeds
    ]


def _every_share(store) -> list[tuple[Any, str]]:
    """Every share on the gateway, with the address of its owner."""
    emails = store.display_names()
    return [
        (share, emails.get(connection.owner_id, ""))
        for connection in store.list_connections()
        for share in connection.shares
    ]


@mcp.custom_route("/admin/indexes", methods=["GET"])
async def admin_indexes(request: Request) -> Response:
    """The index sections of the admin page alone: the page puts them in
    place of its own every 10 seconds while an index is reading."""
    if not _admin(request):
        return JSONResponse({"error": "not found"}, status_code=404)
    store = _store()
    index = await _admin_indexes_view(store, _every_mailbox(store))
    only = request.query_params.get("only", "")
    return HTMLResponse(ui.admin_indexes_fragment(
        index, time.time(), busy=admin.index_busy(index),
        only=only if only in ("mail", "calendars", "files", "articles") else "",
    ))


def _signup_state(store) -> str:
    return admin.signup_state(
        _open_registration(), bool(os.environ.get("MAIL_ONBOARD_CODE")), store.has_user()
    )


async def _users_view(
    store, *, only: str | None = None, entries: list[Any] | None = None
) -> list[dict[str, Any]]:
    if entries is None:
        entries = await asyncio.to_thread(
            server.ACTIVITY.read, limit=None
        ) if server.ACTIVITY is not None else []
    calls = activity.by_owner(entries, time.time())
    owner = store.owner_id()
    return [
        admin.user_view(
            user, store=store, counter=COUNTER, index=server.INDEX, calls=calls, owner_id=owner
        )
        for user in store.list_users()
        if only is None or user["user_id"] == only
    ]


async def _tool_count() -> int:
    try:
        return len(await mcp.list_tools())
    except Exception:  # a figure must never take the page down
        return 0


@mcp.custom_route("/admin", methods=["GET"])
async def admin_home(request: Request) -> Response:
    uid = _admin(request)
    if not uid:
        return await _refused(request)
    store = _store()
    mailboxes = _every_mailbox(store)
    COUNTER.refresh(account for account, _ in mailboxes)
    log = server.ACTIVITY
    entries = await asyncio.to_thread(log.read, limit=None) if log is not None else []
    index = await _admin_indexes_view(store, mailboxes)
    return HTMLResponse(
        ui.admin_page(
            _email_of(uid),
            me=uid,
            users=await _users_view(store, entries=entries),
            index=index,
            index_busy=admin.index_busy(index),
            signup=_signup_state(store),
            now=time.time(),
            notice=_notice_text(request.query_params.get("notice", ""), ADMIN_NOTICES),
            section=request.query_params.get("section", "users"),
            system=admin.system_view(
                store=store, log=log, history=COUNTER.history, entries=entries,
                tools=await _tool_count(),
            ),
        )
    )


def _retention_seconds(key: str) -> float:
    """For comparing retentions: "None" keeps nothing, "Forever" everything."""
    seconds = activity.RETENTION[key][1]
    return float("inf") if seconds is None else float(seconds)


@mcp.custom_route("/admin/activity", methods=["POST"])
async def admin_activity_retention(request: Request) -> Response:
    """Set how long the activity log keeps calls. Deleting calls asks first."""
    uid = _admin(request)
    if not uid:
        return await _refused(request)
    form = await _form(request)
    if form is None:
        return _expired()
    choice = str(form.get("retention", ""))
    log = server.ACTIVITY
    if choice not in activity.RETENTION or log is None:
        return _redirect("/admin")
    if (
        _retention_seconds(choice) < _retention_seconds(log.retention)
        and form.get("confirm") != "1"
    ):
        label = activity.RETENTION[choice][0]
        entries = await asyncio.to_thread(log.read, limit=None)
        seconds = activity.RETENTION[choice][1]
        cutoff = time.time() - seconds if seconds else float("inf")
        doomed = sum(1 for entry in entries if entry.ts < cutoff)
        if doomed:
            question = (
                tr("Stop recording calls and delete the whole activity log?")
                if choice == "off"
                else tr("Keep calls for {period} and delete the older ones?",
                        period=tr(label).lower())
            )
            return HTMLResponse(
                ui.confirm_page(
                    title=tr("Shorten the activity log"),
                    question=question,
                    detail=trn("{count} recorded call will be deleted for every user.",
                               "{count} recorded calls will be deleted for every user.", doomed)
                    + " " + tr("This cannot be undone."),
                    action="/admin/activity",
                    fields={"retention": choice, "confirm": "1"},
                    confirm_label=tr("Delete them") if choice != "off" else tr("Delete the log"),
                    email=_email_of(uid),
                    cancel="/admin?section=log",
                )
            )
    await _store().set_activity_retention(choice)
    removed = await asyncio.to_thread(log.set_retention, choice)
    if removed:
        logger.info("Activity log retention set to %s: %d call(s) deleted", choice, removed)
    return _redirect("/admin?section=log", "retention")


@mcp.custom_route("/admin/mailboxes/{account_id}", methods=["GET"])
async def admin_mailbox(request: Request) -> Response:
    """One mailbox in detail: its curve, when its mail arrives, where it sits."""
    uid = _admin(request)
    if not uid:
        return await _refused(request)
    store = _store()
    wanted = request.path_params["account_id"]
    emails = store.display_names()
    for connection in store.list_connections():
        for account in connection.accounts:
            if account.account_id == wanted:
                COUNTER.refresh([account])
                box = await _read_mailbox_stats(
                    account, connection, emails.get(connection.owner_id, ""),
                    counter=COUNTER, history=COUNTER.history, index=server.INDEX,
                    received=request.query_params.get("received", ""),
                )
                return HTMLResponse(
                    ui.admin_mailbox_page(
                        _email_of(uid), box, owner_id=connection.owner_id, now=time.time(),
                        zone=time.strftime("%Z") or tr("the server's time zone"),
                    )
                )
    return _redirect("/admin")


@mcp.custom_route("/admin/counts", methods=["GET"])
async def admin_counts(request: Request) -> JSONResponse:
    """How many counts are still under way: the page reloads once none is."""
    if not _admin(request):
        return JSONResponse({"error": "not found"}, status_code=404)
    return JSONResponse({"pending": COUNTER.pending_count()})


@mcp.custom_route("/admin/count", methods=["POST"])
async def admin_count(request: Request) -> Response:
    if not _admin(request):
        return await _refused(request)
    if await _form(request) is None:
        return _expired()
    COUNTER.refresh((account for account, _ in _every_mailbox(_store())), force=True)
    return _redirect("/admin", "counting")


@mcp.custom_route("/admin/index/round", methods=["POST"])
async def admin_index_round(request: Request) -> Response:
    if not _admin(request):
        return await _refused(request)
    if await _form(request) is None:
        return _expired()
    _reindex()
    return _redirect("/admin?section=index", "index_round")


def _admin_target(request: Request):
    """The user an admin page is about, or None when there is no such user."""
    user_id = request.path_params["user_id"]
    return user_id if _store().get_user(user_id) is not None else None


@mcp.custom_route("/admin/users/{user_id}", methods=["GET"])
async def admin_user(request: Request) -> Response:
    uid = _admin(request)
    if not uid:
        return await _refused(request)
    store = _store()
    user_id = _admin_target(request)
    if not user_id:
        return _redirect("/admin")
    users = await _users_view(store, only=user_id)
    COUNTER.refresh(
        account
        for connection in store.list_connections(owner_id=user_id)
        for account in connection.accounts
    )
    # A link just created is in the session once, never in a URL or the store.
    fresh = request.session.pop("invite_link", None)
    link = (
        _invite_url(request, fresh["token"])
        if isinstance(fresh, dict) and fresh.get("user_id") == user_id
        else ""
    )
    return HTMLResponse(
        ui.admin_user_page(
            _email_of(uid),
            users[0],
            me=uid,
            now=time.time(),
            notice=_notice_text(request.query_params.get("notice", ""), ADMIN_NOTICES),
            invite_link=link,
            can_delete=user_id not in (store.owner_id(), uid),
        )
    )


@mcp.custom_route("/admin/users/new", methods=["POST"])
async def admin_user_new(request: Request) -> Response:
    """An account for someone else: they set their passkey from a one-time link."""
    uid = _admin(request)
    if not uid:
        return await _refused(request)
    form = await _form(request)
    if form is None:
        return _expired()
    store = _store()
    email = _clean_email(form.get("email"))
    name = clean_name(form.get("name"))
    admin_rights = bool(form.get("admin"))

    async def refused(message: str) -> HTMLResponse:
        index = await _admin_indexes_view(store, _every_mailbox(store))
        return HTMLResponse(
            ui.admin_page(
                _email_of(uid),
                me=uid,
                users=await _users_view(store),
                index=index,
                index_busy=admin.index_busy(index),
                signup=_signup_state(store),
                now=time.time(),
                error=message,
                new_user={"email": str(form.get("email", "")), "name": str(form.get("name", "")),
                          "admin": admin_rights},
            ),
            status_code=400,
        )

    if not email:
        return await refused(tr("Enter the person's email address."))
    if store.find_user_by_email(email):
        return await refused(tr("There is already an account for {email}.", email=email))
    user_id, token = await store.create_invited_user(email, admin=admin_rights, name=name)
    request.session["invite_link"] = {"user_id": user_id, "token": token}
    logger.info("Admin %s created user %s (admin: %s)", uid, user_id, admin_rights)
    return _redirect(f"/admin/users/{user_id}", "user_created")


@mcp.custom_route("/admin/users/{user_id}/invite", methods=["POST"])
async def admin_user_invite(request: Request) -> Response:
    uid = _admin(request)
    if not uid:
        return await _refused(request)
    if await _form(request) is None:
        return _expired()
    user_id = _admin_target(request)
    if not user_id:
        return _redirect("/admin")
    token = await _store().renew_invite(user_id)
    request.session["invite_link"] = {"user_id": user_id, "token": token}
    logger.info("Admin %s issued a new invitation link for %s", uid, user_id)
    return _redirect(f"/admin/users/{user_id}", "invite_renewed")


@mcp.custom_route("/admin/users/{user_id}/edit", methods=["GET"])
async def admin_user_edit(request: Request) -> Response:
    uid = _admin(request)
    if not uid:
        return await _refused(request)
    store = _store()
    user_id = _admin_target(request)
    if not user_id:
        return _redirect("/admin")
    user = store.get_user(user_id)
    return HTMLResponse(
        ui.admin_user_form_page(
            _email_of(uid),
            user_id=user_id,
            values={"email": user.get("email", ""), "name": user.get("name", ""),
                    "admin": store.is_admin(user_id)},
            rights_locked=_rights_locked(store, user_id, uid),
            current_email=store.display_name(user_id),
        )
    )


def _rights_locked(store, user_id: str, uid: str) -> str:
    """Why this user's administrator rights cannot be changed here, if they cannot."""
    if user_id == store.owner_id():
        return tr("The owner of the gateway is always an administrator.")
    if user_id == uid:
        return tr("You cannot remove your own administrator rights.")
    return ""


@mcp.custom_route("/admin/users/{user_id}/edit", methods=["POST"])
async def admin_user_update(request: Request) -> Response:
    uid = _admin(request)
    if not uid:
        return await _refused(request)
    form = await _form(request)
    if form is None:
        return _expired()
    store = _store()
    user_id = _admin_target(request)
    if not user_id:
        return _redirect("/admin")
    locked = _rights_locked(store, user_id, uid)
    email = _clean_email(form.get("email"))
    name = clean_name(form.get("name"))
    admin_rights = bool(form.get("admin"))

    def refused(message: str) -> HTMLResponse:
        return HTMLResponse(
            ui.admin_user_form_page(
                _email_of(uid),
                user_id=user_id,
                values={"email": str(form.get("email", "")), "name": str(form.get("name", "")),
                        "admin": admin_rights},
                rights_locked=locked,
                error=message,
                current_email=store.display_name(user_id),
            ),
            status_code=400,
        )

    if not email:
        return refused(tr("Enter an email address."))
    problem = await store.update_user(
        user_id, email=email, name=name, admin=None if locked else admin_rights
    )
    if problem == "taken":
        return refused(tr("There is already an account for {email}.", email=email))
    if problem:
        return _redirect("/admin")
    logger.info("Admin %s updated user %s", uid, user_id)
    return _redirect(f"/admin/users/{user_id}", "user_updated")


@mcp.custom_route("/admin/users/{user_id}/signout", methods=["GET"])
async def admin_signout_confirm(request: Request) -> Response:
    uid = _admin(request)
    if not uid:
        return await _refused(request)
    user_id = _admin_target(request)
    if not user_id:
        return _redirect("/admin")
    email = _store().display_name(user_id)
    yourself = user_id == uid
    return HTMLResponse(
        ui.confirm_page(
            title=tr("Sign out everywhere"),
            question=tr("Close every session of {email}?", email=email),
            detail=(
                tr("Every browser signed in to this account has to sign in again with a "
                   "passkey, this one included.") if yourself else
                tr("Every browser signed in to this account has to sign in again with a "
                   "passkey.")
            ) + " " + tr("Connectors are not touched: agents keep their access."),
            action=f"/admin/users/{user_id}/signout",
            fields={},
            confirm_label=tr("Sign out everywhere"),
            email=_email_of(uid),
            cancel=f"/admin/users/{user_id}",
        )
    )


@mcp.custom_route("/admin/users/{user_id}/signout", methods=["POST"])
async def admin_signout(request: Request) -> Response:
    uid = _admin(request)
    if not uid:
        return await _refused(request)
    form = await _form(request)
    if form is None:
        return _expired()
    user_id = _admin_target(request)
    if not user_id:
        return _redirect("/admin")
    if str(form.get("confirm", "")) == "yes":
        await _store().bump_session_epoch(user_id)
        logger.info("Admin %s signed user %s out everywhere", uid, user_id)
        if user_id == uid:
            request.session.clear()
            return RedirectResponse("/login", status_code=303)
    return _redirect(f"/admin/users/{user_id}", "signed_out")


@mcp.custom_route("/admin/users/{user_id}/delete", methods=["GET"])
async def admin_delete_confirm(request: Request) -> Response:
    uid = _admin(request)
    if not uid:
        return await _refused(request)
    store = _store()
    user_id = _admin_target(request)
    if not user_id:
        return _redirect("/admin")
    if user_id in (store.owner_id(), uid):
        return _redirect(f"/admin/users/{user_id}")
    email = store.display_name(user_id)
    connections = store.list_connections(owner_id=user_id)
    mailboxes = sum(len(c.accounts) for c in connections)
    calendars = sum(len(c.calendars) for c in connections)
    return HTMLResponse(
        ui.confirm_page(
            title=tr("Delete this user"),
            question=tr("Delete {email} and everything they set up here?", email=email),
            detail=tr(
                "Their passkeys, their {connectors} with {mailboxes} and {calendars}, and "
                "their activity log are deleted. Agents using those connectors lose access "
                "at once. Nothing on the mail and calendar servers is touched. This cannot "
                "be undone.",
                connectors=trn("{count} connector", "{count} connectors", len(connections)),
                mailboxes=trn("{count} mailbox", "{count} mailboxes", mailboxes),
                calendars=trn("{count} calendar", "{count} calendars", calendars),
            ),
            action=f"/admin/users/{user_id}/delete",
            fields={},
            confirm_label=tr("Delete user"),
            email=_email_of(uid),
            cancel=f"/admin/users/{user_id}",
        )
    )


@mcp.custom_route("/admin/users/{user_id}/delete", methods=["POST"])
async def admin_delete(request: Request) -> Response:
    uid = _admin(request)
    if not uid:
        return await _refused(request)
    form = await _form(request)
    if form is None:
        return _expired()
    store = _store()
    user_id = _admin_target(request)
    if not user_id:
        return _redirect("/admin")
    if user_id in (store.owner_id(), uid) or str(form.get("confirm", "")) != "yes":
        return _redirect(f"/admin/users/{user_id}")
    accounts = [
        account.account_id
        for connection in store.list_connections(owner_id=user_id)
        for account in connection.accounts
    ]
    calendars = [
        calendar.account_id
        for connection in store.list_connections(owner_id=user_id)
        for calendar in connection.calendars
    ]
    shares = [
        share.account_id
        for connection in store.list_connections(owner_id=user_id)
        for share in connection.shares
    ]
    feeds = [
        feed.account_id
        for connection in store.list_connections(owner_id=user_id)
        for feed in connection.feeds
    ]
    clients = await store.delete_user(user_id)
    for client_id in clients or []:
        _forget(client_id)
    COUNTER.forget(accounts)
    CAL_COUNTER.forget(calendars)
    SHARE_COUNTER.forget(shares)
    FEED_COUNTER.forget(feeds)
    for feed_id in feeds:
        server.ARTICLE_PAGES.forget(feed_id)
    _reindex()  # the index drops the mailboxes that are gone
    if server.ACTIVITY is not None:
        await asyncio.to_thread(server.ACTIVITY.forget_owner, user_id)
    logger.info("Admin %s deleted user %s", uid, user_id)
    return _redirect("/admin", "user_deleted")


# ---------------------------------------------------------------------------
# OAuth discovery metadata, derived from the request so the gateway works
# behind any host or proxy without configuration. Inserted ahead of the SDK's
# fixed-issuer routes.
# ---------------------------------------------------------------------------


async def oauth_authorization_server_metadata(request: Request) -> JSONResponse:
    base = _base_url(request)
    return JSONResponse(
        {
            "issuer": base,
            "authorization_endpoint": f"{base}/authorize",
            "token_endpoint": f"{base}/token",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "token_endpoint_auth_methods_supported": ["client_secret_post"],
            "code_challenge_methods_supported": ["S256"],
            "scopes_supported": [SCOPE],
        }
    )


def _resource_metadata(base: str, resource: str) -> JSONResponse:
    return JSONResponse(
        {
            "resource": resource,
            "authorization_servers": [base],
            "scopes_supported": [SCOPE],
            "bearer_methods_supported": ["header"],
        }
    )


async def oauth_protected_resource_metadata(request: Request) -> JSONResponse:
    base = _base_url(request)
    return _resource_metadata(base, f"{base}/mcp")


async def connector_resource_metadata(request: Request) -> Response:
    """The metadata of ``/mcp/{id}``: its ``resource`` is that URL (RFC 9728 §3.3)."""
    store = _store()
    connection_id = request.path_params["connection_id"]
    if store is None or store.get_connection(connection_id) is None:
        return JSONResponse({"error": "not_found"}, status_code=404)
    base = _base_url(request)
    return _resource_metadata(base, connector_mcp_url(base, connection_id))


# ---------------------------------------------------------------------------
# One MCP URL per connector
# ---------------------------------------------------------------------------


def connector_mcp_url(base_url: str, connection_id: str) -> str:
    """The MCP server URL of one connector, the one to paste into the agent.

    Claude refuses a second custom connector whose URL it already has, so a
    single ``/mcp`` for every connector allowed only one of them per Claude
    account.
    """
    return f"{base_url}/mcp/{connection_id}"


def _connector_metadata_url(base_url: str, connection_id: str) -> str:
    # RFC 9728 §3.1: the well-known suffix goes between the host and the path.
    return f"{base_url}/.well-known/oauth-protected-resource/mcp/{connection_id}"


class ConnectorEndpoint:
    """``/mcp/{connection_id}``: the MCP endpoint of one connector.

    Behind it is the transport of ``/mcp``: the same sessions and the same
    tools, and the token still decides which mailboxes a call reaches. Two
    things differ. A request without a token is sent to this connector's own
    metadata, whose ``resource`` is this URL. And a token must have been issued
    to this connector's client: the URL of one connector with the credentials
    of another is refused (RFC 6750 §3.1), not served from the other's
    mailboxes.
    """

    def __init__(self, transport, required_scopes: list[str]):
        self._transport = transport
        self._scopes = required_scopes

    async def __call__(self, scope, receive, send):
        connection_id = scope["path_params"]["connection_id"]
        store = _store()
        connection = store.get_connection(connection_id) if store else None
        if connection is None:
            response = JSONResponse({"error": "not_found"}, status_code=404)
            await response(scope, receive, send)
            return
        metadata = _connector_metadata_url(public_url(), connection_id)
        user = scope.get("user")
        if (
            isinstance(user, AuthenticatedUser)
            and user.access_token.client_id != connection.client_id
        ):
            logger.warning(
                "Refused a token of %s at the MCP URL of connector %s",
                user.access_token.client_id,
                connection_id,
            )
            description = "This token was issued to another connector"
            response = JSONResponse(
                {"error": "invalid_token", "error_description": description},
                status_code=401,
                headers={
                    "WWW-Authenticate": f'Bearer error="invalid_token", '
                    f'error_description="{description}", '
                    f'resource_metadata="{metadata}"'
                },
            )
            await response(scope, receive, send)
            return
        guard = RequireAuthMiddleware(self._transport, self._scopes, metadata)
        await guard(scope, receive, send)


# ---------------------------------------------------------------------------
# Static assets
# ---------------------------------------------------------------------------


def _asset(
    content: str | bytes, media_type: str, version: str, request: Request
) -> Response:
    """Serve an asset with a long cache, keyed by the hash in its URL."""
    if request.headers.get("if-none-match") == f'"{version}"':
        return Response(status_code=304)
    return Response(
        content,
        media_type=media_type,
        headers={
            "Cache-Control": "public, max-age=31536000, immutable",
            "ETag": f'"{version}"',
        },
    )


@mcp.custom_route("/assets/app.css", methods=["GET"])
async def app_css(request: Request) -> Response:
    return _asset(assets.APP_CSS, "text/css; charset=utf-8", assets.CSS_VERSION, request)


@mcp.custom_route("/assets/app.js", methods=["GET"])
async def app_js(request: Request) -> Response:
    return _asset(
        assets.APP_JS, "text/javascript; charset=utf-8", assets.JS_VERSION, request
    )


async def _favicon(request: Request) -> Response:
    """The favicon, at the paths browsers ask for on their own. A request that
    names the current version (the links in each page do) is cached for good;
    a bare one for a day, so a new icon still reaches the browsers that never
    read the links."""
    name = request.url.path.lstrip("/")
    data, media_type = assets.FAVICONS[name]
    version = assets.FAVICON_VERSIONS[name]
    if request.query_params.get("v") == version:
        return _asset(data, media_type, version, request)
    if request.headers.get("if-none-match") == f'"{version}"':
        return Response(status_code=304)
    return Response(
        data,
        media_type=media_type,
        headers={"Cache-Control": "public, max-age=86400", "ETag": f'"{version}"'},
    )


for _path in assets.FAVICONS:
    mcp.custom_route(f"/{_path}", methods=["GET"])(_favicon)


@mcp.custom_route("/assets/fonts/{name}", methods=["GET"])
async def app_font(request: Request) -> Response:
    """The typefaces, looked up by exact name: the path never reaches the disk."""
    name = request.path_params["name"]
    font = assets.FONTS.get(name)
    if font is None:
        return Response(status_code=404)
    return _asset(font, "font/woff2", assets.FONT_VERSIONS[name], request)


# ---------------------------------------------------------------------------
# ASGI app
# ---------------------------------------------------------------------------


CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)


class SecurityHeaders:
    """Headers for the browser-facing half only.

    The pages carry no inline script or style, so the policy can forbid both
    outright. It is applied to HTML responses alone: /mcp is a JSON and SSE
    endpoint that no browser renders, and a stray policy there would only
    confuse a future reader.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = message.setdefault("headers", [])
                content_type = next(
                    (
                        value.decode()
                        for key, value in headers
                        if key.decode().lower() == "content-type"
                    ),
                    "",
                )
                if content_type.startswith("text/html"):
                    headers.extend(
                        [
                            (b"content-security-policy", CSP.encode()),
                            (b"x-content-type-options", b"nosniff"),
                            (b"referrer-policy", b"same-origin"),
                            (b"x-frame-options", b"DENY"),
                            # These pages carry client secrets and the activity
                            # log; they must not outlive the session in a cache.
                            (b"cache-control", b"no-store"),
                        ]
                    )
            await send(message)

        await self.app(scope, receive, send_with_headers)


MAINTENANCE_SECONDS = 300


async def _maintenance() -> None:
    """Housekeeping while the app runs.

    Expired authorization codes and tokens are dropped (``/authorize`` needs
    no session, so abandoned codes would otherwise pile up), calls older than
    the activity log's retention are deleted, every mailbox is counted every
    few hours for its curve, and mailbox connections nobody used for a while
    are closed.
    """
    # The first count of every mailbox waits for the second round, so a
    # restart does not open a burst of IMAP connections at once.
    sampled_at = time.time() - admin.SAMPLE_EVERY + MAINTENANCE_SECONDS
    job = jobs.BOARD.job(jobs.HOUSEKEEPING)
    while True:
        job.start()
        try:
            if server.STORE is not None:
                removed = await server.STORE.purge_expired()
                if removed:
                    logger.info("Purged %d expired code(s) and token(s)", removed)
            if server.ACTIVITY is not None:
                await asyncio.to_thread(server.ACTIVITY.prune)
            if server.STORE is not None and time.time() - sampled_at >= admin.SAMPLE_EVERY:
                # Count every mailbox now and then, so each curve gets its
                # point of the day even when nobody opens the admin pages.
                sampled_at = time.time()
                mailboxes = [account for account, _ in _every_mailbox(server.STORE)]
                COUNTER.refresh(mailboxes)
                if COUNTER.history is not None:
                    COUNTER.history.keep_only({account.account_id for account in mailboxes})
            if server.STORE is not None:
                # Mailboxes and calendars removed elsewhere: their figures go.
                COUNTER.keep_only(
                    {account.account_id for account, _ in _every_mailbox(server.STORE)}
                )
                CAL_COUNTER.keep_only(
                    {
                        calendar.account_id
                        for connection in server.STORE.list_connections()
                        for calendar in connection.calendars
                    }
                )
                SHARE_COUNTER.keep_only(
                    {
                        share.account_id
                        for connection in server.STORE.list_connections()
                        for share in connection.shares
                    }
                )
                FEED_COUNTER.keep_only(
                    {
                        feed.account_id
                        for connection in server.STORE.list_connections()
                        for feed in connection.feeds
                    }
                )
            COUNTER.next_round_at = sampled_at + admin.SAMPLE_EVERY
            if server.WATCHER is not None:
                # Mailboxes changed elsewhere (another process, a restored store).
                server.WATCHER.reconcile()
            if server.BLOCKLISTS is not None and server.STORE is not None:
                # The lists in use, downloaded again once a day.
                in_use = {
                    key for account, _ in _every_mailbox(server.STORE)
                    if not account.read_only for key in account.blocklists
                }
                server.BLOCKLISTS.nudge(in_use)
                jobs.BOARD.keep_names(jobs.BLOCKLIST, in_use)
            if server.HABITS is not None and server.STORE is not None:
                server.HABITS.forget_except(
                    {account.account_id for account, _ in _every_mailbox(server.STORE)}
                )
            if server.REGISTRY is not None:
                closed = await server.REGISTRY.reap_idle()
                if closed:
                    logger.info("Closed %d idle mailbox connection(s)", closed)
        except Exception as e:
            logger.exception("Housekeeping failed; trying again later")
            job.fail(str(e) or type(e).__name__, next_at=time.time() + MAINTENANCE_SECONDS)
        else:
            job.finish(next_at=time.time() + MAINTENANCE_SECONDS)
        await asyncio.sleep(MAINTENANCE_SECONDS)


COUNTS_FILE = "mail_stats.enc"  # next to the store
CALENDAR_COUNTS_FILE = "calendar_stats.enc"
SHARE_COUNTS_FILE = "share_stats.enc"
FEED_COUNTS_FILE = "feed_stats.enc"


async def _load_kept_counts(store) -> None:
    """The counts of the last run, from their sealed files next to the store."""
    for counter, name, purpose in (
        (COUNTER, COUNTS_FILE, admin.STATE_PURPOSE),
        (CAL_COUNTER, CALENDAR_COUNTS_FILE, calstats.STATE_PURPOSE),
        (SHARE_COUNTER, SHARE_COUNTS_FILE, sharestats.STATE_PURPOSE),
        (FEED_COUNTER, FEED_COUNTS_FILE, feedstats.STATE_PURPOSE),
    ):
        counter.keep_sealed(
            sealed.SealedFile(store.path.with_name(name), store.derived_keys(purpose), purpose)
        )
        try:
            await counter.load()
        except Exception:  # counted again from the servers: nothing lost but time
            logger.exception("Could not read the kept counts")


def _with_housekeeping(app) -> None:
    """Run :func:`_maintenance` and the indexer for the app's lifetime.

    At the start the counts of the last run are read back. At the end what
    took work to compute is written first (the index file, the counts, the
    calendar index), then the watches and clients are closed.
    """
    inner = app.router.lifespan_context

    @contextlib.asynccontextmanager
    async def lifespan(scope_app):
        async with inner(scope_app) as state:
            STOPPING.clear()
            await stalls.WATCH.start()
            if server.STORE is not None and server.ACTIVITY is not None:
                chosen = server.STORE.activity_retention()
                if chosen in activity.RETENTION:
                    await asyncio.to_thread(server.ACTIVITY.set_retention, chosen)
            if server.STORE is not None:
                await _load_kept_counts(server.STORE)
            task = asyncio.create_task(_maintenance())
            if server.INDEXER is not None:
                await server.INDEXER.start()
            if server.SEMANTIC is not None:
                await server.SEMANTIC.start()
            if server.CAL_INDEXER is not None:
                await server.CAL_INDEXER.start()
            if server.FILE_INDEXER is not None:
                await server.FILE_INDEXER.start()
            if server.FEED_INDEXER is not None:
                await server.FEED_INDEXER.start()
            if server.WATCHER is not None:
                await server.WATCHER.start()
            await HEALTH.start(_every_service)
            try:
                yield state
            finally:
                STOPPING.set()
                await stalls.WATCH.stop()
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
                # What took work to compute is written first: Docker gives a
                # stopping container 10 seconds before it kills it.
                if server.SEMANTIC is not None:
                    # Before the index is saved: no vector arrives after it.
                    await server.SEMANTIC.stop()
                if server.INDEXER is not None:
                    # It folds the log of the index into its file.
                    await server.INDEXER.stop()
                await COUNTER.stop()
                await CAL_COUNTER.stop()
                await SHARE_COUNTER.stop()
                await FEED_COUNTER.stop()
                if server.CAL_INDEXER is not None:
                    await server.CAL_INDEXER.stop()
                if server.FILE_INDEXER is not None:
                    # Nothing to write: the index is on disk already.
                    await server.FILE_INDEXER.stop()
                if server.FEED_INDEXER is not None:
                    await server.FEED_INDEXER.stop()
                if server.WATCHER is not None:
                    await server.WATCHER.stop()
                if server.BLOCKLISTS is not None:
                    await server.BLOCKLISTS.stop()
                await HEALTH.stop()
                if server.REGISTRY is not None:
                    await server.REGISTRY.aclose()

    app.router.lifespan_context = lifespan


def build_app():
    if server.STORE is None:  # pragma: no cover - import-order guard
        raise RuntimeError(
            "mail_mcp.server was imported without MAIL_MULTITENANT=1, so the MCP "
            "endpoint would be served without OAuth. Import mail_mcp.web first, "
            "or set MAIL_MULTITENANT=1 in the environment."
        )
    origin = public_url()  # refuse to start without it
    if not server.STORE.has_user() and not os.environ.get("MAIL_ONBOARD_CODE"):
        logger.warning(
            "No account exists yet and MAIL_ONBOARD_CODE is not set: whoever "
            "opens %s/register first becomes the owner. Create your account "
            "before exposing the gateway, or set MAIL_ONBOARD_CODE.",
            origin,
        )
    app = mcp.streamable_http_app(transport_security=server.transport_security())
    _with_housekeeping(app)

    # Shadow the SDK's fixed-issuer metadata with request-derived versions
    # (matched first because they are inserted at the front of the route list).
    app.router.routes.insert(
        0,
        Route(
            "/.well-known/oauth-protected-resource",
            oauth_protected_resource_metadata,
            methods=["GET"],
        ),
    )
    # Where a client looks first for the metadata of /mcp (RFC 9728 §3.1).
    app.router.routes.insert(
        0,
        Route(
            "/.well-known/oauth-protected-resource/mcp",
            oauth_protected_resource_metadata,
            methods=["GET"],
        ),
    )
    app.router.routes.insert(
        0,
        Route(
            "/.well-known/oauth-protected-resource/mcp/{connection_id}",
            connector_resource_metadata,
            methods=["GET"],
        ),
    )
    app.router.routes.insert(
        0,
        Route(
            "/mcp/{connection_id}",
            endpoint=ConnectorEndpoint(
                StreamableHTTPASGIApp(mcp.session_manager), [SCOPE]
            ),
        ),
    )
    app.router.routes.insert(
        0,
        Route(
            "/.well-known/oauth-authorization-server",
            oauth_authorization_server_metadata,
            methods=["GET"],
        ),
    )

    app.add_exception_handler(404, _page_not_found)

    # Innermost first: the guard reads the session the middleware decoded.
    app.add_middleware(BrowserGuard)
    app.add_middleware(
        SessionMiddleware,
        secret_key=_session_secret(),
        session_cookie="mail_mcp_session",
        same_site="lax",
        https_only=_secure_cookies(),
        max_age=14 * 24 * 3600,
    )
    app.add_middleware(SecurityHeaders)
    app.add_middleware(stalls.Timing)  # outermost: the whole of each request
    return app


app = build_app()


def main() -> None:
    """Entry point: run the onboarding UI and the MCP endpoint together."""
    import argparse

    import uvicorn

    parser = argparse.ArgumentParser(description="Mail MCP Gateway web server")
    parser.add_argument("--host", default=os.environ.get("MAIL_HOST", "0.0.0.0"))
    parser.add_argument(
        "--port", type=int, default=int(os.environ.get("MAIL_PORT", "8000"))
    )
    args = parser.parse_args()

    logger.info("Starting the Mail MCP Gateway on %s:%s", args.host, args.port)
    config = uvicorn.Config(
        app,
        host=args.host,
        port=args.port,
        proxy_headers=True,
        # Requests still open when the gateway stops (an agent's stream) get
        # this long, then are cut: what the gateway keeps is written after.
        timeout_graceful_shutdown=GRACEFUL_SECONDS,
    )
    server_class()(config).run()


GRACEFUL_SECONDS = 3


def server_class():
    """uvicorn's server, which also tells the long requests (:data:`STOPPING`)
    the moment the gateway is asked to stop."""
    import uvicorn

    class Server(uvicorn.Server):
        def handle_exit(self, sig, frame) -> None:
            STOPPING.set()
            super().handle_exit(sig, frame)

    return Server


if __name__ == "__main__":
    main()
