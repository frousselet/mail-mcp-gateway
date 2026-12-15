"""The figures of the FreshRSS accounts, and the dashboard's Articles view."""

from __future__ import annotations

import datetime
import time

import httpx
import pytest
from fake_freshrss import API_PASSWORD, USERNAME, build
from test_web_feeds import _attached, client  # noqa: F401 (fixtures)

from mail_mcp import feedstats, jobs, sealed, ui, web
from mail_mcp.feeds import FeedAccount
from mail_mcp.freshrss_client import FreshRssClient

DAY = 86400


@pytest.fixture
def freshrss():
    state = build()
    now = time.time()
    # Fresh articles: two today in Le Monde, one 10 days ago in Ars Technica.
    for feed, title, age in ((1, "Grève", 0), (1, "Budget", 0.1), (2, "GPU", 10)):
        entry = state.add(feed, title, "<p>…</p>")
        entry.id = int((now - age * DAY) * 1_000_000)
    state.entries[-2].read = True  # Budget
    state.feeds[4] = ("Blog dormant", "")
    return state


@pytest.fixture
def account() -> FeedAccount:
    return FeedAccount(url="https://rss.test", username=USERNAME, secret=API_PASSWORD,
                       account_id="rss_test", label="Maison")


def _client(state, account) -> FreshRssClient:
    return FreshRssClient(account, transport=httpx.ASGITransport(app=state.app))


async def test_the_count_reads_the_ids_of_each_feed(freshrss, account):
    stats = await feedstats.collect(_client(freshrss, account), account)
    assert stats.error == "" and stats.counted_at > 0
    assert stats.feed_count == 4 and stats.articles == 7
    assert stats.unread == 5 and stats.starred == 1
    assert stats.added_since(time.time() - 29 * DAY) == 3
    rows = {row.title: row for row in stats.feeds}
    assert (rows["Le Monde"].articles, rows["Le Monde"].recent, rows["Le Monde"].unread) == (
        4, 2, 3)
    assert rows["Ars Technica"].category == "Tech" and rows["Ars Technica"].recent == 1
    assert rows["Blog dormant"].articles == 0 and rows["Blog dormant"].latest == 0
    assert stats.categories["Actualités"] == 4
    quiet = [row.title for row in stats.quiet(time.time())]
    assert quiet[0] == "Blog dormant" and "Café / Débats" in quiet and "Le Monde" not in quiet
    today = datetime.date.today()
    assert stats.days[today.toordinal()] >= 1
    assert stats.months[f"{today.year:04d}-{today.month:02d}"] >= 2


async def test_several_accounts_add_up(freshrss, account):
    one = await feedstats.collect(_client(freshrss, account), account)
    other = FeedAccount(url="https://rss.test", username=USERNAME, secret=API_PASSWORD,
                        account_id="rss_2", label="Bureau")
    two = await feedstats.collect(_client(freshrss, other), other)
    both = feedstats.combine([one, two, feedstats.FeedStats(error="down")])
    assert both.accounts == 2 and both.articles == 14 and both.feed_count == 8
    assert feedstats.combine([feedstats.FeedStats(error="down")]) is None


async def test_a_count_that_fails_says_why(freshrss, account):
    counter = feedstats.FeedCounter(lambda feed: _client(freshrss, feed))
    wrong = FeedAccount(url="https://rss.test", username=USERNAME, secret="nope",
                        account_id="rss_bad")
    result = await counter.count(wrong)
    assert result.error.startswith("FreshRSS refused the login")
    counter.refresh([account])
    await counter.wait()
    assert counter.result(account).articles == 7
    assert jobs.BOARD.job(jobs.FEED_COUNT, "rss_test").figures == {"articles": 7}


async def test_the_figures_survive_a_restart_sealed(freshrss, account):
    stats = await feedstats.collect(_client(freshrss, account), account)
    again = sealed.from_plain(feedstats.FeedStats, sealed.to_plain(stats))
    assert again == stats


