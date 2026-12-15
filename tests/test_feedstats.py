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
    assert stats.unread == 6 and stats.starred == 1
    assert stats.added_since(time.time() - 29 * DAY) == 3
    rows = {row.title: row for row in stats.feeds}
    assert (rows["Le Monde"].articles, rows["Le Monde"].recent, rows["Le Monde"].unread) == (
        4, 2, 4)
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
    assert "<dt>Articles</dt>" in figures and "6 unread" in figures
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
