"""WebDAV shares: the same file operations as SMB, over HTTPS.

A WebDAV share is the address of a folder on a WebDAV server (Nextcloud,
ownCloud, a NAS, Apache or nginx with WebDAV). The share client
(:class:`mail_mcp.smb_client.SmbClient`) runs the same tools on it through
:class:`WebDavBackend`, so the rules stay the same: read-only by default, a
file is replaced only when asked and through a spare file, nothing is moved
over anything, one item deleted at a time.

The requests (RFC 4918): PROPFIND to list and look up, GET (with a Range) to
read, PUT with ``If-None-Match: *`` to create without replacing, MOVE with
``Overwrite: F`` (``T`` only to swap the spare file in), MKCOL, DELETE.
DELETE on a folder deletes everything in it (RFC 4918, 9.6.1), so a folder is
listed first and deleted only when empty.

Network: the connection goes through :func:`mail_mcp.netguard.pinned_sync_transport`,
the same rule as the mail and calendar servers (no private address in
multi-user mode unless the operator allows it). Redirects are not followed:
the address the user typed is the one the password goes to.
"""

from __future__ import annotations

import fnmatch
import logging
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import quote, unquote, urlsplit
from xml.etree import ElementTree as ET

import httpx

from mail_mcp import netguard
from mail_mcp.shares import ShareAccount, join
from mail_mcp.smb_client import Backend, FileInfo, SmbError

logger = logging.getLogger("mail-mcp.webdav")

_DAV = "{DAV:}"
_PROPFIND = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<d:propfind xmlns:d="DAV:"><d:prop>'
    "<d:resourcetype/><d:getcontentlength/><d:getlastmodified/>"
    "</d:prop></d:propfind>"
)
# The size of the space of the folder (RFC 4331).
_QUOTA = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<d:propfind xmlns:d="DAV:"><d:prop>'
    "<d:quota-available-bytes/><d:quota-used-bytes/>"
    "</d:prop></d:propfind>"
)
_NOT_FOUND = "There is no such file or folder in the share."
_TAKEN = "A file or folder of that name is already there."


