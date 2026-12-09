"""Address book accounts (CardDAV) and the contacts read from them.

An *address book account* is one CardDAV login: a server, a username and a
password. Like mailboxes and calendars, it belongs to a connection, so the
agent of one connector finds the people of that connector's owner.

Apple iCloud is the first case: the app-specific password that unlocks iCloud
Mail over IMAP unlocks iCloud Contacts over CardDAV, at contacts.icloud.com.
Fastmail, Nextcloud, Infomaniak and any other CardDAV server work the same way.

The vCard reader below keeps what an agent needs to reach someone (names,
addresses, numbers, organisation, birthday, notes) and leaves the photo out.
It reads vCard 3.0 and 4.0 as CardDAV servers serve them (RFC 2426, RFC 6350):
folded lines, escaped values, ``TYPE`` parameters and Apple's ``itemN.`` groups
with their ``X-ABLabel``.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from mail_mcp.i18n import tr

_ADDRESS_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# Servers that need no URL: discovery starts from this well-known host.
CARDDAV_PRESETS: dict[str, str] = {
    "icloud.com": "https://contacts.icloud.com",
    "me.com": "https://contacts.icloud.com",
    "mac.com": "https://contacts.icloud.com",
    "fastmail.com": "https://carddav.fastmail.com",
}


class ContactsConfigError(ValueError):
    """Raised when an address book account is incomplete or inconsistent."""


@dataclass
class ContactsAccount:
    """Everything needed to read one person's address books."""

    address: str  # the account identity, usually an email address
    account_id: str = ""
    label: str = ""

    url: str = ""  # CardDAV entry point; discovered when left empty
    username: str = ""
    secret: str = ""
    # A mailbox of the same connection whose password this account uses, by
    # id, as for calendars: the store then keeps no password of its own.
    password_from: str = ""

    verify_ssl: bool = True
    timeout: float = 30.0
    created_at: int = 0
    discovered_home: str = ""  # addressbook-home-set, cached after discovery

    def __post_init__(self) -> None:
        self.address = self.address.strip()
        self.username = (self.username or self.address).strip()
        self.label = self.label.strip() or self.address
        self.url = self.url.strip().rstrip("/")

    def validate(self) -> None:
        """Raise :class:`ContactsConfigError` if the account cannot be used."""
        if not self.address:
            raise ContactsConfigError(tr("An account identity (email address) is required."))
        if not _ADDRESS_RE.match(self.address) and not self.url:
            raise ContactsConfigError(
                tr(
                    "{address} is not an email address, so a CardDAV URL is required.",
                    address=repr(self.address),
                )
            )
        if not self.secret:
            raise ContactsConfigError(
                tr("A password is required (an app-specific password on iCloud).")
            )
        url = self.entry_point()
        if not url:
            raise ContactsConfigError(
                tr("No CardDAV server known for this domain. Enter the server URL.")
            )
        if not url.startswith("https://"):
            # The password travels in every request (HTTP Basic).
            host = (urlsplit(url).hostname or "").lower()
            local = host in ("localhost", "127.0.0.1", "::1")
            if not (url.startswith("http://") and local):
                raise ContactsConfigError(
                    tr("The CardDAV URL must start with https:// (plain http is only "
                    "accepted for a server on localhost).")
                )

    def entry_point(self) -> str:
        """Where discovery starts: the given URL, or the provider's known host."""
        if self.url:
            return self.url
        domain = self.address.rpartition("@")[2].lower()
        return CARDDAV_PRESETS.get(domain, "")

    def matches(self, selector: str) -> bool:
        wanted = selector.strip().lower()
        return wanted in {self.account_id.lower(), self.address.lower(), self.label.lower()} - {""}

    # --- serialisation (secrets handled by the store) ---

    def to_record(self) -> dict[str, Any]:
        return {
            key: value
            for key, value in self.__dict__.items()
            if not key.startswith("_") and key != "secret"
        }

    @classmethod
    def from_record(cls, record: dict[str, Any], secret: str = "") -> ContactsAccount:
        known = set(cls.__dataclass_fields__)
        kwargs = {k: v for k, v in record.items() if k in known}
        kwargs["secret"] = secret
        return cls(**kwargs)

    def public_dict(self) -> dict[str, Any]:
        return {
            "account_id": self.account_id,
            "address": self.address,
            "label": self.label,
            "url": self.entry_point(),
        }


