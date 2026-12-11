"""The languages of the pages: the catalogs, the choice of language, and the
numbers and words that follow it."""

from __future__ import annotations

import html
import json

import httpx
import pytest
from asgi_lifespan import LifespanManager
from conftest import FormClient

from mail_mcp import i18n, server, web
from mail_mcp.activity import ActivityLog
from mail_mcp.store import ConnectionStore, MailboxRegistry

REAL_UID = web._uid  # captured at import, before a fixture stands in for it

FRENCH = "fr-FR,fr;q=0.9,en;q=0.8"


@pytest.fixture
def speak():
    """Draw in a language for the length of a test."""
    tokens = []

    def use(language: str) -> None:
        tokens.append(i18n.LANGUAGE.set(language))

    yield use
    for token in reversed(tokens):
        i18n.LANGUAGE.reset(token)


# --- the catalogs -------------------------------------------------------------


OTHERS = [code for code in i18n.LANGUAGES if code != i18n.DEFAULT]


@pytest.mark.parametrize("language", OTHERS)
def test_every_text_of_the_pages_is_translated(language):
    assert i18n.problems(language) == []


def test_the_catalogs_hold_nothing_but_texts():
    for language in OTHERS:
        path = i18n.LOCALES / f"{language}.json"
        for key, entry in json.loads(path.read_text(encoding="utf-8")).items():
            forms = entry.values() if isinstance(entry, dict) else [entry]
            for form in forms:
                assert isinstance(form, str) and form.strip(), (language, key)
                assert "\u2014" not in form, (language, key)  # no em dash


def test_french_spaces_its_punctuation():
    catalog = i18n.catalog("fr")
    assert catalog["Sign out?"] == "Se déconnecter\u202f?"
    assert "\u00a0:" in catalog["Last round failed: {error}"]
    for key, entry in catalog.items():
        for form in entry.values() if isinstance(entry, dict) else [entry]:
            assert " :" not in form and " ?" not in form and " !" not in form, key


def test_a_problem_shows_when_a_catalog_lacks_a_text(tmp_path):
    source = tmp_path / "page.py"
    source.write_text('tr("A text nobody translated")\ntrn("{count} cat", "{count} cats", 2)\n')
    found = i18n.problems("fr", tmp_path)
    assert "missing: 'A text nobody translated'" in found
    assert "missing: '{count} cat'" in found


# --- choosing the language ------------------------------------------------------


@pytest.mark.parametrize(
    ("header", "language"),
    [
        (FRENCH, "fr"),
        ("es-419,es;q=0.9", "es"),
        ("ja", "ja"),
        ("vi-VN,vi;q=0.9,en-US;q=0.8", "vi"),
        ("de-DE,de;q=0.9,ja;q=0.5", "ja"),  # the first one this gateway speaks
        ("en-GB;q=0.4,fr;q=0.8", "fr"),  # by preference, not by position
        ("de-DE", "en"),
        ("fr;q=0", "en"),
        ("", "en"),
        (None, "en"),
        ("*", "en"),
        ("zh-CN,zh;q=0.9", "zh-Hans"),
        ("zh", "zh-Hans"),
        ("zh-TW", "zh-Hant"),
        ("zh-HK", "zh-Hant"),
        ("zh-Hant-TW", "zh-Hant"),
        ("pt", "pt-BR"),
        ("pt-BR", "pt-BR"),
        ("pt-PT,pt;q=0.9", "pt-PT"),
        ("pt-AO", "pt-PT"),
        ("it-IT", "it"),
        ("ko-KR", "ko"),
        ("ar-MA", "ar"),
        ("hi-IN", "hi"),
        ("br-FR,fr;q=0.8", "br"),
    ],
)
def test_the_browser_language_is_followed(header, language):
    assert i18n.negotiate(header) == language


def test_the_persons_setting_wins_over_the_browser():
    assert i18n.choose("ja", FRENCH) == "ja"
    assert i18n.choose(None, FRENCH) == "fr"
    assert i18n.choose("klingon", FRENCH) == "fr"


# --- texts, plurals, numbers ------------------------------------------------------


def test_a_text_is_drawn_in_the_language_of_the_request(speak):
    assert i18n.tr("Sign out") == "Sign out"
    speak("ja")
    assert i18n.tr("Sign out") == "サインアウト"
    assert i18n.tr("Week of {date}", date="2026-12-07") == "2026-12-07 の週"
    assert i18n.tr("A text that no catalog holds") == "A text that no catalog holds"


