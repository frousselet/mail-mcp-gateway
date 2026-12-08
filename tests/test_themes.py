"""The themes of the mail: grouped by meaning, named by their subjects, by week."""

from __future__ import annotations

import asyncio
from datetime import datetime

import numpy as np
import pytest

from mail_mcp import charts, themes, ui
from mail_mcp.themes import ThemeCache, Themes, find_themes, week_starts

NOW = datetime(2026, 12, 8, 18, 0).timestamp()  # a Tuesday, local time

TOPICS = {
    "bills": ["Facture EDF électricité", "Votre facture électricité EDF", "Facture gaz EDF"],
    "flats": ["Assemblée copropriété syndic", "Copropriété : convocation syndic",
              "Syndic copropriété travaux"],
    "trips": ["Vol retardé Air France", "Air France : votre vol", "Embarquement vol Air France"],
}


def _mail(per_topic: int = 30, seed: int = 1):
    """Messages about three topics, each near its own direction, spread over 12 weeks."""
    rng = np.random.default_rng(seed)
    centres = rng.normal(size=(len(TOPICS), 32))
    starts = week_starts(NOW)
    dates, subjects, vectors, truth = [], [], [], []
    for t, (topic, lines) in enumerate(TOPICS.items()):
        for i in range(per_topic):
            vector = centres[t] + rng.normal(scale=0.15, size=32)
            vectors.append(np.clip(np.rint(vector / np.linalg.norm(vector) * 127), -127, 127))
            subjects.append(lines[i % len(lines)])
            dates.append(starts[i % 12] + 3600 * (1 + t))
            truth.append(topic)
    order = np.argsort(dates, kind="stable")
    return (
        [dates[i] for i in order],
        [subjects[i] for i in order],
        np.array([vectors[i] for i in order], dtype=np.int8),
        [truth[i] for i in order],
    )


def test_the_weeks_start_on_monday_at_midnight_the_current_one_last():
    starts = week_starts(NOW)
    assert len(starts) == 12
    days = [datetime.fromtimestamp(start) for start in starts]
    assert all(day.weekday() == 0 and (day.hour, day.minute) == (0, 0) for day in days)
    assert days[-1] == datetime(2026, 12, 7)
    assert days[0] == datetime(2026, 9, 21)


def test_the_mail_is_grouped_by_meaning_and_each_theme_named_by_its_words():
    dates, subjects, matrix, _ = _mail()
    found = find_themes(dates, subjects, matrix, now=NOW)
    assert found.reason == ""
    assert found.messages == 90
    assert sum(map(sum, found.counts)) == 90
    assert len(found.labels) == len(found.counts) >= 3
    # Biggest theme first.
    totals = [sum(row) for row in found.counts]
    assert totals == sorted(totals, reverse=True)
    # Each theme holds one topic only, and is named after it.
    words = {
        "bills": {"facture", "edf", "électricité", "gaz"},
        "flats": {"copropriété", "syndic", "assemblée", "convocation", "travaux"},
        "trips": {"vol", "air", "france", "retardé", "embarquement"},
    }
    named = set()
    for label in found.labels:
        parts = set(label.split(" · "))
        assert parts, label
        topic = next(name for name, vocabulary in words.items() if parts <= vocabulary)
        named.add(topic)
    assert named == set(TOPICS)
    # No two themes are named by the same words.
    assert len({frozenset(label.split(" · ")) for label in found.labels}) == len(found.labels)


def test_themes_named_by_the_same_words_are_one():
    dates, subjects, matrix, _ = _mail()
    same = ["Facture EDF électricité"] * len(subjects)
    found = find_themes(dates, same, matrix, now=NOW)
    assert len(found.labels) == 1
    assert set(found.labels[0].split(" · ")) == {"edf", "facture", "électricité"}
    assert sum(found.counts[0]) == 90


def test_each_message_is_counted_in_its_week():
    dates, subjects, matrix, _ = _mail()
    found = find_themes(dates, subjects, matrix, now=NOW)
    weekly = [sum(row[week] for row in found.counts) for week in range(12)]
    # 30 messages a topic, i % 12: the first six weeks get three a topic, the rest two.
    assert weekly == [9] * 6 + [6] * 6
    assert found.weeks == week_starts(NOW)


def test_older_mail_and_empty_vectors_are_left_out():
    dates, subjects, matrix, _ = _mail()
    old = week_starts(NOW)[0] - 86400
    dates = [old, *dates]
    subjects = ["Ancien", *subjects]
    matrix = np.vstack([np.zeros((1, matrix.shape[1]), dtype=np.int8) + 5, matrix])
    matrix[1] = 0  # a vector of zeros has no direction
    found = find_themes(dates, subjects, matrix, now=NOW)
    assert found.messages == 89


def test_too_few_messages_make_no_theme():
    dates, subjects, matrix, _ = _mail(per_topic=10)
    found = find_themes(dates, subjects, matrix, now=NOW)
    assert found.reason == "few"
    assert found.labels == [] and found.messages == 30
    nothing = find_themes([], [], np.zeros((0, 0), dtype=np.int8), now=NOW)
    assert nothing.reason == "few" and nothing.messages == 0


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
    def __init__(self, rows):
        self.rows = rows
        self.calls: list[tuple[list[str], float]] = []

    def received_vectors(self, account_ids, since):
        self.calls.append((account_ids, since))
        return self.rows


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
    assert index.calls == [(["a", "b"], week_starts(NOW)[0])]

    cache.refresh(index, ["a", "b"], now=NOW + 600)  # still fresh
    assert len(index.calls) == 1
    cache.refresh(index, ["a", "b"], now=NOW + 3700)
    await _settle(cache)
    assert len(index.calls) == 2