@dataclass
class ContactsSet:
    """The address book accounts served by one connection."""

    accounts: list[ContactsAccount] = field(default_factory=list)

    def __len__(self) -> int:
        return len(self.accounts)

    def __iter__(self):
        return iter(self.accounts)

    def resolve(self, selector: str | None = None) -> list[ContactsAccount]:
        """Every account, or the one ``selector`` names (address, label or id)."""
        if not self.accounts:
            raise ContactsConfigError(
                "This connection has no address book yet. Add one in the web UI first."
            )
        if not selector:
            return list(self.accounts)
        for account in self.accounts:
            if account.matches(selector):
                return [account]
        known = ", ".join(a.address for a in self.accounts)
        raise ContactsConfigError(
            f"No address book account matches {selector!r}. Available: {known}."
        )


# ---------------------------------------------------------------------------
# vCard
# ---------------------------------------------------------------------------


@dataclass
class Entry:
    """One email address, phone number, postal address or link, with its kind."""

    value: str
    kind: str = ""  # "home", "work", "mobile", Apple's own label...


@dataclass
class Contact:
    uid: str
    name: str
    href: str = ""
    etag: str = ""
    book: str = ""  # display name of the address book it came from
    given: str = ""
    family: str = ""
    nickname: str = ""
    organisation: str = ""
    title: str = ""
    emails: list[Entry] = field(default_factory=list)
    phones: list[Entry] = field(default_factory=list)
    addresses: list[Entry] = field(default_factory=list)
    urls: list[Entry] = field(default_factory=list)
    birthday: str = ""
    anniversary: str = ""
    note: str = ""
    related: list[Entry] = field(default_factory=list)
    group: bool = False  # an Apple group card, not a person
    _haystack: str = field(default="", repr=False)
    _digits: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        words = [
            self.name, self.given, self.family, self.nickname, self.organisation,
            self.title, *(entry.value for entry in self.emails),
            *(entry.value for entry in self.addresses),
        ]
        self._haystack = fold(" ".join(words))
        self._digits = " ".join(_digits(entry.value) for entry in self.phones)

    def matches(self, terms: list[str]) -> bool:
        """Every term in a name, an email or postal address, the organisation, or a
        phone number.

        A number matches whatever its format: the last nine digits are
        compared, so "06 12 34 56 78" finds "+33 6 12 34 56 78".
        """
        for term in terms:
            if term in self._haystack:
                continue
            digits = _digits(term)
            if len(digits) >= 4 and _PHONE_RE.match(term):
                needle = digits[-9:]
                if any(needle in number for number in self._digits.split()):
                    continue
            return False
        return True


_PHONE_RE = re.compile(r"^[+\d\s().-]+$")
_LINE_RE = re.compile(
    r"^(?:(?P<group>[A-Za-z0-9-]+)\.)?(?P<name>[A-Za-z0-9-]+)(?P<params>(?:;[^:]*)?):(?P<value>.*)$"
)
_APPLE_LABEL_RE = re.compile(r"^_\$!<(.*)>!\$_$")
_KIND_WORDS = {"home", "work", "cell", "mobile", "fax", "voice", "pager", "iphone", "main",
               "other", "internet", "pref", "text"}