async def test_the_panels_name_the_busiest_and_the_quiet_feeds(freshrss, account):
    stats = await feedstats.collect(_client(freshrss, account), account)
    now = time.time()
    figures = ui.feed_figures(stats, now=now)
    assert "<dt>Feeds</dt>" in figures and "3 categories" in figures
    assert "<dt>Articles</dt>" in figures and "5 unread" in figures
    assert "<dt>Favorites</dt>" in figures and "<dt>Received</dt>" in figures
    panels = ui.feed_panels(stats, now=now, tools=[("list_articles", 4), ("send_message", 9)])
    assert ">Activity<" in panels and ">Age<" in panels and "articles in the last year" in panels
    assert ">Feeds<" in panels and ">Unread<" in panels and ">Categories<" in panels
    assert ">Inactive feeds<" in panels and "Blog dormant" in panels
    assert "list_articles" in panels and "send_message" not in panels
    assert ui.JOB_KINDS[jobs.FEED_COUNT][0] == "Article count"


async def test_the_dashboard_shows_the_articles_tab(client, monkeypatch):  # noqa: F811
    state = build()

    def factory(feed):
        return FreshRssClient(feed, transport=httpx.ASGITransport(app=state.app))

    monkeypatch.setattr(web, "FreshRssClient", factory)
    monkeypatch.setattr(web.FEED_COUNTER, "_factory", factory)
    await _attached(client)
    overview = await client.get("/")
    assert 'href="/?view=articles"' in overview.text
    first = await client.get("/?view=articles")
    assert first.status_code == 200
    await web.FEED_COUNTER.wait()
    page = await client.get("/?view=articles")
    assert "data-poll" not in page.text
    assert "<dt>Feeds</dt>" in page.text and "<dt>Articles</dt>" in page.text
    assert ">Le Monde<" in page.text
    assert (await client.get("/stats/pending")).json() == {"pending": 0}



async def test_read_rate_trend_and_unread_age(freshrss, account):
    stats = await feedstats.collect(_client(freshrss, account), account)
    rows = {row.title: row for row in stats.feeds}
    monde = rows["Le Monde"]
    assert (monde.recent, monde.recent_read, monde.read_rate) == (2, 1, 0.5)
    assert len(monde.weeks) == feedstats.WEEKS and monde.weeks[-1] == 2
    assert rows["Ars Technica"].weeks[-2] == 1 and rows["Ars Technica"].read_rate == 0.0
    assert monde.change is None  # nothing in the 4 weeks before
    assert stats.unread_ages["day"] == 1 and stats.unread_ages["week"] == 0
    assert stats.unread_ages["month"] == 1 and stats.unread_ages["older"] == 3
    row = feedstats.FeedRow(title="x", weeks=[0] * 5 + [2, 2, 2, 2, 3, 3, 3, 3])
    assert row.change == 0.5
    assert ">+50%</span>" in ui._trend_rows([row], several=False)
    row.weeks = [0] * 5 + [5, 5, 5, 5, 2, 2, 2, 2]
    assert ">\u221260%</span>" in ui._trend_rows([row], several=False)


def _indexed(now: float):
    from mail_mcp.feed_index import ArticleIndex
    from mail_mcp.feeds import Article

    index = ArticleIndex()
    index.begin_account("rss_test", "print")
    long = " ".join(f"mot{i}" for i in range(500))
    rows = [
        ("01", "feed/1", "Budget de la ville voté", "Rédaction", "Le conseil a voté…", 0),
        ("02", "feed/1", "Budget des écoles", "Rédaction", "Les écoles… Lire la suite", 1),
        ("03", "feed/1", "Grève des transports", "Alice Martin", "Début de l'article…", 2),
        ("04", "feed/1", "Grève reconduite", "Alice Martin", "Suite du mouvement…", 3),
        ("05", "feed/1", "Météo du week-end", "", "Pluie…", 4),
        ("06", "feed/2", "Linux kernel budget", "Bob", long, 5),
        ("07", "feed/2", "GPU prices", "Bob", long, 6),
        ("08", "feed/2", "Rust in the kernel", "", long, 7),
        ("09", "feed/2", "New laptops", "", long, 8),
        ("10", "feed/2", "Old laptops", "", long, 9),
        ("11", "feed/2", "Very old", "", long, 200),  # outside the 90 days
    ]
    for item, feed, title, author, text, age in rows:
        index.put("rss_test", Article(
            id=item.rjust(16, "0"), title=title, feed_id=feed, author=author,
            html=f"<p>{text}</p>", url=f"https://site.test/{item}",
            published=datetime.datetime.fromtimestamp(now - age * DAY, tz=datetime.UTC),
        ))
    return index


