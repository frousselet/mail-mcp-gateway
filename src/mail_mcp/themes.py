"""The themes of a person's mail, found by meaning, over all of it.

All the mail received is grouped by what it is about: the vector of each
message (:mod:`mail_mcp.semantic`), with the mean of all of them taken away,
beside the TF-IDF of the words of its subject, weighed alike. Spherical
k-means makes up to :data:`MAX_GROUPS` fine groups (each message goes to the
closest of ``k`` directions, which then move to the middle of their
messages; the tightest of :data:`TRIES` starts is kept), and the closest
groups are merged until :data:`SHOWN` themes remain. The groups are made on
:data:`SAMPLE` messages at most, drawn at random; every message then goes to
the theme of the closest group. Each theme is named by the words of its
subjects that set it apart from the others (their frequency in the theme,
weighed by how rare they are in the rest: class-based TF-IDF); themes named
by the same words are one. Nothing is chosen in advance, so the names are
only as good as the subjects.

The index is read a page at a time on the event loop, and the grouping runs
in a thread, once an hour at most for a given set of mailboxes; the
dashboard shows the last result as a cloud.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import math
import re
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

logger = logging.getLogger("mail-mcp.themes")

# Dates before this are broken (a missing Date read as 1970, mostly).
EARLIEST = datetime(1990, 1, 1).timestamp()
MIN_MESSAGES = 40  # fewer, and there is nothing to group
SHOWN = 40  # themes at most in the cloud
MAX_GROUPS = 60  # first grouping, finer: each group is about one thing
MIN_GROUPS = 3
SAMPLE = 6000  # messages the groups are made on; the rest join the closest
CHUNK = 4096  # messages turned into numbers at a time
READ_PAGE = 5000  # rows read from the index at a time
ITERATIONS = 30
TRIES = 5  # starts of the grouping; the tightest is kept
VOCABULARY = 1000  # subject words weighed, the most common ones
LABEL_WORDS = 2  # short names: the cloud has many
MAX_AGE = 3600  # seconds a result is shown before it is worked out again

_WORD_RE = re.compile(r"[^\W\d_]{3,}", re.UNICODE)
# Words that say nothing of a theme: French and English function words, and
# what mail clients put in subjects.
_STOP_TEXT = """
    les des une est pas pour par sur dans avec aux que qui quoi dont ces ses mes tes nos vos
    leur leurs son sans sous entre vers chez mais donc car comme plus moins tres tout tous
    toute toutes cette cet celui celle ceux elles ils nous vous elle lui moi toi etre avoir
    fait faire peut sont ont avez avons sera ete votre notre vos mon ton sa ma ta
    the and for with from your you our are this that was were has have had will can not
    but all any new now out get got its his her him she they them their what when where who
    how why about into over just more most only than then there these those very via per
    re fw fwd tr ref objet subject message messages mail email mails emails
    bonjour hello merci thanks info infos information informations rappel reminder
    nouveau nouvelle nouveaux new update mise jour
