"""The themes of the mail: grouped by meaning, named by their subjects, over all of it."""

from __future__ import annotations

import asyncio
from datetime import datetime

import numpy as np
import pytest

from mail_mcp import charts, themes, ui
from mail_mcp.themes import ThemeCache, Themes, find_themes, read_received

NOW = datetime(2026, 12, 8, 18, 0).timestamp()

TOPICS = {
    "bills": ["Facture EDF électricité", "Votre facture électricité EDF", "Facture gaz EDF"],
    "flats": ["Assemblée copropriété syndic", "Copropriété : convocation syndic",
              "Syndic copropriété travaux"],
    "trips": ["Vol retardé Air France", "Air France : votre vol", "Embarquement vol Air France"],
}
TOPIC_WORDS = {
    "bills": {"facture", "edf", "électricité", "gaz"},
    "flats": {"copropriété", "syndic", "assemblée", "convocation", "travaux"},
    "trips": {"vol", "air", "france", "retardé", "embarquement"},
}


def _mail(per_topic: int = 30, seed: int = 1):
    """Messages about three topics, each near its own direction, over years."""
    rng = np.random.default_rng(seed)
    centres = rng.normal(size=(len(TOPICS), 32))
    first = datetime(2014, 3, 3, 9, 0).timestamp()
    dates, subjects, vectors, truth = [], [], [], []
    for t, (topic, lines) in enumerate(TOPICS.items()):
        for i in range(per_topic):
            vector = centres[t] + rng.normal(scale=0.15, size=32)
            vectors.append(np.clip(np.rint(vector / np.linalg.norm(vector) * 127), -127, 127))
            subjects.append(lines[i % len(lines)])
            dates.append(first + 86400 * (i * 90 + t))
            truth.append(topic)
    return dates, subjects, np.array(vectors, dtype=np.int8), truth


def _topic(label: str) -> str:
    parts = set(label.split(" · "))
    assert parts, label
    return next(name for name, words in TOPIC_WORDS.items() if parts <= words)


def test_the_mail_is_grouped_by_meaning_and_each_theme_named_by_its_words():
    dates, subjects, matrix, _ = _mail()
    found = find_themes(dates, subjects, matrix, now=NOW)
    assert found.reason == ""
    assert found.messages == sum(found.counts) == 90
    assert len(found.labels) == len(found.counts) >= 3
    assert found.counts == sorted(found.counts, reverse=True)  # biggest first
    # Each theme holds one topic only, is named after it in two words at
    # most, and the topics have all their messages.
    per_topic = dict.fromkeys(TOPICS, 0)
    for label, count in zip(found.labels, found.counts, strict=True):
        assert 1 <= len(label.split(" · ")) <= themes.LABEL_WORDS
        per_topic[_topic(label)] += count
    assert per_topic == dict.fromkeys(TOPICS, 30)
    # No two themes are named by the same words.
    assert len({frozenset(label.split(" · ")) for label in found.labels}) == len(found.labels)
    # All the mail, whatever its age; the oldest date is kept for the page.
    assert found.first == dates[0]


def test_themes_named_by_the_same_words_are_one():
    dates, subjects, matrix, _ = _mail()
    same = ["Facture EDF"] * len(subjects)
    found = find_themes(dates, same, matrix, now=NOW)
    assert found.labels == ["edf · facture"] or found.labels == ["facture · edf"]
    assert found.counts == [90]


def test_broken_dates_and_empty_vectors():
    dates, subjects, matrix, _ = _mail()
    dates = [0.0, None, *dates[2:]]  # a missing Date read as 1970, and none at all
    matrix = matrix.copy()
    matrix[5] = 0  # a vector of zeros has no direction
    found = find_themes(dates, subjects, matrix, now=NOW)
    # The messages count, but not their dates; the empty vector is left out.
    assert found.messages == 89
    assert found.first == min(d for d in dates[2:])


def test_too_few_messages_make_no_theme():
    dates, subjects, matrix, _ = _mail(per_topic=10)
    found = find_themes(dates, subjects, matrix, now=NOW)
    assert found.reason == "few"
    assert found.labels == [] and found.messages == 30
    nothing = find_themes([], [], np.zeros((0, 0), dtype=np.int8), now=NOW)
    assert nothing.reason == "few" and nothing.messages == 0
    assert find_themes([1.0], ["x"], None, now=NOW).reason == "few"


