"""The index of the FreshRSS articles, kept current from the fake FreshRSS."""

from __future__ import annotations

import os
import time
from dataclasses import replace

import httpx
import pytest
from fake_freshrss import API_PASSWORD, USERNAME, build
from test_semantic import LocalEmbedder

from mail_mcp import admin, cipherdb, jobs, server, ui, web
from mail_mcp.feed_index import ArticleIndex, ArticleIndexer
from mail_mcp.feeds import FeedAccount, FeedSet
from mail_mcp.freshrss_client import FreshRssClient


@pytest.fixture
def freshrss():
    return build()


@pytest.fixture
def account() -> FeedAccount:
    return FeedAccount(url="https://rss.test", username=USERNAME, secret=API_PASSWORD,
                       account_id="rss_test", read_only=False, index=True)


@pytest.fixture
def accounts(account) -> list[FeedAccount]:
    return [account]


@pytest.fixture
def index(tmp_path) -> ArticleIndex:
    return ArticleIndex(tmp_path / "feed_index.db", [os.urandom(32)])


@pytest.fixture
async def indexer(index, accounts, freshrss):
    transport = httpx.ASGITransport(app=freshrss.app)
    indexer = ArticleIndexer(
        index, lambda: accounts, embedder=LocalEmbedder(),
        client_factory=lambda feed: FreshRssClient(feed, transport=transport),
    )
    yield indexer
    await indexer.stop()


def _short(entry) -> str:
    return format(entry.id, "x").rjust(16, "0")


def _titles(hits) -> list[str]:
    return [hit.title for hit in hits]


async def test_the_first_round_reads_every_article(indexer, index, freshrss):
    await indexer.run_once()
    status = index.status("rss_test")
    assert status["articles"] == 4 and status["unread"] == 3 and status["error"] == ""
    assert status["synced_at"] > 0
    hits, total = index.search("ELECTIONS resultats", ["rss_test"])
    assert total == 1 and _titles(hits) == ["Élections municipales"]
    hit = hits[0]
    assert hit.item == _short(freshrss.entries[0])
    assert hit.feed_title == "Le Monde" and hit.feed_id == "feed/1"
    assert hit.author == "Rédaction" and "Actualités" in hit.labels
    assert "**résultats**" in hit.excerpt
    # The author and the labels are searched too, the feed's name as well.
    assert _titles(index.search("redaction", ["rss_test"])[0]) == ["Élections municipales"]
    assert set(_titles(index.search("ars technica", ["rss_test"])[0])) == {"A new kernel"}
    job = jobs.BOARD.job(jobs.FEED_INDEX, "rss_test")
    assert job.state == jobs.SCHEDULED and job.figures == {"read": 4, "articles": 4}


async def test_the_file_on_disk_is_encrypted(indexer, index):
    await indexer.run_once()
    await index.save(force=True)
    disk = b"".join(f.read_bytes() for f in cipherdb.files(index.path) if f.exists())
    assert disk and b"premier tour" not in disk and "Météo".encode() not in disk


async def test_later_rounds_add_purge_and_follow_the_states(indexer, index, freshrss):
    await indexer.run_once()
    freshrss.add(2, "Rust 2.0", "<p>A new edition.</p>")
    freshrss.purge(_short(freshrss.entries[3]))  # Tribune
    freshrss.entries[0].read = True
    freshrss.entries[1].starred = True
    await indexer.run_once()
    assert index.items("rss_test") == {_short(e) for e in freshrss.entries}
    assert index.status("rss_test")["articles"] == 4
    assert _titles(index.search("rust", ["rss_test"])[0]) == ["Rust 2.0"]
    assert index.search("tribune", ["rss_test"]) == ([], 0)
    hits, _ = index.search("elections", ["rss_test"])
    assert hits[0].read
    starred, _ = index.search("kernel", ["rss_test"], state="starred")
    assert _titles(starred) == ["A new kernel"]


async def test_an_article_read_again_unchanged_keeps_its_vector(
    indexer, index, accounts, account
):
    accounts[0] = replace(account, index_semantic=True)
    await indexer.run_once()
    while await indexer.compute_vectors():
        pass
    assert index.vector_status("rss_test") == (4, 4)
    calls = len(indexer.embedder.calls)
    # A round that reads everything again (no date known): nothing new to compute.
    index.db.execute("UPDATE accounts SET since = 0")
    await indexer.run_once()
    assert index.vector_status("rss_test") == (4, 4)
    assert not await indexer.compute_vectors()
    assert len(indexer.embedder.calls) == calls


async def test_filters_by_feed_category_state_and_date(indexer, index, freshrss):
    await indexer.run_once()
    ids = ["rss_test"]
    assert _titles(index.search("pluie", ids, feed_id="feed/1")[0]) == ["Météo"]
    assert index.search("kernel", ids, feed_id="feed/1") == ([], 0)
    assert _titles(index.search("avis", ids, label="Opinions/Idées")[0]) == ["Tribune"]
    assert index.search("avis", ids, label="Tech") == ([], 0)
    assert _titles(index.search("kernel", ids, state="read")[0]) == ["A new kernel"]
    assert index.search("kernel", ids, state="unread") == ([], 0)
    assert _titles(index.search("pluie", ids, state="starred")[0]) == ["Météo"]
    later = freshrss.entries[3].id / 1_000_000
    assert _titles(index.search("avis", ids, since=later)[0]) == ["Tribune"]
    assert index.search("pluie", ids, since=later) == ([], 0)