def fold(text: str) -> str:
    """Lower case without accents, for matching."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def _digits(value: str) -> str:
    return "".join(c for c in value if c.isdigit())


def _unescape(value: str) -> str:
    out: list[str] = []
    escaped = False
    for character in value:
        if escaped:
            out.append("\n" if character in "nN" else character)
            escaped = False
        elif character == "\\":
            escaped = True
        else:
            out.append(character)
    return "".join(out)


def _split(value: str, separator: str) -> list[str]:
    """Split on a separator that is not escaped, then unescape each part."""
    parts, current, escaped = [], [], False
    for character in value:
        if escaped:
            current.append("\\" + character)
            escaped = False
        elif character == "\\":
            escaped = True
        elif character == separator:
            parts.append(_unescape("".join(current)))
            current = []
        else:
            current.append(character)
    parts.append(_unescape("".join(current)))
    return parts


def _kind(params: str) -> str:
    kinds: list[str] = []
    for param in params.split(";"):
        key, _, raw = param.partition("=")
        key = key.strip().upper()
        values = raw if key == "TYPE" else (key if not raw else "")
        for value in values.replace('"', "").split(","):
            value = value.strip().lower()
            if value in _KIND_WORDS and value not in ("internet", "pref", "voice", "text"):
                kinds.append("mobile" if value in ("cell", "iphone") else value)
    return ", ".join(dict.fromkeys(kinds))


def unfold(text: str) -> list[str]:
    """The logical lines of a vCard (RFC 6350 §3.2)."""
    lines: list[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]
        elif raw:
            lines.append(raw)
    return lines


def parse_vcard(text: str, *, href: str = "", etag: str = "", book: str = "") -> Contact | None:
    """The first vCard in ``text``, or None if there is none."""
    labels: dict[str, str] = {}
    props: list[tuple[str, str, str, str]] = []  # group, NAME, params, value
    inside = False
    for line in unfold(text):
        match = _LINE_RE.match(line)
        if not match:
            continue
        name = match["name"].upper()
        value = match["value"]
        if name == "BEGIN" and value.strip().upper() == "VCARD":
            inside = True
            continue
        if name == "END" and value.strip().upper() == "VCARD":
            break
        if not inside or name == "PHOTO":
            continue
        group = (match["group"] or "").lower()
        if name == "X-ABLABEL" and group:
            label = _unescape(value).strip()
            apple = _APPLE_LABEL_RE.match(label)
            labels[group] = (apple[1] if apple else label).lower()
            continue
        props.append((group, name, match["params"] or "", value))
    if not inside:
        return None

    contact: dict[str, Any] = {
        "uid": "", "name": "", "emails": [], "phones": [], "addresses": [], "urls": [],
        "related": [],
    }

    def kind_of(group: str, params: str) -> str:
        return labels.get(group) or _kind(params)

    for group, name, params, value in props:
        if name == "UID":
            contact["uid"] = _unescape(value).strip()
        elif name == "FN":
            contact["name"] = _unescape(value).strip()
        elif name == "N":
            parts = _split(value, ";") + [""] * 5
            contact["family"], contact["given"] = parts[0].strip(), parts[1].strip()
        elif name == "NICKNAME":
            contact["nickname"] = _unescape(value).strip()
        elif name == "ORG":
            contact["organisation"] = ", ".join(p.strip() for p in _split(value, ";") if p.strip())
        elif name == "TITLE":
            contact["title"] = _unescape(value).strip()
        elif name == "EMAIL":
            contact["emails"].append(Entry(_unescape(value).strip(), kind_of(group, params)))
        elif name == "TEL":
            number = _unescape(value).strip()
            if number.lower().startswith("tel:"):
                number = number[4:]
            contact["phones"].append(Entry(number, kind_of(group, params)))
        elif name == "ADR":
            parts = [p.strip() for p in _split(value, ";")]
            # PO box, extended, street, locality, region, postal code, country
            text = ", ".join(p.replace("\n", ", ") for p in parts if p)
            if text:
                contact["addresses"].append(Entry(text, kind_of(group, params)))
        elif name == "URL":
            contact["urls"].append(Entry(_unescape(value).strip(), kind_of(group, params)))
        elif name == "BDAY":
            contact["birthday"] = _unescape(value).strip()
        elif name == "ANNIVERSARY" or (name == "X-ABDATE" and labels.get(group) == "anniversary"):
            contact["anniversary"] = _unescape(value).strip()
        elif name == "NOTE":
            contact["note"] = _unescape(value).strip()
        elif name in ("RELATED", "X-ABRELATEDNAMES"):
            contact["related"].append(Entry(_unescape(value).strip(), kind_of(group, params)))
        elif name in ("KIND", "X-ADDRESSBOOKSERVER-KIND") and value.strip().lower() == "group":
            contact["group"] = True

    if not contact["name"]:
        given = contact.get("given", "")
        family = contact.get("family", "")
        contact["name"] = (
            " ".join(part for part in (given, family) if part)
            or contact.get("organisation", "")
            or (contact["emails"][0].value if contact["emails"] else "")
        )
    if not contact["uid"]:
        contact["uid"] = href.rstrip("/").rpartition("/")[2].removesuffix(".vcf") or href
    return Contact(href=href, etag=etag, book=book, **contact)


def search_terms(query: str) -> list[str]:
    """The words of a query, folded; quoted phrases and phone numbers stay whole."""
    query = query.strip()
    if _PHONE_RE.match(query) and len(_digits(query)) >= 4:
        return [query]
    terms = [m[1] if m[1] is not None else m[2] for m in re.finditer(r'"([^"]*)"|(\S+)', query)]
    return [fold(term).strip() for term in terms if term and term.strip()]