def test_much_mail_is_grouped_on_a_sample_and_every_message_counted(monkeypatch):
    dates, subjects, matrix, _ = _mail(per_topic=60)
    monkeypatch.setattr(themes, "SAMPLE", 45)
    monkeypatch.setattr(themes, "CHUNK", 16)
    found = find_themes(dates, subjects, matrix, now=NOW)
    assert found.messages == sum(found.counts) == 180
    per_topic = dict.fromkeys(TOPICS, 0)
    for label, count in zip(found.labels, found.counts, strict=True):
        per_topic[_topic(label)] += count
    assert per_topic == dict.fromkeys(TOPICS, 60)


def test_the_grouping_gives_the_same_themes_each_time():
    dates, subjects, matrix, _ = _mail()
    first = find_themes(dates, subjects, matrix, now=NOW)
    again = find_themes(dates, subjects, matrix, now=NOW)
    assert (first.labels, first.counts) == (again.labels, again.counts)


def test_function_words_never_name_a_theme():
    dates, subjects, matrix, _ = _mail()
    subjects = [f"Re: Bonjour, {subject} pour vous" for subject in subjects]
    found = find_themes(dates, subjects, matrix, now=NOW)
    for label in found.labels:
        assert not {"re", "bonjour", "pour", "vous"} & set(label.split(" · ")), label


class FakeIndex:
    """Pages of ``(doc id, date, subject, vector)``, by id, as the index gives them."""

    def __init__(self, rows):
        dates, subjects, matrix = rows
        self.rows = [
            (i + 1, date, subject, bytes(matrix[i].tobytes()))
            for i, (date, subject) in enumerate(zip(dates, subjects, strict=True))
        ]
        self.calls: list[list[str]] = []
        self.pages = 0

    def received_page(self, account_ids, *, after=0, limit=5000):
        if not after:
            self.calls.append(account_ids)
        self.pages += 1
        return [row for row in self.rows if row[0] > after][:limit]


async def _settle(cache: ThemeCache) -> None:
    for task in list(cache._tasks.values()):
        await task


async def test_the_cache_works_the_themes_out_in_the_background_once_an_hour():
    dates, subjects, matrix, _ = _mail()
    index = FakeIndex((dates, subjects, matrix))
    cache = ThemeCache()
    assert cache.result(["a"]) is None
    cache.refresh(index, ["b", "a"], now=NOW)
    assert cache.pending(["a", "b"])
    cache.refresh(index, ["a", "b"], now=NOW)  # already under way
    await _settle(cache)
    assert not cache.pending(["a", "b"])
    assert cache.result(["a", "b"]).messages == 90
    assert index.calls == [["a", "b"]]

    cache.refresh(index, ["a", "b"], now=NOW + 600)  # still fresh
    assert len(index.calls) == 1
    cache.refresh(index, ["a", "b"], now=NOW + 3700)
    await _settle(cache)
    assert len(index.calls) == 2


async def test_the_index_is_read_a_page_at_a_time(monkeypatch):
    dates, subjects, matrix, _ = _mail()
    index = FakeIndex((dates, subjects, matrix))
    monkeypatch.setattr(themes, "READ_PAGE", 7)
    read_dates, read_subjects, read_matrix = await read_received(index, ["a"])
    assert index.pages == 13  # 90 rows, 7 a page, and the last one short
    assert read_dates == dates and read_subjects == subjects
    assert np.array_equal(read_matrix, matrix)
    # A vector of another width (another model) is left out.
    index.rows[5] = (*index.rows[5][:3], b"\x01\x02")
    read_dates, _, read_matrix = await read_received(index, ["a"])
    assert len(read_dates) == 89 and read_matrix.shape == (89, matrix.shape[1])
    empty = await read_received(FakeIndex(([], [], np.zeros((0, 0), np.int8))), ["a"])
    assert empty[0] == [] and empty[2].shape == (0, 0)


