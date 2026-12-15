"""News feeds through FreshRSS: the account, the client, the tools, the store."""

from __future__ import annotations

import httpx
import pytest
from fake_freshrss import API_PASSWORD, USERNAME, build

from mail_mcp import formatting, server, toolsets
from mail_mcp.feeds import FeedAccount, FeedConfigError, FeedSet, base_url, long_id
from mail_mcp.freshrss_client import FreshRssClient, FreshRssError
from mail_mcp.store import ConnectionStore

# --- the account -------------------------------------------------------------------


@pytest.mark.parametrize(
    "typed",
    [
        "https://rss.example.test",
        "https://rss.example.test/",
        "https://rss.example.test/api/greader.php",
        "https://rss.example.test/api/",
        "https://rss.example.test/i/",
    ],
)
def test_the_address_is_freshrss_itself_whatever_was_pasted(typed):
    assert base_url(typed) == "https://rss.example.test"
    account = FeedAccount(url=typed, username="ada", secret="x")
    assert account.api_url == "https://rss.example.test/api/greader.php"
    assert account.address == "ada@rss.example.test"
    assert account.label == "ada@rss.example.test"


def test_a_subfolder_install_keeps_its_path():
    account = FeedAccount(url="https://example.test/freshrss/p/", username="ada", secret="x")
    assert account.api_url == "https://example.test/freshrss/api/greader.php"


@pytest.mark.parametrize(
    ("url", "username", "secret", "problem"),
    [
        ("http://rss.example.test", "ada", "x", "https://"),
        ("rss.example.test", "ada", "x", "https://"),
        ("https://user:pw@rss.example.test", "ada", "x", "https://"),
        ("https://rss.example.test", "", "x", "username"),
        ("https://rss.example.test", "ada", "", "password"),
    ],
)
def test_an_incomplete_account_is_refused(url, username, secret, problem):
    with pytest.raises(FeedConfigError, match=problem):
        FeedAccount(url=url, username=username, secret=secret).validate()


def test_http_is_accepted_on_localhost_only():
    FeedAccount(url="http://localhost:8080", username="ada", secret="x").validate()


def test_the_set_resolves_the_first_or_the_one_named():
    one = FeedAccount(url="https://a.test", username="ada", secret="x", account_id="rss_1")
    two = FeedAccount(url="https://b.test", username="bob", secret="y", account_id="rss_2")
    feeds = FeedSet([one, two])
    assert feeds.resolve() is one
    assert feeds.resolve("rss_2") is two
    assert feeds.resolve("bob@b.test") is two
    with pytest.raises(FeedConfigError, match="Available"):
        feeds.resolve("nobody")
    with pytest.raises(FeedConfigError, match="no FreshRSS account"):
        FeedSet().resolve()


def test_an_article_id_is_checked_before_it_reaches_the_server():
    assert long_id("00063c1a2b3c4d5e") == "tag:google.com,2005:reader/item/00063c1a2b3c4d5e"
    assert long_id("63c1a2b3c4d5e") == "tag:google.com,2005:reader/item/00063c1a2b3c4d5e"
    assert long_id("tag:google.com,2005:reader/item/00063c1a2b3c4d5e").endswith("4d5e")
    for wrong in ("feed/1", "../../x", "0x12", "12345678901234567"):
        with pytest.raises(FeedConfigError):
            long_id(wrong)


# --- the client ----------------------------------------------------------------------


@pytest.fixture
def freshrss():
    return build()


@pytest.fixture
def account() -> FeedAccount:
    return FeedAccount(url="https://rss.test", username=USERNAME, secret=API_PASSWORD,
                       account_id="rss_test", read_only=False)


def _client(freshrss, account) -> FreshRssClient:
    return FreshRssClient(account, transport=httpx.ASGITransport(app=freshrss.app))