"""
STOP_WORDS = frozenset(_STOP_TEXT.split())


@dataclass
class Themes:
    """Themes and their messages, biggest first; "Other" last, when some
    messages say nothing in their subjects."""

    labels: list[str] = field(default_factory=list)
    counts: list[int] = field(default_factory=list)
    messages: int = 0  # messages grouped
    first: float | None = None  # date of the oldest
    reason: str = ""  # why there are none
    made_at: float = 0.0


@functools.lru_cache(maxsize=65536)
def _fold(word: str) -> str:
    plain = unicodedata.normalize("NFKD", word.lower())
    return "".join(c for c in plain if not unicodedata.combining(c))


def _words(subject: str) -> list[tuple[str, str]]:
    """``(folded, as written)`` of the telling words of a subject, once each."""
    seen: set[str] = set()
    out: list[tuple[str, str]] = []
    for match in _WORD_RE.finditer(subject or ""):
        written = match.group(0)
        key = _fold(written)
        if key in STOP_WORDS or key in seen:
            continue
        seen.add(key)
        out.append((key, written))
    return out


def _cluster(x: Any, k: int, seed: int = 0) -> tuple[Any, float, Any]:
    """Spherical k-means on unit rows, k-means++ start: ``(group of each
    row, tightness, middles)``, the tightness being the summed similarity of
    each row to the middle of its group."""
    import numpy as np

    rng = np.random.default_rng(seed)
    n = len(x)
    centres = np.empty((k, x.shape[1]), dtype=np.float32)
    centres[0] = x[rng.integers(n)]
    distance = 1.0 - x @ centres[0]
    for i in range(1, k):
        weights = np.clip(distance, 0, None) ** 2
        total = weights.sum()
        pick = rng.choice(n, p=weights / total) if total > 0 else rng.integers(n)
        centres[i] = x[pick]
        distance = np.minimum(distance, 1.0 - x @ centres[i])
    assigned = np.full(n, -1)
    for _ in range(ITERATIONS):
        now = np.argmax(x @ centres.T, axis=1)
        if np.array_equal(now, assigned):
            break
        assigned = now
        for i in range(k):
            members = x[assigned == i]
            if len(members):
                centre = members.sum(axis=0)
                centres[i] = centre / (np.linalg.norm(centre) or 1.0)
            else:  # an empty group takes the row farthest from its own
                worst = int(np.argmin(np.max(x @ centres.T, axis=1)))
                centres[i] = x[worst]
    tightness = float(np.sum(np.max(x @ centres.T, axis=1)))
    return assigned, tightness, centres


def _grouped(x: Any, k: int) -> tuple[Any, Any]:
    """``(middles of the fine groups, theme of each)``: ``k`` fine groups
    (the tightest of :data:`TRIES` starts), then the two closest groups
    merged, again and again, until two thirds of them remain,
    :data:`SHOWN` at most (closeness: the average similarity of their rows,
    two by two)."""
    import numpy as np

    assigned, _, centres = max(
        (_cluster(x, k, seed) for seed in range(TRIES)), key=lambda r: r[1]
    )
    groups = [int(g) for g in np.unique(assigned)]
    members = {g: [g] for g in groups}
    sizes = {g: int(np.sum(assigned == g)) for g in groups}
    sums = {g: x[assigned == g].sum(axis=0) for g in groups}
    wanted = max(MIN_GROUPS, min(SHOWN, round(len(groups) * 2 / 3)))
    while len(members) > wanted:
        keys = sorted(members)
        _, first, second = max(
            (float(sums[a] @ sums[b]) / (sizes[a] * sizes[b]), a, b)
            for i, a in enumerate(keys)
            for b in keys[i + 1 :]
        )
        members[first] += members.pop(second)
        sizes[first] += sizes.pop(second)
        sums[first] = sums[first] + sums.pop(second)
    theme_of = {}
    for theme, merged in enumerate(members.values()):
        for group in merged:
            theme_of[group] = theme
    return centres[groups], np.array([theme_of[g] for g in groups], dtype=np.int64)


class _Words:
    """The subject words of every message, read once: which are weighed
    (the :data:`VOCABULARY` most common, seen more than once), how rare each
    one is, and how it is most often written."""

    def __init__(self, subjects: list[str]):
        self.keys: list[tuple[str, ...]] = []
        pairs: Counter = Counter()
        for subject in subjects:
            words = _words(subject)
            self.keys.append(tuple(key for key, _ in words))
            pairs.update(words)
        seen: Counter = Counter()
        best: dict[str, tuple[int, str]] = {}
        for (key, written), times in pairs.items():
            seen[key] += times
            if times > best.get(key, (0, ""))[0]:  # the first seen, if as common
                best[key] = (times, written)
        self.written = {key: written for key, (_, written) in best.items()}
        common = [key for key, count in seen.most_common(VOCABULARY) if count > 1]
        self.column = {key: i for i, key in enumerate(common)}
        total = max(1, len(subjects))
        self.weight = [math.log(total / seen[key]) for key in common]

    def matrix(self, rows: Any) -> Any:
        """TF-IDF of the subject words of these messages, one unit row each
        (zeros when a subject has no word seen elsewhere)."""
        import numpy as np

        out = np.zeros((len(rows), len(self.column)), dtype=np.float32)
        for r, row in enumerate(rows):
            for key in self.keys[row]:
                column = self.column.get(key)
                if column is not None:
                    out[r, column] = self.weight[column]
        out /= np.maximum(np.linalg.norm(out, axis=1), 1e-6)[:, None]
        return out

    def labels(self, assigned: Any, k: int) -> list[str]:
        """Each theme's most telling subject words (class-based TF-IDF)."""
        per_theme = [Counter() for _ in range(k)]
        for keys, theme in zip(self.keys, assigned, strict=True):
            per_theme[int(theme)].update(keys)
        overall: Counter = Counter()
        for counts in per_theme:
            overall.update(counts)
        average = sum(overall.values()) / max(1, k)
        labels = []
        for counts in per_theme:
            size = sum(counts.values()) or 1
            scored = sorted(
                counts,
                key=lambda word: (
                    -(counts[word] / size) * math.log(1 + average / overall[word]),
                    word,
                ),
            )
            # A word seen once says nothing of a theme.
            chosen = [word for word in scored if counts[word] > 1][:LABEL_WORDS]
            labels.append(
                " · ".join(self.written[word].lower() for word in chosen)
            )
        return labels


