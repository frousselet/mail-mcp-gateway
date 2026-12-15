"""Full articles: the page of an article whose FreshRSS feed gives an excerpt."""

from __future__ import annotations

import httpx
import pytest
from fake_freshrss import API_PASSWORD, USERNAME, build
from starlette.applications import Starlette
from starlette.responses import HTMLResponse, RedirectResponse, Response
from starlette.routing import Route

from mail_mcp import article_page, formatting, server
from mail_mcp.article_page import CUT, MAYBE, WHOLE, PageError, PageReader, judge
from mail_mcp.feeds import FeedAccount, FeedSet
from mail_mcp.freshrss_client import FreshRssClient

LONG = " ".join(f"mot{i}" for i in range(450))
MEDIUM = " ".join(f"mot{i}" for i in range(120))

# --- what the feed's text looks like ----------------------------------------------------


@pytest.mark.parametrize(
    ("html", "text", "verdict"),
    [
        ("", "", CUT),
        ("<p>Le gouvernement a annoncé hier soir…</p>", "Le gouvernement a annoncé hier soir…",
         CUT),
        (f"<p>{MEDIUM} [...]</p>", f"{MEDIUM} [...]", CUT),
        (f"<p>{LONG}…</p>", f"{LONG}…", CUT),
        (f"<p>{MEDIUM}</p><p><a href='https://site.test/a'>Lire la suite</a></p>",
         f"{MEDIUM}\nLire la suite", CUT),
        (f"<p>{MEDIUM}</p><p>Continue reading</p>", f"{MEDIUM}\nContinue reading", CUT),
        (f"<p>{MEDIUM} <a href='https://site.test/a/'>→</a></p>", f"{MEDIUM} →", CUT),
        ("<p>Court billet.</p>", "Court billet.", CUT),
        (f"<p>{MEDIUM}</p>", MEDIUM, MAYBE),
        (f"<p>{MEDIUM} <a href='https://ailleurs.test/b'>source</a></p>", f"{MEDIUM} source",
         MAYBE),
        (f"<p>{LONG}</p>", LONG, WHOLE),
    ],
)
def test_the_feed_text_is_judged(html, text, verdict):
    assert judge(html, text, "https://site.test/a") == verdict


START = ("Le conseil municipal a voté mardi le budget de la ville pour l'année prochaine, "
         "avec une hausse des investissements dans les écoles")
ARTICLE = START + ". " + " ".join(
    f"Le paragraphe {i} détaille les dépenses prévues pour les quartiers et les écoles."
    for i in range(30)
)


def test_the_page_wins_only_when_it_is_the_same_article_and_longer():
    assert article_page.better(START + "…", "Budget voté", ARTICLE)
    # A paywall: the start of the article, then nothing.
    assert not article_page.better(START + "…", "Budget voté", START + " Abonnez-vous.")
    # A longer page about something else (a cookie wall, a home page).
    other = " ".join(f"Cookies partenaires publicité numéro {i} consentement." for i in range(40))
    assert not article_page.better(START + "…", "Budget voté", other)
    # A feed text that is not on the page, but a title that is.
    assert article_page.better("Résumé écrit pour le flux.", "Le conseil municipal vote le budget",
                               ARTICLE)
    assert article_page.better("", "Budget", ARTICLE)


def test_links_of_the_page_become_absolute():
    html = ('<p><a href="/a/b">x</a> <a href=\'c.html\'>y</a> <a href="#n">z</a> '
            '<a href="https://autre.test/">w</a></p>')
    fixed = article_page.absolute_links(html, "https://site.test/dir/page")
    assert 'href="https://site.test/a/b"' in fixed
    assert "href='https://site.test/dir/c.html'" in fixed
    assert 'href="#n"' in fixed and 'href="https://autre.test/"' in fixed


# --- the page ------------------------------------------------------------------------------