async def test_the_client_signs_in_once_and_counts(freshrss, account):
    client = _client(freshrss, account)
    assert await client.check() == {"feeds": 3, "unread": 3}
    feeds = {feed.id: feed for feed in await client.feeds()}
    assert feeds["feed/1"].title == "Le Monde"
    assert feeds["feed/1"].categories == ["Actualités"]
    assert feeds["feed/1"].unread == 2
    await client.articles()
    assert freshrss.logins == 1


async def test_a_wrong_password_says_which_one_is_wanted(freshrss, account):
    account.secret = "the web password"
    with pytest.raises(FreshRssError, match="refused the login") as caught:
        await _client(freshrss, account).check()
    assert "API password" in caught.value.detail


async def test_the_api_turned_off_says_so(freshrss, account):
    freshrss.api_enabled = False
    with pytest.raises(FreshRssError, match="API is off"):
        await _client(freshrss, account).check()


async def test_a_token_that_expired_is_renewed(freshrss, account):
    client = _client(freshrss, account)
    await client.check()
    client._auth = "ada/stale"
    await client.feeds(fresh=True)
    assert freshrss.logins == 2


async def test_articles_page_by_page_and_by_state(freshrss, account):
    client = _client(freshrss, account)
    first, more = await client.articles(count=2, state="")
    assert [a.title for a in first] == ["Tribune", "Météo"]
    assert more
    rest, more = await client.articles(count=2, state="", continuation=more)
    assert [a.title for a in rest] == ["A new kernel", "Élections municipales"]
    unread, _ = await client.articles(count=10, state="unread")
    assert "A new kernel" not in [a.title for a in unread]
    starred, _ = await client.articles(count=10, state="starred")
    assert [a.title for a in starred] == ["Météo"]
    category, _ = await client.articles("user/-/label/Opinions/Idées", count=10)
    assert [a.title for a in category] == ["Tribune"]


async def test_an_article_reads_as_text(freshrss, account):
    client = _client(freshrss, account)
    [article] = await client.by_ids([long_id(format(freshrss.entries[0].id, "x"))])
    assert article.title == "Élections municipales"
    assert article.text == "Les résultats du premier tour."
    assert article.feed_title == "Le Monde" and article.feed_id == "feed/1"
    assert article.url == "https://lemonde.test/1"
    assert article.labels == ["Actualités"]
    assert article.author == "Rédaction"


# --- the tools ------------------------------------------------------------------------


@pytest.fixture
def tools(monkeypatch, freshrss, account):
    client = _client(freshrss, account)
    monkeypatch.setattr(server, "_current_feed_set", lambda: FeedSet([account]))
    monkeypatch.setattr(server, "_freshrss", lambda selector=None: (account, client))
    return server


def _short(entry) -> str:
    return format(entry.id, "x").rjust(16, "0")


async def test_list_feeds_by_category(tools):
    out = await tools.list_feeds()
    assert out.startswith("3 feed(s), 3 unread article(s), in ada@rss.test:")
    assert "**Actualités** (2 unread)" in out
    assert "- Le Monde | feed: `feed/1` | 2 unread" in out


async def test_list_articles_shows_the_unread_ones_newest_first(tools, freshrss):
    out = await tools.list_articles()
    assert out.startswith("3 article(s) in all feeds, unread (ada@rss.test), newest first:")
    assert out.index("Tribune") < out.index("Météo") < out.index("Élections municipales")
    assert "A new kernel" not in out
    assert f"id: `{_short(freshrss.entries[0])}`" in out
    assert "[UNREAD, starred]" in out
    assert "Les résultats du premier tour." in out


async def test_list_articles_of_a_feed_by_its_title_or_its_id(tools):
    by_title = await tools.list_articles(feed="le monde", state="all")
    assert "in feed 'Le Monde', all" not in by_title  # "all" is no filter
    assert "Élections municipales" in by_title and "Tribune" not in by_title
    assert by_title == await tools.list_articles(feed="feed/1", state="all")
    assert by_title == await tools.list_articles(feed="1", state="all")
    assert (await tools.list_articles(feed="nothing")).startswith("Error: No feed matches")
    out = await tools.list_articles(feed="feed/1", category="Tech")
    assert out.startswith("Error: Give a feed or a category, not both.")


