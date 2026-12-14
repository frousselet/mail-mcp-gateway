"""Encrypted store for users, MCP connections, mailboxes and OAuth state.

Vocabulary:

- a **user** signs in to the web UI with a passkey and owns connections;
- a **connection** is one MCP connector: an OAuth client (``client_id`` /
  ``client_secret``) that an agent uses against the shared ``/mcp`` endpoint;
- a connection serves one or more **mailboxes** (:class:`~mail_mcp.accounts.MailAccount`)
  and any number of **calendar accounts**
  (:class:`~mail_mcp.calendars.CalendarAccount`), so one connector can give an
  agent the mail and the calendars of one person, or of several.

Everything lives in one JSON file whose secrets (mailbox passwords, refresh
tokens, OAuth client secrets) are sealed field-by-field with Fernet. Bearer
secrets (access/refresh tokens, authorization codes) are stored as SHA-256
hashes only. A file plus an in-process lock is enough for a self-hosted,
single-process deployment; swap in a database to scale out.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import stat
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from mail_mcp.accounts import AUTH_PASSWORD, AccountSet, MailAccount
from mail_mcp.calendars import CalendarAccount, CalendarSet
from mail_mcp.contacts import ContactsAccount, ContactsSet
from mail_mcp.feeds import FeedAccount, FeedSet
from mail_mcp.shares import ShareAccount, ShareSet
from mail_mcp.toolsets import record_kinds

logger = logging.getLogger("mail-mcp.store")

DEFAULT_STORE_PATH = "/data/mail_connections.json"
MAX_CODES_PER_CLIENT = 20
INVITE_SECONDS = 7 * 86400  # how long a link to create one's passkey works
NAME_MAX = 80  # characters of a person's name


def clean_name(value: object) -> str:
    """A person's name as typed, made safe to keep: control characters and
    runs of spaces dropped, ``NAME_MAX`` characters at most; "" for none."""
    text = "".join(c if c.isprintable() else " " for c in str(value or ""))
    return " ".join(text.split())[:NAME_MAX].strip()


def shown_name(user: dict[str, Any]) -> str:
    """What the pages call an account: its name, else its address."""
    return user.get("name") or user.get("email", "")


# ---------------------------------------------------------------------------
# Encryption
# ---------------------------------------------------------------------------


KEY_FILE_ENV = "MAIL_SECRET_KEY_FILE"
LEGACY_KEY_NAME = "secret.key"
# scrypt cost for a passphrase in MAIL_SECRET_KEY: about 32 MiB and a fraction
# of a second, paid once at start-up.
_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2**15, 8, 1


class StoreKeyError(RuntimeError):
    """The encryption key cannot be found or used; starting would lose secrets."""


class StoreAccessError(RuntimeError):
    """The gateway may not read and write its own files: it stops before it
    touches any (a store it cannot read would otherwise start empty)."""


def _check_access(*paths: Path) -> None:
    """Stop at once when a file of the gateway, or its folder, is not its own.

    The image runs as the user nonroot (65532) since December 2026; before, as
    root: the folders it left belong to root until they are given away.
    """
    uid = os.getuid() if hasattr(os, "getuid") else None
    for path in paths:
        for item in (path.parent, path):
            try:
                status = item.stat()
            except FileNotFoundError:
                continue
            except PermissionError:
                status = None
            folder_here = status is not None and stat.S_ISDIR(status.st_mode)
            wanted = os.R_OK | os.W_OK | (os.X_OK if folder_here else 0)
            if status is not None and os.access(item, wanted):
                continue
            owner = status.st_uid if status is not None else None
            folder = item if folder_here else item.parent
            whose = f"user {owner}" if owner is not None else "another user"
            raise StoreAccessError(
                f"{item} belongs to {whose}, and the gateway (user {uid}) cannot "
                f"read and write it. Give the folder to the gateway once, on the "
                f"host: sudo chown -R {uid}:{uid} <the folder mounted at {folder}>."
            )


@dataclass(frozen=True)
class _Key:
    """A Fernet key, and its 32 raw bytes (signing key, then encryption key).

    The raw bytes are kept here, from the key itself, because other keys are
    derived from them: the Fernet object does not expose them (its private
    attributes went away when cryptography moved Fernet to Rust).
    """

    fernet: Fernet
    material: bytes


def _key(token: bytes | str) -> _Key:
    """The key from its base64 form; ValueError or TypeError if it is not one."""
    fernet = Fernet(token)  # validates the format and the length
    return _Key(fernet, base64.urlsafe_b64decode(token))


@dataclass
class _Keys:
    """The key that seals new secrets, and older ones still able to open them."""

    primary: _Key
    fallbacks: list[_Key]
    # A key file left on the data volume, removed once nothing needs it.
    legacy_file: Path | None
    where: str


def _fernet_from_passphrase(passphrase: str, salt: bytes) -> _Key:
    kdf = Scrypt(salt=salt, length=32, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P)
    return _key(base64.urlsafe_b64encode(kdf.derive(passphrase.encode())))


def _fernet_from_passphrase_sha256(passphrase: str) -> _Key:
    """How earlier releases turned a passphrase into a key: kept only to re-seal."""
    digest = hashlib.sha256(passphrase.encode()).digest()
    return _key(base64.urlsafe_b64encode(digest))


def _read_key_file(path: Path) -> _Key:
    try:
        return _key(path.read_bytes().strip())
    except (OSError, ValueError, TypeError) as e:
        raise StoreKeyError(f"The encryption key in {path} cannot be used ({e}).") from e


def _write_key_file(path: Path, key: bytes) -> None:
    """Create a key file readable by its owner only, never overwriting one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(key + b"\n")


