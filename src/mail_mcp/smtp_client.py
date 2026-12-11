"""SMTP sending.

Unlike IMAP, SMTP connections are not kept open: a submission is a short
exchange and providers drop idle sessions anyway, so each send opens, sends and
closes. The blocking work runs in a worker thread.
"""

from __future__ import annotations

import asyncio
import logging
import smtplib
import ssl
import time
from typing import Any

from mail_mcp import netguard
from mail_mcp.accounts import AUTH_XOAUTH2, SECURITY_NONE, SECURITY_SSL, MailAccount
from mail_mcp.i18n import tr
from mail_mcp.imap_client import ssl_context
from mail_mcp.xoauth2 import TokenError, access_token_for, sasl_xoauth2_b64

logger = logging.getLogger("mail-mcp.smtp")


class SmtpError(RuntimeError):
    """Raised for any SMTP failure, with a message fit for an agent.

    ``answer`` is set only when the server refused the login: it is the reply
    it gave, which the connection test may show in the browser.
    ``account_id`` names the mailbox whose password was refused, when one was.
    """

    def __init__(
        self, message: str, *, detail: str = "", answer: str = "", account_id: str = ""
    ):
        self.message = message
        self.detail = detail
        self.answer = answer
        self.account_id = account_id
        super().__init__(f"{message} {detail}".strip())


class _GuardedSMTP(smtplib.SMTP):
    def _get_socket(self, host, port, timeout):
        # To an address the network guard checked, from a single lookup.
        return netguard.connect(host, port, timeout, self.source_address)


class _GuardedSMTP_SSL(smtplib.SMTP_SSL):
    def _get_socket(self, host, port, timeout):
        sock = netguard.connect(host, port, timeout, self.source_address)
        # The host name, not the address, goes to TLS: SNI and the certificate.
        return self.context.wrap_socket(sock, server_hostname=self._host)


def _connect(account: MailAccount, context: ssl.SSLContext) -> smtplib.SMTP:
    try:
        if account.smtp_security == SECURITY_SSL:
            return _GuardedSMTP_SSL(
                account.smtp_host,
                account.smtp_port,
                timeout=account.timeout,
                context=context,
            )
        server = _GuardedSMTP(
            account.smtp_host, account.smtp_port, timeout=account.timeout
        )
    except netguard.TargetError as e:
        raise SmtpError(str(e)) from e
    server.ehlo()
    if account.smtp_security != SECURITY_NONE:
        server.starttls(context=context)
        server.ehlo()
    return server


def largest_message(server: smtplib.SMTP) -> int:
    """The largest message the server takes, in bytes, from the SIZE keyword
    of its EHLO answer (RFC 1870); 0 when it names none."""
    value = str(server.esmtp_features.get("size", "")).strip()
    return int(value) if value.isdigit() else 0


def _authenticate(
    server: smtplib.SMTP, account: MailAccount, access_token: str | None
) -> None:
    if account.auth == AUTH_XOAUTH2:
        argument = sasl_xoauth2_b64(account.smtp_username, access_token or "")
        code, response = server.docmd("AUTH", "XOAUTH2 " + argument)
        if code not in (235, 503):
            raise smtplib.SMTPAuthenticationError(code, response)
    else:
        server.login(account.smtp_username, account.secret)