async def test_a_failure_is_kept_as_such(monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(themes, "find_themes", broken)
    cache = ThemeCache()
    cache.refresh(FakeIndex(([], [], np.zeros((0, 0), dtype=np.int8))), ["a"], now=NOW)
    await _settle(cache)
    assert cache.result(["a"]).reason == "failed"


def test_the_cache_does_nothing_outside_the_server():
    cache = ThemeCache()
    cache.refresh(FakeIndex(([], [], np.zeros((0, 0), dtype=np.int8))), ["a"], now=NOW)
    assert not cache.pending(["a"]) and cache.result(["a"]) is None
    with pytest.raises(RuntimeError):
        asyncio.get_running_loop()


# --- the chart ----------------------------------------------------------------------------


def test_the_cloud_sizes_each_theme_by_its_messages_the_biggest_in_the_middle():
    labels = ["facture · edf", "vol · air", "syndic", "colis", "banque"]
    counts = [400, 100, 25, 4, 1]
    html = charts.theme_cloud(labels, counts, title="Themes of your mail",
                              sub="530 messages received", total=1000)
    assert html.count("<li ") == 5
    # Six sizes by the square root of the share of the biggest.
    assert '<li class="size6" title="facture · edf: 400 messages, 40%">' in html
    assert '<li class="size3" title="vol · air: 100 messages, 10%">' in html
    assert '<li class="size2" title="syndic: 25 messages, 2%">' in html
    assert '<li class="size1" title="banque: 1 message, 0%">' in html
    assert '<span class="sr-only">: 400 messages</span>' in html
    assert 'facture <span class="sep">·</span> edf<span' in html
    # The biggest in the middle, the others to each side in turn.
    order = [html.index(f'title="{label}:') for label in labels]
    assert sorted(range(5), key=lambda i: order[i]) == [3, 1, 0, 2, 4]
    # No legend: the size says it, the count is in each name's tooltip.
    assert 'class="legend"' not in html
    assert "<table" not in html
    assert charts.theme_cloud([], [], title="t", sub="s", total=0) == ""
    assert charts.theme_cloud(["a"], [0], title="t", sub="s", total=0) == ""


def test_theme_names_are_escaped():
    html = charts.theme_cloud(["<b>x</b>"], [3], title="Themes", sub="s", total=3)
    assert "<b>x</b>" not in html and "&lt;b&gt;x&lt;/b&gt;" in html


def _figures(**themes_figures):
    return {"themes_wanted": True, "themes": None, "themes_reading": False, **themes_figures}


def test_the_overview_shows_the_themes_or_says_why_not():
    dates, subjects, matrix, _ = _mail()
    found = find_themes(dates, subjects, matrix, now=NOW)
    html = ui._themes_chart(_figures(themes=found))
    assert "Themes of your mail" in html
    assert "90 messages received since March 2014" in html
    assert "still being read" not in html
    assert 'class="cloud"' in html
    reading = ui._themes_chart(_figures(themes=found, themes_reading=True))
    assert "since March 2014. Older mail is still being read" in reading
    # "Other" is no theme to show.
    other = Themes(labels=["vol · air", "Other"], counts=[50, 900], messages=950, first=None)
    html = ui._themes_chart(_figures(themes=other))
    assert 'title="vol · air: 50 messages' in html and 'title="Other' not in html
    assert "950 messages received</span>" in html
    only_other = Themes(labels=["Other"], counts=[60], messages=60)
    assert "No theme stands out" in ui._themes_chart(_figures(themes=only_other))

    assert "Search by meaning too" in ui._themes_chart(_figures(themes_wanted=False))
    assert "Grouping your mail by theme." in ui._themes_chart(_figures())
    assert "could not be found" in ui._themes_chart(
        _figures(themes=Themes(reason="failed"))
    )
    few = Themes(messages=12, reason="few")
    assert "Too few messages: 12, 40 needed." in ui._themes_chart(_figures(themes=few))
    assert "still reading your mail" in ui._themes_chart(
        _figures(themes=few, themes_reading=True)
    )


def test_never_more_than_forty_themes_the_closest_are_merged(monkeypatch):
    monkeypatch.setattr(themes, "SHOWN", 10)
    monkeypatch.setattr(themes, "MAX_GROUPS", 20)
    words = ["pomme", "poire", "cerise", "prune", "fraise", "melon", "orange", "citron",
             "banane", "mangue", "kiwi", "figue", "raisin", "abricot", "ananas"]
    rng = np.random.default_rng(2)
    centres = rng.normal(size=(len(words), 48))
    centres[1] = centres[0] + rng.normal(scale=0.2, size=48)  # pears, close to apples
    subjects, vectors = [], []
    for t, word in enumerate(words):
        for _ in range(20 + t):
            vector = centres[t] + rng.normal(scale=0.1, size=48)
            vectors.append(np.rint(vector / np.linalg.norm(vector) * 127))
            subjects.append(f"Panier {word} {word}s")
    found = find_themes(
        [NOW] * len(subjects), subjects, np.array(vectors, dtype=np.int8), now=NOW
    )
    assert len(found.labels) == 10
    assert "Other" not in found.labels
    assert sum(found.counts) == found.messages == len(subjects)
    assert found.counts == sorted(found.counts, reverse=True)
    # Apples and pears, the closest, share a theme.
    assert any({"pomme", "poire"} & set(label.split(" · ")) for label in found.labels)
    assert themes.SHOWN == 10 and themes.LABEL_WORDS == 2