def find_themes(
    dates: list[float | None], subjects: list[str], matrix: Any, *, now: float
) -> Themes:
    """Group the messages by meaning and count the messages of each theme."""
    import numpy as np

    vectors = np.asarray(matrix)
    count = len(subjects) if vectors.ndim == 2 and len(vectors) == len(subjects) else 0
    norms = np.concatenate(
        [np.zeros(0, dtype=np.float32)]
        + [
            np.linalg.norm(vectors[i : i + CHUNK].astype(np.float32), axis=1)
            for i in range(0, count, CHUNK)
        ]
    )
    keep = np.flatnonzero(norms > 0)
    if len(keep) < MIN_MESSAGES:
        return Themes(messages=len(keep), reason="few", made_at=now)
    words = _Words([subjects[i] for i in keep])

    def meaning(rows: Any) -> Any:
        return vectors[keep[rows]].astype(np.float32) / norms[keep[rows]][:, None]

    # The vectors of a model all lean the same way (any two messages look
    # alike); taking their mean away leaves what sets each one apart.
    middle = sum(
        meaning(np.arange(i, min(i + CHUNK, len(keep)))).sum(axis=0)
        for i in range(0, len(keep), CHUNK)
    ) / len(keep)

    def features(rows: Any) -> Any:
        x = meaning(rows) - middle
        x /= np.maximum(np.linalg.norm(x, axis=1), 1e-6)[:, None]
        # Meaning and subject words, weighed alike: the small model alone
        # puts short notices of unrelated things together.
        x = np.hstack([x, words.matrix(rows)])
        x /= np.maximum(np.linalg.norm(x, axis=1), 1e-6)[:, None]
        return x

    sample = (
        np.sort(np.random.default_rng(0).choice(len(keep), SAMPLE, replace=False))
        if len(keep) > SAMPLE
        else np.arange(len(keep))
    )
    centres, theme_of = _grouped(
        features(sample), max(MIN_GROUPS, min(MAX_GROUPS, round(math.sqrt(len(sample)))))
    )
    assigned = np.concatenate([
        theme_of[np.argmax(features(np.arange(i, min(i + CHUNK, len(keep)))) @ centres.T, axis=1)]
        for i in range(0, len(keep), CHUNK)
    ])
    k = int(theme_of.max()) + 1
    labels = words.labels(assigned, k)
    sizes = np.bincount(assigned, minlength=k).tolist()
    # Two themes named by the same words are one for whoever reads them: the
    # biggest gives the name.
    merged: dict[tuple[str, ...], tuple[str, int]] = {}
    for i in sorted(range(k), key=lambda i: -sizes[i]):
        name = labels[i] or "Other"
        key = tuple(sorted(name.split(" · ")))
        known, size = merged.get(key, (name, 0))
        merged[key] = (known, size + sizes[i])
    rows = sorted(
        (item for item in merged.values() if item[1]),
        key=lambda item: (item[0] == "Other", -item[1], item[0]),
    )
    known_dates = [
        date for date in (dates[i] for i in keep) if date is not None and date >= EARLIEST
    ]
    return Themes(
        labels=[label for label, _ in rows],
        counts=[size for _, size in rows],
        messages=len(keep),
        first=min(known_dates) if known_dates else None,
        made_at=now,
    )


async def read_received(
    index: Any, account_ids: list[str]
) -> tuple[list[float | None], list[str], Any]:
    """``(dates, subjects, int8 matrix)`` of all the mail received that has a
    vector, read from the index a page at a time so that the event loop
    serves the others in between. A vector of another width than the first
    is left out."""
    import numpy as np

    dates: list[float | None] = []
    subjects: list[str] = []
    blocks = []
    width = 0
    after = 0
    while True:
        page = index.received_page(account_ids, after=after, limit=READ_PAGE)
        vectors = []
        for _, date, subject, vector in page:
            width = width or len(vector)
            if len(vector) != width:
                continue
            dates.append(None if date is None else float(date))
            subjects.append(subject or "")
            vectors.append(vector)
        if vectors:
            blocks.append(
                np.frombuffer(b"".join(vectors), dtype=np.int8).reshape(len(vectors), width)
            )
        if len(page) < READ_PAGE:
            break
        after = page[-1][0]
        await asyncio.sleep(0)
    matrix = np.concatenate(blocks) if blocks else np.zeros((0, 0), dtype=np.int8)
    return dates, subjects, matrix


class ThemeCache:
    """The last themes of each set of mailboxes, worked out in a thread."""

    def __init__(self, max_age: float = MAX_AGE):
        self.max_age = max_age
        self._results: dict[tuple[str, ...], Themes] = {}
        self._tasks: dict[tuple[str, ...], asyncio.Task] = {}

    def result(self, account_ids: list[str]) -> Themes | None:
        return self._results.get(tuple(sorted(account_ids)))

    def pending(self, account_ids: list[str]) -> bool:
        task = self._tasks.get(tuple(sorted(account_ids)))
        return task is not None and not task.done()

    def refresh(self, index: Any, account_ids: list[str], now: float | None = None) -> None:
        """Work the themes out again in the background when they are missing
        or older than :attr:`max_age`."""
        key = tuple(sorted(account_ids))
        if not key or self.pending(account_ids):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # called outside the server: nothing to run it on
            return
        now = time.time() if now is None else now
        known = self._results.get(key)
        if known is not None and now - known.made_at < self.max_age:
            return
        self._tasks[key] = loop.create_task(self._work(index, key, now))

    async def _work(self, index: Any, key: tuple[str, ...], now: float) -> None:
        try:
            dates, subjects, matrix = await read_received(index, list(key))
            self._results[key] = await asyncio.to_thread(
                find_themes, dates, subjects, matrix, now=now
            )
        except Exception:
            logger.exception("Finding the themes of the mail failed")
            self._results[key] = Themes(reason="failed", made_at=now)