PAGE = (
    "<html><head><title>Budget</title><script>var x = 1;</script></head><body>"
    "<nav><a href='/'>Accueil</a> <a href='/sport'>Sport</a></nav>"
    "<article><h1>Le conseil municipal vote le budget</h1>"
    + "".join(f"<p>{part}.</p>" for part in ARTICLE.split(". "))
    + "<p>Voir <a href='/budget.pdf'>le document</a>.</p></article>"
    "<footer>Mentions légales</footer></body></html>"
)


class Site:
    """The web sites the articles link to."""

    def __init__(self) -> None:
        self.hits: list[str] = []

        async def page(request):
            self.hits.append(request.url.path)
            path = request.url.path
            if path == "/moved":
                return RedirectResponse("https://lemonde.test/1", status_code=301)
            if path == "/loop":
                return RedirectResponse("https://lemonde.test/loop", status_code=302)
            if path == "/paywall":
                return HTMLResponse(f"<html><body><article><p>{START}</p><p>Abonnez-vous."
                                    "</p></article></body></html>")
            if path == "/pdf":
                return Response(b"%PDF-1.7", media_type="application/pdf")
            if path in ("/1", "/short"):
                return HTMLResponse(PAGE)
            return HTMLResponse("Not found", status_code=404)

        self.app = Starlette(routes=[Route("/{path:path}", page)])


@pytest.fixture
def site():
    return Site()


@pytest.fixture
def reader(site):
    return PageReader(transport=httpx.ASGITransport(app=site.app))


async def test_the_page_is_read_in_the_sandbox(reader):
    html = await reader.page_html("https://lemonde.test/1")
    assert "paragraphe 12 détaille" in html.lower()
    assert "Accueil" not in html and "Mentions légales" not in html and "var x" not in html
    assert 'href="https://lemonde.test/budget.pdf"' in html


async def test_what_cannot_be_read_says_why(reader):
    with pytest.raises(PageError, match="HTTP 404"):
        await reader.fetch("https://lemonde.test/gone")
    with pytest.raises(PageError, match="not HTML"):
        await reader.fetch("https://lemonde.test/pdf")
    with pytest.raises(PageError, match="too many times"):
        await reader.fetch("https://lemonde.test/loop")
    with pytest.raises(PageError, match="no web address"):
        await reader.fetch("javascript:alert(1)")
    body, final = await reader.fetch("https://lemonde.test/moved")
    assert final == "https://lemonde.test/1" and b"<article>" in body


async def test_a_page_on_a_private_address_is_refused():
    with pytest.raises(PageError):
        await PageReader().fetch("http://127.0.0.1:9/")


# --- get_article ---------------------------------------------------------------------------


@pytest.fixture
def freshrss():
    state = build()
    state.add(1, "Le conseil municipal vote le budget", f"<p>{START}…</p>",
              link="https://lemonde.test/1")
    state.add(1, "Abonnés", f"<p>{START}…</p>", link="https://lemonde.test/paywall")
    state.add(1, "Disparu", f"<p>{START}…</p>", link="https://lemonde.test/gone")
    state.add(2, "Long", f"<p>{LONG}</p>", link="https://ars.test/long")
    for i in range(5):
        state.add(3, f"Billet {i}", f"<p>{MEDIUM}</p>", link=f"https://cafe.test/billet{i}")
    return state


@pytest.fixture
def tools(monkeypatch, freshrss, reader):
    account = FeedAccount(url="https://rss.test", username=USERNAME, secret=API_PASSWORD,
                          account_id="rss_full", full_text=True)
    client = FreshRssClient(account, transport=httpx.ASGITransport(app=freshrss.app))
    monkeypatch.setattr(server, "_current_feed_set", lambda: FeedSet([account]))
    monkeypatch.setattr(server, "_freshrss", lambda selector=None: (account, client))
    monkeypatch.setattr(server, "ARTICLE_PAGES", reader)
    return account


def _id(freshrss, title: str) -> str:
    entry = next(e for e in freshrss.entries if e.title == title)
    return format(entry.id, "x").rjust(16, "0")