def test_plurals_follow_each_language(speak):
    def calls(count):
        return i18n.trn("{count} call", "{count} calls", count)

    assert [calls(0), calls(1), calls(2)] == ["0 calls", "1 call", "2 calls"]
    speak("fr")  # French treats 0 like 1
    assert [calls(0), calls(1), calls(2)] == ["0 appel", "1 appel", "2 appels"]
    speak("es")
    assert [calls(0), calls(1), calls(2)] == ["0 llamadas", "1 llamada", "2 llamadas"]
    speak("ja")  # one form only
    assert calls(1) == "1 回の呼び出し" and calls(5) == "5 回の呼び出し"


def test_plural_categories_follow_the_cldr():
    def form(language, counts):
        return [i18n._plural_form(language, count) for count in counts]

    # Arabic: zero, one, two, few (3 to 10 in each hundred), many (11 to 99).
    assert form("ar", [0, 1, 2, 3, 10, 11, 99, 100, 102, 103, 111]) == [
        "zero", "one", "two", "few", "few", "many", "many", "other", "other", "few", "many"]
    # Breton: 1, 21, 81 but not 11, 71, 91; 2, 22 but not 12; 3, 4, 9 but not 13, 79.
    assert form("br", [1, 21, 11, 71, 2, 22, 12, 3, 4, 9, 13, 79, 5]) == [
        "one", "one", "other", "other", "two", "two", "other", "few", "few", "few", "other",
        "other", "other"]
    # Portuguese of Brazil and Hindi count 0 with 1; Portugal and Italy do not.
    assert form("pt-BR", [0, 1, 2]) == form("hi", [0, 1, 2]) == ["one", "one", "other"]
    assert form("pt-PT", [0, 1, 2]) == form("it", [0, 1, 2]) == ["other", "one", "other"]
    assert form("zh-Hant", [1, 2]) == form("ko", [1, 2]) == ["other", "other"]


def test_numbers_follow_the_language(speak):
    assert i18n.num(1234567) == "1,234,567" and i18n.pct(0.125, 1) == "12.5%"
    speak("fr")
    assert i18n.num(1234567) == "1\u202f234\u202f567"
    assert i18n.num(3.5, 1) == "3,5" and i18n.pct(0.125, 1) == "12,5\u202f%"
    speak("es")  # groups from five digits only
    assert (i18n.num(1234), i18n.num(12345)) == ("1234", "12.345")
    speak("vi")
    assert i18n.num(-1234.5, 1) == "-1.234,5"
    speak("pt-PT")  # a no-break space, from five digits
    assert (i18n.num(1234), i18n.num(12345)) == ("1234", "12\u00a0345")
    speak("pt-BR")
    assert i18n.num(1234) == "1.234"
    speak("it")
    assert (i18n.num(1234), i18n.num(12345)) == ("1234", "12.345")
    speak("hi")  # lakh and crore
    assert i18n.num(1234567) == "12,34,567"
    speak("ar")  # Latin digits, the percent sign kept left to right
    assert i18n.num(1234567) == "1,234,567" and i18n.pct(0.125, 1) == "12.5\u200e%\u200e"
    speak("br")
    assert i18n.num(1234) == "1\u00a0234" and i18n.pct(0.125, 1) == "12,5\u00a0%"


def test_months_and_days_follow_the_language(speak):
    assert i18n.month_year(3, 2026) == "March 2026"
    speak("fr")
    assert (i18n.month_year(3, 2026), i18n.day_month(3, 2)) == ("mars 2026", "3 févr.")
    assert i18n.day_month_year(3, 2, 2026) == "3 févr. 2026"
    speak("es")
    assert i18n.month_year(3, 2026) == "marzo de 2026"
    speak("ja")
    assert (i18n.month_year(3, 2026), i18n.weekdays()[0]) == ("2026年3月", "月")
    speak("vi")
    assert i18n.month_year(3, 2026) == "tháng 3 năm 2026"
    speak("zh-Hans")
    assert (i18n.month_year(3, 2026), i18n.day_month(3, 2)) == ("2026年3月", "2月3日")
    assert i18n.day_month_year(3, 2, 2026) == "2026年2月3日"
    speak("ko")
    assert i18n.month_year(3, 2026) == "2026년 3월"
    speak("pt-PT")
    assert i18n.month_year(3, 2026) == "março de 2026"
    speak("it")
    assert i18n.month_year(3, 2026) == "marzo 2026"
    speak("br")
    assert i18n.month_year(2, 2026) == "C\u02bchwevrer 2026"


