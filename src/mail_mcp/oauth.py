"""OAuth 2.1 authorization server backed by the connection store.

Implements the ``OAuthAuthorizationServerProvider`` protocol of the MCP SDK.
Every connection created in the web UI owns one confidential OAuth client
(``client_id`` / ``client_secret``). An agent presents those credentials, runs
the authorization-code + PKCE flow against ``/authorize`` and ``/token`` (both
mounted by the SDK when this provider is configured) and receives an access
token bound to that ``client_id``. Tool calls then resolve the connection, and
therefore its mailboxes, from the token.

PKCE verification and redirect-URI checks are done by the SDK's handlers; this
provider only mints and validates codes and tokens.
"""

from __future__ import annotations

import logging
import os
import re
import secrets
import time
from urllib.parse import urlparse

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from mail_mcp.store import ConnectionStore, OAuthCode, OAuthTokenRecord

logger = logging.getLogger("mail-mcp.oauth")

SCOPE = "mail"
CODE_TTL = 300  # 5 minutes
ACCESS_TTL = 3600  # 1 hour
REFRESH_TTL = 60 * 60 * 24 * 30  # 30 days

# Redirect URIs allowed for connection OAuth clients. Claude's web connector
# uses a fixed callback; override or extend with MAIL_OAUTH_REDIRECT_URIS.
_DEFAULT_REDIRECTS = [
    "https://claude.ai/api/mcp/auth_callback",
    "https://claude.com/api/mcp/auth_callback",
]


def _redirect_uris() -> list[str]:
    raw = os.environ.get("MAIL_OAUTH_REDIRECT_URIS", "")
    if raw.strip():
        return [uri.strip() for uri in raw.split(",") if uri.strip()]
    return list(_DEFAULT_REDIRECTS)


_CONNECTOR_PATH = re.compile(r"/mcp/([^/]+)/?")


def connector_in_resource(resource: str | None) -> str | None:
    """The connector a resource indicator names (``…/mcp/{id}``), else None."""
    if not resource:
        return None
    match = _CONNECTOR_PATH.fullmatch(urlparse(resource).path)
    return match.group(1) if match else None