def _same_file(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return False


# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------


@dataclass
class Connection:
    """One MCP connector and the mailboxes it serves."""

    connection_id: str
    client_id: str
    client_secret: str  # decrypted in memory
    owner_id: str = ""
    label: str = ""
    default_account_id: str = ""
    accounts: list[MailAccount] = field(default_factory=list)
    calendars: list[CalendarAccount] = field(default_factory=list)
    default_calendar_id: str = ""
    address_books: list[ContactsAccount] = field(default_factory=list)
    shares: list[ShareAccount] = field(default_factory=list)
    feeds: list[FeedAccount] = field(default_factory=list)
    created_at: int = 0
    revision: int = 0
    # Whether the agent may send mail through this connector at all. New
    # connectors start without it; those made before it existed keep sending.
    can_send: bool = True
    # DLP: whether what the agent reads through this connector has its
    # one-time codes, sign-in links, card numbers and IBAN masked. New
    # connectors start with it; those made before it existed do not.
    masking: bool = False

    def account_set(self) -> AccountSet:
        return AccountSet(
            accounts=list(self.accounts), default_account_id=self.default_account_id
        )

    def calendar_set(self) -> CalendarSet:
        return CalendarSet(
            accounts=list(self.calendars), default_account_id=self.default_calendar_id
        )

    def contacts_set(self) -> ContactsSet:
        return ContactsSet(accounts=list(self.address_books))

    def share_set(self) -> ShareSet:
        return ShareSet(accounts=list(self.shares))

    def feed_set(self) -> FeedSet:
        return FeedSet(accounts=list(self.feeds))


@dataclass
class OAuthCode:
    code: str
    client_id: str
    redirect_uri: str
    code_challenge: str
    scopes: list[str] = field(default_factory=list)
    expires_at: float = 0.0
    redirect_uri_provided_explicitly: bool = True


@dataclass
class OAuthTokenRecord:
    token: str
    client_id: str
    scopes: list[str] = field(default_factory=list)
    expires_at: float = 0.0


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------


class ConnectionStore:
    """Encrypted, file-backed store for everything the gateway persists."""

    def __init__(self, path: str | None = None):
        self._path = Path(
            path or os.environ.get("MAIL_STORE", "") or DEFAULT_STORE_PATH
        )
        self._lock = asyncio.Lock()
        self._data: dict[str, Any] = {}
        # Called after each write, the lock still held: it must not write.
        self.on_saved: Callable[[], None] | None = None
        key_file = os.environ.get(KEY_FILE_ENV, "").strip()
        if os.environ.get("MAIL_SECRET_KEY", "").strip():
            key_file = ""  # the key comes from the environment
        _check_access(self._path, *([Path(key_file)] if key_file else []))
        self._load()
        for key in (
            "connections", "users", "credentials", "codes", "tokens", "refresh",
            "settings",
        ):
            self._data.setdefault(key, {})
        keys = self._resolve_keys()
        self._key = keys.primary
        self._fernet = keys.primary.fernet
        self._fallbacks = list(keys.fallbacks)
        self._crypto = MultiFernet([key.fernet for key in (keys.primary, *keys.fallbacks)])
        self.key_location = keys.where
        if self._reseal(keys) and keys.legacy_file is not None:
            self._retire_key_file(keys.legacy_file)
        self._migrate()

    # --- persistence ---

    def _load(self) -> None:
        if not self._path.exists():
            self._data = {}
            return
        try:
            self._data = json.loads(self._path.read_text())
            return
        except (json.JSONDecodeError, OSError) as e:
            # Starting empty would be fine; the next write silently replacing
            # every stored credential would not. Keep the file that could not
            # be read, under a name nothing will overwrite.
            backup = self._path.with_name(f"{self._path.name}.unreadable-{int(time.time())}")
            try:
                self._path.replace(backup)
                kept = f"It has been kept as {backup.name}."
            except OSError:
                kept = "It could NOT be set aside, so do not restart before copying it."
            logger.error(
                "The store at %s could not be read (%s). Starting with an empty "
                "store; every connector and mailbox will have to be added again. %s",
                self._path,
                e,
                kept,
            )
            self._data = {}

    def _write(self, payload: str) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(payload)
        try:
            tmp.chmod(0o600)
        except OSError:
            pass
        tmp.replace(self._path)

    async def _save(self) -> None:
        """Write the store, off the event loop.

        Called with the lock held, so writes stay in order; the snapshot is
        taken before the thread starts, so a later change cannot tear it.
        """
        payload = json.dumps(self._data, indent=2)
        await asyncio.to_thread(self._write, payload)
        if self.on_saved is not None:
            try:
                self.on_saved()
            except Exception:  # the write is done: a listener must not undo it
                logger.warning("A listener of the store failed", exc_info=True)

    def _migrate(self) -> None:
        """Bring an older store file up to date, once, at start-up."""
        changed = False
        for connection in self._data.get("connections", {}).values():
            for account in connection.get("accounts", {}).values():
                plain = account.pop("oauth_client_secret", None)
                if plain:
                    account["oauth_client_secret_enc"] = self._enc(plain)
                    changed = True
                elif plain is not None:
                    changed = True
        if changed:
            self._write(json.dumps(self._data, indent=2))
            logger.info("Encrypted the OAuth client secrets left in clear in the store.")

    # --- the encryption key ---

    def _resolve_keys(self) -> _Keys:
        """Find the key that seals secrets, and any older key still in use.

        In order: ``MAIL_SECRET_KEY`` (a Fernet key, or a passphrase run
        through scrypt), then the file named by ``MAIL_SECRET_KEY_FILE``, then,
        as before, a ``secret.key`` next to the store. That last place is the
        data volume, so a copy of the volume (a backup) opened every secret in
        it: with ``MAIL_SECRET_KEY_FILE`` set, a key found there is moved out.
        """
        legacy_path = self._path.with_name(LEGACY_KEY_NAME)
        raw = os.environ.get("MAIL_SECRET_KEY", "").strip()
        key_file = os.environ.get(KEY_FILE_ENV, "").strip()

        if key_file and not raw:
            path = Path(key_file)
            if _same_file(path, legacy_path):
                logger.warning(
                    "%s points at %s, which is next to the store it protects. "
                    "Point it outside the data volume.",
                    KEY_FILE_ENV,
                    path,
                )
                legacy_path = None  # it is the key, not a copy to retire
        legacy = (
            _read_key_file(legacy_path)
            if legacy_path is not None and legacy_path.exists()
            else None
        )
        legacy_file = legacy_path if legacy is not None else None

        if raw:
            try:
                return _Keys(
                    _key(raw),
                    [legacy] if legacy else [],
                    legacy_file,
                    "MAIL_SECRET_KEY",
                )
            except (ValueError, TypeError):
                fallbacks = [_fernet_from_passphrase_sha256(raw)]
                if legacy:
                    fallbacks.append(legacy)
                return _Keys(
                    _fernet_from_passphrase(raw, self._kdf_salt()),
                    fallbacks,
                    legacy_file,
                    "MAIL_SECRET_KEY",
                )

        if key_file:
            path = Path(key_file)
            if path.exists():
                return _Keys(
                    _read_key_file(path), [legacy] if legacy else [], legacy_file, str(path)
                )
            if legacy is not None:
                # Same key, new place: nothing to re-encrypt.
                _write_key_file(path, legacy_path.read_bytes().strip())
                if _read_key_file(path).material != legacy.material:
                    raise StoreKeyError(f"Could not copy the encryption key to {path}.")
                logger.warning(
                    "Moved the encryption key from %s to %s.", legacy_path, path
                )
                return _Keys(legacy, [], legacy_file, str(path))
            if self._has_sealed_secrets():
                raise StoreKeyError(
                    f"{path} does not exist, but the store at {self._path} holds "
                    "encrypted passwords. Restore that key file (or set "
                    "MAIL_SECRET_KEY): a new key would make every one of them "
                    "unreadable."
                )
            key = Fernet.generate_key()
            _write_key_file(path, key)
            logger.info("Generated an encryption key at %s.", path)
            return _Keys(_key(key), [], None, str(path))

        # Neither is set: the key lives beside the secrets, as in earlier releases.
        if legacy is None:
            key = Fernet.generate_key()
            _write_key_file(self._path.with_name(LEGACY_KEY_NAME), key)
            legacy = _key(key)
        logger.warning(
            "The encryption key is stored at %s, next to the secrets it protects: "
            "anyone with a copy of that directory, a backup for instance, can read "
            "every stored password. Set %s to a path outside the data volume; the "
            "key is moved there on the next start.",
            self._path.with_name(LEGACY_KEY_NAME),
            KEY_FILE_ENV,
        )
        return _Keys(legacy, [], None, str(self._path.with_name(LEGACY_KEY_NAME)))

    def _kdf_salt(self) -> bytes:
        """The salt scrypt uses for a passphrase key, created once per store."""
        settings = self._data["settings"]
        if not settings.get("kdf_salt"):
            settings["kdf_salt"] = base64.b64encode(secrets.token_bytes(16)).decode()
            self._write(json.dumps(self._data, indent=2))
        return base64.b64decode(settings["kdf_salt"])

    def _sealed_fields(self):
        """Every (record, field) that holds an encrypted secret."""
        for connection in self._data.get("connections", {}).values():
            yield connection, "client_secret_enc"
            for account in connection.get("accounts", {}).values():
                yield account, "secret_enc"
                yield account, "oauth_client_secret_enc"
            for calendar in connection.get("calendars", {}).values():
                yield calendar, "secret_enc"
            for book in connection.get("contacts", {}).values():
                yield book, "secret_enc"
            for share in connection.get("shares", {}).values():
                yield share, "secret_enc"
            for feed in connection.get("feeds", {}).values():
                yield feed, "secret_enc"

    def _has_sealed_secrets(self) -> bool:
        return any(record.get(name) for record, name in self._sealed_fields())

    def _reseal(self, keys: _Keys) -> bool:
        """Re-encrypt under the primary key what an older key sealed.

        True when no secret is left that only an older key could open, which is
        what makes it safe to delete that older key.
        """
        if not keys.fallbacks:
            return True
        resealed = unreadable = 0
        for record, name in self._sealed_fields():
            token = record.get(name)
            if not token:
                continue
            try:
                keys.primary.fernet.decrypt(token.encode())
                continue
            except InvalidToken:
                pass
            try:
                record[name] = self._crypto.rotate(token.encode()).decode()
                resealed += 1
            except InvalidToken:
                unreadable += 1
        if resealed:
            self._write(json.dumps(self._data, indent=2))
            logger.info("Re-encrypted %d stored secret(s) under the current key.", resealed)
        if unreadable:
            logger.error(
                "%d stored secret(s) cannot be decrypted with any known key. "
                "Re-add the affected mailboxes.",
                unreadable,
            )
        return unreadable == 0

    @staticmethod
    def _retire_key_file(path: Path) -> None:
        """Delete a key file the store no longer needs from the data volume."""
        try:
            path.unlink()
        except OSError as e:
            logger.error("Could not delete the old key file %s (%s). Delete it.", path, e)
            return
        logger.warning(
            "Deleted the old key file %s from the data volume. Backups taken "
            "before today still contain it.",
            path,
        )

    def _enc(self, value: str) -> str:
        return self._fernet.encrypt(value.encode()).decode()

    def _dec(self, value: str) -> str:
        try:
            return self._crypto.decrypt(value.encode()).decode()
        except InvalidToken:
            logger.error(
                "A stored secret could not be decrypted: the encryption key changed. "
                "Re-add the affected mailbox."
            )
            return ""

    def session_secret(self) -> str:
        """A cookie-signing key that survives a restart.

        Derived from the store's own encryption key, which is already generated
        once and persisted, so sessions no longer die on every restart while
        the mailbox passwords survive. It is a separate value, not the key
        itself: signing cookies and encrypting credentials are different jobs.
        """
        return hmac.new(self._key.material, b"mail-mcp session cookie", hashlib.sha256).hexdigest()

    def derived_keys(self, purpose: bytes) -> list[bytes]:
        """32-byte keys for ``purpose``: from the current key, then older ones.

        Each is an HKDF expansion of a store key, so what they seal (the
        full-text index) opens with the store's key and nothing else, and one
        derived key reveals neither the store key nor the other derived keys.
        """
        out: list[bytes] = []
        for key in [self._key, *self._fallbacks]:
            hkdf = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=purpose)
            out.append(hkdf.derive(key.material))
        return out

    @property
    def path(self) -> Path:
        return self._path

    @staticmethod
    def _hash(token: str) -> str:
        """Hash a bearer secret for storage.

        Tokens and authorization codes are high-entropy random strings, so a
        plain SHA-256 is enough (no salt needed) and the usable secret never
        touches the disk.
        """
        return hashlib.sha256(token.encode()).hexdigest()

    # --- connections ---

    async def create_connection(self, *, owner_id: str, label: str = "") -> Connection:
        async with self._lock:
            connection_id = "con_" + secrets.token_hex(8)
            record = {
                "connection_id": connection_id,
                "client_id": "mail_" + secrets.token_hex(12),
                "client_secret_enc": self._enc(secrets.token_urlsafe(32)),
                "owner_id": owner_id,
                "label": label,
                "default_account_id": "",
                "accounts": {},
                "calendars": {},
                "contacts": {},
                "shares": {},
                "feeds": {},
                "default_calendar_id": "",
                "created_at": int(time.time()),
                "revision": 0,
                "can_send": False,
                "masking": True,
            }
            self._data["connections"][connection_id] = record
            await self._save()
            return self._to_connection(record)

    def _to_connection(self, record: dict[str, Any]) -> Connection:
        accounts: list[MailAccount] = []
        for account_record in record.get("accounts", {}).values():
            secret = self._dec(account_record.get("secret_enc", ""))
            account = MailAccount.from_record(account_record, secret=secret)
            if account_record.get("oauth_client_secret_enc"):
                account.oauth_client_secret = self._dec(
                    account_record["oauth_client_secret_enc"]
                )
            accounts.append(account)
        accounts.sort(key=lambda a: a.created_at)
        passwords = {
            account.account_id: account.secret
            for account in accounts
            if account.auth == AUTH_PASSWORD
        }

        def secret_of(lent: dict[str, Any]) -> str:
            linked = lent.get("password_from", "")
            if linked in passwords:
                return passwords[linked]
            return self._dec(lent.get("secret_enc", ""))

        calendars = [
            CalendarAccount.from_record(calendar_record, secret=secret_of(calendar_record))
            for calendar_record in record.get("calendars", {}).values()
        ]
        calendars.sort(key=lambda c: c.created_at)
        books = [
            ContactsAccount.from_record(book_record, secret=secret_of(book_record))
            for book_record in record.get("contacts", {}).values()
        ]
        books.sort(key=lambda b: b.created_at)
        shares = [
            ShareAccount.from_record(share, secret=self._dec(share.get("secret_enc", "")))
            for share in record.get("shares", {}).values()
        ]
        shares.sort(key=lambda s: s.created_at)
        feeds = [
            FeedAccount.from_record(feed, secret=self._dec(feed.get("secret_enc", "")))
            for feed in record.get("feeds", {}).values()
        ]
        feeds.sort(key=lambda f: f.created_at)
        return Connection(
            connection_id=record["connection_id"],
            client_id=record["client_id"],
            client_secret=self._dec(record["client_secret_enc"]),
            owner_id=record.get("owner_id", ""),
            label=record.get("label", ""),
            default_account_id=record.get("default_account_id", ""),
            accounts=accounts,
            calendars=calendars,
            default_calendar_id=record.get("default_calendar_id", ""),
            address_books=books,
            shares=shares,
            feeds=feeds,
            created_at=record.get("created_at", 0),
            revision=record.get("revision", 0),
            can_send=bool(record.get("can_send", True)),
            masking=bool(record.get("masking", False)),
        )

    def get_connection(self, connection_id: str) -> Connection | None:
        record = self._data["connections"].get(connection_id)
        return self._to_connection(record) if record else None

    def get_connection_by_client_id(self, client_id: str) -> Connection | None:
        for record in self._data["connections"].values():
            if record["client_id"] == client_id:
                return self._to_connection(record)
        return None

    def connection_kinds(self) -> dict[str, frozenset[str]]:
        """What each connector holds (mailboxes, filters, calendars, address books).

        Read from the records, without decrypting anything: cheap enough for
        every write of the store.
        """
        return {
            connection_id: record_kinds(record)
            for connection_id, record in self._data["connections"].items()
        }

    def list_connections(self, owner_id: str | None = None) -> list[Connection]:
        out = [
            self._to_connection(record)
            for record in self._data["connections"].values()
            if owner_id is None or record.get("owner_id", "") == owner_id
        ]
        out.sort(key=lambda c: c.created_at, reverse=True)
        return out

    async def delete_connection(
        self, connection_id: str, owner_id: str | None = None
    ) -> bool:
        async with self._lock:
            record = self._data["connections"].get(connection_id)
            if record is None:
                return False
            if owner_id is not None and record.get("owner_id", "") != owner_id:
                return False
            self._data["connections"].pop(connection_id, None)
            self._drop_client_tokens(record["client_id"])
            for account_id in record.get("accounts", {}):
                self._forget_rules_mark(account_id)
            await self._save()
            return True

    async def rotate_client_secret(
        self, connection_id: str, owner_id: str | None = None
    ) -> str | None:
        """Issue a new client secret, invalidating tokens issued to the old one."""
        async with self._lock:
            record = self._data["connections"].get(connection_id)
            if record is None:
                return None
            if owner_id is not None and record.get("owner_id", "") != owner_id:
                return None
            new_secret = secrets.token_urlsafe(32)
            record["client_secret_enc"] = self._enc(new_secret)
            self._drop_client_tokens(record["client_id"])
            await self._save()
            return new_secret

    def _drop_client_tokens(self, client_id: str) -> None:
        """Forget every token and code of one OAuth client (lock held)."""
        for bucket in ("tokens", "refresh", "codes"):
            for key, token_record in list(self._data[bucket].items()):
                if isinstance(token_record, dict) and token_record.get("client_id") == client_id:
                    self._data[bucket].pop(key, None)

    # --- gateway-wide settings an administrator changes ---

    def activity_retention(self) -> str | None:
        """How long the activity log keeps calls, or None before anyone chose."""
        value = self._data["settings"].get("activity_retention")
        return value if isinstance(value, str) else None

    async def set_activity_retention(self, retention: str) -> None:
        async with self._lock:
            self._data["settings"]["activity_retention"] = retention
            await self._save()

    def token_counts(self, now: float | None = None) -> dict[str, int]:
        """OAuth access and refresh tokens still valid, for the admin's figures."""
        moment = now if now is not None else time.time()

        def alive(bucket: str) -> int:
            return sum(
                1
                for record in self._data[bucket].values()
                if isinstance(record, dict)
                and (not record.get("expires_at") or record["expires_at"] > moment)
            )

        return {"access": alive("tokens"), "refresh": alive("refresh")}

    async def rename_connection(
        self, connection_id: str, label: str, owner_id: str | None = None
    ) -> bool:
        async with self._lock:
            record = self._data["connections"].get(connection_id)
            if record is None:
                return False
            if owner_id is not None and record.get("owner_id", "") != owner_id:
                return False
            record["label"] = label
            await self._save()
            return True

    async def set_can_send(
        self, connection_id: str, allowed: bool, owner_id: str | None = None
    ) -> bool:
        async with self._lock:
            record = self._data["connections"].get(connection_id)
            if record is None:
                return False
            if owner_id is not None and record.get("owner_id", "") != owner_id:
                return False
            record["can_send"] = bool(allowed)
            await self._save()
            return True

    async def set_masking(
        self, connection_id: str, on: bool, owner_id: str | None = None
    ) -> bool:
        async with self._lock:
            record = self._data["connections"].get(connection_id)
            if record is None:
                return False
            if owner_id is not None and record.get("owner_id", "") != owner_id:
                return False
            record["masking"] = bool(on)
            await self._save()
            return True

    # --- messages sent, for the sending limits ---

    def sends_since(self, account_id: str, since: float) -> int:
        """How many messages this mailbox sent since ``since`` (a timestamp)."""
        stamps = self._data.get("sends", {}).get(account_id, [])
        return sum(1 for stamp in stamps if stamp >= since)

    async def record_send(self, account_id: str, at: float | None = None) -> None:
        """Note one message sent; only the last day is kept."""
        now = time.time() if at is None else at
        async with self._lock:
            sends = self._data.setdefault("sends", {})
            stamps = [stamp for stamp in sends.get(account_id, []) if stamp > now - 86400]
            stamps.append(now)
            sends[account_id] = stamps
            await self._save()

    # --- where the gateway's rules stopped, per mailbox ---

    def rules_mark(self, account_id: str) -> tuple[int, int] | None:
        """``(UIDVALIDITY, last UID the rules saw)`` of a mailbox's inbox, if any."""
        mark = self._data.get("rules_marks", {}).get(account_id)
        if not isinstance(mark, list) or len(mark) != 2:
            return None
        return int(mark[0]), int(mark[1])

    async def set_rules_mark(self, account_id: str, uidvalidity: int, uid: int) -> None:
        async with self._lock:
            existing = {
                box_id
                for record in self._data["connections"].values()
                for box_id in record.get("accounts", {})
            }
            marks = {
                box_id: mark
                for box_id, mark in self._data.get("rules_marks", {}).items()
                if box_id in existing
            }
            if account_id in existing:
                marks[account_id] = [int(uidvalidity), int(uid)]
            self._data["rules_marks"] = marks
            await self._save()

    def _forget_rules_mark(self, account_id: str) -> None:
        self._data.get("rules_marks", {}).pop(account_id, None)

    async def set_rules(
        self,
        connection_id: str,
        account_id: str,
        rules: str,
        owner_id: str | None = None,
    ) -> bool:
        """Replace the rules the gateway runs on a mailbox's new mail."""
        async with self._lock:
            record = self._data["connections"].get(connection_id)
            if record is None:
                return False
            if owner_id is not None and record.get("owner_id", "") != owner_id:
                return False
            box = record.get("accounts", {}).get(account_id)
            if box is None:
                return False
            box["rules"] = rules
            record["revision"] = record.get("revision", 0) + 1
            await self._save()
            return True

    async def set_blocklists(
        self,
        connection_id: str,
        account_id: str,
        keys: list[str],
        action: str,
        allow: list[str],
        owner_id: str | None = None,
    ) -> bool:
        """Replace the blocklists a mailbox's new mail is checked against."""
        async with self._lock:
            record = self._data["connections"].get(connection_id)
            if record is None:
                return False
            if owner_id is not None and record.get("owner_id", "") != owner_id:
                return False
            box = record.get("accounts", {}).get(account_id)
            if box is None:
                return False
            if keys and not box.get("blocklists") and not box.get("rules_on"):
                # Turned on, the lists start from the mail that arrives then.
                self._forget_rules_mark(account_id)
            box["blocklists"] = list(keys)
            box["blocklist_action"] = action
            box["blocklist_allow"] = list(allow)
            record["revision"] = record.get("revision", 0) + 1
            await self._save()
            return True

    # --- mailboxes inside a connection ---

    async def add_account(
        self, connection_id: str, account: MailAccount, owner_id: str | None = None
    ) -> MailAccount | None:
        async with self._lock:
            record = self._data["connections"].get(connection_id)
            if record is None:
                return None
            if owner_id is not None and record.get("owner_id", "") != owner_id:
                return None
            account.account_id = account.account_id or "box_" + secrets.token_hex(6)
            account.created_at = account.created_at or int(time.time())
            stored = account.to_record()
            stored["secret_enc"] = self._enc(account.secret)
            if account.oauth_client_secret:
                stored["oauth_client_secret_enc"] = self._enc(account.oauth_client_secret)
            record.setdefault("accounts", {})[account.account_id] = stored
            if not record.get("default_account_id"):
                record["default_account_id"] = account.account_id
            record["revision"] = record.get("revision", 0) + 1
            await self._save()
            return account

    async def update_account(
        self, connection_id: str, account: MailAccount, owner_id: str | None = None
    ) -> MailAccount | None:
        """Replace the settings of a mailbox already attached to a connection.

        The mailbox keeps its id, its creation date and whether it is the
        default. An empty password (or OAuth client secret) means "unchanged":
        the stored one is kept, so fixing a port does not require the password
        again. The revision changes, so the live connections using the old
        settings are closed and the next tool call uses the new ones.
        """
        async with self._lock:
            record = self._data["connections"].get(connection_id)
            if record is None:
                return None
            if owner_id is not None and record.get("owner_id", "") != owner_id:
                return None
            current = record.get("accounts", {}).get(account.account_id)
            if current is None:
                return None
            account.created_at = current.get("created_at") or account.created_at
            stored = account.to_record()
            stored["secret_enc"] = (
                self._enc(account.secret) if account.secret else current.get("secret_enc", "")
            )
            if account.oauth_client_secret:
                stored["oauth_client_secret_enc"] = self._enc(account.oauth_client_secret)
            elif current.get("oauth_client_secret_enc") and account.auth == "xoauth2":
                stored["oauth_client_secret_enc"] = current["oauth_client_secret_enc"]
            if account.auth != AUTH_PASSWORD:
                # No password any more: the calendars using it keep the last one.
                self._unlink_calendars(record, account.account_id, current)
            if not account.rules_on and not account.blocklists:
                # Turned on again later, the rules start from the mail that
                # arrives then, not from everything that came in between.
                self._forget_rules_mark(account.account_id)
            record["accounts"][account.account_id] = stored
            record["revision"] = record.get("revision", 0) + 1
            await self._save()
            return account

    async def remove_account(
        self, connection_id: str, account_id: str, owner_id: str | None = None
    ) -> bool:
        async with self._lock:
            record = self._data["connections"].get(connection_id)
            if record is None:
                return False
            if owner_id is not None and record.get("owner_id", "") != owner_id:
                return False
            removed = record.get("accounts", {}).pop(account_id, None)
            if removed is None:
                return False
            self._forget_rules_mark(account_id)
            # The calendars using its password keep a copy of it.
            self._unlink_calendars(record, account_id, removed)
            if record.get("default_account_id") == account_id:
                remaining = list(record.get("accounts", {}))
                record["default_account_id"] = remaining[0] if remaining else ""
            record["revision"] = record.get("revision", 0) + 1
            await self._save()
            return True

    async def set_default_account(
        self, connection_id: str, account_id: str, owner_id: str | None = None
    ) -> bool:
        async with self._lock:
            record = self._data["connections"].get(connection_id)
            if record is None:
                return False
            if owner_id is not None and record.get("owner_id", "") != owner_id:
                return False
            if account_id not in record.get("accounts", {}):
                return False
            record["default_account_id"] = account_id
            record["revision"] = record.get("revision", 0) + 1
            await self._save()
            return True

    # --- calendars inside a connection ---

    async def add_calendar(
        self, connection_id: str, calendar: CalendarAccount, owner_id: str | None = None
    ) -> CalendarAccount | None:
        async with self._lock:
            record = self._data["connections"].get(connection_id)
            if record is None:
                return None
            if owner_id is not None and record.get("owner_id", "") != owner_id:
                return None
            if not self._can_lend(record, calendar.password_from):
                return None
            calendar.account_id = calendar.account_id or "cal_" + secrets.token_hex(6)
            calendar.created_at = calendar.created_at or int(time.time())
            stored = calendar.to_record()
            stored["secret_enc"] = "" if calendar.password_from else self._enc(calendar.secret)
            record.setdefault("calendars", {})[calendar.account_id] = stored
            if not record.get("default_calendar_id"):
                record["default_calendar_id"] = calendar.account_id
            record["revision"] = record.get("revision", 0) + 1
            await self._save()
            return calendar

    async def update_calendar(
        self, connection_id: str, calendar: CalendarAccount, owner_id: str | None = None
    ) -> CalendarAccount | None:
        """Replace the settings of a calendar account already attached.

        Same rules as :meth:`update_account`: the account keeps its id, its
        creation date and whether it is the default, and an empty password
        keeps the stored one. The revision changes, so the next tool call
        uses the new settings.
        """
        async with self._lock:
            record = self._data["connections"].get(connection_id)
            if record is None:
                return None
            if owner_id is not None and record.get("owner_id", "") != owner_id:
                return None
            current = record.get("calendars", {}).get(calendar.account_id)
            if current is None or not self._can_lend(record, calendar.password_from):
                return None
            calendar.created_at = current.get("created_at") or calendar.created_at
            stored = calendar.to_record()
            if calendar.password_from:
                stored["secret_enc"] = ""
            elif calendar.secret:
                stored["secret_enc"] = self._enc(calendar.secret)
            else:
                stored["secret_enc"] = current.get("secret_enc", "")
            record["calendars"][calendar.account_id] = stored
            record["revision"] = record.get("revision", 0) + 1
            await self._save()
            return calendar

    @staticmethod
    def _can_lend(record: dict[str, Any], account_id: str) -> bool:
        """No mailbox named, or one of this connection that signs in with a password."""
        if not account_id:
            return True
        account = record.get("accounts", {}).get(account_id)
        return account is not None and account.get("auth", AUTH_PASSWORD) == AUTH_PASSWORD

    @staticmethod
    def _unlink_calendars(
        record: dict[str, Any], account_id: str, account: dict[str, Any]
    ) -> None:
        """Give the calendars and address books using a mailbox's password
        their own copy of it."""
        for kind in ("calendars", "contacts"):
            for lent in record.get(kind, {}).values():
                if lent.get("password_from") == account_id:
                    lent["password_from"] = ""
                    lent["secret_enc"] = account.get("secret_enc", "")

    # --- address books inside a connection ---

    async def add_contacts(
        self, connection_id: str, book: ContactsAccount, owner_id: str | None = None
    ) -> ContactsAccount | None:
        async with self._lock:
            record = self._data["connections"].get(connection_id)
            if record is None:
                return None
            if owner_id is not None and record.get("owner_id", "") != owner_id:
                return None
            if not self._can_lend(record, book.password_from):
                return None
            book.account_id = book.account_id or "abk_" + secrets.token_hex(6)
            book.created_at = book.created_at or int(time.time())
            stored = book.to_record()
            stored["secret_enc"] = "" if book.password_from else self._enc(book.secret)
            record.setdefault("contacts", {})[book.account_id] = stored
            record["revision"] = record.get("revision", 0) + 1
            await self._save()
            return book

    async def update_contacts(
        self, connection_id: str, book: ContactsAccount, owner_id: str | None = None
    ) -> ContactsAccount | None:
        """Replace the settings of an address book account; an empty password
        keeps the stored one, as for calendars."""
        async with self._lock:
            record = self._data["connections"].get(connection_id)
            if record is None:
                return None
            if owner_id is not None and record.get("owner_id", "") != owner_id:
                return None
            current = record.get("contacts", {}).get(book.account_id)
            if current is None or not self._can_lend(record, book.password_from):
                return None
            book.created_at = current.get("created_at") or book.created_at
            stored = book.to_record()
            if book.password_from:
                stored["secret_enc"] = ""
            elif book.secret:
                stored["secret_enc"] = self._enc(book.secret)
            else:
                stored["secret_enc"] = current.get("secret_enc", "")
            record["contacts"][book.account_id] = stored
            record["revision"] = record.get("revision", 0) + 1
            await self._save()
            return book

    async def remove_contacts(
        self, connection_id: str, book_id: str, owner_id: str | None = None
    ) -> bool:
        async with self._lock:
            record = self._data["connections"].get(connection_id)
            if record is None:
                return False
            if owner_id is not None and record.get("owner_id", "") != owner_id:
                return False
            if record.get("contacts", {}).pop(book_id, None) is None:
                return False
            record["revision"] = record.get("revision", 0) + 1
            await self._save()
            return True

    # --- file shares inside a connection ---

    def _owned_record(self, connection_id: str, owner_id: str | None) -> dict[str, Any] | None:
        record = self._data["connections"].get(connection_id)
        if record is None:
            return None
        if owner_id is not None and record.get("owner_id", "") != owner_id:
            return None
        return record

    async def add_share(
        self, connection_id: str, share: ShareAccount, owner_id: str | None = None
    ) -> ShareAccount | None:
        async with self._lock:
            record = self._owned_record(connection_id, owner_id)
            if record is None:
                return None
            share.account_id = share.account_id or "shr_" + secrets.token_hex(6)
            share.created_at = share.created_at or int(time.time())
            stored = share.to_record()
            stored["secret_enc"] = self._enc(share.secret)
            record.setdefault("shares", {})[share.account_id] = stored
            record["revision"] = record.get("revision", 0) + 1
            await self._save()
            return share

    async def update_share(
        self, connection_id: str, share: ShareAccount, owner_id: str | None = None
    ) -> ShareAccount | None:
        """Replace the settings of a share; an empty password keeps the stored one."""
        async with self._lock:
            record = self._owned_record(connection_id, owner_id)
            if record is None:
                return None
            current = record.get("shares", {}).get(share.account_id)
            if current is None:
                return None
            share.created_at = current.get("created_at") or share.created_at
            stored = share.to_record()
            stored["secret_enc"] = (
                self._enc(share.secret) if share.secret else current.get("secret_enc", "")
            )
            record["shares"][share.account_id] = stored
            record["revision"] = record.get("revision", 0) + 1
            await self._save()
            return share

    async def remove_share(
        self, connection_id: str, share_id: str, owner_id: str | None = None
    ) -> bool:
        async with self._lock:
            record = self._owned_record(connection_id, owner_id)
            if record is None or record.get("shares", {}).pop(share_id, None) is None:
                return False
            record["revision"] = record.get("revision", 0) + 1
            await self._save()
            return True

    # --- FreshRSS accounts inside a connection ---

    async def add_feed(
        self, connection_id: str, feed: FeedAccount, owner_id: str | None = None
    ) -> FeedAccount | None:
        async with self._lock:
            record = self._owned_record(connection_id, owner_id)
            if record is None:
                return None
            feed.account_id = feed.account_id or "rss_" + secrets.token_hex(6)
            feed.created_at = feed.created_at or int(time.time())
            stored = feed.to_record()
            stored["secret_enc"] = self._enc(feed.secret)
            record.setdefault("feeds", {})[feed.account_id] = stored
            record["revision"] = record.get("revision", 0) + 1
            await self._save()
            return feed

    async def update_feed(
        self, connection_id: str, feed: FeedAccount, owner_id: str | None = None
    ) -> FeedAccount | None:
        """Replace the settings of a FreshRSS account; an empty password keeps
        the stored one."""
        async with self._lock:
            record = self._owned_record(connection_id, owner_id)
            if record is None:
                return None
            current = record.get("feeds", {}).get(feed.account_id)
            if current is None:
                return None
            feed.created_at = current.get("created_at") or feed.created_at
            stored = feed.to_record()
            stored["secret_enc"] = (
                self._enc(feed.secret) if feed.secret else current.get("secret_enc", "")
            )
            record["feeds"][feed.account_id] = stored
            record["revision"] = record.get("revision", 0) + 1
            await self._save()
            return feed

    async def remove_feed(
        self, connection_id: str, feed_id: str, owner_id: str | None = None
    ) -> bool:
        async with self._lock:
            record = self._owned_record(connection_id, owner_id)
            if record is None or record.get("feeds", {}).pop(feed_id, None) is None:
                return False
            record["revision"] = record.get("revision", 0) + 1
            await self._save()
            return True

    async def remove_calendar(
        self, connection_id: str, calendar_id: str, owner_id: str | None = None
    ) -> bool:
        async with self._lock:
            record = self._data["connections"].get(connection_id)
            if record is None:
                return False
            if owner_id is not None and record.get("owner_id", "") != owner_id:
                return False
            if record.get("calendars", {}).pop(calendar_id, None) is None:
                return False
            if record.get("default_calendar_id") == calendar_id:
                remaining = list(record.get("calendars", {}))
                record["default_calendar_id"] = remaining[0] if remaining else ""
            record["revision"] = record.get("revision", 0) + 1
            await self._save()
            return True

    async def set_default_calendar(
        self, connection_id: str, calendar_id: str, owner_id: str | None = None
    ) -> bool:
        async with self._lock:
            record = self._data["connections"].get(connection_id)
            if record is None:
                return False
            if owner_id is not None and record.get("owner_id", "") != owner_id:
                return False
            if calendar_id not in record.get("calendars", {}):
                return False
            record["default_calendar_id"] = calendar_id
            record["revision"] = record.get("revision", 0) + 1
            await self._save()
            return True

    # --- users and passkeys ---

    def has_user(self) -> bool:
        return bool(self._data["users"])

    async def create_user(self, email: str) -> str:
        async with self._lock:
            user_id = "usr_" + secrets.token_hex(8)
            self._data["users"][user_id] = {
                "email": email,
                "created_at": int(time.time()),
            }
            await self._save()
            return user_id

    def get_user(self, user_id: str) -> dict[str, Any] | None:
        return self._data["users"].get(user_id)

    def is_admin(self, user_id: str) -> bool:
        """The owner, and anyone an administrator made one."""
        user = self._data["users"].get(user_id)
        return user is not None and (bool(user.get("admin")) or user_id == self.owner_id())

    async def create_invited_user(
        self, email: str, *, admin: bool = False, name: str = ""
    ) -> tuple[str, str]:
        """An account with no passkey yet, and the one-time token to give it one.

        Only the token's hash is kept. It expires after ``INVITE_SECONDS``.
        """
        token = secrets.token_urlsafe(32)
        async with self._lock:
            user_id = "usr_" + secrets.token_hex(8)
            self._data["users"][user_id] = {
                "email": email,
                "created_at": int(time.time()),
                "admin": bool(admin),
                "invite_hash": self._hash(token),
                "invite_expires_at": int(time.time()) + INVITE_SECONDS,
            }
            if name:
                self._data["users"][user_id]["name"] = name
            await self._save()
        return user_id, token

    async def renew_invite(self, user_id: str) -> str | None:
        """A new invitation token for an account (the previous one stops working)."""
        token = secrets.token_urlsafe(32)
        async with self._lock:
            user = self._data["users"].get(user_id)
            if user is None:
                return None
            user["invite_hash"] = self._hash(token)
            user["invite_expires_at"] = int(time.time()) + INVITE_SECONDS
            await self._save()
        return token

    def user_for_invite(self, token: str) -> str | None:
        """The account a still-valid invitation token belongs to."""
        if not token:
            return None
        wanted = self._hash(token)
        now = time.time()
        for user_id, user in self._data["users"].items():
            stored = user.get("invite_hash", "")
            if stored and hmac.compare_digest(stored, wanted):
                return user_id if user.get("invite_expires_at", 0) > now else None
        return None

    async def finish_invite(self, user_id: str) -> None:
        """The invitation was used: its token stops working."""
        async with self._lock:
            user = self._data["users"].get(user_id)
            if user is not None and ("invite_hash" in user or "invite_expires_at" in user):
                user.pop("invite_hash", None)
                user.pop("invite_expires_at", None)
                await self._save()

    async def update_user(
        self, user_id: str, *, email: str | None = None, admin: bool | None = None,
        name: str | None = None,
    ) -> str:
        """Change an account's address, name or rights: "" when done, else why not.

        An empty ``name`` removes it: the pages show the address again.

        The owner always stays an administrator.
        """
        async with self._lock:
            user = self._data["users"].get(user_id)
            if user is None:
                return "missing"
            if email is not None and email.lower() != user.get("email", "").lower():
                for other_id, other in self._data["users"].items():
                    if other_id != user_id and other.get("email", "").lower() == email.lower():
                        return "taken"
            if email is not None:
                user["email"] = email
            if name is not None:
                if name:
                    user["name"] = name
                else:
                    user.pop("name", None)
            if admin is not None and user_id != self.owner_id():
                user["admin"] = bool(admin)
            await self._save()
            return ""

    async def set_user_name(self, user_id: str, name: str) -> bool:
        """Keep the name a person goes by on the pages; "" shows their address."""
        return await self.update_user(user_id, name=name) == ""

    def display_name(self, user_id: str) -> str:
        """What the pages call an account: its name, else its address."""
        return shown_name(self._data["users"].get(user_id) or {})

    def display_names(self) -> dict[str, str]:
        """:meth:`display_name` of every account, by id."""
        return {user_id: shown_name(record) for user_id, record in self._data["users"].items()}

    async def set_user_themes(self, user_id: str, text: str | None) -> bool:
        """Keep the list of themes a person wants their mail sorted into
        (:mod:`mail_mcp.themes`); None goes back to the default one."""
        async with self._lock:
            user = self._data["users"].get(user_id)
            if user is None:
                return False
            if text is None:
                user.pop("themes", None)
            else:
                user["themes"] = text
            await self._save()
            return True

    async def set_user_language(self, user_id: str, language: str | None) -> bool:
        """Keep the language a person wants the pages in (mail_mcp.i18n);
        None follows their browser."""
        async with self._lock:
            user = self._data["users"].get(user_id)
            if user is None:
                return False
            if language is None:
                user.pop("language", None)
            else:
                user["language"] = language
            await self._save()
            return True

    def owner_id(self) -> str | None:
        """The first account created on this gateway: its owner and admin."""
        users = self._data["users"]
        if not users:
            return None
        order = {user_id: position for position, user_id in enumerate(users)}
        return min(users, key=lambda user_id: (users[user_id].get("created_at", 0), order[user_id]))

    def list_users(self) -> list[dict[str, Any]]:
        """Every account, oldest first, with its id (never anything secret)."""
        owner = self.owner_id()
        out = [
            {
                "user_id": user_id,
                "email": record.get("email", ""),
                "name": record.get("name", ""),
                "created_at": record.get("created_at", 0),
                "admin": bool(record.get("admin")) or user_id == owner,
                "invite_expires_at": record.get("invite_expires_at", 0)
                if record.get("invite_hash")
                else 0,
            }
            for user_id, record in self._data["users"].items()
        ]
        out.sort(key=lambda user: user["created_at"])
        return out

    async def delete_user(self, user_id: str) -> list[str] | None:
        """Remove an account with its passkeys, its connectors and their tokens.

        Returns the OAuth client ids of the connectors removed, so the caller
        can close their live connections; None when there was no such user.
        """
        async with self._lock:
            if self._data["users"].pop(user_id, None) is None:
                return None
            for credential_id, record in list(self._data["credentials"].items()):
                if record.get("user_id") == user_id:
                    self._data["credentials"].pop(credential_id, None)
            clients = []
            for connection_id, record in list(self._data["connections"].items()):
                if record.get("owner_id", "") == user_id:
                    self._data["connections"].pop(connection_id, None)
                    self._drop_client_tokens(record["client_id"])
                    clients.append(record["client_id"])
                    for account_id in record.get("accounts", {}):
                        self._forget_rules_mark(account_id)
            await self._save()
            return clients

    async def bump_session_epoch(self, user_id: str) -> None:
        """Retire every session cookie issued to this user so far."""
        async with self._lock:
            user = self._data["users"].get(user_id)
            if user is not None:
                user["session_epoch"] = user.get("session_epoch", 0) + 1
                await self._save()

    def find_user_by_email(self, email: str) -> str | None:
        for user_id, record in self._data["users"].items():
            if record.get("email", "").lower() == email.lower():
                return user_id
        return None

    async def add_credential(
        self,
        user_id: str,
        credential_id: str,
        public_key: str,
        sign_count: int,
        transports: list[str] | None = None,
    ) -> None:
        """Store a passkey. Public keys are not secret, so they go in as-is."""
        async with self._lock:
            self._data["credentials"][credential_id] = {
                "user_id": user_id,
                "public_key": public_key,
                "sign_count": sign_count,
                "transports": transports or [],
                "created_at": int(time.time()),
                "last_used": 0,
            }
            await self._save()

    def get_credential(self, credential_id: str) -> dict[str, Any] | None:
        return self._data["credentials"].get(credential_id)

    def list_credentials(self, user_id: str) -> list[dict[str, Any]]:
        """The passkeys that can sign in as this user, oldest first."""
        out = [
            {"credential_id": credential_id, **record}
            for credential_id, record in self._data["credentials"].items()
            if record.get("user_id") == user_id
        ]
        out.sort(key=lambda record: record.get("created_at", 0))
        return out

    async def delete_credential(self, user_id: str, credential_id: str) -> bool:
        """Remove one passkey, never the last one: that would lock the user out."""
        async with self._lock:
            record = self._data["credentials"].get(credential_id)
            if record is None or record.get("user_id") != user_id:
                return False
            remaining = [
                other
                for other, value in self._data["credentials"].items()
                if value.get("user_id") == user_id and other != credential_id
            ]
            if not remaining:
                return False
            self._data["credentials"].pop(credential_id, None)
            await self._save()
            return True

    async def update_sign_count(self, credential_id: str, sign_count: int) -> None:
        async with self._lock:
            record = self._data["credentials"].get(credential_id)
            if record is not None:
                record["sign_count"] = sign_count
                record["last_used"] = int(time.time())
                await self._save()

    # --- OAuth codes (stored by hash) ---

    async def save_code(self, code: OAuthCode) -> None:
        """Keep a new authorization code.

        ``/authorize`` needs no session, only a client id, so anyone can make
        this run. Expired codes are dropped here and each client keeps at most
        ``MAX_CODES_PER_CLIENT`` pending ones, so the store cannot be grown
        without bound.
        """
        async with self._lock:
            codes = self._data["codes"]
            now = time.time()
            for key, record in list(codes.items()):
                if record.get("expires_at", 0) < now:
                    codes.pop(key, None)
            mine = sorted(
                (record.get("expires_at", 0), key)
                for key, record in codes.items()
                if record.get("client_id") == code.client_id
            )
            for _, key in mine[: max(0, len(mine) - MAX_CODES_PER_CLIENT + 1)]:
                codes.pop(key, None)
            codes[self._hash(code.code)] = {
                "client_id": code.client_id,
                "redirect_uri": code.redirect_uri,
                "redirect_uri_provided_explicitly": code.redirect_uri_provided_explicitly,
                "code_challenge": code.code_challenge,
                "scopes": code.scopes,
                "expires_at": code.expires_at,
            }
            await self._save()

    def get_code(self, code: str) -> OAuthCode | None:
        record = self._data["codes"].get(self._hash(code))
        if not record:
            return None
        known = OAuthCode.__dataclass_fields__
        return OAuthCode(code=code, **{k: v for k, v in record.items() if k in known})

    async def pop_code(self, code: str) -> None:
        async with self._lock:
            self._data["codes"].pop(self._hash(code), None)
            await self._save()

    # --- OAuth tokens (stored by hash) ---

    async def save_token(
        self,
        record: OAuthTokenRecord,
        refresh_token: str | None = None,
        refresh_expires_at: float = 0.0,
        family: str = "",
    ) -> None:
        """Keep an access token, and the refresh token issued with it.

        ``family`` ties together every token descended from one authorization,
        so that a replayed refresh token can revoke the whole line.
        """
        async with self._lock:
            self._data["tokens"][self._hash(record.token)] = {
                "client_id": record.client_id,
                "scopes": record.scopes,
                "expires_at": record.expires_at,
                "family": family,
            }
            if refresh_token:
                # The refresh token carries its own client and scopes. It used
                # to be a pointer to the access token, so the first call made
                # with an expired access token deleted the refresh token with
                # it and the connector had to be authorized again by hand.
                self._data["refresh"][self._hash(refresh_token)] = {
                    "client_id": record.client_id,
                    "scopes": record.scopes,
                    "expires_at": refresh_expires_at,
                    "access_hash": self._hash(record.token),
                    "family": family,
                }
            await self._save()

    def get_token(self, token: str) -> OAuthTokenRecord | None:
        record = self._data["tokens"].get(self._hash(token))
        if not record:
            return None
        return OAuthTokenRecord(
            token=token,
            client_id=record.get("client_id", ""),
            scopes=record.get("scopes", []),
            expires_at=record.get("expires_at", 0.0),
        )

    def get_token_by_hash(self, token_hash: str) -> OAuthTokenRecord | None:
        record = self._data["tokens"].get(token_hash)
        if not record:
            return None
        # Only the hash is stored, so the raw token is unknown here.
        return OAuthTokenRecord(
            token="",
            client_id=record.get("client_id", ""),
            scopes=record.get("scopes", []),
            expires_at=record.get("expires_at", 0.0),
        )

    def get_refresh(self, refresh_token: str) -> OAuthTokenRecord | None:
        """The connector and scopes behind a refresh token, if it is still live."""
        record = self._data["refresh"].get(self._hash(refresh_token))
        if not record:
            return None
        if isinstance(record, str):  # a pointer from an older store file
            pointed = self._data["tokens"].get(record)
            if not pointed:
                return None
            return self.get_token_by_hash(record)
        if record.get("consumed_at"):
            return None
        if record.get("expires_at") and record["expires_at"] < time.time():
            return None
        return OAuthTokenRecord(
            token="",
            client_id=record.get("client_id", ""),
            scopes=record.get("scopes", []),
            expires_at=record.get("expires_at", 0.0),
        )

    def get_refresh_access_hash(self, refresh_token: str) -> str | None:
        """The access token a refresh token was issued beside, when known."""
        record = self._data["refresh"].get(self._hash(refresh_token))
        if isinstance(record, str):
            return record
        return record.get("access_hash") if record else None

    def refresh_family(self, refresh_token: str) -> str:
        record = self._data["refresh"].get(self._hash(refresh_token))
        return record.get("family", "") if isinstance(record, dict) else ""

    def refresh_was_used(self, refresh_token: str) -> dict[str, Any] | None:
        """The record of a refresh token that was already exchanged, if it was."""
        record = self._data["refresh"].get(self._hash(refresh_token))
        if isinstance(record, dict) and record.get("consumed_at"):
            return record
        return None

    async def consume_refresh(self, refresh_token: str) -> None:
        """Retire a refresh token after use, but remember it was used.

        Deleting it would make a replay look like any unknown token. Kept as
        consumed, a second presentation is recognised as the theft it is.
        """
        async with self._lock:
            record = self._data["refresh"].get(self._hash(refresh_token))
            if isinstance(record, dict):
                self._data["tokens"].pop(record.get("access_hash", ""), None)
                record["consumed_at"] = time.time()
            else:
                self._data["refresh"].pop(self._hash(refresh_token), None)
            await self._save()

    async def revoke_family(self, family: str) -> int:
        """Revoke every token descended from one authorization."""
        if not family:
            return 0
        async with self._lock:
            removed = 0
            for bucket in ("tokens", "refresh"):
                for key, record in list(self._data[bucket].items()):
                    if isinstance(record, dict) and record.get("family") == family:
                        self._data[bucket].pop(key, None)
                        removed += 1
            await self._save()
            return removed

    async def expire_access(self, token: str) -> None:
        """Drop one access token that has timed out, and nothing else.

        Expiry is routine, so it must not cascade: the refresh token that came
        with it is exactly what the client is about to use.
        """
        async with self._lock:
            self._data["tokens"].pop(self._hash(token), None)
            await self._save()

    async def revoke(self, token: str) -> None:
        """Revoke a token the client asked to revoke, and what hangs off it."""
        await self.revoke_hash(self._hash(token))

    async def revoke_hash(self, token_hash: str) -> None:
        async with self._lock:
            self._data["tokens"].pop(token_hash, None)
            self._data["refresh"].pop(token_hash, None)
            for refresh_hash, record in list(self._data["refresh"].items()):
                pointed = record if isinstance(record, str) else record.get("access_hash")
                if pointed == token_hash:
                    self._data["refresh"].pop(refresh_hash, None)
            await self._save()

    async def purge_expired(self) -> int:
        """Drop expired codes and tokens; returns how many were removed.

        Consumed refresh tokens stay until they would have expired anyway: up
        to then, a replay of one must still be recognised.
        """
        async with self._lock:
            now = time.time()
            removed = 0
            for bucket in ("codes", "tokens", "refresh"):
                for key, record in list(self._data[bucket].items()):
                    if not isinstance(record, dict):
                        continue
                    expires = record.get("expires_at", 0)
                    if expires and expires < now:
                        self._data[bucket].pop(key, None)
                        removed += 1
            if removed:
                await self._save()
            return removed