async def test_a_new_week_works_the_themes_out_again():
    dates, subjects, matrix, _ = _mail()
    index = FakeIndex((dates, subjects, matrix))
    cache = ThemeCache(max_age=10**9)
    sunday_night = datetime(2026, 12, 13, 23, 50).timestamp()
    cache.refresh(index, ["a"], now=sunday_night)
    await _settle(cache)
    cache.refresh(index, ["a"], now=sunday_night + 1200)  # Monday 00:10
    await _settle(cache)
    assert len(index.calls) == 2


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
    cache.refresh(FakeIndex(([], [], None)), ["a"], now=NOW)
    assert not cache.pending(["a"]) and cache.result(["a"]) is None
    with pytest.raises(RuntimeError):
        asyncio.get_running_loop()


# --- the chart ----------------------------------------------------------------------------


def test_the_heatmap_has_a_row_per_theme_and_the_values_in_the_tooltips():
    weeks = [f"{day} Oct" for day in range(1, 13)]
    html = charts.theme_heatmap(
        ["facture · edf", "vol · air"], weeks, [[0] * 11 + [10], [1] * 12],
        title="Themes of your mail", sub="Last 12 weeks",
    )
    assert html.count('<th scope="row"') == 2
    assert 'title="facture · edf: 10 messages"' in html
    assert 'title="vol · air, week of 1 Oct: 1 message"' in html
    assert 'class="h5" title="facture · edf, week of 12 Oct: 10 messages"' in html
    assert 'class="h0" title="facture · edf, week of 1 Oct: 0 messages"' in html
    assert 'class="h1" title="vol · air, week of 12 Oct: 1 message"' in html
    # A week label every four weeks, counted from the current one; the rest for
    # screen readers only.
    assert '<span class="week">12 Oct</span>' in html
    assert '<span class="week">8 Oct</span>' in html and '<span class="week">4 Oct</span>' in html
    assert '<span class="sr-only">11 Oct</span>' in html
    assert "<table" in html and html.count("<table") == 1  # no table of numbers below
    assert charts.theme_heatmap([], weeks, [], title="t", sub="s") == ""
    assert charts.theme_heatmap(["a"], weeks, [[0] * 12], title="t", sub="s") == ""


def test_theme_names_are_escaped():
    html = charts.theme_heatmap(
        ["<b>x</b>"], ["1 Oct"], [[3]], title="Themes", sub="s", label_every=1
    )
    assert "<b>x</b>" not in html and "&lt;b&gt;x&lt;/b&gt;" in html


def _figures(**themes_figures):
    return {"themes_wanted": True, "themes": None, "themes_reading": False, **themes_figures}


def test_the_overview_shows_the_themes_or_says_why_not():
    dates, subjects, matrix, _ = _mail()
    found = find_themes(dates, subjects, matrix, now=NOW)
    html = ui._themes_chart(_figures(themes=found))
    assert "Themes of your mail" in html
    assert "90 messages received in the last 12 weeks" in html
    assert '<span class="week">7 Dec</span>' in html  # the current week, labelled

    assert "Search by meaning too" in ui._themes_chart(_figures(themes_wanted=False))
    assert "Grouping your mail by theme." in ui._themes_chart(_figures())
    assert "could not be found" in ui._themes_chart(
        _figures(themes=Themes(reason="failed"))
    )
    few = Themes(messages=12, reason="few", weeks=week_starts(NOW))
    assert "Too few messages: 12 in 12 weeks, 40 needed." in ui._themes_chart(
        _figures(themes=few)
    )
    assert "still reading your mail" in ui._themes_chart(
        _figures(themes=few, themes_reading=True)
    )


def test_never_more_than_ten_themes_the_closest_are_merged():
    words = ["pomme", "poire", "cerise", "prune", "fraise", "melon", "orange", "citron",
             "banane", "mangue", "kiwi", "figue", "raisin", "abricot", "ananas"]
    rng = np.random.default_rng(2)
    centres = rng.normal(size=(len(words), 48))
    centres[1] = centres[0] + rng.normal(scale=0.2, size=48)  # pears, close to apples
    starts = week_starts(NOW)
    dates, subjects, vectors, truth = [], [], [], []
    for t, word in enumerate(words):
        for i in range(20 + t):
            vector = centres[t] + rng.normal(scale=0.1, size=48)
            vectors.append(np.rint(vector / np.linalg.norm(vector) * 127))
            subjects.append(f"Panier {word} {word}s")
            dates.append(starts[i % 12] + 60 * t)
            truth.append(word)
    found = find_themes(dates, subjects, np.array(vectors, dtype=np.int8), now=NOW)
    assert len(found.labels) == themes.SHOWN
    assert "Other" not in found.labels
    assert sum(map(sum, found.counts)) == found.messages == len(subjects)
    totals = [sum(row) for row in found.counts]
    assert totals == sorted(totals, reverse=True)
    # Apples and pears, the closest, share a theme.
    assert any({"pomme", "poire"} <= set(label.split(" · ")) for label in found.labels)
