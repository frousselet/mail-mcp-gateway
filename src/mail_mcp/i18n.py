"""The languages of the web pages: English, French, Spanish, Japanese and
Vietnamese.

Every text of the pages is written in English in the code, inside
:func:`tr` (or :func:`trn` when it depends on a count); the English text is
its own key in the catalogs of the other languages, ``locales/<code>.json``.
A text missing from a catalog shows in English, and a test refuses a catalog
that lacks one.

The language of a request is chosen once, before the page is drawn, and kept
in :data:`LANGUAGE`: the person's own setting when they chose one, otherwise
the first language of their browser this gateway speaks (``Accept-Language``),
otherwise English. Numbers and months follow it too (:func:`num`,
:func:`month_year`).

What the agent reads (tool descriptions and results, over MCP) stays in
English: it is not shown to people as such, and the agents read English best.

``python -m mail_mcp.i18n`` lists the texts of the code that a catalog lacks
(or no longer needs), for each language.
"""

from __future__ import annotations

import ast
import contextvars
import functools
import json
import re
import sys
from pathlib import Path
from typing import Any

DEFAULT = "en"
# Each language in its own name, as the setting lists them.
LANGUAGES = {
    "en": "English",
    "fr": "Français",
    "es": "Español",
    "ja": "日本語",
    "vi": "Tiếng Việt",
}
AUTOMATIC = "auto"  # the setting that follows the browser
# A language for checks only: every text it draws is wrapped in ⟦ ⟧, so that
# a page can be searched for text that escaped translation.
PSEUDO = "x-pseudo"

LANGUAGE: contextvars.ContextVar[str] = contextvars.ContextVar("language", default=DEFAULT)

LOCALES = Path(__file__).parent / "locales"
SOURCES = Path(__file__).parent

_PLACEHOLDER_RE = re.compile(r"\{(\w+)\}")


@functools.cache
def catalog(language: str) -> dict[str, Any]:
    """The texts of a language, by their English text (empty for English)."""
    if language not in LANGUAGES or language == DEFAULT:
        return {}
    path = LOCALES / f"{language}.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def current() -> str:
    return LANGUAGE.get()


def _plural_form(language: str, count: int) -> str:
    """The CLDR plural category of a whole number, in a language."""
    if language in ("ja", "vi"):
        return "other"
    if language == "fr":
        return "one" if count in (0, 1) else "other"
    return "one" if count == 1 else "other"


def _fill(text: str, values: dict[str, Any]) -> str:
    if not values:
        return text
    return _PLACEHOLDER_RE.sub(
        lambda m: str(values[m.group(1)]) if m.group(1) in values else m.group(0), text
    )


def tr(text: str, /, **values: Any) -> str:
    """``text`` in the language of the request, its ``{placeholders}`` filled
    with ``values`` as they are (escape them before when they come from
    outside and the result goes into a page unescaped)."""
    language = LANGUAGE.get()
    if language == PSEUDO:
        return "⟦" + _fill(text, values) + "⟧"
    found = catalog(language).get(text) if language != DEFAULT else None
    return _fill(found if isinstance(found, str) and found else text, values)


def trn(one: str, other: str, count: int, /, **values: Any) -> str:
    """The form of a text for ``count`` (given as ``{count}``, written with
    :func:`num`), in the language of the request. ``one`` is the key."""
    language = LANGUAGE.get()
    values.setdefault("count", num(count))
    if language == PSEUDO:
        return "⟦" + _fill(one if count == 1 else other, values) + "⟧"
    english = one if count == 1 else other
    if language == DEFAULT:
        return _fill(english, values)
    entry = catalog(language).get(one)
    if isinstance(entry, dict):
        form = entry.get(_plural_form(language, count)) or entry.get("other")
        if form:
            return _fill(form, values)
    return _fill(english, values)


# ---------------------------------------------------------------------------
# Numbers and dates
# ---------------------------------------------------------------------------

# Separators of thousands and of decimals (CLDR): French puts a narrow
# no-break space, Spanish groups from five digits only.
_GROUP = {"en": ",", "fr": "\u202f", "es": ".", "ja": ",", "vi": "."}
_DECIMAL = {"en": ".", "fr": ",", "es": ",", "ja": ".", "vi": ","}


def num(value: int | float | None, digits: int = 0) -> str:
    """A number as the language of the request writes it."""
    if value is None:
        return ""
    language = LANGUAGE.get()
    if language not in _GROUP:
        language = DEFAULT
    text = f"{abs(value):,.{digits}f}" if digits else f"{round(abs(value)):,}"
    whole, _, fraction = text.partition(".")
    if language == "es" and len(whole.replace(",", "")) <= 4:
        whole = whole.replace(",", "")
    whole = whole.replace(",", _GROUP[language])
    sign = "-" if value < 0 and text.strip("0.,") else ""
    return sign + whole + (_DECIMAL[language] + fraction if fraction else "")


_MONTHS = {
    "en": ("January", "February", "March", "April", "May", "June", "July", "August",
           "September", "October", "November", "December"),
    "fr": ("janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août",
           "septembre", "octobre", "novembre", "décembre"),
    "es": ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
           "septiembre", "octubre", "noviembre", "diciembre"),
}
_SHORT_MONTHS = {
    "en": ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"),
    "fr": ("janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.",
           "nov.", "déc."),
    "es": ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sept", "oct", "nov",
           "dic"),
}
_WEEKDAYS = {
    "en": ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"),
    "fr": ("lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim."),
    "es": ("lun", "mar", "mié", "jue", "vie", "sáb", "dom"),
    "ja": ("月", "火", "水", "木", "金", "土", "日"),
    "vi": ("T2", "T3", "T4", "T5", "T6", "T7", "CN"),
}


