"""The themes of the mail: grouped by meaning over all of it, named from a
list first, then by a small language model."""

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


def _centres(seed: int = 1):
    return np.random.default_rng(seed).normal(size=(len(TOPICS), 32))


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


def _listed(*pairs: tuple[str, int], seed: int = 1):
    """``(name, vector)`` of listed themes, each in the direction of a topic."""
    centres = _centres(seed)
    return [(name, centres[t] / np.linalg.norm(centres[t])) for name, t in pairs]


class Namer:
    """Answers as a language model would, and keeps what it was asked."""

    def __init__(self, answer=None):
        self.answer = answer or (lambda lines: "Voyages en avion")
        self.asked: list[tuple[list[list[str]], list[list[str]]]] = []

    def __call__(self, groups, offered):
        self.asked.append((groups, offered))
        return [self.answer(lines) for lines in groups]


def test_groups_take_a_listed_theme_and_the_model_names_the_others():
    dates, subjects, matrix, _ = _mail()
    namer = Namer()
    found = find_themes(dates, subjects, matrix, now=NOW, namer=namer,
                        listed=_listed(("Factures", 0), ("Logement", 1)))
    assert found.reason == "" and found.model_problem == ""
    assert dict(zip(found.labels, found.counts, strict=True)) == {
        "Factures": 30, "Logement": 30, "Voyages en avion": 30}
    assert found.messages == sum(found.counts) == 90
    assert found.by_list >= 2 and found.by_model >= 1 and found.unnamed == 0
    # The model was asked once, about the trips only, with the list offered.
    # Each group is offered the closest names of the list, three at most.
    [(groups, offered)] = namer.asked
    assert len(offered) == len(groups)
    assert all(sorted(names) == ["Factures", "Logement"] for names in offered)
    assert all(set(lines) <= set(TOPICS["trips"]) for lines in groups)
    assert all(len(lines) == len(set(lines)) <= themes.SHOWN_SUBJECTS for lines in groups)
    assert found.first == dates[0]  # all the mail, whatever its age


def test_a_name_from_the_model_that_the_list_holds_joins_that_theme():
    dates, subjects, matrix, _ = _mail()
    # "Logement" is listed, but in no topic's direction: the model names the
    # flats with it, and the trips with a name of their own, quoted.
    unrelated = np.random.default_rng(9).normal(size=32)
    namer = Namer(lambda lines: "« logement »." if "syndic" in lines[0].lower() else "Thème : vols")
    found = find_themes(dates, subjects, matrix, now=NOW, namer=namer,
                        listed=[*_listed(("Factures", 0)), ("Logement", unrelated)])
    assert dict(zip(found.labels, found.counts, strict=True)) == {
        "Factures": 30, "Logement": 30, "Vols": 30}


def test_without_a_list_or_a_model_every_group_is_other():
    dates, subjects, matrix, _ = _mail()
    found = find_themes(dates, subjects, matrix, now=NOW)
    assert found.labels == ["Other"] and found.counts == [90]
    assert found.by_list == found.by_model == 0 and found.unnamed > 0


def test_names_are_remembered_and_the_model_asked_about_new_groups_only():
    dates, subjects, matrix, _ = _mail()
    listed = _listed(("Factures", 0))
    first = find_themes(dates, subjects, matrix, now=NOW, listed=listed, namer=Namer(
        lambda lines: "Logement" if "syndic" in lines[0].lower() else "Voyages"))
    assert first.memory and {name for _, name in first.memory} == {"Logement", "Voyages"}
    again = Namer()
    second = find_themes(dates, subjects, matrix, now=NOW, listed=listed, namer=again,
                         memory=first.memory)
    assert again.asked == []
    assert (second.labels, second.counts) == (first.labels, first.counts)
    assert second.by_model == first.by_model
    # Vectors of another model are no memory.
    stale = [(np.ones(8, dtype=np.float32), "Ancien")]
    third = find_themes(dates, subjects, matrix, now=NOW, listed=listed, memory=stale)
    assert "Ancien" not in third.labels


def test_a_model_that_fails_leaves_the_list_and_other():
    dates, subjects, matrix, _ = _mail()

    def broken(groups, listed):
        raise RuntimeError("SIGILL")

    found = find_themes(dates, subjects, matrix, now=NOW, namer=broken,
                        listed=_listed(("Factures", 0), ("Logement", 1)))
    assert found.model_problem == "SIGILL" and found.memory == []
    assert dict(zip(found.labels, found.counts, strict=True)) == {
        "Factures": 30, "Logement": 30, "Other": 30}


@pytest.mark.parametrize(("answer", "name"), [
    ("Voyages", "Voyages"),
    ("  « factures » . ", "Factures"),
    ("Thème : Banque en ligne", "Banque en ligne"),
    ('"Sécurité des comptes"', "Sécurité des comptes"),
    ("", ""),
    ("Ce groupe parle de beaucoup de choses très différentes", ""),
    ("x" * 41, ""),
])
def test_what_the_model_says_is_cleaned_into_a_name(answer, name):
    assert themes.clean_name(answer) == name


