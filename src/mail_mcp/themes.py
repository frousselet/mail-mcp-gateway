"""The themes of a person's mail, found by meaning, week by week.

The mail received over the last :data:`WEEKS` weeks is grouped by what it is
about: the vector of each message (:mod:`mail_mcp.semantic`), with the mean
of all of them taken away, beside the TF-IDF of the words of its subject,
weighed alike. Spherical k-means makes up to :data:`MAX_GROUPS` fine groups
(each message goes to the closest of ``k`` directions, which then move to the
middle of their messages; the tightest of :data:`TRIES` starts is kept), and
the closest groups are merged until :data:`SHOWN` themes remain. Each theme
is named by the words of its subjects that set it apart from the others
(their frequency in the theme, weighed by how rare they are in the rest:
class-based TF-IDF); themes named by the same words are one. Nothing is
chosen in advance, so the names are only as good as the subjects.

The work runs in a thread, once an hour at most for a given set of mailboxes;
the dashboard shows the last result.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

logger = logging.getLogger("mail-mcp.themes")

WEEKS = 12
MIN_MESSAGES = 40  # fewer, and there is nothing to group
SHOWN = 10  # themes at most, one row each
MAX_GROUPS = 20  # first grouping, finer: each group is about one thing
MIN_GROUPS = 3
ITERATIONS = 30
TRIES = 5  # starts of the grouping; the tightest is kept
VOCABULARY = 1000  # subject words weighed, the most common ones
LABEL_WORDS = 3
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
    """Themes by week: ``counts[theme][week]`` messages."""

    labels: list[str] = field(default_factory=list)
    weeks: list[float] = field(default_factory=list)  # each week's first moment
    counts: list[list[int]] = field(default_factory=list)
    messages: int = 0  # messages grouped
    reason: str = ""  # why there are none
    made_at: float = 0.0


def week_starts(now: float, weeks: int = WEEKS) -> list[float]:
    """The first moment (Monday 00:00, local time) of each of the last weeks,
    the current one last."""
    # Naive local times: each Monday is turned into a moment with the offset
    # of its own date, so a change to or from summer time moves nothing.
    today = datetime.fromtimestamp(now)
    monday = (today - timedelta(days=today.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return [(monday - timedelta(weeks=weeks - 1 - i)).timestamp() for i in range(weeks)]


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


def _cluster(x: Any, k: int, seed: int = 0) -> tuple[Any, float]:
    """Spherical k-means on unit rows, k-means++ start: ``(group of each
    row, tightness)``, the tightness being the summed similarity of each row
    to the middle of its group."""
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
    return assigned, tightness


def _grouped(x: Any, k: int) -> Any:
    """The theme of each row: ``k`` fine groups (the tightest of
    :data:`TRIES` starts), then the two closest groups merged, again and again,
    until :data:`SHOWN` remain (closeness: the average similarity of their
    rows, two by two)."""
    import numpy as np

    assigned, _ = max((_cluster(x, k, seed) for seed in range(TRIES)), key=lambda r: r[1])
    members = {int(g): np.flatnonzero(assigned == g) for g in np.unique(assigned)}
    sums = {g: x[rows].sum(axis=0) for g, rows in members.items()}
    while len(members) > SHOWN:
        keys = sorted(members)
        _, first, second = max(
            (float(sums[a] @ sums[b]) / (len(members[a]) * len(members[b])), a, b)
            for i, a in enumerate(keys)
            for b in keys[i + 1 :]
        )
        members[first] = np.concatenate([members[first], members.pop(second)])
        sums[first] = sums[first] + sums.pop(second)
    out = np.empty(len(x), dtype=np.int64)
    for theme, rows in enumerate(members.values()):
        out[rows] = theme
    return out


def _word_matrix(subjects: list[str]) -> Any:
    """TF-IDF of the subject words, one unit row per message (zeros when a
    subject has no word seen elsewhere)."""
    import numpy as np

    keys = [[key for key, _ in _words(subject)] for subject in subjects]
    seen = Counter(key for row in keys for key in row)
    common = [key for key, count in seen.most_common(VOCABULARY) if count > 1]
    column = {key: i for i, key in enumerate(common)}
    out = np.zeros((len(subjects), len(common)), dtype=np.float32)
    for r, row in enumerate(keys):
        for key in row:
            if key in column:
                out[r, column[key]] = math.log(len(subjects) / seen[key])
    norms = np.linalg.norm(out, axis=1)
    out /= np.maximum(norms, 1e-6)[:, None]
    return out


def _labels(subjects: list[str], assigned: Any, k: int) -> list[str]:
    """Each theme's most telling subject words (class-based TF-IDF)."""
    per_theme = [Counter() for _ in range(k)]
    spelling: dict[str, Counter] = {}
    for subject, theme in zip(subjects, assigned, strict=True):
        for key, written in _words(subject):
            per_theme[int(theme)][key] += 1
            spelling.setdefault(key, Counter())[written] += 1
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
        labels.append(" · ".join(spelling[word].most_common(1)[0][0].lower() for word in chosen))
    return labels