def _language() -> str:
    language = LANGUAGE.get()
    return language if language in LANGUAGES else DEFAULT


def pct(share: float | None, digits: int = 0) -> str:
    """A share of 1 as a percentage, as the language of the request writes
    it (French and Spanish put a narrow space before the sign)."""
    if share is None:
        return ""
    value = num(share * 100, digits)
    return f"{value}\u202f%" if _language() in ("fr", "es") else f"{value}%"


def month_year(month: int, year: int) -> str:
    """"March 2026", in the language of the request."""
    language = _language()
    if language == "ja":
        return f"{year}年{month}月"
    if language == "vi":
        return f"tháng {month} năm {year}"
    name = _MONTHS[language][month - 1]
    return f"{name} de {year}" if language == "es" else f"{name} {year}"


def short_month(month: int) -> str:
    """"Mar", in the language of the request."""
    language = _language()
    if language == "ja":
        return f"{month}月"
    if language == "vi":
        return f"Th{month}"
    return _SHORT_MONTHS[language][month - 1]


def day_month(day: int, month: int) -> str:
    """"3 Mar", in the language of the request."""
    language = _language()
    if language == "ja":
        return f"{month}月{day}日"
    if language == "vi":
        return f"{day}/{month}"
    return f"{day} {short_month(month)}"


def weekdays() -> tuple[str, ...]:
    """The days of the week, Monday first, short, in the language of the request."""
    return _WEEKDAYS[_language()]


# ---------------------------------------------------------------------------
# Choosing the language
# ---------------------------------------------------------------------------


def negotiate(header: str | None) -> str:
    """The language of an ``Accept-Language`` header this gateway speaks,
    the one the browser prefers most; English when it names none."""
    best, best_q = DEFAULT, -1.0
    for position, part in enumerate((header or "").split(",")):
        tag, _, params = part.strip().partition(";")
        code = tag.strip().lower().split("-")[0]
        if code not in LANGUAGES:
            continue
        q = 1.0
        for param in params.split(";"):
            key, _, value = param.strip().partition("=")
            if key == "q":
                try:
                    q = float(value)
                except ValueError:
                    q = 0.0
        if q > best_q or (q == best_q and position == 0):
            best, best_q = code, q
    return best if best_q > 0 else DEFAULT


def choose(setting: str | None, header: str | None) -> str:
    """The language of a request: the person's setting unless it follows the
    browser, then the browser's."""
    if setting and setting in LANGUAGES:
        return setting
    return negotiate(header)


# ---------------------------------------------------------------------------
# The texts of the code
# ---------------------------------------------------------------------------


def _string(node: ast.AST) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def texts(sources: Path = SOURCES) -> dict[str, str | None]:
    """Every text the code passes to :func:`tr` and :func:`trn`: the key, and
    for :func:`trn` its English plural (None for :func:`tr`)."""
    found: dict[str, str | None] = {}
    for path in sorted(sources.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else (
                func.attr if isinstance(func, ast.Attribute) else ""
            )
            if name == "tr" and node.args:
                text = _string(node.args[0])
                if text is not None:
                    found.setdefault(text, None)
            elif name == "trn" and len(node.args) >= 2:
                one, other = _string(node.args[0]), _string(node.args[1])
                if one is not None and other is not None:
                    found[one] = other
            elif name == "N_" and node.args:  # texts translated later, by key
                text = _string(node.args[0])
                if text is not None:
                    found.setdefault(text, None)
    return found


def N_(text: str) -> str:
    """Marks a text for translation where it is written; :func:`tr` translates
    it where it is shown."""
    return text


def placeholders(text: str) -> set[str]:
    return set(_PLACEHOLDER_RE.findall(text))


def problems(language: str, sources: Path = SOURCES) -> list[str]:
    """What the catalog of a language lacks or holds wrongly."""
    wanted = texts(sources)
    held = catalog(language)
    out = []
    for key, plural in wanted.items():
        entry = held.get(key)
        if entry is None or entry == "" or entry == {}:
            out.append(f"missing: {key!r}")
            continue
        if plural is None:
            if not isinstance(entry, str):
                out.append(f"not a plain text: {key!r}")
            elif placeholders(entry) != placeholders(key):
                out.append(f"placeholders differ: {key!r} -> {entry!r}")
            continue
        forms = {"ja": ["other"], "vi": ["other"]}.get(language, ["one", "other"])
        if not isinstance(entry, dict) or any(not entry.get(form) for form in forms):
            out.append(f"plural forms {forms} wanted: {key!r}")
            continue
        names = placeholders(key) | placeholders(plural)
        for form in forms:
            if placeholders(entry[form]) - names:
                out.append(f"unknown placeholder in {form}: {key!r} -> {entry[form]!r}")
            if "count" in placeholders(plural) and "count" not in placeholders(entry[form]) \
                    and form == "other":
                out.append(f"{{count}} missing in {form}: {key!r} -> {entry[form]!r}")
    for key in held:
        if key not in wanted:
            out.append(f"no longer used: {key!r}")
    return out


def main() -> None:
    languages = sys.argv[1:] or [code for code in LANGUAGES if code != DEFAULT]
    total = 0
    for language in languages:
        for problem in problems(language):
            print(f"{language}: {problem}")
            total += 1
    print(f"{len(texts())} texts, {total} problem(s)")
    sys.exit(1 if total else 0)


if __name__ == "__main__":
    main()