def _when(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        moment = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


class WebDavBackend(Backend):
    """A folder of a WebDAV server, by names inside the share's folder."""

    def __init__(self, account: ShareAccount, *, transport: httpx.BaseTransport | None = None):
        self.account = account
        self._transport = transport
        self._client: httpx.Client | None = None
        base = urlsplit(account.url)
        self._origin = f"{base.scheme}://{base.netloc}"
        # The folder's path on the server, ending with "/", names quoted once.
        path = base.path.rstrip("/") + "/"
        for name in account.folder_names():
            path += quote(name, safe="") + "/"
        self._root = path

    # --- plumbing ---

    def _http(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(
                auth=httpx.BasicAuth(self.account.username, self.account.secret),
                timeout=self.account.timeout,
                follow_redirects=False,
                transport=self._transport or netguard.pinned_sync_transport(),
                headers={"User-Agent": "mail-mcp-gateway/0.1 WebDAV"},
            )
        return self._client

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def _path(self, names: list[str], folder: bool = False) -> str:
        path = self._root + "/".join(quote(name, safe="") for name in names)
        if folder and names:
            path += "/"
        return path

    def _url(self, names: list[str], folder: bool = False) -> str:
        return self._origin + self._path(names, folder)

    def _send(self, method: str, url: str, *, during: str, **kwargs) -> httpx.Response:
        try:
            response = self._http().request(method, url, **kwargs)
        except netguard.TargetError as e:
            raise SmbError(str(e)) from e
        except httpx.TimeoutException as e:
            raise SmbError(
                f"The file server {self.account.host} did not answer in time.", detail=str(e)
            ) from e
        except httpx.HTTPError as e:
            raise SmbError(
                f"Cannot connect to the file server at {self.account.host}.", detail=str(e)
            ) from e
        if response.status_code in (401, 407):
            raise SmbError(
                f"The file server {self.account.host} refused the username or the password.",
                detail=f"HTTP {response.status_code} on {method}",
                account_id=self.account.account_id,
            )
        return response

    def _fail(self, response: httpx.Response, *, during: str) -> SmbError:
        status = response.status_code
        messages = {
            403: f"The file server refused this to {self.account.username} (access denied).",
            404: _NOT_FOUND,
            409: _NOT_FOUND,  # the folder it goes in is missing
            412: _TAKEN,
            423: "Another program holds that file open.",  # locked
            507: "The share is full.",
        }
        if 300 <= status < 400:
            message = (
                f"The file server {self.account.host} sent the gateway to another address. "
                "Enter the final address of the folder in the share's settings."
            )
        else:
            message = messages.get(status) or (
                f"The file server {self.account.host} answered with an error during {during}."
            )
        logger.debug("WebDAV %s -> HTTP %s: %s", during, status, response.text[:300])
        return SmbError(message, detail=f"HTTP {status} during {during}")

    def _propfind(
        self, names: list[str], depth: str, *, folder: bool
    ) -> list[tuple[str, FileInfo]]:
        """PROPFIND on ``names``, as a folder ("/" at the end) or a file first.

        A server that wants the other form redirects to it (Apache does, for a
        folder named without its "/"): the other form is asked then, on the
        same server, never the address of the redirect.
        """
        headers = {"Depth": depth, "Content-Type": "application/xml; charset=utf-8"}
        response = self._send(
            "PROPFIND", self._url(names, folder=folder), during="the listing",
            content=_PROPFIND, headers=headers,
        )
        if response.status_code in (301, 302, 307, 308) and names:
            response = self._send(
                "PROPFIND", self._url(names, folder=not folder), during="the listing",
                content=_PROPFIND, headers=headers,
            )
        if response.status_code != 207:
            raise self._fail(response, during="the listing")
        try:
            tree = ET.fromstring(response.content)
        except ET.ParseError as e:
            raise SmbError(
                f"The file server {self.account.host} sent a listing the gateway cannot read.",
                detail=str(e),
            ) from e
        found: list[tuple[str, FileInfo]] = []
        for item in tree.iter(f"{_DAV}response"):
            href = item.findtext(f"{_DAV}href") or ""
            path = urlsplit(href).path if href.startswith(("http://", "https://")) else href
            props: dict[str, Any] = {}
            for propstat in item.iter(f"{_DAV}propstat"):
                if " 200 " not in f" {propstat.findtext(f'{_DAV}status') or ''} ":
                    continue
                for prop in propstat.iter(f"{_DAV}prop"):
                    kind = prop.find(f"{_DAV}resourcetype")
                    if kind is not None:
                        props["dir"] = kind.find(f"{_DAV}collection") is not None
                    if prop.findtext(f"{_DAV}getcontentlength"):
                        props["size"] = prop.findtext(f"{_DAV}getcontentlength")
                    if prop.findtext(f"{_DAV}getlastmodified"):
                        props["modified"] = prop.findtext(f"{_DAV}getlastmodified")
            name = unquote(path.rstrip("/").rsplit("/", 1)[-1])
            try:
                size = int(props.get("size") or 0)
            except ValueError:
                size = 0
            found.append((path, FileInfo(
                path="", name=name, is_dir=bool(props.get("dir")), size=size,
                modified=_when(props.get("modified")), hidden=name.startswith("."),
            )))
        return found

    @staticmethod
    def _same(path: str, other: str) -> bool:
        return unquote(path).rstrip("/") == unquote(other).rstrip("/")

    # --- operations ---

    def check(self) -> dict[str, Any]:
        try:
            entries = self.list_dir([])
        except SmbError as e:
            if e.message != _NOT_FOUND:
                raise
            raise SmbError(
                f"There is no folder at {self.account.address} on the file server.",
                detail=e.detail,
            ) from e
        return {"server": self.account.host, "items": len(entries)}

    def space(self) -> tuple[int, int] | None:
        """The quota of the folder (RFC 4331): what is used and what is left
        make the whole. A server without quotas answers 404 for them."""
        try:
            response = self._send(
                "PROPFIND", self._url([], folder=True), during="the disk size",
                content=_QUOTA,
                headers={"Depth": "0", "Content-Type": "application/xml; charset=utf-8"},
            )
        except SmbError as e:
            logger.info("No disk size from %s: %s", self.account.host, e.detail or e)
            return None
        if response.status_code != 207:
            return None
        try:
            tree = ET.fromstring(response.content)
        except ET.ParseError:
            return None
        values: dict[str, int] = {}
        for propstat in tree.iter(f"{_DAV}propstat"):
            if " 200 " not in f" {propstat.findtext(f'{_DAV}status') or ''} ":
                continue
            for name in ("quota-available-bytes", "quota-used-bytes"):
                text = (propstat.findtext(f"{_DAV}prop/{_DAV}{name}") or "").strip()
                if text and name not in values:
                    try:
                        values[name] = int(text)
                    except ValueError:
                        continue
        free, used = values.get("quota-available-bytes"), values.get("quota-used-bytes")
        # Nextcloud says -3 (or another negative number) for "no quota".
        if free is None or used is None or free < 0 or used < 0 or free + used <= 0:
            return None
        return free + used, free

    def list_dir(self, names: list[str], pattern: str = "*") -> list[FileInfo]:
        listed = self._propfind(names, "1", folder=True)
        here = self._path(names, folder=True)
        own = [info for path, info in listed if self._same(path, here)]
        if own and not own[0].is_dir:
            raise SmbError("That is a file, not a folder.")
        entries = [info for path, info in listed if not self._same(path, here)]
        out: list[FileInfo] = []
        for info in entries:
            if not fnmatch.fnmatch(info.name.casefold(), (pattern or "*").casefold()):
                continue
            info.path = join([*names, info.name])
            out.append(info)
        return out

    def stat(self, names: list[str]) -> FileInfo:
        listed = self._propfind(names, "0", folder=not names)
        if not listed:
            raise SmbError(_NOT_FOUND)
        info = listed[0][1]
        info.path = join(names)
        info.name = names[-1] if names else ""
        info.hidden = info.name.startswith(".")
        return info

    def read(self, names: list[str], limit: int) -> bytes:
        if limit <= 0:
            return b""
        with self._http().stream(
            "GET", self._url(names), headers={"Range": f"bytes=0-{limit - 1}"}
        ) as response:
            if response.status_code in (401, 407):
                raise SmbError(
                    f"The file server {self.account.host} refused the username or the password.",
                    account_id=self.account.account_id,
                )
            if response.status_code not in (200, 206):
                response.read()
                raise self._fail(response, during="the reading")
            chunks: list[bytes] = []
            left = limit
            for chunk in response.iter_bytes():
                chunks.append(chunk[:left])
                left -= len(chunks[-1])
                if left <= 0:
                    break
            return b"".join(chunks)

    def write_new(self, names: list[str], data: bytes) -> None:
        response = self._send(
            "PUT", self._url(names), during="the writing", content=data,
            headers={"If-None-Match": "*", "Content-Type": "application/octet-stream"},
        )
        if response.status_code not in (200, 201, 204):
            raise self._fail(response, during="the writing")

    def _move(self, source: list[str], target: list[str], overwrite: bool, during: str) -> None:
        response = self._send(
            "MOVE", self._url(source), during=during,
            headers={"Destination": self._url(target), "Overwrite": "T" if overwrite else "F"},
        )
        if response.status_code not in (201, 204):
            raise self._fail(response, during=during)

    def replace(self, source: list[str], target: list[str]) -> None:
        self._move(source, target, True, "the replacing")

    def move(self, source: list[str], target: list[str]) -> None:
        self._move(source, target, False, "the move")

    def make_dir(self, names: list[str]) -> None:
        response = self._send("MKCOL", self._url(names, folder=True), during="the folder creation")
        if response.status_code == 405:  # something of that name is there
            raise SmbError(_TAKEN)
        if response.status_code not in (200, 201):
            raise self._fail(response, during="the folder creation")

    def remove(self, names: list[str], is_dir: bool) -> None:
        if is_dir and self.list_dir(names):
            # DELETE would take everything in it.
            raise SmbError("That folder is not empty.")
        response = self._send("DELETE", self._url(names, folder=is_dir), during="the deletion")
        if response.status_code not in (200, 204):
            raise self._fail(response, during="the deletion")