def test_the_pseudo_language_marks_every_text(speak):
    speak(i18n.PSEUDO)
    assert i18n.tr("Sign out") == "⟦Sign out⟧"
    assert i18n.trn("{count} call", "{count} calls", 3) == "⟦3 calls⟧"


# --- the pages ------------------------------------------------------------------


@pytest.fixture
async def gateway(store_path, tmp_path, monkeypatch):
    store = ConnectionStore(store_path)
    user = await store.create_user("ana@example.test")
    await store.add_credential(user, "cred-ana", "pk", 0)
    monkeypatch.setattr(server, "STORE", store)
    monkeypatch.setattr(server, "REGISTRY", MailboxRegistry(store))
    monkeypatch.setattr(server, "ACTIVITY", ActivityLog(str(tmp_path / "log.jsonl"), "1y"))

    def signed_in(request):  # the real check, on a session that names Ana
        request.session["uid"] = user
        return REAL_UID(request)

    monkeypatch.setattr(web, "_uid", signed_in)
    return store, user


@pytest.fixture
async def client(gateway):
    async with LifespanManager(web.build_app()) as manager, FormClient(
        transport=httpx.ASGITransport(app=manager.app),
        base_url="https://gateway.test",
        follow_redirects=False,
    ) as http:
        yield http


async def test_a_page_speaks_the_browser_language(client):
    page = await client.get("/account", headers={"Accept-Language": FRENCH})
    assert page.status_code == 200
    assert '<html lang="fr"' in page.text
    assert ">Langue<" in page.text and "Se déconnecter" in page.text
    # The page script gets its own texts in the same language.
    assert html.escape('"Copied.": "Copié."', quote=True) in page.text

    english = await client.get("/account")
    assert '<html lang="en"' in english.text and ">Language<" in english.text
    assert "data-i18n" not in english.text


async def test_the_persons_language_wins_over_the_browser(client, gateway):
    store, user = gateway
    saved = await client.post(
        "/account/language", data={"language": "ja"}, headers={"Accept-Language": FRENCH}
    )
    assert saved.status_code == 303
    assert saved.headers["location"] == "/account?notice=language_saved"
    assert store.get_user(user)["language"] == "ja"

    page = await client.get(saved.headers["location"], headers={"Accept-Language": FRENCH})
    assert '<html lang="ja"' in page.text
    assert "言語を保存しました。" in page.text
    assert '<option value="ja" lang="ja" selected>' in page.text

    await client.post("/account/language", data={"language": "auto"})
    assert "language" not in store.get_user(user)
    page = await client.get("/account", headers={"Accept-Language": FRENCH})
    assert '<html lang="fr"' in page.text
    assert '<option value="auto" lang="" selected>Langue du navigateur</option>' in page.text


async def test_an_unknown_language_is_not_kept(client, gateway):
    store, user = gateway
    await client.post("/account/language", data={"language": "ja"})
    await client.post("/account/language", data={"language": "klingon"})
    assert store.get_user(user)["language"] == "ja"


async def test_the_language_setting_needs_the_form_token(client, gateway):
    store, user = gateway
    refused = await client.post("/account/language", data={"language": "ja", "csrf": "forged"})
    assert refused.status_code == 403
    assert "language" not in store.get_user(user)


async def test_what_an_agent_reads_stays_in_english():
    seen = {}

    async def app(scope, receive, send):
        seen[scope["path"]] = i18n.current()

    guard = web.BrowserGuard(app)
    for path in ("/mcp", "/mcp/", "/token", "/connectors"):
        scope = {
            "type": "http",
            "method": "GET",
            "path": path,
            "headers": [(b"accept-language", b"ja,fr;q=0.8")],
        }
        await guard(scope, None, None)
    assert seen == {"/mcp": "en", "/mcp/": "en", "/token": "en", "/connectors": "ja"}


async def test_an_arabic_page_runs_right_to_left(client):
    page = await client.get("/account", headers={"Accept-Language": "ar-MA,ar;q=0.9"})
    assert '<html lang="ar" dir="rtl"' in page.text
    assert ">اللغة<" in page.text
    for header, lang in (("zh-TW", "zh-Hant"), ("pt-PT", "pt-PT"), ("br", "br")):
        other = await client.get("/account", headers={"Accept-Language": header})
        assert f'<html lang="{lang}"' in other.text and 'dir="rtl"' not in other.text


async def test_every_language_is_offered_in_its_own_name(client):
    page = await client.get("/account")
    for code, name in i18n.LANGUAGES.items():
        assert f'<option value="{code}" lang="{code}"' in page.text and f">{name}<" in page.text