# ---------------------------------------------------------------------------
# Mailbox registry (live IMAP clients, cached per connection)
# ---------------------------------------------------------------------------


@dataclass
class _RegistryEntry:
    revision: int
    accounts: AccountSet
    calendars: CalendarSet
    contacts: ContactsSet
    shares: ShareSet = field(default_factory=ShareSet)
    feeds: FeedSet = field(default_factory=FeedSet)
    clients: dict[str, Any] = field(default_factory=dict)


IDLE_SECONDS = 15 * 60


class MailboxRegistry:
    """Keeps the live clients (IMAP and CalDAV) of one connection.

    Entries are rebuilt when the connection's ``revision`` changes, so editing
    a mailbox or a calendar in the web UI takes effect without a restart.
    """

    def __init__(self, store: ConnectionStore):
        self._store = store
        self._entries: dict[str, _RegistryEntry] = {}
        # Teardown tasks are kept until they finish so they are not garbage
        # collected mid-flight.
        self._closing: set[asyncio.Task[None]] = set()

    def _close_later(self, clients: dict[str, Any]) -> None:
        if not clients:
            return
        task = asyncio.get_event_loop().create_task(_close_clients(dict(clients)))
        clients.clear()
        self._closing.add(task)
        task.add_done_callback(self._closing.discard)

    def forget(self, client_id: str) -> None:
        """Drop a connection's live clients now: it was deleted or re-keyed.

        Access is refused anyway once the connection is gone; this closes the
        authenticated IMAP sessions and CalDAV pools it still held open, and
        drops the decrypted credentials from memory.
        """
        entry = self._entries.pop(client_id, None)
        if entry is not None:
            self._close_later(entry.clients)

    async def reap_idle(self, idle_seconds: float = IDLE_SECONDS) -> int:
        """Close the connections nobody has used for a while.

        Also drops entries whose connection was deleted without going through
        :meth:`forget` (another process, a restored store file).
        """
        closed = 0
        now = time.time()
        for client_id, entry in list(self._entries.items()):
            if self._store.get_connection_by_client_id(client_id) is None:
                self.forget(client_id)
                continue
            for key, client in list(entry.clients.items()):
                last = getattr(client, "_last_used", 0.0) or 0.0
                if last and now - last > idle_seconds:
                    entry.clients.pop(key, None)
                    try:
                        await client.close()
                    except Exception:
                        pass
                    closed += 1
        return closed

    def _entry(self, client_id: str) -> _RegistryEntry | None:
        connection = self._store.get_connection_by_client_id(client_id)
        if connection is None:
            self.forget(client_id)
            return None
        cached = self._entries.get(client_id)
        if cached is not None and cached.revision == connection.revision:
            return cached
        if cached is not None:
            self._close_later(cached.clients)
        entry = _RegistryEntry(
            revision=connection.revision,
            accounts=connection.account_set(),
            calendars=connection.calendar_set(),
            contacts=connection.contacts_set(),
            shares=connection.share_set(),
            feeds=connection.feed_set(),
        )
        self._entries[client_id] = entry
        return entry

    def sets_for_client_id(
        self, client_id: str
    ) -> tuple[AccountSet, CalendarSet, ContactsSet, ShareSet, FeedSet] | None:
        """A connection's mailboxes, calendar accounts, address books, file
        shares and FreshRSS accounts, at once."""
        entry = self._entry(client_id)
        if entry is None:
            return None
        return entry.accounts, entry.calendars, entry.contacts, entry.shares, entry.feeds

    def account_set_for_client_id(self, client_id: str) -> AccountSet | None:
        entry = self._entry(client_id)
        return entry.accounts if entry is not None else None

    def calendar_set_for_client_id(self, client_id: str) -> CalendarSet | None:
        entry = self._entry(client_id)
        return entry.calendars if entry is not None else None

    def contacts_set_for_client_id(self, client_id: str) -> ContactsSet | None:
        entry = self._entry(client_id)
        return entry.contacts if entry is not None else None

    def share_set_for_client_id(self, client_id: str) -> ShareSet | None:
        entry = self._entry(client_id)
        return entry.shares if entry is not None else None

    def feed_set_for_client_id(self, client_id: str) -> FeedSet | None:
        entry = self._entry(client_id)
        return entry.feeds if entry is not None else None

    def imap_for(self, client_id: str, account: MailAccount):
        from mail_mcp.imap_client import ImapClient

        entry = self._entries.get(client_id)
        if entry is None:
            return ImapClient(account)
        client = entry.clients.get(account.account_id)
        if client is None:
            client = ImapClient(account)
            entry.clients[account.account_id] = client
        return client

    def caldav_for(self, client_id: str, calendar: CalendarAccount):
        from mail_mcp.caldav_client import CalDavClient

        entry = self._entries.get(client_id)
        if entry is None:
            return CalDavClient(calendar)
        client = entry.clients.get(calendar.account_id)
        if client is None:
            client = CalDavClient(calendar)
            entry.clients[calendar.account_id] = client
        return client

    def carddav_for(self, client_id: str, book: ContactsAccount):
        from mail_mcp.carddav_client import CardDavClient

        entry = self._entries.get(client_id)
        if entry is None:
            return CardDavClient(book)
        client = entry.clients.get(book.account_id)
        if client is None:
            client = CardDavClient(book)
            entry.clients[book.account_id] = client
        return client

    def freshrss_for(self, client_id: str, feed: FeedAccount):
        from mail_mcp.freshrss_client import FreshRssClient

        entry = self._entries.get(client_id)
        if entry is None:
            return FreshRssClient(feed)
        client = entry.clients.get(feed.account_id)
        if client is None:
            client = FreshRssClient(feed)
            entry.clients[feed.account_id] = client
        return client

    def smb_for(self, client_id: str, share: ShareAccount):
        from mail_mcp.smb_client import SmbClient

        entry = self._entries.get(client_id)
        if entry is None:
            return SmbClient(share)
        client = entry.clients.get(share.account_id)
        if client is None:
            client = SmbClient(share)
            entry.clients[share.account_id] = client
        return client

    async def aclose(self) -> None:
        for entry in self._entries.values():
            await _close_clients(entry.clients)
        self._entries.clear()


async def _close_clients(clients: dict[str, Any]) -> None:
    for client in list(clients.values()):
        try:
            await client.close()
        except Exception:
            pass
    clients.clear()