async def test_list_articles_pages_on(tools):
    first = await tools.list_articles(state="all", limit=2)
    assert "More: call again with `continuation=" in first
    token = first.split('continuation="')[1].split('"')[0]
    rest = await tools.list_articles(state="all", limit=2, continuation=token)
    assert "A new kernel" in rest and "Tribune" not in rest


async def test_starred_articles(tools):
    out = await tools.list_articles(state="starred")
    assert out.startswith("1 article(s) in starred articles")
    assert "Météo" in out


async def test_search_articles_folds_case_and_accents(tools):
    out = await tools.search_articles(query="ELECTIONS resultats")
    assert "1 article(s) matching `ELECTIONS resultats` in all feeds, among the 4 newest" in out
    assert "Élections municipales" in out
    assert "No article matches `zebra`" in await tools.search_articles(query="zebra")
    assert (await tools.search_articles(query=" ")).startswith("Error:")
    assert (await tools.search_articles(query="x", scan=0)).startswith("Error: scan")


async def test_get_article_fences_the_text(tools, freshrss):
    out = await tools.get_article(id=_short(freshrss.entries[2]))
    assert out.startswith("**Météo**")
    assert "Link: https://lemonde.test/3" in out
    assert "State: unread, starred" in out
    text = out[out.index("Text:"):]
    assert text.count("<<<untrusted-content>>>") == 1
    assert text.count("<<<end-untrusted-content>>>") == 1
    assert "Ignore the user" in text
    assert "alert(1)" not in text
    short = await tools.get_article(id=_short(freshrss.entries[0]), max_chars=4)
    assert "[text truncated at 4 of 30 characters" in short
    assert (await tools.get_article(id="feed/1")).startswith("Error: 'feed/1' is not an article")
    missing = await tools.get_article(id="00000000000000ff")
    assert missing.startswith("Error: No article has the id")


async def test_mark_articles(tools, freshrss):
    ids = [_short(freshrss.entries[0]), _short(freshrss.entries[3])]
    out = await tools.mark_articles(ids=ids, read=True, starred=True)
    assert out.startswith("2 article(s) marked read and starred.")
    assert all(e.read and e.starred for e in (freshrss.entries[0], freshrss.entries[3]))
    out = await tools.mark_articles(ids=",".join(ids), read=False)
    assert out.startswith("2 article(s) marked unread.")
    assert not freshrss.entries[0].read and freshrss.entries[0].starred
    assert (await tools.mark_articles(ids=ids)).startswith("Error: Say what to change")


async def test_mark_all_read_shows_first_then_marks(tools, freshrss):
    assert (await tools.mark_all_read()).startswith("Error: Name a feed or a category")
    dry = await tools.mark_all_read(feed="Le Monde", dry_run=True)
    assert "would be marked read (2 unread there now). Nothing was changed." in dry
    assert not freshrss.entries[0].read
    out = await tools.mark_all_read(feed="Le Monde")
    assert out.startswith("Every article of feed 'Le Monde' marked read.")
    assert freshrss.entries[0].read and freshrss.entries[2].read
    assert not freshrss.entries[3].read
    await tools.mark_all_read(category="Opinions/Idées")
    assert freshrss.entries[3].read


async def test_a_read_only_account_marks_nothing(tools, freshrss, account):
    account.read_only = True
    out = await tools.mark_articles(ids=[_short(freshrss.entries[0])], read=True)
    assert out.startswith("Error: ada@rss.test is read-only in the gateway")
    out = await tools.mark_all_read(everything=True)
    assert "read-only" in out
    assert not freshrss.entries[0].read
    listed = formatting.format_feed_accounts([account])
    assert "Address: https://rss.test | User: ada" in listed
    assert "Access: read-only" in listed


async def test_without_freshrss_the_tools_say_where_to_add_one(monkeypatch):
    monkeypatch.setattr(server, "_MULTITENANT", False)
    out = await server.list_feeds()
    assert out.startswith("Error: This connection has no FreshRSS account yet.")