async def test_the_index_adds_times_authors_words_and_excerpts(freshrss, account):
    now = time.time()
    index = _indexed(now)
    account.index = True
    counter = feedstats.FeedCounter(lambda feed: _client(freshrss, feed), index=lambda: index)
    stats = await counter.count(account)
    assert stats.index is None  # the first round has not ended
    index.finish_account("rss_test")
    stats = await counter.count(account)
    figures = stats.index
    assert figures is not None and figures.articles == 10
    assert sum(map(sum, figures.hours)) == 11
    assert dict(figures.authors) == {"Rédaction": 2, "Alice Martin": 2, "Bob": 2}
    assert figures.words["budget"] == 3 and figures.spelled["budget"] == "Budget"
    assert figures.words["greve"] == 2 and figures.spelled["greve"] == "Grève"
    rows = {row.title: row for row in stats.feeds}
    assert (rows["Le Monde"].checked, rows["Le Monde"].cut) == (5, 5)
    assert (rows["Ars Technica"].checked, rows["Ars Technica"].cut) == (5, 0)
    again = sealed.from_plain(feedstats.FeedStats, sealed.to_plain(stats))
    assert again == stats
    both = feedstats.combine([stats, stats])
    assert both.index.articles == 20 and both.index.words["budget"] == 6
    # Without the index on the account, nothing is read from it.
    account.index = False
    assert (await counter.count(account)).index is None


async def test_the_new_panels(freshrss, account):
    now = time.time()
    index = _indexed(now)
    index.finish_account("rss_test")
    account.index = True
    counter = feedstats.FeedCounter(lambda feed: _client(freshrss, feed), index=lambda: index)
    stats = await counter.count(account)
    panels = ui.feed_panels(stats, now=now, tools=[], feeds_read=[("Le Monde", 3)], zone="CET")
    for title in ("Read rate", "Unread age", "Trend", "Last 13 weeks", "Publication times",
                  "Last 12 months, hours in CET", "Authors", "Excerpts", "Themes",
                  "Read by the agent"):
        assert f">{title}<" in panels, title
    assert "Alice Martin" in panels and "Grève" in panels
    assert "50" in panels and "c-spark" in panels
    plain = ui.feed_panels(stats.__class__(feeds=stats.feeds, unread_ages=stats.unread_ages),
                           now=now, tools=[])
    assert ">Publication times<" not in plain and ">Read by the agent<" not in plain
    assert ">Read rate<" in plain


def test_the_agent_reads_are_counted_by_feed():
    from mail_mcp import activity

    now = time.time()
    entries = [
        activity.ActivityEntry(ts=now - 10, tool="get_article", feed="Le Monde"),
        activity.ActivityEntry(ts=now - 20, tool="get_article", feed="Le Monde"),
        activity.ActivityEntry(ts=now - 30, tool="get_article", feed="Ars Technica"),
        activity.ActivityEntry(ts=now - 40, tool="get_article", feed="Ars", status="error"),
        activity.ActivityEntry(ts=now - 50, tool="list_articles"),
    ]
    overview = activity.overview(None, "", entries=entries, now=now)
    assert overview.feeds_read == [("Le Monde", 2), ("Ars Technica", 1)]
    line = entries[0].to_json()
    assert activity.ActivityEntry.from_json(line).feed == "Le Monde"