def find_themes(
    dates: list[float], subjects: list[str], matrix: Any, *, now: float, weeks: int = WEEKS
) -> Themes:
    """Group the messages by meaning and count each theme week by week."""
    import numpy as np

    starts = week_starts(now, weeks)
    x = np.asarray(matrix, dtype=np.float32)
    norms = np.linalg.norm(x, axis=1) if len(x) else np.zeros(0)
    keep = [
        i for i, date in enumerate(dates) if date >= starts[0] and norms[i] > 0
    ]
    if len(keep) < MIN_MESSAGES:
        return Themes(weeks=starts, messages=len(keep), reason="few", made_at=now)
    x = x[keep] / norms[keep][:, None]
    # The vectors of a model all lean the same way (any two messages look
    # alike); taking their mean away leaves what sets each one apart.
    x = x - x.mean(axis=0)
    x /= np.maximum(np.linalg.norm(x, axis=1), 1e-6)[:, None]
    kept_dates = [dates[i] for i in keep]
    kept_subjects = [subjects[i] for i in keep]
    # Meaning and subject words, weighed alike: the small model alone puts
    # short notices of unrelated things together.
    x = np.hstack([x, _word_matrix(kept_subjects)])
    x /= np.maximum(np.linalg.norm(x, axis=1), 1e-6)[:, None]
    assigned = _grouped(x, max(MIN_GROUPS, min(MAX_GROUPS, round(math.sqrt(len(keep))))))
    k = int(assigned.max()) + 1
    labels = _labels(kept_subjects, assigned, k)
    counts = [[0] * weeks for _ in range(k)]
    for date, theme in zip(kept_dates, assigned, strict=True):
        week = sum(1 for start in starts if start <= date) - 1
        counts[int(theme)][week] += 1
    # Two themes named by the same words are one for whoever reads them: the
    # biggest gives the name.
    merged: dict[tuple[str, ...], tuple[str, list[int]]] = {}
    for i in sorted(range(k), key=lambda i: -sum(counts[i])):
        name = labels[i] or "Other"
        key = tuple(sorted(name.split(" · ")))
        known, row = merged.get(key, (name, [0] * weeks))
        merged[key] = (known, [a + b for a, b in zip(row, counts[i], strict=True)])
    rows = sorted(
        (item for item in merged.values() if sum(item[1])),
        key=lambda item: (item[0] == "Other", -sum(item[1]), item[0]),
    )
    return Themes(
        labels=[label for label, _ in rows],
        weeks=starts,
        counts=[row for _, row in rows],
        messages=len(keep),
        made_at=now,
    )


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
        """Work the themes out again in the background when they are missing,
        older than :attr:`max_age`, or from an earlier week."""
        key = tuple(sorted(account_ids))
        if not key or self.pending(account_ids):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # called outside the server: nothing to run it on
            return
        now = time.time() if now is None else now
        known = self._results.get(key)
        if (
            known is not None
            and now - known.made_at < self.max_age
            and (not known.weeks or known.weeks[-1] == week_starts(now, 1)[0])
        ):
            return
        # The index is read here, on the event loop; only the grouping runs
        # in a thread.
        dates, subjects, matrix = index.received_vectors(list(key), week_starts(now)[0])
        self._tasks[key] = loop.create_task(
            self._work(key, dates, subjects, matrix, now)
        )

    async def _work(self, key, dates, subjects, matrix, now) -> None:
        try:
            self._results[key] = await asyncio.to_thread(
                find_themes, dates, subjects, matrix, now=now
            )
        except Exception:
            logger.exception("Finding the themes of the mail failed")
            self._results[key] = Themes(reason="failed", made_at=now)