def test_the_list_is_read_a_line_a_theme():
    default = themes.parse_list(None)
    assert len(default) == 20 and default[0].name == "Factures"
    assert default[0].texts[0] == "Factures" and len(default[0].texts) == 3  # French, English
    listed = themes.parse_list(
        "# mes thèmes\n\nBanque : virement ; transfer\nbanque : doublon\n  Jardin  \n"
        + "Très long nom de thème qui dépasse la limite permise : x\n"
    )
    assert [theme.name for theme in listed] == [
        "Banque", "Jardin", "Très long nom de thème qui dépasse la li"]
    assert listed[0].texts == ("Banque", "virement", "transfer")
    assert listed[1].texts == ("Jardin",)
    many = "\n".join(f"Thème {i}" for i in range(100))
    assert len(themes.parse_list(many)) == 100  # no ceiling on a list
    assert themes.parse_list("") == []
    assert themes.fold_name("Sécurité  des Comptes") == themes.fold_name("securite des comptes")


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
    found = find_themes(dates, subjects, matrix, now=NOW, namer=Namer(),
                        listed=_listed(("Factures", 0), ("Logement", 1)))
    assert dict(zip(found.labels, found.counts, strict=True)) == {
        "Factures": 60, "Logement": 60, "Voyages en avion": 60}


def test_the_grouping_gives_the_same_themes_each_time():
    dates, subjects, matrix, _ = _mail()
    listed = _listed(("Factures", 0))
    first = find_themes(dates, subjects, matrix, now=NOW, listed=listed, namer=Namer())
    again = find_themes(dates, subjects, matrix, now=NOW, listed=listed, namer=Namer())
    assert (first.labels, first.counts) == (again.labels, again.counts)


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
        self.names: dict[tuple[str, ...], list[tuple[bytes, str]]] = {}
        self.saved = 0

    def received_page(self, account_ids, *, after=0, limit=5000):
        if not after:
            self.calls.append(account_ids)
        self.pages += 1
        return [row for row in self.rows if row[0] > after][:limit]

    def theme_names(self, account_ids):
        return list(self.names.get(tuple(sorted(account_ids)), []))

    def set_theme_names(self, account_ids, names):
        key = tuple(sorted(account_ids))
        if self.names.get(key) == names:
            return False
        self.names[key] = list(names)
        return True

    async def save(self, *, force=False):
        self.saved += 1
        return True


async def _settle(cache: ThemeCache) -> None:
    for task in list(cache._tasks.values()):
        await task


class Embedder:
    """Vectors of the texts of the list: each theme's name in a topic's direction."""

    available = True

    def __init__(self):
        self.asked: list[str] = []
        self.centres = _centres()

    async def query(self, text):
        self.asked.append(text)
        t = {"Factures": 0, "Logement": 1}.get(text)
        vector = self.centres[t] if t is not None else np.random.default_rng(len(text)).normal(
            size=32)
        return (vector / np.linalg.norm(vector)).astype(np.float32)


class ModelNamer:
    """As mail_mcp.namer.Namer: available, and names groups (slowly)."""

    available = True

    def __init__(self):
        self.calls = 0

    def name_groups(self, groups, offered):
        self.calls += 1
        return ["Voyages" for _ in groups]


async def test_the_cache_works_the_themes_out_in_the_background_once_an_hour():
    dates, subjects, matrix, _ = _mail()
    index = FakeIndex((dates, subjects, matrix))
    cache = ThemeCache()
    embedder, namer = Embedder(), ModelNamer()
    listed = "Factures : facture\nLogement"
    assert cache.result(["a"]) is None
    cache.refresh(index, ["b", "a"], now=NOW, listed=listed, embedder=embedder, namer=namer)
    assert cache.pending(["a", "b"])
    cache.refresh(index, ["a", "b"], now=NOW, listed=listed)  # already under way
    await _settle(cache)
    assert not cache.pending(["a", "b"])
    found = cache.result(["a", "b"])
    assert dict(zip(found.labels, found.counts, strict=True)) == {
        "Factures": 30, "Logement": 30, "Voyages": 30}
    assert index.calls == [["a", "b"]] and namer.calls == 1
    assert embedder.asked == ["Factures", "facture", "Logement"]

    cache.refresh(index, ["a", "b"], now=NOW + 600, listed=listed)  # still fresh
    assert len(index.calls) == 1
    cache.refresh(index, ["a", "b"], now=NOW + 3700, listed=listed, embedder=embedder,
                  namer=namer)
    await _settle(cache)
    # Read again; the list's vectors and the model's names were kept.
    assert len(index.calls) == 2 and namer.calls == 1 and len(embedder.asked) == 3
    assert cache.result(["a", "b"]).labels == found.labels

    # Another list: worked out again at once, the trips still named.
    cache.refresh(index, ["a", "b"], now=NOW + 3800, listed="Factures", embedder=embedder,
                  namer=namer)
    await _settle(cache)
    other = cache.result(["a", "b"])
    assert len(index.calls) == 3 and "Logement" not in other.labels
    assert "Factures" in other.labels and "Voyages" in other.labels