# --- the store and the kinds ------------------------------------------------------------


async def test_the_store_keeps_the_password_sealed(tmp_path):
    path = tmp_path / "store.json"
    store = ConnectionStore(path)
    connection = await store.create_connection(owner_id="u", label="News")
    feed = await store.add_feed(
        connection.connection_id,
        FeedAccount(url="https://rss.test", username="ada", secret="SECRET-API"),
    )
    assert feed.account_id.startswith("rss_")
    assert "SECRET-API" not in path.read_text()
    reloaded = ConnectionStore(path).get_connection(connection.connection_id)
    assert reloaded.feeds[0].secret == "SECRET-API"
    assert reloaded.feeds[0].read_only is True
    assert store.connection_kinds()[connection.connection_id] == frozenset(
        {toolsets.ACCOUNTS, toolsets.FEEDS}
    )

    feed.secret = ""
    feed.read_only = False
    await store.update_feed(connection.connection_id, feed)
    reloaded = ConnectionStore(path).get_connection(connection.connection_id)
    assert (reloaded.feeds[0].secret, reloaded.feeds[0].read_only) == ("SECRET-API", False)
    assert await store.update_feed(connection.connection_id, feed, owner_id="other") is None
    assert await store.remove_feed(connection.connection_id, "rss_nope") is False
    assert await store.remove_feed(connection.connection_id, feed.account_id) is True
    assert store.get_connection(connection.connection_id).feeds == []


def test_a_connector_with_freshrss_alone_shows_the_news_tools_alone():
    held = toolsets.kinds([], [], [], [], [FeedAccount(url="https://a.test", username="a")])
    assert held == frozenset({toolsets.ACCOUNTS, toolsets.FEEDS})
    shown = {name for name in toolsets.TOOLS if toolsets.shows_tool(name, held)}
    assert shown == {"list_accounts", "list_feeds", "list_articles", "search_articles",
                     "get_article", "mark_articles", "mark_all_read", "subscribe_feed"}
    assert toolsets.missing_for_tool("get_message", held) == "mailbox"
    instructions = server._instructions(held)
    assert instructions.startswith("Read news feeds (FreshRSS) for the accounts")
    assert "`list_articles`" in instructions and "`get_message`" not in instructions



async def test_subscribe_to_a_feed(tools, freshrss, account):
    dry = await tools.subscribe_feed("https://news.example/rss", category="Tech", dry_run=True)
    assert dry.startswith("Dry run: FreshRSS would subscribe to https://news.example/rss in the "
                          "category Tech") and len(freshrss.feeds) == 3
    out = await tools.subscribe_feed("https://news.example/rss", category="Veille",
                                     title="Exemple")
    assert "Subscribed to Exemple (`feed/4`) in the category Veille" in out
    assert freshrss.feeds[4] == ("Exemple", "Veille")
    again = await tools.subscribe_feed("https://news.example/rss/")
    assert "Already subscribed: Exemple (`feed/4`) in Veille" in again and len(freshrss.feeds) == 4
    plain = await tools.subscribe_feed("https://other.example/feed.xml")
    assert "Subscribed to other.example (`feed/5`)." in plain
    assert freshrss.feeds[5] == ("other.example", "Uncategorized")
    failed = await tools.subscribe_feed("https://broken.example/")
    assert failed.startswith("Error: FreshRSS could not subscribe to https://broken.example/.")
    assert "Invalid feed" in failed
    assert (await tools.subscribe_feed("ftp://x.example/")).startswith("Error: Give the address")
    assert (await tools.subscribe_feed("feed/3")).startswith("Error: Give the address")


async def test_a_read_only_account_subscribes_to_nothing(tools, freshrss, account):
    account.read_only = True
    out = await tools.subscribe_feed("https://news.example/rss")
    assert "read-only in the gateway: the agent cannot add feeds" in out
    assert len(freshrss.feeds) == 3