async def test_a_cut_article_is_read_from_its_page(tools, freshrss, site):
    out = await server.get_article(id=_id(freshrss, "Le conseil municipal vote le budget"))
    assert "Source: the article's page (the feed holds an excerpt)" in out
    assert "Le paragraphe 29 détaille" in out
    assert "Accueil" not in out
    # Read again: from memory, not from the site.
    hits = len(site.hits)
    again = await server.get_article(id=_id(freshrss, "Le conseil municipal vote le budget"))
    assert "Le paragraphe 29 détaille" in again and len(site.hits) == hits


async def test_a_paywall_or_a_missing_page_leaves_the_feed_text(tools, freshrss):
    out = await server.get_article(id=_id(freshrss, "Abonnés"))
    assert "Source:" not in out and START in out
    gone = await server.get_article(id=_id(freshrss, "Disparu"))
    assert "Source: the feed, an excerpt (page not read: lemonde.test answered HTTP 404.)" in gone
    assert START in gone


async def test_a_whole_article_stays_as_the_feed_gives_it(tools, freshrss, site):
    out = await server.get_article(id=_id(freshrss, "Long"))
    assert "Source:" not in out and "mot449" in out
    assert site.hits == []


async def test_a_feed_whose_pages_fail_is_left_alone_after_three(tools, freshrss, site):
    for i in range(5):
        out = await server.get_article(id=_id(freshrss, f"Billet {i}"))
        if i < 3:
            assert "Source: the feed, an excerpt (page not read" in out
        else:
            assert "Source:" not in out
    assert len(site.hits) == 3


async def test_whole_posts_teach_the_reader_to_leave_the_feed_alone():
    pages: list[str] = []

    def read(data: bytes) -> str:
        return data.decode()

    async def page(request):
        pages.append(request.url.path)
        return HTMLResponse(f"<p>{MEDIUM}</p>")  # the same text as the feed: not better

    app = Starlette(routes=[Route("/{path:path}", page)])
    reader = PageReader(transport=httpx.ASGITransport(app=app), read=read)
    state = build()
    for i in range(5):
        state.add(3, f"Billet {i}", f"<p>{MEDIUM}</p>", link=f"https://cafe.test/{i}")
    client = FreshRssClient(FeedAccount(url="https://rss.test", username=USERNAME,
                                        secret=API_PASSWORD),
                            transport=httpx.ASGITransport(app=state.app))
    articles = [a for a in (await client.articles("feed/3", count=10))[0]
                if a.title.startswith("Billet")]
    for article in articles:
        outcome = await reader.complete(article, account_id="rss_x")
        assert (outcome.verdict, outcome.source) == (MAYBE, "feed")
    assert len(pages) == 3
    # A cut article is still read, trusted feed or not.
    cut = articles[0].__class__(id="ff", title="x", url="https://cafe.test/cut",
                                feed_id="feed/3", html="<p>Début…</p>")
    await reader.complete(cut, account_id="rss_x")
    assert pages[-1] == "/cut"
    reader.forget("rss_x")
    await reader.complete(articles[0], account_id="rss_x")
    assert len(pages) == 5


async def test_without_the_option_the_page_is_never_read(tools, freshrss, site):
    tools.full_text = False
    out = await server.get_article(id=_id(freshrss, "Le conseil municipal vote le budget"))
    assert "Source:" not in out and site.hits == []


def test_the_account_list_says_full_articles():
    account = FeedAccount(url="https://rss.test", username="ada", secret="x", full_text=True)
    assert "full articles" in formatting.format_feed_accounts([account])
    account.full_text = False
    assert "full articles" not in formatting.format_feed_accounts([account])


async def test_the_activity_log_keeps_the_feed_of_the_article_read(tools, freshrss):
    from mail_mcp import activity

    entry = activity.ActivityEntry(ts=0.0, tool="get_article")
    activity.start(entry)
    try:
        await server.get_article(id=_id(freshrss, "Long"))
    finally:
        activity.start(None)
    assert entry.feed == "Ars Technica"