class MailOAuthProvider(
    OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]
):
    def __init__(self, store: ConnectionStore, on_reuse=None):
        self._store = store
        # Told about a replayed refresh token, so it shows in the activity log.
        self._on_reuse = on_reuse

    # --- clients ---

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        connection = self._store.get_connection_by_client_id(client_id)
        if connection is None:
            return None
        return OAuthClientInformationFull(
            client_id=connection.client_id,
            client_secret=connection.client_secret,
            redirect_uris=_redirect_uris(),  # type: ignore[arg-type]
            token_endpoint_auth_method="client_secret_post",
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            scope=SCOPE,
            client_name=connection.label or "Mail MCP connection",
        )

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        # Dynamic registration is off: connections are created in the web UI.
        raise NotImplementedError("Dynamic client registration is disabled.")

    # --- authorization codes ---

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        self._check_resource(client, params.resource)
        code = "code_" + secrets.token_urlsafe(24)
        await self._store.save_code(
            OAuthCode(
                code=code,
                client_id=client.client_id,
                redirect_uri=str(params.redirect_uri),
                code_challenge=params.code_challenge,
                scopes=params.scopes or [SCOPE],
                expires_at=time.time() + CODE_TTL,
                # RFC 6749 4.1.3: the token request must repeat redirect_uri
                # only if the authorization request carried it.
                redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            )
        )
        return construct_redirect_uri(
            str(params.redirect_uri), code=code, state=params.state
        )

    def _check_resource(
        self, client: OAuthClientInformationFull, resource: str | None
    ) -> None:
        """Refuse the MCP URL of one connector with the client of another.

        The token would be bound to the client's connector and refused at the
        other's URL, so the agent would sign in again and again. Refusing here
        (RFC 8707 §2, ``invalid_target``) shows the mistake in the agent's
        dialog instead. A resource naming no connector, such as the shared
        ``/mcp``, is accepted as before.
        """
        named = connector_in_resource(resource)
        if named is None:
            return
        connection = self._store.get_connection_by_client_id(client.client_id)
        if connection is None or connection.connection_id != named:
            logger.warning(
                "Refused to authorize %s for the MCP URL of connector %s",
                client.client_id,
                named,
            )
            raise AuthorizeError(
                "invalid_target",
                "This client ID belongs to another connector than the MCP "
                "server URL. Use the URL, client ID and secret shown together "
                "on the connector's page.",
            )

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        record = self._store.get_code(authorization_code)
        if record is None or record.client_id != client.client_id:
            return None
        if record.expires_at < time.time():
            await self._store.pop_code(authorization_code)
            return None
        return AuthorizationCode(
            code=record.code,
            scopes=record.scopes,
            expires_at=record.expires_at,
            client_id=record.client_id,
            code_challenge=record.code_challenge,
            redirect_uri=record.redirect_uri,  # type: ignore[arg-type]
            redirect_uri_provided_explicitly=record.redirect_uri_provided_explicitly,
        )

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        await self._store.pop_code(authorization_code.code)
        # A new authorization starts a new family of tokens.
        return await self._issue_tokens(
            client.client_id, authorization_code.scopes, family=secrets.token_hex(8)
        )

    # --- refresh tokens ---

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        used = self._store.refresh_was_used(refresh_token)
        if used is not None:
            await self._reuse_detected(client.client_id, used.get("family", ""))
            return None
        record = self._store.get_refresh(refresh_token)
        if record is None or record.client_id != client.client_id:
            return None
        return RefreshToken(
            token=refresh_token, client_id=client.client_id, scopes=record.scopes
        )

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        # Rotate: the access token behind this refresh token goes, and the
        # refresh token is retired but remembered, so a replay of it is caught.
        family = self._store.refresh_family(refresh_token.token) or secrets.token_hex(8)
        await self._store.consume_refresh(refresh_token.token)
        return await self._issue_tokens(
            client.client_id, scopes or refresh_token.scopes, family=family
        )

    async def _reuse_detected(self, client_id: str, family: str) -> None:
        """A refresh token came back after it was exchanged.

        Either the client replayed it by mistake or someone else holds a copy.
        The two cannot be told apart, so the whole line of tokens is revoked
        (RFC 9700 4.14.2): the rightful client re-authorizes, a thief is out.
        """
        revoked = await self._store.revoke_family(family)
        logger.warning(
            "A refresh token of %s was used twice; revoked %d token(s) issued "
            "from the same authorization.",
            client_id,
            revoked,
        )
        if self._on_reuse is not None:
            try:
                self._on_reuse(client_id)
            except Exception:
                logger.exception("Could not record the refresh token reuse")

    # --- access tokens ---

    async def load_access_token(self, token: str) -> AccessToken | None:
        record = self._store.get_token(token)
        if record is None:
            return None
        if record.expires_at < time.time():
            # Expiry is routine: drop this token only. Revoking would take the
            # refresh token with it, which is what the client needs next.
            await self._store.expire_access(token)
            return None
        return AccessToken(
            token=token,
            client_id=record.client_id,
            scopes=record.scopes,
            expires_at=int(record.expires_at),
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        await self._store.revoke(token.token)

    # --- helpers ---

    async def _issue_tokens(
        self, client_id: str, scopes: list[str], family: str = ""
    ) -> OAuthToken:
        access = "at_" + secrets.token_urlsafe(32)
        refresh = "rt_" + secrets.token_urlsafe(32)
        now = time.time()
        await self._store.save_token(
            OAuthTokenRecord(
                token=access,
                client_id=client_id,
                scopes=scopes,
                expires_at=now + ACCESS_TTL,
            ),
            refresh_token=refresh,
            refresh_expires_at=now + REFRESH_TTL,
            family=family,
        )
        return OAuthToken(
            access_token=access,
            token_type="Bearer",
            expires_in=ACCESS_TTL,
            scope=" ".join(scopes),
            refresh_token=refresh,
        )
