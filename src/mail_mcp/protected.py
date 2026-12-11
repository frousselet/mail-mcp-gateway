"""Protected folders (DLP): folders of a mailbox the agent never reads.

The owner names them in the mailbox's settings; a name covers the folder and
its subfolders, and may be a role (``sent``, ``archive``...). Through the
tools, nothing is read from them nor written to them, and the listings and
the searches of the index leave them out. The gateway itself (its rules, the
index, the statistics) still reads them: they are kept from the agent, not
from their owner.
"""

from __future__ import annotations

import inspect
from collections.abc import Iterable
from typing import Any

from mail_mcp import mutf7
from mail_mcp.imap_client import FolderInfo, ImapClient, ImapError


def covers(
    protected: Iterable[str],
    *,
    name: str,
    raw: str = "",
    role: str = "",
    delimiter: str = "",
) -> bool:
    """Whether a folder (its display name, raw name and role) is one of the
    ``protected`` ones or below one."""
    folded = name.casefold()
    separators = [delimiter] if delimiter else ["/", "."]
    for wanted in protected:
        key = wanted.casefold()
        if (
            folded == key
            or (raw and raw == wanted)
            or (role and role == key)
            or (key == "inbox" and (raw or name).upper() == "INBOX")
        ):
            return True
        if any(folded.startswith(key + separator) for separator in separators):
            return True
    return False


class ProtectedFolder(ImapError):
    """A tool named a folder its owner keeps from the agent."""

    activity_status = "denied"

    def __init__(self, folder: str):
        super().__init__(
            f"The folder {folder!r} is protected: its owner keeps it out of the "
            "agent's reach. Nothing in it can be read, searched, moved or written. "
            "Do not look for its messages another way."
        )


# The client's methods that name a folder, by the name of that argument:
# a name as the user writes it (resolved as the client resolves it), or the
# raw name the server uses.
_BY_NAME = {
    "resolve_folder": ("name",),
    "delete_empty_folder": ("name",),
    "status": ("folder",),
    "search": ("folder",),
    "fetch_summaries": ("folder",),
    "fetch_raw": ("folder",),
    "fetch_header": ("folder",),
    "store_flags": ("folder",),
    "expunge": ("folder",),
    "move": ("folder", "destination"),
    "copy": ("folder", "destination"),
    "append": ("folder",),
}
_BY_RAW = {
    "message_counts": "raws",
    "folder_states": "raws",
    "folder_uids": "raw",
    "received_since": "raw",
    "fetch_for_index": "raw",
    "fetch_structures": "raw",
    "arrivals_since": "raw",
    "message_dates": "raw",
    "headers_since": "raw",
    "uids_after": "raw",
    "fetch_for_rules": "raw",
    "fetch_sections": "raw",
}


class GuardedImap:
    """The IMAP client of a mailbox as the agent's tools see it: the protected
    folders left out of the listing, and refused wherever a call names one.

    Everything else passes through to the client; ``inner`` is the client
    itself, for what the gateway does on its own (a copy in Sent).
    """

    def __init__(self, inner: ImapClient, protected: list[str]):
        self.inner = inner
        self.protected = protected

    def __getattr__(self, attribute: str) -> Any:
        value = getattr(self.inner, attribute)
        if attribute in _BY_NAME:
            return self._checked(value, by_name=_BY_NAME[attribute])
        if attribute in _BY_RAW:
            return self._checked(value, by_raw=_BY_RAW[attribute])
        return value

    def _checked(self, method: Any, *, by_name: tuple[str, ...] = (), by_raw: str = "") -> Any:
        signature = inspect.signature(method)

        async def call(*args: Any, **kwargs: Any) -> Any:
            bound = signature.bind(*args, **kwargs)
            bound.apply_defaults()
            for argument in by_name:
                await self.refuse(bound.arguments.get(argument))
            if by_raw:
                value = bound.arguments.get(by_raw)
                for raw in [value] if isinstance(value, str) else list(value or []):
                    await self.refuse_raw(raw)
            return await method(*args, **kwargs)

        return call

    async def list_folders(self, refresh: bool = False) -> list[FolderInfo]:
        folders = await self.inner.list_folders(refresh=refresh)
        return [folder for folder in folders if not self._covers(folder)]

    async def create_folder(self, name: str) -> str:
        if covers(self.protected, name=name.strip(), raw=mutf7.encode(name.strip())):
            raise ProtectedFolder(name)
        return await self.inner.create_folder(name)

    def _covers(self, folder: FolderInfo) -> bool:
        return covers(
            self.protected,
            name=folder.name,
            raw=folder.raw_name,
            role=folder.role,
            delimiter=folder.delimiter,
        )

    async def hides(self, folder: str | None) -> bool:
        """Whether ``folder`` (as a tool names it) is protected."""
        raw = await self.inner.resolve_folder(folder)
        return await self._hides_raw(raw, folder or "INBOX")

    async def _hides_raw(self, raw: str, name: str = "") -> bool:
        for info in await self.inner.list_folders():
            if info.raw_name == raw:
                return self._covers(info)
        return covers(self.protected, name=name or mutf7.decode(raw), raw=raw)

    async def refuse(self, folder: str | None) -> None:
        if await self.hides(folder):
            raise ProtectedFolder(folder or "INBOX")

    async def refuse_raw(self, raw: str) -> None:
        if await self._hides_raw(raw):
            raise ProtectedFolder(mutf7.decode(raw))


def guard(client: ImapClient, protected: list[str]) -> ImapClient | GuardedImap:
    """``client``, guarded when its mailbox protects folders."""
    return GuardedImap(client, protected) if protected else client


def unguarded(client: Any) -> ImapClient:
    """The client under a guard, for what the gateway does on its own."""
    return getattr(client, "inner", client) if isinstance(client, GuardedImap) else client
