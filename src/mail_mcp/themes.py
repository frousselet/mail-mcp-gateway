"""The themes of a person's mail, found by meaning, over all of it, with
names a person reads.

All the mail received is grouped by what it is about: the vector of each
message (:mod:`mail_mcp.semantic`), with the mean of all of them taken away,
beside the TF-IDF of the words of its subject, weighed alike. Spherical
k-means makes up to :data:`MAX_GROUPS` fine groups (each message goes to the
closest of ``k`` directions, which then move to the middle of their
messages; the tightest of :data:`TRIES` starts is kept), on :data:`SAMPLE`
messages at most, drawn at random; every message then goes to the closest
group.

Each group is then named, in this order:

1. From a list of themes (:data:`DEFAULT_LIST`, or the person's own): each
   message leans to the listed theme closest by meaning (both centred on the
   mailbox, at :data:`LISTED_FLOOR` at least), and a group takes the theme
   that :data:`LISTED_SHARE` of its messages lean to.
2. A group that takes none keeps the name it had the last time, when its
   middle has hardly moved (:data:`SAME_GROUP`).
3. The others are named by a small language model on this server
   (:mod:`mail_mcp.namer`), from the subjects closest to their middle; a name
   the list holds goes to that theme.

Groups with the same name are one theme. Without a name, a group is "Other",
which the cloud leaves out.

The index is read a page at a time on the event loop, and the grouping runs
in a thread, once an hour at most for a given set of mailboxes and list;
the dashboard shows the last result as a cloud.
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
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from mail_mcp import jobs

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
MAX_AGE = 3600  # seconds a result is shown before it is worked out again
OTHER = "Other"
LISTED_FLOOR = 0.06  # similarity (centred) under which a message leans to no listed theme
LISTED_SHARE = 0.5  # of a group's messages that must lean to a listed theme for it to take it
SAME_GROUP = 0.92  # a group this close to one named before keeps its name
SHOWN_SUBJECTS = 12  # subjects of a group the language model reads, the closest to its middle
OFFERED = 3  # names of the list offered to the language model for a group, the closest
NAME_CHARS = 40  # of a theme's name
NAME_WORDS = 5  # a longer answer of the language model is no name
# The themes offered first: see src/mail_mcp/data/themes.txt.
DEFAULT_LIST = (Path(__file__).parent / "data" / "themes.txt").read_text(encoding="utf-8")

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
    # (middle, name) of the groups named by the language model or kept from
    # the time before: what the next run keeps when a group has hardly moved.
    memory: list[tuple[Any, str]] = field(default_factory=list, repr=False)
    by_list: int = 0  # groups named from the list
    by_model: int = 0  # groups named by the language model (this time or before)
    unnamed: int = 0  # groups left as "Other"
    model_problem: str = ""  # why the language model named nothing, if it did not


@dataclass(frozen=True)
class Listed:
    """A theme of the list: its name, and the texts the model reads of it."""

    name: str
    texts: tuple[str, ...]


def fold_name(name: str) -> str:
    """A theme's name as compared: no case, accent, quote or extra space."""
    plain = unicodedata.normalize("NFKD", name.casefold().replace("\u2019", "'"))
    return " ".join("".join(c for c in plain if not unicodedata.combining(c)).split())


def parse_list(text: str | None) -> list[Listed]:
    """The themes of a list written a line each (see :data:`DEFAULT_LIST`);
    None gives the default one. Blank lines and lines starting with # are
    skipped, and so is a name seen before."""
    out: list[Listed] = []
    seen: set[str] = set()
    for line in (DEFAULT_LIST if text is None else text).splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, _, words = line.partition(":")
        name = " ".join(name.split())[:NAME_CHARS].strip()
        if not name or fold_name(name) in seen:
            continue
        seen.add(fold_name(name))
        parts = tuple(" ".join(part.split()) for part in words.split(";") if part.strip())
        out.append(Listed(name, (name, *parts)))
    return out