async def send(
    account: MailAccount, message: bytes, recipients: list[str], sender: str | None = None
) -> dict[str, Any]:
    """Send one message; returns a small report about what was accepted."""
    if account.read_only:
        raise SmtpError("This mailbox is connected read-only, so sending is not allowed.")
    if not recipients:
        raise SmtpError("No recipient to send to.")

    access_token = None
    if account.auth == AUTH_XOAUTH2:
        try:
            access_token = await access_token_for(
                provider=account.oauth_provider,
                refresh_token=account.secret,
                client_id=account.oauth_client_id,
                client_secret=account.oauth_client_secret,
                tenant=account.oauth_tenant,
            )
        except TokenError as e:
            raise SmtpError(tr("OAuth token refresh failed."), detail=str(e)) from e

    envelope_from = sender or account.address
    context = ssl_context(account.verify_ssl)

    def _send() -> dict[str, Any]:
        try:
            server = _connect(account, context)
        except (OSError, smtplib.SMTPException, ssl.SSLError) as e:
            raise SmtpError(
                tr(
                    "Cannot reach the SMTP server {smtp_host}:{smtp_port}.",
                    smtp_host=account.smtp_host, smtp_port=account.smtp_port
                ),
                detail=str(e),
            ) from e
        try:
            _authenticate(server, account, access_token)
        except smtplib.SMTPAuthenticationError as e:
            server.close()
            raise SmtpError(
                tr("SMTP login rejected for {address}.", address=account.address),
                detail=f"{e.smtp_code} {_text(e.smtp_error)} Many providers "
                "require an app password for SMTP.",
                account_id=account.account_id,
            ) from e
        except smtplib.SMTPException as e:
            server.close()
            raise SmtpError(tr("SMTP authentication failed."), detail=str(e)) from e
        largest = largest_message(server)
        if largest and len(message) > largest:
            try:
                server.quit()
            except smtplib.SMTPException:
                server.close()
            raise SmtpError(
                f"The message is {len(message)} bytes; {account.smtp_host} takes "
                f"{largest} bytes at most (SIZE in its EHLO answer, RFC 1870). "
                "Send smaller attachments, or a link to the file.",
            )
        try:
            refused = server.sendmail(envelope_from, recipients, message)
        except smtplib.SMTPRecipientsRefused as e:
            raise SmtpError(
                "Every recipient was refused by the server.",
                detail="; ".join(
                    f"{addr}: {_text(err[1])}" for addr, err in e.recipients.items()
                ),
            ) from e
        except smtplib.SMTPException as e:
            raise SmtpError("The server refused the message.", detail=str(e)) from e
        finally:
            try:
                server.quit()
            except smtplib.SMTPException:
                server.close()
        return {
            "accepted": [r for r in recipients if r not in refused],
            "refused": {addr: _text(err[1]) for addr, err in refused.items()},
        }

    result = await asyncio.to_thread(_send)
    logger.info(
        "Sent message from %s to %d recipient(s)", account.address, len(result["accepted"])
    )
    return result


def _text(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode(errors="replace")
    return str(value)


async def check(account: MailAccount) -> dict[str, Any]:
    """Open an SMTP session and authenticate, without sending anything."""
    access_token = None
    if account.auth == AUTH_XOAUTH2:
        try:
            access_token = await access_token_for(
                provider=account.oauth_provider,
                refresh_token=account.secret,
                client_id=account.oauth_client_id,
                client_secret=account.oauth_client_secret,
                tenant=account.oauth_tenant,
            )
        except TokenError as e:
            raise SmtpError(tr("OAuth token refresh failed."), detail=str(e)) from e
    context = ssl_context(account.verify_ssl)

    def _probe() -> dict[str, Any]:
        try:
            server = _connect(account, context)
        except (OSError, smtplib.SMTPException, ssl.SSLError) as e:
            raise SmtpError(
                tr(
                    "Cannot reach the SMTP server {smtp_host}:{smtp_port}.",
                    smtp_host=account.smtp_host, smtp_port=account.smtp_port
                ),
                detail=str(e),
            ) from e
        try:
            _authenticate(server, account, access_token)
        except smtplib.SMTPAuthenticationError as e:
            raise SmtpError(
                tr("SMTP login rejected for {address}.", address=account.address),
                detail=f"{e.smtp_code} {_text(e.smtp_error)}",
                answer=f"{e.smtp_code} {_text(e.smtp_error)}",
                account_id=account.account_id,
            ) from e
        except smtplib.SMTPException as e:
            raise SmtpError(tr("SMTP authentication failed."), detail=str(e)) from e
        finally:
            try:
                server.quit()
            except smtplib.SMTPException:
                server.close()
        return {"ok": True, "host": f"{account.smtp_host}:{account.smtp_port}"}

    return await asyncio.to_thread(_probe)


# The SIZE each server named, by host and port, for an hour: (bytes, when).
_LARGEST: dict[tuple[str, int], tuple[int, float]] = {}
LARGEST_SECONDS = 3600


async def largest_for(account: MailAccount) -> int:
    """The largest message ``account``'s SMTP server takes, from the SIZE of
    its EHLO answer (RFC 1870), without signing in; 0 when it names none or
    cannot be reached. Asked once an hour per server.

    Files read from a share are checked against it before they are read whole:
    a file the server would refuse anyway never fills the gateway's memory.
    """
    key = (account.smtp_host.lower(), account.smtp_port)
    known = _LARGEST.get(key)
    if known is not None and time.time() - known[1] < LARGEST_SECONDS:
        return known[0]
    context = ssl_context(account.verify_ssl)

    def _ask() -> int:
        server = _connect(account, context)
        try:
            return largest_message(server)
        finally:
            try:
                server.quit()
            except smtplib.SMTPException:
                server.close()

    try:
        largest = await asyncio.to_thread(_ask)
    except (OSError, smtplib.SMTPException, ssl.SSLError, SmtpError) as e:
        logger.info("No SIZE from %s:%s: %s", account.smtp_host, account.smtp_port, e)
        return 0
    _LARGEST[key] = (largest, time.time())
    return largest