async def test_the_model_is_not_asked_again_after_a_restart():
    dates, subjects, matrix, _ = _mail()
    index = FakeIndex((dates, subjects, matrix))
    embedder, namer = Embedder(), ModelNamer()
    listed = "Factures : facture\nLogement"
    first = ThemeCache()
    first.refresh(index, ["a"], now=NOW, listed=listed, embedder=embedder, namer=namer)
    await _settle(first)
    assert namer.calls == 1 and index.saved == 1  # saved at once, sealed with the mail
    assert {name for _, name in index.theme_names(["a"])} == {"Voyages"}

    restarted = ThemeCache()
    restarted.refresh(index, ["a"], now=NOW + 60, listed=listed, embedder=embedder, namer=namer)
    await _settle(restarted)
    assert namer.calls == 1 and index.saved == 1
    assert "Voyages" in restarted.result(["a"]).labels


async def test_names_stay_while_the_model_cannot_run():
    dates, subjects, matrix, _ = _mail()
    index = FakeIndex((dates, subjects, matrix))
    kept = [(np.ones(32, dtype=np.float32).tobytes(), "Ancien nom")]
    index.names[("a",)] = list(kept)

    class Broken(ModelNamer):
        def name_groups(self, groups, offered):
            raise RuntimeError("the language model process stopped")

    cache = ThemeCache()
    cache.refresh(index, ["a"], now=NOW, listed="Factures", embedder=Embedder(), namer=Broken())
    await _settle(cache)
    assert cache.result(["a"]).model_problem
    assert index.names[("a",)] == kept and index.saved == 0


async def test_without_the_models_the_cloud_still_comes():
    dates, subjects, matrix, _ = _mail()
    cache = ThemeCache()
    cache.refresh(FakeIndex((dates, subjects, matrix)), ["a"], now=NOW)
    await _settle(cache)
    assert cache.result(["a"]).labels == ["Other"]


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
    found = find_themes(dates, subjects, matrix, now=NOW, listed=_listed(("Factures", 0)),
                        namer=Namer())
    html = ui._themes_chart(_figures(themes=found))
    assert ">Themes<" in html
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

    assert '<a href="/themes">Edit the themes</a>' in html
    naming = ui._themes_chart(_figures(themes=other, themes_naming=True))
    assert "950 messages received. Naming more themes</span>" in naming

    assert "\u201cNatural-language search\u201d" in ui._themes_chart(_figures(themes_wanted=False))
    assert "/themes" not in ui._themes_chart(_figures(themes_wanted=False))
    assert "Grouping your mail by theme." in ui._themes_chart(_figures())
    assert "could not be found" in ui._themes_chart(
        _figures(themes=Themes(reason="failed"))
    )
    few = Themes(messages=12, reason="few")
    assert "Too few messages: 12, 40 needed." in ui._themes_chart(_figures(themes=few))
    assert "still reading your mail" in ui._themes_chart(
        _figures(themes=few, themes_reading=True)
    )


def test_never_more_than_forty_themes_the_smallest_go_to_other(monkeypatch):
    monkeypatch.setattr(themes, "SHOWN", 10)
    monkeypatch.setattr(themes, "MAX_GROUPS", 20)
    words = ["pomme", "poire", "cerise", "prune", "fraise", "melon", "orange", "citron",
             "banane", "mangue", "kiwi", "figue", "raisin", "abricot", "ananas"]
    rng = np.random.default_rng(2)
    centres = rng.normal(size=(len(words), 48))
    subjects, vectors = [], []
    for t, word in enumerate(words):
        for _ in range(20 + t):
            vector = centres[t] + rng.normal(scale=0.1, size=48)
            vectors.append(np.rint(vector / np.linalg.norm(vector) * 127))
            subjects.append(f"Panier {word} {word}s")
    namer = Namer(lambda lines: lines[0].split()[1].capitalize())
    found = find_themes(
        [NOW] * len(subjects), subjects, np.array(vectors, dtype=np.int8), now=NOW, namer=namer
    )
    assert len(found.labels) == 11 and found.labels[-1] == "Other"
    assert sum(found.counts) == found.messages == len(subjects)
    assert found.counts[:-1] == sorted(found.counts[:-1], reverse=True)
    assert found.labels[0] == "Ananas"  # the biggest basket