def clean_name(answer: str) -> str:
    """The name in what the language model said, or "" when it said none."""
    text = " ".join((answer or "").split())
    for prefix in ("thème :", "thème:", "theme:", "nom :", "nom:", "name:"):
        if text.casefold().startswith(prefix):
            text = text[len(prefix):].strip()
    text = text.strip(" .,;:!?\"'`*_-\u00ab\u00bb\u201c\u201d\u2018\u2019")
    if not text or len(text.split()) > NAME_WORDS or len(text) > NAME_CHARS:
        return ""
    return text[0].upper() + text[1:]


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


Namer = Callable[[list[list[str]], list[list[str]]], list[str]]


def find_themes(
    dates: list[float | None],
    subjects: list[str],
    matrix: Any,
    *,
    now: float,
    listed: list[tuple[str, Any]] | None = None,
    namer: Namer | None = None,
    memory: list[tuple[Any, str]] | None = None,
) -> Themes:
    """Group the messages by meaning, name the groups and count the messages
    of each theme.

    ``listed``: ``(name, unit vector of its texts)`` of each theme of the
    list, in the model's space; ``namer``: names groups of subjects, given
    for each the names of the list closest to it (it may raise); ``memory``:
    what the last run
    remembered (:attr:`Themes.memory`).
    """
    import numpy as np

    listed = listed or []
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
        return Themes(messages=len(keep), reason="few", made_at=now, memory=list(memory or []))
    words = _Words([subjects[i] for i in keep])

    def meaning(rows: Any) -> Any:
        return vectors[keep[rows]].astype(np.float32) / norms[keep[rows]][:, None]

    # The vectors of a model all lean the same way (any two messages look
    # alike); taking their mean away leaves what sets each one apart.
    middle = sum(
        meaning(np.arange(i, min(i + CHUNK, len(keep)))).sum(axis=0)
        for i in range(0, len(keep), CHUNK)
    ) / len(keep)

    def centred(x: Any) -> Any:
        x = x - middle
        return x / np.maximum(np.linalg.norm(x, axis=-1, keepdims=True), 1e-6)

    def features(rows: Any) -> Any:
        # Meaning and subject words, weighed alike: the small model alone
        # puts short notices of unrelated things together.
        x = np.hstack([centred(meaning(rows)), words.matrix(rows)])
        x /= np.maximum(np.linalg.norm(x, axis=1), 1e-6)[:, None]
        return x

    sample = (
        np.sort(np.random.default_rng(0).choice(len(keep), SAMPLE, replace=False))
        if len(keep) > SAMPLE
        else np.arange(len(keep))
    )
    x = features(sample)
    k = max(MIN_GROUPS, min(MAX_GROUPS, round(math.sqrt(len(sample)))))
    _, _, centres = max((_cluster(x, k, seed) for seed in range(TRIES)), key=lambda r: r[1])

    # Every message to its group; on the way, the middle of each group by
    # meaning, how close each message is to its group, and the listed theme
    # each one leans to (the last column: none).
    themes_matrix = (
        centred(np.stack([np.asarray(vector, dtype=np.float32) for _, vector in listed]))
        if listed
        else None
    )
    assigned = np.empty(len(keep), dtype=np.int64)
    closeness = np.empty(len(keep), dtype=np.float32)
    sums = np.zeros((k, vectors.shape[1]), dtype=np.float32)
    votes = np.zeros((k, len(listed) + 1), dtype=np.int64)
    for i in range(0, len(keep), CHUNK):
        rows = np.arange(i, min(i + CHUNK, len(keep)))
        scores = features(rows) @ centres.T
        group = np.argmax(scores, axis=1)
        assigned[rows] = group
        closeness[rows] = scores[np.arange(len(rows)), group]
        x = centred(meaning(rows))
        np.add.at(sums, group, x)
        if themes_matrix is not None:
            leaning = x @ themes_matrix.T
            best = np.argmax(leaning, axis=1)
            best[leaning[np.arange(len(rows)), best] < LISTED_FLOOR] = len(listed)
            np.add.at(votes, (group, best), 1)
    sizes = np.bincount(assigned, minlength=k)
    middles = sums / np.maximum(np.linalg.norm(sums, axis=1, keepdims=True), 1e-6)

    names: list[str] = [""] * k
    by_list = 0
    for g in range(k):
        if sizes[g] and listed:
            j = int(np.argmax(votes[g, :-1]))
            if votes[g, j] >= LISTED_SHARE * sizes[g]:
                names[g] = listed[j][0]
                by_list += 1
    remembered: list[tuple[Any, str]] = []
    for vector, name in memory or []:
        vector = np.asarray(vector, dtype=np.float32)
        if vector.shape == (vectors.shape[1],):
            remembered.append((vector, name))
    kept: list[tuple[Any, str]] = []
    left = [g for g in range(k) if sizes[g] and not names[g]]
    if remembered:
        known = np.stack([vector for vector, _ in remembered])
        for g in left:
            similar = known @ middles[g]
            best = int(np.argmax(similar))
            if similar[best] >= SAME_GROUP:
                names[g] = remembered[best][1]
                kept.append((middles[g], names[g]))
    ask = [g for g in left if not names[g]]
    problem = ""
    if ask and namer is not None:
        shown = []
        offered: list[list[str]] = []
        for g in ask:
            if themes_matrix is not None:
                closest = np.argsort(-(themes_matrix @ middles[g]), kind="stable")[:OFFERED]
                offered.append([listed[j][0] for j in closest])
            else:
                offered.append([])
            members = np.flatnonzero(assigned == g)
            ordered = members[np.argsort(-closeness[members], kind="stable")]
            lines: list[str] = []
            for row in ordered:
                subject = " ".join(subjects[keep[row]].split())
                if subject and subject not in lines:
                    lines.append(subject)
                if len(lines) >= SHOWN_SUBJECTS:
                    break
            shown.append(lines)
        try:
            answers = namer(shown, offered)
        except Exception as e:  # the cloud goes on without the model's names
            logger.warning("Naming the themes failed: %s", e)
            problem = str(e) or type(e).__name__
            answers = []
        by_fold = {fold_name(name): name for name, _ in listed}
        for g, answer in zip(ask, answers, strict=False):
            name = clean_name(answer)
            if name:
                names[g] = by_fold.get(fold_name(name), name)
                kept.append((middles[g], names[g]))
    by_model = len(kept)

    # Groups with the same name are one theme; the most common spelling wins.
    totals: dict[str, int] = {}
    spelled: dict[str, Counter] = {}
    for g in range(k):
        if not sizes[g]:
            continue
        name = names[g] or OTHER
        key = fold_name(name)
        totals[key] = totals.get(key, 0) + int(sizes[g])
        spelled.setdefault(key, Counter())[name] += int(sizes[g])
    other = totals.pop(fold_name(OTHER), 0)
    spelled.pop(fold_name(OTHER), None)
    rows = sorted(
        ((spelled[key].most_common(1)[0][0], size) for key, size in totals.items()),
        key=lambda item: (-item[1], item[0]),
    )
    if len(rows) > SHOWN:  # the smallest go to Other
        other += sum(size for _, size in rows[SHOWN:])
        rows = rows[:SHOWN]
    if other:
        rows.append((OTHER, other))
    known_dates = [
        date for date in (dates[i] for i in keep) if date is not None and date >= EARLIEST
    ]
    return Themes(
        labels=[label for label, _ in rows],
        counts=[size for _, size in rows],
        messages=len(keep),
        first=min(known_dates) if known_dates else None,
        made_at=now,
        memory=kept,
        by_list=by_list,
        by_model=by_model,
        unnamed=sum(1 for g in range(k) if sizes[g] and not names[g]),
        model_problem=problem,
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
    """The last themes of each set of mailboxes, worked out in a thread.

    The vectors of the listed themes are kept for each list. What the
    language model named for each set of mailboxes is kept in the index
    (:meth:`mail_mcp.fulltext.MailIndex.theme_names`), encrypted with the mail
    and saved at once, so that no run, not even after a restart, asks it
    again about a group it named.
    """

    def __init__(self, max_age: float = MAX_AGE):
        self.max_age = max_age
        self._results: dict[tuple[str, ...], Themes] = {}
        self._tasks: dict[tuple[str, ...], asyncio.Task] = {}
        self._lists: dict[tuple[str, ...], str] = {}  # the list each result was made with
        self._vectors: dict[str, list[tuple[str, Any]]] = {}

    def result(self, account_ids: list[str]) -> Themes | None:
        return self._results.get(tuple(sorted(account_ids)))

    def pending(self, account_ids: list[str]) -> bool:
        task = self._tasks.get(tuple(sorted(account_ids)))
        return task is not None and not task.done()

    def refresh(
        self,
        index: Any,
        account_ids: list[str],
        now: float | None = None,
        *,
        listed: str | None = None,
        embedder: Any = None,
        namer: Any = None,
        owner_id: str = "",
    ) -> None:
        """Work the themes out again in the background when they are missing,
        older than :attr:`max_age`, or made with another list.

        ``listed``: the person's list of themes (None: the default one);
        ``embedder``: :class:`mail_mcp.semantic.Embedder`, for the vectors of
        the list; ``namer``: :class:`mail_mcp.namer.Namer`, or None;
        ``owner_id``: whose themes they are, for the Tasks page.
        """
        key = tuple(sorted(account_ids))
        if not key or self.pending(account_ids):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # called outside the server: nothing to run it on
            return
        now = time.time() if now is None else now
        text = DEFAULT_LIST if listed is None else listed
        known = self._results.get(key)
        if (
            known is not None
            and now - known.made_at < self.max_age
            and self._lists.get(key) == text
        ):
            return
        job = jobs.BOARD.job(
            jobs.THEMES, name=owner_id or "|".join(key), owner_id=owner_id
        )
        self._tasks[key] = loop.create_task(
            self._work(index, key, now, text, embedder, namer, job)
        )

    async def _listed(self, text: str, embedder: Any) -> list[tuple[str, Any]]:
        """``(name, unit vector)`` of each theme of a list: the mean of the
        vectors of its name and of its words."""
        import numpy as np

        if text in self._vectors:
            return self._vectors[text]
        if embedder is None or not getattr(embedder, "available", False):
            return []
        out = []
        for theme in parse_list(text):
            rows = [
                np.asarray(await embedder.query(part), dtype=np.float32)
                for part in theme.texts
            ]
            mean = np.mean(rows, axis=0)
            out.append((theme.name, mean / (np.linalg.norm(mean) or 1.0)))
        self._vectors = {text: out}  # one list at a time is enough
        return out

    async def _work(
        self, index: Any, key: tuple[str, ...], now: float, text: str, embedder: Any,
        namer: Any, job: jobs.Job | None = None,
    ) -> None:
        import numpy as np

        job = job if job is not None else jobs.Job(jobs.THEMES)
        job.start()
        try:
            dates, subjects, matrix = await read_received(index, list(key))
            try:
                listed = await self._listed(text, embedder)
            except Exception as e:  # the model process failed: the cloud goes on without
                logger.warning("The themes of the list could not be read: %s", e)
                listed = []
            memory = [
                (np.frombuffer(vector, dtype=np.float32), name)
                for vector, name in index.theme_names(list(key))
            ]
            # First without the language model, which takes minutes: the list
            # and the names kept from before show at once.
            found = await asyncio.to_thread(
                find_themes, dates, subjects, matrix, now=now, listed=listed, memory=memory
            )
            self._results[key], self._lists[key] = found, text
            asked = bool(
                found.unnamed and namer is not None and getattr(namer, "available", False)
            )
            if asked:
                job.advance(0, total=found.unnamed, phase="naming")
                found = await asyncio.to_thread(
                    find_themes, dates, subjects, matrix, now=now, listed=listed,
                    memory=memory, namer=namer.name_groups,
                )
                self._results[key] = found
            # The names are kept once the model has read every group left, or
            # when none was left: while it cannot run, the last ones stay.
            if not found.reason and not found.model_problem and (asked or not found.unnamed):
                kept = [
                    (np.asarray(vector, dtype=np.float32).tobytes(), name)
                    for vector, name in found.memory
                ]
                if index.set_theme_names(list(key), kept) and asked:
                    await index.save(force=True)  # minutes of work: not lost to a restart
            if found.model_problem:
                job.fail(found.model_problem)
            else:
                job.finish(mailboxes=len(key), themes=len(found.labels))
        except asyncio.CancelledError:
            job.stop()
            raise
        except Exception as e:
            logger.exception("Finding the themes of the mail failed")
            self._results[key] = Themes(reason="failed", made_at=now)
            self._lists[key] = text
            job.fail(str(e) or type(e).__name__)
