"""The languages of the web pages: English, French, Spanish, Japanese,
Vietnamese, Chinese (simplified and traditional), Portuguese (Brazil and
Portugal), Italian, Korean, Arabic, Hindi and Breton.

Every text of the pages is written in English in the code, inside
:func:`tr` (or :func:`trn` when it depends on a count); the English text is
its own key in the catalogs of the other languages, ``locales/<code>.json``.
A text missing from a catalog shows in English, and a test refuses a catalog
that lacks one.

The language of a request is chosen once, before the page is drawn, and kept
in :data:`LANGUAGE`: the person's own setting when they chose one, otherwise
the first language of their browser this gateway speaks (``Accept-Language``),
otherwise English. Numbers and months follow it too (:func:`num`,
:func:`month_year`), as the CLDR writes them; Arabic pages run right to left
(:data:`RIGHT_TO_LEFT`).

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
    "zh-Hans": "简体中文",
    "zh-Hant": "繁體中文",
    "pt-BR": "Português (Brasil)",
    "pt-PT": "Português (Portugal)",
    "it": "Italiano",
    "ko": "한국어",
    "ar": "العربية",
    "hi": "हिन्दी",
    "br": "Brezhoneg",
}
# The languages written right to left: their pages are mirrored.
RIGHT_TO_LEFT = frozenset({"ar"})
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


# The plural forms a catalog gives for each language (CLDR, whole numbers);
# "many", which French, Spanish, Italian and Portuguese use for exact
# millions only, falls back to "other".
PLURAL_FORMS = {
    "ja": ("other",),
    "vi": ("other",),
    "zh-Hans": ("other",),
    "zh-Hant": ("other",),
    "ko": ("other",),
    "ar": ("zero", "one", "two", "few", "many", "other"),
    "br": ("one", "two", "few", "other"),
}


def plural_forms(language: str) -> tuple[str, ...]:
    return PLURAL_FORMS.get(language, ("one", "other"))


def _plural_form(language: str, count: int) -> str:
    """The CLDR plural category of a whole number, in a language."""
    n = abs(count)
    if plural_forms(language) == ("other",):
        return "other"
    if language in ("fr", "pt-BR", "hi"):
        return "one" if n in (0, 1) else "other"
    if language == "ar":
        if n in (0, 1, 2):
            return ("zero", "one", "two")[n]
        if 3 <= n % 100 <= 10:
            return "few"
        return "many" if 11 <= n % 100 <= 99 else "other"
    if language == "br":
        if n % 10 == 1 and n % 100 not in (11, 71, 91):
            return "one"
        if n % 10 == 2 and n % 100 not in (12, 72, 92):
            return "two"
        if n % 10 in (3, 4, 9) and not (
            10 <= n % 100 <= 19 or 70 <= n % 100 <= 79 or 90 <= n % 100 <= 99
        ):
            return "few"
        return "many" if n and n % 1_000_000 == 0 else "other"
    return "one" if n == 1 else "other"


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
# no-break space, Portuguese of Portugal and Breton a no-break space; Spanish,
# Italian and Portuguese of Portugal group from five digits only; Hindi groups
# by lakh and crore (12,34,567). Arabic keeps Latin digits, its CLDR default.
_GROUP = {
    "en": ",", "fr": "\u202f", "es": ".", "ja": ",", "vi": ".",
    "zh-Hans": ",", "zh-Hant": ",", "pt-BR": ".", "pt-PT": "\u00a0", "it": ".",
    "ko": ",", "ar": ",", "hi": ",", "br": "\u00a0",
}
_DECIMAL = {
    "en": ".", "fr": ",", "es": ",", "ja": ".", "vi": ",",
    "zh-Hans": ".", "zh-Hant": ".", "pt-BR": ",", "pt-PT": ",", "it": ",",
    "ko": ".", "ar": ".", "hi": ".", "br": ",",
}
_GROUPED_FROM_FIVE = frozenset({"es", "it", "pt-PT"})


def num(value: int | float | None, digits: int = 0) -> str:
    """A number as the language of the request writes it."""
    if value is None:
        return ""
    language = LANGUAGE.get()
    if language not in _GROUP:
        language = DEFAULT
    text = f"{abs(value):,.{digits}f}" if digits else f"{round(abs(value)):,}"
    whole, _, fraction = text.partition(".")
    if language in _GROUPED_FROM_FIVE and len(whole.replace(",", "")) <= 4:
        whole = whole.replace(",", "")
    elif language == "hi" and len(whole.replace(",", "")) > 5:
        digits_only = whole.replace(",", "")
        head, tail = digits_only[:-3], digits_only[-3:]
        pairs = [head[max(0, i - 2):i] for i in range(len(head), 0, -2)][::-1]
        whole = ",".join([*pairs, tail])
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
    "pt": ("janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto",
           "setembro", "outubro", "novembro", "dezembro"),
    "it": ("gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto",
           "settembre", "ottobre", "novembre", "dicembre"),
    "ar": ("يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس",
           "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر"),
    "hi": ("जनवरी", "फ़रवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई", "अगस्त",
           "सितंबर", "अक्टूबर", "नवंबर", "दिसंबर"),
    "br": ("Genver", "C\u02bchwevrer", "Meurzh", "Ebrel", "Mae", "Mezheven", "Gouere", "Eost",
           "Gwengolo", "Here", "Du", "Kerzu"),
}
_SHORT_MONTHS = {
    "en": ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"),
    "fr": ("janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.",
           "nov.", "déc."),
    "es": ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sept", "oct", "nov",
           "dic"),
    "pt": ("jan.", "fev.", "mar.", "abr.", "mai.", "jun.", "jul.", "ago.", "set.", "out.",
           "nov.", "dez."),
    "it": ("gen", "feb", "mar", "apr", "mag", "giu", "lug", "ago", "set", "ott", "nov", "dic"),
    "ar": _MONTHS["ar"],  # no shorter names in Arabic
    "hi": ("जन॰", "फ़र॰", "मार्च", "अप्रैल", "मई", "जून", "जुल॰", "अग॰", "सित॰", "अक्टू॰",
           "नव॰", "दिस॰"),
    "br": ("Gen.", "C\u02bchwe.", "Meur.", "Ebr.", "Mae", "Mezh.", "Goue.", "Eost", "Gwen.", "Here",
           "Du", "Kzu."),
}
_WEEKDAYS = {
    "en": ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"),
    "fr": ("lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim."),
    "es": ("lun", "mar", "mié", "jue", "vie", "sáb", "dom"),
    "ja": ("月", "火", "水", "木", "金", "土", "日"),
    "vi": ("T2", "T3", "T4", "T5", "T6", "T7", "CN"),
    "zh-Hans": ("周一", "周二", "周三", "周四", "周五", "周六", "周日"),
    "zh-Hant": ("週一", "週二", "週三", "週四", "週五", "週六", "週日"),
    "pt-BR": ("seg.", "ter.", "qua.", "qui.", "sex.", "sáb.", "dom."),
    "pt-PT": ("seg.", "ter.", "qua.", "qui.", "sex.", "sáb.", "dom."),
    "it": ("lun", "mar", "mer", "gio", "ven", "sab", "dom"),
    "ko": ("월", "화", "수", "목", "금", "토", "일"),
    "ar": ("إثنين", "ثلاثاء", "أربعاء", "خميس", "جمعة", "سبت", "أحد"),
    "hi": ("सोम", "मंगल", "बुध", "गुरु", "शुक्र", "शनि", "रवि"),
    "br": ("Lun", "Meu.", "Mer.", "Yaou", "Gwe.", "Sad.", "Sul"),
}
# Month names shared by the two Portuguese.
_NAMES = {"pt-BR": "pt", "pt-PT": "pt"}


def _language() -> str:
    language = LANGUAGE.get()
    return language if language in LANGUAGES else DEFAULT


def pct(share: float | None, digits: int = 0) -> str:
    """A share of 1 as a percentage, as the language of the request writes
    it (CLDR: French and Spanish put a narrow space before the sign, Breton a
    no-break space; Arabic keeps the sign left to right)."""
    if share is None:
        return ""
    value = num(share * 100, digits)
    language = _language()
    if language in ("fr", "es"):
        return f"{value}\u202f%"
    if language == "br":
        return f"{value}\u00a0%"
    if language == "ar":
        return f"{value}\u200e%\u200e"
    return f"{value}%"


_HAN = frozenset({"ja", "zh-Hans", "zh-Hant"})


def month_year(month: int, year: int) -> str:
    """"March 2026", in the language of the request."""
    language = _language()
    if language in _HAN:
        return f"{year}年{month}月"
    if language == "ko":
        return f"{year}년 {month}월"
    if language == "vi":
        return f"tháng {month} năm {year}"
    name = _MONTHS[_NAMES.get(language, language)][month - 1]
    if language in ("es", "pt-BR", "pt-PT"):
        return f"{name} de {year}"
    return f"{name} {year}"


def short_month(month: int) -> str:
    """"Mar", in the language of the request."""
    language = _language()
    if language in _HAN:
        return f"{month}月"
    if language == "ko":
        return f"{month}월"
    if language == "vi":
        return f"Th{month}"
    return _SHORT_MONTHS[_NAMES.get(language, language)][month - 1]


def day_month(day: int, month: int) -> str:
    """"3 Mar", in the language of the request."""
    language = _language()
    if language in _HAN:
        return f"{month}月{day}日"
    if language == "ko":
        return f"{month}월 {day}일"
    if language == "vi":
        return f"{day}/{month}"
    if language in ("pt-BR", "pt-PT"):
        return f"{day} de {short_month(month)}"
    return f"{day} {short_month(month)}"


def weekdays() -> tuple[str, ...]:
    """The days of the week, Monday first, short, in the language of the request."""
    return _WEEKDAYS[_language()]


def day_month_year(day: int, month: int, year: int) -> str:
    """"3 Mar 2026", in the language of the request."""
    language = _language()
    if language in _HAN:
        return f"{year}年{month}月{day}日"
    if language == "ko":
        return f"{year}년 {month}월 {day}일"
    if language == "vi":
        return f"{day}/{month}/{year}"
    if language in ("pt-BR", "pt-PT"):
        return f"{day_month(day, month)} de {year}"
    return f"{day_month(day, month)} {year}"


def full_date(day: int, month: int, year: int, weekday: int) -> str:
    """"Tue 3 Mar 2026", in the language of the request (``weekday``: 0 is Monday)."""
    language = _language()
    name = _WEEKDAYS[language][weekday]
    if language == "ja":
        return f"{year}年{month}月{day}日({name})"
    if language in _HAN:
        return f"{year}年{month}月{day}日 {name}"
    if language == "ko":
        return f"{year}년 {month}월 {day}일 ({name})"
    if language == "vi":
        return f"{name} {day}/{month}/{year}"
    if language in ("pt-BR", "pt-PT"):
        return f"{name} {day_month(day, month)} de {year}"
    return f"{name} {day_month(day, month)} {year}"


# ---------------------------------------------------------------------------
# Choosing the language
# ---------------------------------------------------------------------------


_TRADITIONAL_REGIONS = frozenset({"tw", "hk", "mo"})


def _speaks(tag: str) -> str | None:
    """The language of this gateway a BCP 47 tag asks for, if any: zh-TW,
    zh-HK and zh-Hant ask for traditional Chinese, other Chinese for
    simplified; pt and pt-BR for the Portuguese of Brazil (the CLDR's
    Portuguese), other Portuguese (pt-PT, pt-AO...) for that of Portugal."""
    parts = tag.strip().lower().replace("_", "-").split("-")
    language, rest = parts[0], parts[1:]
    if language == "zh":
        if "hant" in rest or (_TRADITIONAL_REGIONS & set(rest) and "hans" not in rest):
            return "zh-Hant"
        return "zh-Hans"
    if language == "pt":
        return "pt-BR" if not rest or "br" in rest else "pt-PT"
    return language if language in LANGUAGES else None


def negotiate(header: str | None) -> str:
    """The language of an ``Accept-Language`` header this gateway speaks,
    the one the browser prefers most; English when it names none."""
    best, best_q = DEFAULT, -1.0
    for position, part in enumerate((header or "").split(",")):
        tag, _, params = part.strip().partition(";")
        code = _speaks(tag)
        if code is None:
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
        forms = list(plural_forms(language))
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