async def test_an_account_that_leaves_the_index_leaves_the_file(indexer, index, accounts):
    await indexer.run_once()
    accounts.clear()
    await indexer.step()
    assert index.status("rss_test") is None
    assert index.search("meteo", ["rss_test"]) == ([], 0)
    assert jobs.BOARD.job(jobs.FEED_INDEX, "rss_test").state == jobs.SCHEDULED


async def test_a_round_that_fails_says_why(indexer, index, accounts, account):
    accounts[0] = replace(account, secret="wrong")
    await indexer.run_once()
    status = index.status("rss_test")
    assert status["synced_at"] == 0 and "API password" in status["error"]


async def test_articles_are_found_by_meaning(indexer, index, freshrss, accounts, account):
    accounts[0] = replace(account, index_semantic=True)
    freshrss.add(2, "Orages", "<p>Des averses et de fortes pluies sont attendues ce soir.</p>")
    await indexer.run_once()
    while await indexer.compute_vectors():
        pass
    assert index.vector_status("rss_test") == (5, 5)
    vector = await indexer.embedder.query("prévisions météorologiques")
    hits = index.search_meaning("prévisions météorologiques", vector, ["rss_test"], limit=2)
    assert {"Orages", "Météo"} & set(_titles(hits))
    # Turned off: the vectors go, the words stay.
    accounts[0] = replace(account, index_semantic=False)
    indexer.wake()
    await indexer.compute_vectors()
    assert index.vector_status("rss_test") == (0, 5)


# --- the tools -------------------------------------------------------------------


@pytest.fixture
def tools(monkeypatch, freshrss, accounts, index, indexer):
    transport = httpx.ASGITransport(app=freshrss.app)
    client = FreshRssClient(accounts[0], transport=transport)
    monkeypatch.setattr(server, "_current_feed_set", lambda: FeedSet(list(accounts)))
    monkeypatch.setattr(server, "_freshrss", lambda selector=None: (accounts[0], client))
    monkeypatch.setattr(server, "FEED_INDEX", index)
    monkeypatch.setattr(server, "FEED_INDEXER", indexer)
    monkeypatch.setattr(server, "SEMANTIC", None)
    return server


async def test_search_articles_reads_the_index_once_it_is_ready(tools, indexer, freshrss):
    before = await tools.search_articles(query="meteo")
    assert "among the 4 newest" in before
    assert "The index of this account is not ready yet" in before
    await indexer.run_once()
    # Gone from FreshRSS's newest pages, still in the index.
    out = await tools.search_articles(query="ELECTIONS resultats", scan=1)
    assert out.startswith('1 of 1 article(s) matching "ELECTIONS resultats" in all feeds '
                          "(ada@rss.test), best first.")
    assert f"id: `{_short(freshrss.entries[0])}`" in out
    assert "<<<untrusted-content>>> Les **résultats** du premier tour." in out
    assert "Indexed: 4 article(s), read just now." in out
    assert "Tribune" in await tools.search_articles(query="avis", category="Opinions/Idées")
    assert "No article matches" in await tools.search_articles(query="avis", feed="Le Monde")
    assert "Météo" in await tools.search_articles(query="pluie", state="starred")
    assert (await tools.search_articles(query="avis", state="nope")).startswith("Error: state")


async def test_marking_articles_reads_their_states_again(tools, indexer, freshrss):
    await indexer.run_once()
    assert indexer._due["rss_test"] > time.time()
    out = await tools.mark_articles(ids=[_short(freshrss.entries[0])], read=True)
    assert "marked read" in out
    assert indexer._due["rss_test"] == 0
    await indexer.step()
    hits, _ = indexer.index.search("elections", ["rss_test"], state="read")
    assert _titles(hits) == ["Élections municipales"]


async def test_list_accounts_says_the_account_is_indexed(accounts, account):
    from mail_mcp import formatting

    out = formatting.format_feed_accounts([replace(account, index_semantic=True)])
    assert "indexed (search_articles searches every article, by meaning too)" in out


# --- the web pages ---------------------------------------------------------------


def test_the_form_offers_the_index():
    page = ui.feed_form_page({"connection_id": "c1", "label": "Home"},
                             values={"index": True, "index_semantic": False})
    assert 'id="index" name="index" value="1" checked' in page
    assert "Index the articles" in page and "Article indexing" in page
    assert 'id="index_semantic_label">' in page
    feed = web._feed_from_form({"url": "https://rss.test", "username": "ada",
                                "index": "1", "index_semantic": "1"})
    assert feed.index and feed.index_semantic
    feed = web._feed_from_form({"url": "https://rss.test", "username": "ada",
                                "index_semantic": "1"})
    assert not feed.index and not feed.index_semantic


async def test_the_admin_page_shows_the_article_index(indexer, index, account, monkeypatch):
    await indexer.run_once()
    view = admin.feed_index_view(index, [(account, "ada@example.test")])
    assert view["articles"] == 4 and view["waiting"] == 0
    html = ui.index_sections({"feed_index": view}, time.time(), busy=False, only="articles")
    assert "Article indexing" in html and "4 articles" in html and "3 unread" in html
    assert "ada@rss.test" in html
    monkeypatch.setattr(server, "FEED_INDEX", index)
    assert web._feed_index_view(account).startswith("Index: 4 articles, read ")


def test_the_tasks_page_names_the_article_index():
    assert ui.JOB_KINDS[jobs.FEED_INDEX][0] == "Article indexing"
