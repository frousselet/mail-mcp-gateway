"""Settings the multi-user gateway cannot run without, checked once.

Kept apart from :mod:`mail_mcp.web` and :mod:`mail_mcp.server` so that the
server can check them before it creates anything on disk (the store, its key).
"""

from __future__ import annotations

import os
from urllib.parse import urlparse


class ConfigError(RuntimeError):
    """A setting the gateway cannot run without is missing or wrong."""


def public_url() -> str:
    """``MAIL_PUBLIC_URL``, checked: the only origin the gateway trusts.

    Passkeys, the OAuth metadata and the cross-origin check all hang off this
    origin, so it is never taken from a request: a forged ``Host`` or
    ``X-Forwarded-Host`` header could otherwise name another site.
    """
    raw = os.environ.get("MAIL_PUBLIC_URL", "").strip()
    if not raw:
        raise ConfigError(
            "MAIL_PUBLIC_URL is not set. Set it to the address the gateway is "
            "reached at, for example https://mail-mcp.example.com (or "
            "http://localhost:8000 on this machine)."
        )
    parts = urlparse(raw)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ConfigError(
            f"MAIL_PUBLIC_URL must be an http:// or https:// address, not {raw!r}."
        )
    if parts.path not in ("", "/") or parts.query or parts.fragment or parts.username:
        raise ConfigError(
            "MAIL_PUBLIC_URL must be an origin with no path, query or "
            f"credentials, such as https://mail-mcp.example.com, not {raw!r}."
        )
    return f"{parts.scheme}://{parts.netloc}"
