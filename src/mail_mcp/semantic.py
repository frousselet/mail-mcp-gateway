"""Search by meaning: local embeddings of the indexed mail.

The full-text index finds the words of a query. This finds the messages whose
meaning is close to it, whatever their words: "facture EDF à payer" finds an
electricity bill. Across languages it is weaker: write the query in the
language of the messages.

The model: a small multilingual sentence-embedding model, run with ONNX
Runtime on the processor (no GPU). The Docker image carries it, in
``MAIL_SEMANTIC_MODEL`` (default ``/opt/mail-mcp/model``): ``model.onnx``,
``tokenizer.json``, and ``model.json``, which says how to use them. Nothing
is downloaded while the gateway runs.

Where it runs: in a child process at low priority (nice 10), with
``MAIL_SEMANTIC_THREADS`` threads (2 by default). The gateway never loads the
model itself: if the engine crashes, for example on a processor that lacks an
instruction it needs, only the search by meaning stops, and the reason shows
in the web UI.

What is kept: one vector per message (one byte per dimension), computed from
its subject and the start of its text, in the full-text index and sealed with
it (:mod:`mail_mcp.fulltext`). Newest messages first; Trash and Junk are left
out. A message waits for the full-text index to read it, then for its turn
here.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger("mail-mcp.semantic")

MODEL_DIR = "/opt/mail-mcp/model"
DEFAULT_THREADS = 2
MAX_THREADS = 16
BATCH = 8  # messages per call to the model process; a query waits for one batch at most
PASSAGE_CHARS = 2_000  # of a message's subject and text, before the tokenizer cuts
PASSAGE_TOKENS = 256
QUERY_TOKENS = 64
NICE = 10
START_SECONDS = 180.0  # to load the model
CALL_SECONDS = 600.0  # for one batch
RETRY_SECONDS = 3600.0  # after the model process failed
IDLE_SECONDS = 300.0  # between two looks when nothing is left to compute


class SemanticError(Exception):
    """Search by meaning cannot run, and why, in words for the owner."""


# ---------------------------------------------------------------------------
# The model
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ModelInfo:
    """What ``model.json`` says about the model next to it."""

    directory: Path
    name: str
    revision: str
    dimensions: int
    pooling: str = "mean"  # or "cls"
    query_prefix: str = ""
    passage_prefix: str = ""

    @property
    def model_id(self) -> str:
        """Which vectors this model makes: others must be computed again."""
        return f"{self.name}@{self.revision[:12]}"

    @property
    def short_name(self) -> str:
        return self.name.rpartition("/")[2] or self.name

    @classmethod
    def load(cls, directory: str | Path) -> ModelInfo:
        path = Path(directory)
        manifest = path / "model.json"
        if not manifest.is_file():
            raise SemanticError(f"no model in {path} (MAIL_SEMANTIC_MODEL)")
        for name in ("model.onnx", "tokenizer.json"):
            if not (path / name).is_file():
                raise SemanticError(f"{name} is missing from {path}")
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            info = cls(
                directory=path,
                name=str(data["name"]),
                revision=str(data.get("revision", "")),
                dimensions=int(data["dimensions"]),
                pooling=str(data.get("pooling", "mean")),
                query_prefix=str(data.get("query_prefix", "")),
                passage_prefix=str(data.get("passage_prefix", "")),
            )
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise SemanticError(f"{manifest} cannot be read: {e}") from e
        if info.pooling not in ("mean", "cls") or not 1 <= info.dimensions <= 4096:
            raise SemanticError(f"{manifest} describes a model this gateway cannot use")
        return info


def open_model(info: ModelInfo, threads: int) -> tuple[Any, Any]:
    """``(session, tokenizer)``: ONNX Runtime on the processor, quiet when idle."""
    import onnxruntime
    from tokenizers import Tokenizer

    onnxruntime.set_default_logger_severity(3)  # errors only, in the gateway's logs
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = max(1, threads)
    options.inter_op_num_threads = 1
    options.execution_mode = onnxruntime.ExecutionMode.ORT_SEQUENTIAL
    options.log_severity_level = 3
    # Threads that wait for work sleep instead of spinning on the processor.
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    session = onnxruntime.InferenceSession(
        str(info.directory / "model.onnx"), options, providers=["CPUExecutionProvider"]
    )
    tokenizer = Tokenizer.from_file(str(info.directory / "tokenizer.json"))
    tokenizer.no_padding()
    return session, tokenizer


def encode(session: Any, tokenizer: Any, info: ModelInfo, texts: list[str], max_tokens: int):
    """Unit vectors (float32, one row per text), one text at a time: no padding."""
    import numpy as np

    tokenizer.enable_truncation(max_tokens)
    names = [item.name for item in session.get_inputs()]
    rows = []
    for text in texts:
        encoding = tokenizer.encode(text)
        ids = np.array([encoding.ids], dtype=np.int64)
        feed: dict[str, Any] = {}
        for name in names:
            if name == "input_ids":
                feed[name] = ids
            elif name == "attention_mask":
                feed[name] = np.ones_like(ids)
            elif name == "token_type_ids":
                feed[name] = np.zeros_like(ids)
            else:
                raise SemanticError(f"the model wants an input this gateway does not give: {name}")
        hidden = session.run(None, feed)[0][0]
        vector = hidden[0] if info.pooling == "cls" else hidden.mean(axis=0)
        rows.append(vector.astype(np.float32))
    matrix = np.stack(rows) if rows else np.zeros((0, info.dimensions), np.float32)
    if matrix.shape[1] != info.dimensions:
        raise SemanticError(
            f"the model gives {matrix.shape[1]} dimensions, model.json says {info.dimensions}"
        )
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return matrix / norms


def quantize(matrix) -> list[bytes]:
    """One byte per dimension: the unit vector times 127, rounded."""
    import numpy as np

    values = np.clip(np.rint(matrix * 127.0), -127, 127).astype(np.int8)
    return [row.tobytes() for row in values]


VECTOR_CHUNK = 8192  # rows scored at a time, so a search stays small in memory


def stack(rows) -> tuple[Any, Any]:
    """``(ids, int8 matrix)`` of ``(id, stored vector)`` rows; a vector of
    another width than the first is left out."""
    import numpy as np

    ids: list[int] = []
    blobs: list[bytes] = []
    width = 0
    for row_id, vector in rows:
        if width == 0:
            width = len(vector)
        if len(vector) != width:
            continue
        ids.append(int(row_id))
        blobs.append(vector)
    matrix = (
        np.frombuffer(b"".join(blobs), dtype=np.int8).reshape(len(blobs), width)
        if blobs
        else np.zeros((0, 0), dtype=np.int8)
    )
    return np.array(ids, dtype=np.int64), matrix


def closest(ids, matrix, allowed, vector, limit: int) -> list[tuple[int, float]]:
    """``(id, similarity)`` of the stored vectors closest to ``vector`` among
    the ``allowed`` ids, closest first."""
    import numpy as np

    if not len(ids) or limit <= 0 or matrix.shape[1] != len(vector):
        return []
    keep = np.isin(ids, np.fromiter(allowed, dtype=np.int64))
    ids, rows = ids[keep], matrix[keep]
    if not len(ids):
        return []
    query = np.asarray(vector, dtype=np.float32)
    scores = np.empty(len(ids), dtype=np.float32)
    for start in range(0, len(ids), VECTOR_CHUNK):
        chunk = rows[start : start + VECTOR_CHUNK].astype(np.float32)
        scores[start : start + VECTOR_CHUNK] = chunk @ query / 127.0
    count = min(limit, len(ids))
    best = np.argpartition(-scores, count - 1)[:count]
    best = best[np.argsort(-scores[best], kind="stable")]
    return [(int(ids[i]), float(scores[i])) for i in best]


def passage_text(subject: str, body: str) -> str:
    """What the model reads of a message: its subject, then the start of its text."""
    text = " ".join(f"{subject or ''}\n{body or ''}".split())
    return text[:PASSAGE_CHARS]


# ---------------------------------------------------------------------------
# The model process
# ---------------------------------------------------------------------------


def _serve(reader: Any, writer: Any, directory: str, threads: int) -> None:
    """The child process: load the model, then answer one request at a time."""
    with contextlib.suppress(OSError, AttributeError):
        os.nice(NICE)
    try:
        info = ModelInfo.load(directory)
        session, tokenizer = open_model(info, threads)
        encode(session, tokenizer, info, ["warm up"], 8)
    except Exception as e:
        writer.send(("error", _words(e)))
        return
    writer.send(("ready", info.model_id))
    while True:
        try:
            request = reader.recv()
        except (EOFError, OSError):
            return
        if request is None:
            return
        texts, max_tokens = request
        try:
            matrix = encode(session, tokenizer, info, texts, max_tokens)
            writer.send(("ok", matrix.tobytes()))
        except Exception as e:
            writer.send(("error", _words(e)))


def _child_main(directory: str, threads: str) -> int:
    """``python -m mail_mcp.semantic --serve``: requests on stdin, answers on stdout.

    Both are kept for the protocol; anything else written to stdout goes to
    stderr, with the gateway's logs.
    """
    from multiprocessing.connection import Connection

    reader = Connection(os.dup(0), writable=False)
    writer = Connection(os.dup(1), readable=False)
    nothing = os.open(os.devnull, os.O_RDONLY)
    os.dup2(nothing, 0)
    os.close(nothing)
    os.dup2(2, 1)
    try:
        _serve(reader, writer, directory, int(threads))
    finally:
        reader.close()
        writer.close()
    return 0


def _words(error: BaseException) -> str:
    text = str(error).strip() or type(error).__name__
    return " ".join(text.split())[:300]


def exit_reason(code: int | None) -> tuple[str, bool]:
    """``(reason, for good)`` for a model process that ended with ``code``."""
    if code == -signal.SIGILL:
        return (
            "the model engine stopped on an instruction this processor lacks (SIGILL)",
            True,
        )
    if code == -signal.SIGKILL:
        return "the model process was killed (SIGKILL), most likely for lack of memory", False
    if code is not None and code < 0:
        try:
            name = signal.Signals(-code).name
        except ValueError:
            name = f"signal {-code}"
        return f"the model process stopped on {name}", False
    return f"the model process stopped (exit code {code})", False


class Embedder:
    """Runs the model in its own low-priority process, started on first use.

    Calls are taken one at a time. After a failure, the process is tried
    again an hour later, except after an illegal instruction: that one
    would only happen again.
    """

    def __init__(self, directory: str | Path = MODEL_DIR, threads: int = DEFAULT_THREADS):
        self.directory = Path(directory)
        self.threads = max(1, min(MAX_THREADS, int(threads)))
        self.info: ModelInfo | None = None
        self.problem = ""
        try:
            self.info = ModelInfo.load(self.directory)
        except SemanticError as e:
            self.problem = str(e)
        self._process: Any = None
        self._reader: Any = None
        self._writer: Any = None
        self._lock = asyncio.Lock()
        self._failed_at = 0.0
        self._for_good = False
        self.computed = 0  # vectors made since the gateway started
        self.busy_seconds = 0.0

    @property
    def available(self) -> bool:
        if self.info is None or self._for_good:
            return False
        return not self._failed_at or time.time() - self._failed_at >= RETRY_SECONDS

    @property
    def retry_at(self) -> float | None:
        """When a failed model process is tried again, if it is."""
        if self.info is None or self._for_good or not self._failed_at:
            return None
        return self._failed_at + RETRY_SECONDS

    @property
    def running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    async def passages(self, texts: list[str]) -> list[bytes]:
        """One stored vector per message text (see :func:`passage_text`)."""
        info = self._ready()
        matrix = await self._call([info.passage_prefix + text for text in texts], PASSAGE_TOKENS)
        self.computed += len(texts)
        return quantize(matrix)

    async def query(self, text: str):
        """The unit vector of a query (float32)."""
        info = self._ready()
        return (await self._call([info.query_prefix + text], QUERY_TOKENS))[0]

    def _ready(self) -> ModelInfo:
        if self.info is None:
            raise SemanticError(self.problem)
        if not self.available:
            raise SemanticError(self.problem or "the model process is not running")
        return self.info

    async def _call(self, texts: list[str], max_tokens: int):
        async with self._lock:
            started = time.monotonic()
            try:
                return await asyncio.to_thread(self._call_blocking, texts, max_tokens)
            finally:
                self.busy_seconds += time.monotonic() - started

    def _call_blocking(self, texts: list[str], max_tokens: int):
        import numpy as np

        if not self.running:
            self._start_blocking()
        self._writer.send((texts, max_tokens))
        kind, payload = self._receive(CALL_SECONDS)
        if kind != "ok":
            raise SemanticError(f"the model could not read that text: {payload}")
        assert self.info is not None
        return np.frombuffer(payload, dtype=np.float32).reshape(-1, self.info.dimensions)

    def _start_blocking(self) -> None:
        """Start the model process: this Python, ``-m mail_mcp.semantic --serve``.

        A fresh interpreter, not a fork: it shares nothing with the gateway
        but the pipes, and imports nothing of it but this module.
        """
        from multiprocessing.connection import Connection

        self._close()
        process = subprocess.Popen(
            [sys.executable, "-m", "mail_mcp.semantic", "--serve", str(self.directory),
             str(self.threads)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            close_fds=True,
        )
        assert process.stdin is not None and process.stdout is not None
        self._writer = Connection(os.dup(process.stdin.fileno()), readable=False)
        self._reader = Connection(os.dup(process.stdout.fileno()), writable=False)
        process.stdin.close()
        process.stdout.close()
        self._process = process
        kind, payload = self._receive(START_SECONDS)
        if kind != "ready":
            self._fail(f"the model could not be loaded: {payload}", for_good=False)
        logger.info(
            "Search by meaning: model %s loaded in process %s (%d thread(s), nice %d).",
            payload, process.pid, self.threads, NICE,
        )
        self.problem = ""

    def _receive(self, seconds: float) -> tuple[str, Any]:
        deadline = time.monotonic() + seconds
        while True:
            try:
                if self._reader.poll(1.0):
                    return self._reader.recv()
            except (EOFError, OSError):
                break
            if self._process.poll() is not None:
                break
            if time.monotonic() > deadline:
                self._fail(f"the model took more than {int(seconds)} s to answer", for_good=False)
        try:
            code = self._process.wait(5)
        except subprocess.TimeoutExpired:
            code = None
        reason, for_good = exit_reason(code)
        self._fail(reason, for_good=for_good)
        raise AssertionError("unreachable")  # pragma: no cover

    def _fail(self, reason: str, *, for_good: bool) -> None:
        self.problem = reason[:1].upper() + reason[1:]
        self._failed_at = time.time()
        self._for_good = self._for_good or for_good
        logger.error(
            "Search by meaning stopped: %s.%s", reason,
            "" if for_good else " Trying again in an hour.",
        )
        self._close()
        raise SemanticError(self.problem)

    def _close(self) -> None:
        process, reader, writer = self._process, self._reader, self._writer
        self._process = self._reader = self._writer = None
        if writer is not None:
            with contextlib.suppress(Exception):
                writer.send(None)
            with contextlib.suppress(Exception):
                writer.close()
        if reader is not None:
            with contextlib.suppress(Exception):
                reader.close()
        if process is not None:
            for stop in (None, process.terminate, process.kill):
                if stop is not None:
                    with contextlib.suppress(OSError):
                        stop()
                try:
                    process.wait(5)
                    break
                except subprocess.TimeoutExpired:
                    continue

    async def stop(self) -> None:
        await asyncio.to_thread(self._close)


# ---------------------------------------------------------------------------
# Keeping the vectors current
# ---------------------------------------------------------------------------


class SemanticIndexer:
    """Computes the vectors of the indexed mail in the background, newest first.

    Only the mailboxes whose owner turned on the search by meaning; the
    vectors of a mailbox that turns it off are dropped. :meth:`wake` is
    called when the full-text index added mail or a mailbox changed.
    """

    def __init__(self, index: Any, accounts: Callable[[], list[Any]], embedder: Embedder):
        self.index = index
        self._accounts = accounts
        self.embedder = embedder
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._kept: set[str] | None = None

    def wanted(self) -> set[str]:
        return {
            account.account_id
            for account in self._accounts()
            if account.index and account.index_semantic
        }

    def wake(self) -> None:
        self._kept = None
        self._wake.set()

    def nudge(self) -> None:
        """New mail reached the full-text index: its turn may have come."""
        self._wake.set()

    async def start(self) -> None:
        if self._task is not None or not self.index.available:
            return
        self._wake = asyncio.Event()
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await self.embedder.stop()

    async def _run(self) -> None:
        while True:
            more = False
            try:
                more = await self.step()
            except asyncio.CancelledError:
                raise
            except SemanticError as e:
                logger.warning("Search by meaning: %s", e)
            except Exception:
                logger.exception("Computing vectors failed; trying again later")
            if more:
                await asyncio.sleep(0)
                continue
            wait = IDLE_SECONDS
            retry = self.embedder.retry_at
            if retry is not None:
                wait = min(wait, max(1.0, retry - time.time()))
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout=wait)
            self._wake.clear()

    async def step(self) -> bool:
        """Compute one batch; True while some messages are still waiting."""
        index = self.index
        wanted = self.wanted()
        if wanted != self._kept:
            index.keep_vectors(wanted)
            self._kept = wanted
        if not wanted or not self.embedder.available or self.embedder.info is None:
            return False
        index.set_vector_model(self.embedder.info.model_id)
        batch = index.pending_vectors(sorted(wanted), BATCH)
        if not batch:
            return False
        texts = [passage_text(subject, body) for _, subject, body in batch]
        readable = [text for text in texts if text]
        vectors = iter(await self.embedder.passages(readable) if readable else [])
        empty = bytes(self.embedder.info.dimensions)
        index.add_vectors(
            [
                (doc_id, subject, next(vectors) if text else empty)
                for (doc_id, subject, _), text in zip(batch, texts, strict=True)
            ]
        )
        return len(batch) == BATCH


# ---------------------------------------------------------------------------
# A check of the model, for the image build (also on an emulated processor)
# ---------------------------------------------------------------------------

_CHECK_PASSAGES = [
    "Votre facture d'électricité de novembre est disponible. Montant : 84,20 €.",
    "Rappel : assemblée générale de la copropriété le 12 janvier à 18 h.",
    "Your flight AF1234 from Paris to Lisbon has been delayed by 2 hours.",
    "Invitation au dîner d'anniversaire de Claire samedi soir.",
]
# Plain matches: this checks that the engine works on the processor, not how
# well the model finds things (see the pull request that chose it for that).
_CHECK_QUERIES = [
    ("facture d'électricité", 0),
    ("assemblée générale de la copropriété", 1),
    ("flight delayed", 2),
    ("anniversaire de Claire", 3),
]


def check(directory: str | Path, threads: int = 1) -> int:
    """Load the model in this process and check that it ranks a few texts right.

    In this process, not in a child, so that an emulator running it (see the
    image workflow) covers the model engine too.
    """
    import numpy as np

    info = ModelInfo.load(directory)
    started = time.perf_counter()
    session, tokenizer = open_model(info, threads)
    loaded = time.perf_counter() - started
    passages = encode(
        session, tokenizer, info, [info.passage_prefix + t for t in _CHECK_PASSAGES],
        PASSAGE_TOKENS,
    )
    started = time.perf_counter()
    queries = encode(
        session, tokenizer, info, [info.query_prefix + q for q, _ in _CHECK_QUERIES],
        QUERY_TOKENS,
    )
    per_query = (time.perf_counter() - started) / len(_CHECK_QUERIES)
    scores = queries @ passages.T
    right = []
    for row, (query, want) in zip(scores, _CHECK_QUERIES, strict=True):
        best = int(np.argmax(row))
        right.append(best == want)
        print(
            f"{'ok  ' if best == want else 'MISS'} {query!r}: passage {best} first "
            f"({row[best]:.3f}), expected {want} ({row[want]:.3f})"
        )
    print(
        f"{info.model_id}: {sum(right)}/{len(right)} ranked first, "
        f"loaded in {loaded:.1f} s, {per_query * 1000:.0f} ms per query"
    )
    # The whole first vector, so that two runs can be compared (image workflow).
    print("vectors", " ".join(f"{value:.5f}" for value in passages[0]))
    return 0 if all(right) else 1


if __name__ == "__main__":  # pragma: no cover - run as a child, and by the image workflow
    if sys.argv[1:2] == ["--serve"] and len(sys.argv) == 4:
        sys.exit(_child_main(sys.argv[2], sys.argv[3]))
    if sys.argv[1:2] == ["--check"]:
        sys.exit(check(sys.argv[2] if len(sys.argv) > 2 else os.environ.get(
            "MAIL_SEMANTIC_MODEL", MODEL_DIR)))
    print("usage: python -m mail_mcp.semantic --check [model directory]")
    sys.exit(2)
