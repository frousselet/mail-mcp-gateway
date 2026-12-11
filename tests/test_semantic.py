"""The search by meaning: the model process, the vectors in the index, the tool."""

from __future__ import annotations

import os
import signal
import time
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from conftest import legacy_snapshot
from fake_imap import _message

from mail_mcp import cipherdb, semantic, server
from mail_mcp.accounts import AccountSet
from mail_mcp.fulltext import Indexer, MailIndex
from mail_mcp.semantic import (
    PASSAGE_TOKENS,
    QUERY_TOKENS,
    Embedder,
    ModelInfo,
    SemanticError,
    SemanticIndexer,
    encode,
    exit_reason,
    open_model,
    passage_text,
    quantize,
)

TINY = Path(__file__).parent / "data" / "tiny_embedder"


class LocalEmbedder:
    """The tiny model run in this process: the real encoding, without the child."""

    def __init__(self) -> None:
        self.info = ModelInfo.load(TINY)
        self._session, self._tokenizer = open_model(self.info, 1)
        self.available = True
        self.problem = ""
        self.threads = 1
        self.running = False
        self.retry_at = None
        self.computed = 0
        self.busy_seconds = 0.0
        self.calls: list[list[str]] = []

    async def passages(self, texts: list[str]) -> list[bytes]:
        self.calls.append(list(texts))
        self.computed += len(texts)
        prefixed = [self.info.passage_prefix + text for text in texts]
        return quantize(encode(self._session, self._tokenizer, self.info, prefixed, PASSAGE_TOKENS))

    async def query(self, text: str):
        prefixed = [self.info.query_prefix + text]
        return encode(self._session, self._tokenizer, self.info, prefixed, QUERY_TOKENS)[0]

    async def stop(self) -> None:
        return None


@pytest.fixture
def key() -> bytes:
    return os.urandom(32)


@pytest.fixture
def index_path(tmp_path):
    return tmp_path / "mail_index.enc"


@pytest.fixture
def index(index_path, key) -> MailIndex:
    return MailIndex(index_path, [key])


@pytest.fixture
def box(account):
    return replace(account, index=True, index_semantic=True)


@pytest.fixture
def indexer(index, box) -> Indexer:
    return Indexer(index, lambda: [box])


@pytest.fixture
def embedder() -> LocalEmbedder:
    return LocalEmbedder()


@pytest.fixture
def meaning(index, box, embedder) -> SemanticIndexer:
    return SemanticIndexer(index, lambda: [box], embedder)


def _add(imap_server, folder: str, subject: str, body: str, date: str) -> int:
    return imap_server.state.folders[folder].add(
        _message(1, subject, "Carol <carol@example.test>", "ada@example.test", date, body),
        set(),
    )


async def _compute(meaning: SemanticIndexer) -> None:
    while await meaning.step():
        pass


def _mail(imap_server) -> None:
    """Three more messages, about a flight, a bill and a parcel, after the seed ones."""
    _add(imap_server, "INBOX", "AF1234", "Your flight has been delayed",
         "Thu, 24 Sep 2026 08:00:00 +0000")
    _add(imap_server, "INBOX", "Novembre", "Votre facture EDF : montant a payer",
         "Fri, 25 Sep 2026 08:00:00 +0000")
    _add(imap_server, "Sent", "Suivi", "Le colis est en livraison",
         "Sat, 26 Sep 2026 08:00:00 +0000")


# --- computing the vectors ---------------------------------------------------------


async def test_vectors_are_computed_newest_first_leaving_trash_and_junk_out(
    monkeypatch, indexer, index, box, meaning, embedder, imap_server
):
    monkeypatch.setattr(semantic, "BATCH", 2)
    _mail(imap_server)
    _add(imap_server, "Trash", "Binned", "flight delayed", "Sun, 27 Sep 2026 08:00:00 +0000")
    await indexer.run_once()
    assert index.vector_status(box.account_id) == (0, 6)

    assert await meaning.step() is True
    assert embedder.calls[0] == [
        passage_text("Suivi", "Le colis est en livraison"),
        passage_text("Novembre", "Votre facture EDF : montant a payer"),
    ]
    await _compute(meaning)
    assert index.vector_status(box.account_id) == (6, 6)
    assert index.vector_count() == 6  # none for Trash
    assert index.pending_vectors([box.account_id], 10) == []
    assert index.vector_model() == embedder.info.model_id


async def test_the_received_mail_and_its_vectors_are_read_for_the_themes(
    indexer, index, box, meaning, imap_server
):
    _mail(imap_server)
    _add(imap_server, "Trash", "Binned", "flight delayed", "Sun, 27 Sep 2026 08:00:00 +0000")
    await indexer.run_once()
    await _compute(meaning)
    dates, subjects, matrix = index.received_vectors([box.account_id], 0)
    assert "AF1234" in subjects and "Novembre" in subjects
    assert "Suivi" not in subjects and "Binned" not in subjects  # Sent and Trash
    assert dates == sorted(dates)
    assert matrix.dtype == np.int8 and matrix.shape[0] == len(subjects) == len(dates)
    since = time.mktime((2026, 9, 25, 0, 0, 0, 0, 0, -1))
    later = index.received_vectors([box.account_id], since)
    assert later[1] == ["Novembre"]
    nothing = index.received_vectors([], 0)
    assert nothing[0] == [] and nothing[2].shape[0] == 0

    # A page at a time, by doc id, for the themes of all the mail.
    first = index.received_page([box.account_id], limit=2)
    rest = index.received_page([box.account_id], after=first[-1][0])
    rows = first + rest
    assert len(first) == 2 and len(rows) == len(subjects)
    assert [row[0] for row in rows] == sorted(row[0] for row in rows)
    assert sorted(row[2] for row in rows) == sorted(subjects)
    assert all(len(row[3]) == matrix.shape[1] for row in rows)
    assert index.received_page([]) == []


async def test_a_message_is_found_by_meaning_without_its_words(
    indexer, index, box, meaning, embedder, imap_server
):
    _mail(imap_server)
    await indexer.run_once()
    await _compute(meaning)
    query = "retard d'avion"
    assert index.search(query, [box.account_id])[0] == []  # no word in common
    hits = index.search_meaning(query, await embedder.query(query), [box.account_id])
    assert hits[0].subject == "AF1234"
    assert hits[0].excerpt == "Your flight has been delayed"
    assert len(hits) == 6


async def test_a_message_holding_the_words_too_comes_first(
    indexer, index, box, meaning, embedder, imap_server
):
    _add(imap_server, "INBOX", "Parcel", "Your parcel delivery", "Thu, 24 Sep 2026 08:00:00 +0000")
    _add(imap_server, "INBOX", "Relais", "Votre colis au relais", "Fri, 25 Sep 2026 08:00:00 +0000")
    await indexer.run_once()
    await _compute(meaning)
    for query, first in (("colis", "Relais"), ("parcel", "Parcel")):
        hits = index.search_meaning(query, await embedder.query(query), [box.account_id])
        assert [hit.subject for hit in hits[:2]] == [first, ({"Relais", "Parcel"} - {first}).pop()]
        assert "**" in hits[0].excerpt  # the words, marked


async def test_folder_and_dates_narrow_the_search(
    indexer, index, box, meaning, embedder, imap_server
):
    _mail(imap_server)
    await indexer.run_once()
    await _compute(meaning)
    vector = await embedder.query("colis")
    assert [h.subject for h in index.search_meaning("colis", vector, [box.account_id],
                                                    folder="sent")] == ["Suivi"]
    day = time.mktime((2026, 9, 25, 0, 0, 0, 0, 0, -1))
    found = index.search_meaning("colis", vector, [box.account_id], before=day)
    assert "Suivi" not in [hit.subject for hit in found]
    assert index.search_meaning("colis", vector, [box.account_id], folder="nowhere") == []


async def test_turning_the_meaning_off_drops_the_vectors(
    indexer, index, box, embedder, imap_server
):
    boxes = [box]
    meaning = SemanticIndexer(index, lambda: boxes, embedder)
    await indexer.run_once()
    await _compute(meaning)
    assert index.vector_count() == 3
    boxes[0] = replace(box, index_semantic=False)
    meaning.wake()
    assert await meaning.step() is False
    assert index.vector_count() == 0
    assert index.dirty


async def test_another_model_computes_the_vectors_again(indexer, index, box, meaning):
    await indexer.run_once()
    await _compute(meaning)
    index.set_vector_model("someone/else@123")
    assert index.vector_count() == 0
    await _compute(meaning)
    assert index.vector_count() == 3


async def test_mail_that_leaves_the_index_takes_its_vector_with_it(
    indexer, index, box, meaning, imap_server
):
    await indexer.run_once()
    await _compute(meaning)
    del imap_server.state.folders["INBOX"].messages[2]
    await indexer.run_once()
    assert index.vector_count() == 2
    index.drop_account(box.account_id)
    assert index.vector_count() == 0


async def test_a_vector_for_a_message_gone_meanwhile_is_not_kept(indexer, index, box):
    await indexer.run_once()
    doc_id, subject, _ = index.pending_vectors([box.account_id], 1)[0]
    vector = bytes(8)
    assert index.add_vectors([(doc_id, "another subject", vector)]) == 0
    assert index.add_vectors([(doc_id + 1000, subject, vector)]) == 0
    assert index.add_vectors([(doc_id, subject, vector)]) == 1


async def test_the_vectors_are_sealed_with_the_index_and_reload(
    indexer, index, index_path, box, key, meaning, embedder
):
    await indexer.run_once()
    await _compute(meaning)
    await index.save(force=True)
    on_disk = b"".join(f.read_bytes() for f in cipherdb.files(index.path) if f.exists())
    assert b"Invoice" not in on_disk
    again = MailIndex(index_path, [key])
    assert await again.load() == "loaded"
    assert again.vector_count() == 3
    vector = await embedder.query("invoice")
    assert again.search_meaning("invoice", vector, [box.account_id])


async def test_an_index_saved_before_the_vectors_existed_keeps_its_mail(
    indexer, index, box, key, meaning, tmp_path
):
    await indexer.run_once()
    legacy = tmp_path / "older" / "mail_index.enc"
    legacy_snapshot(index, legacy, key, drop=("DROP TABLE vectors", "DROP INDEX docs_date"))
    older = MailIndex(legacy, [key])
    assert await older.load() == "loaded"
    assert older.status(box.account_id)["messages"] == 3
    assert len(older.pending_vectors([box.account_id], 10)) == 3


async def test_nothing_is_computed_without_a_model(indexer, index, box, tmp_path):
    meaning = SemanticIndexer(index, lambda: [box], Embedder(tmp_path / "none", 1))
    await indexer.run_once()
    assert await meaning.step() is False
    assert index.vector_count() == 0


# --- the model and its process -------------------------------------------------------


def test_a_missing_or_broken_model_is_said(tmp_path):
    with pytest.raises(SemanticError, match="no model in"):
        ModelInfo.load(tmp_path)
    (tmp_path / "model.json").write_text("{}")
    with pytest.raises(SemanticError, match=r"model\.onnx is missing"):
        ModelInfo.load(tmp_path)
    (tmp_path / "model.onnx").write_bytes(b"")
    (tmp_path / "tokenizer.json").write_text("{}")
    with pytest.raises(SemanticError, match="cannot be read"):
        ModelInfo.load(tmp_path)
    embedder = Embedder(tmp_path, 1)
    assert embedder.info is None and not embedder.available
    assert "cannot be read" in embedder.problem


def test_why_a_model_process_stopped():
    reason, for_good = exit_reason(-signal.SIGILL)
    assert "instruction this processor lacks" in reason and for_good
    reason, for_good = exit_reason(-signal.SIGKILL)
    assert "lack of memory" in reason and not for_good
    assert exit_reason(-signal.SIGSEGV)[0] == "the model process stopped on SIGSEGV"
    assert exit_reason(3)[0] == "the model process stopped (exit code 3)"


async def test_the_model_runs_in_its_own_process_at_low_priority():
    embedder = Embedder(TINY, 1)
    try:
        query = await embedder.query("retard d'avion")
        vectors = await embedder.passages(["Your flight has been delayed", "Votre facture"])
        assert embedder.running
        pid = embedder._process.pid
        assert pid != os.getpid()
        assert os.getpriority(os.PRIO_PROCESS, pid) >= os.getpriority(os.PRIO_PROCESS, 0) + 10
        matrix = np.frombuffer(b"".join(vectors), dtype=np.int8).reshape(2, -1) / 127.0
        flight, bill = matrix @ query
        assert flight > 0.9 > bill
        assert embedder.computed == 2
    finally:
        await embedder.stop()
    assert not embedder.running


async def test_a_model_process_that_dies_stops_the_search_by_meaning_only():
    embedder = Embedder(TINY, 1)
    try:
        await embedder.query("vol")
        os.kill(embedder._process.pid, signal.SIGKILL)
        with pytest.raises(SemanticError, match="SIGKILL"):
            await embedder.query("vol")
        assert not embedder.available and not embedder.running
        assert embedder.problem.startswith("The model process was killed")
        assert embedder.retry_at == pytest.approx(time.time() + semantic.RETRY_SECONDS, abs=5)
        with pytest.raises(SemanticError, match="SIGKILL"):
            await embedder.query("vol")
    finally:
        await embedder.stop()


# --- the tool ------------------------------------------------------------------------


@pytest.fixture
def tool(monkeypatch, index, box, account, meaning):
    """search_semantic in single-mailbox mode, against a test index."""
    other = replace(account, account_id="box_plain", address="plain@example.test")
    monkeypatch.setattr(server, "_MULTITENANT", False)
    monkeypatch.setattr(server, "_ENV_ACCOUNTS", AccountSet([box, other], box.account_id))
    monkeypatch.setattr(server, "INDEX", index)
    monkeypatch.setattr(server, "SEMANTIC", meaning)
    return server.search_semantic


async def test_the_tool_finds_by_meaning_and_says_how_much_it_covers(
    tool, indexer, meaning, imap_server
):
    _mail(imap_server)
    await indexer.run_once()
    out = await tool(query="retard d'avion")
    assert "Nothing found" in out
    assert "- ada@example.test: 0 of 6 message(s) so far, newest first." in out
    await _compute(meaning)
    out = await tool(query="retard d'avion", limit=2)
    assert out.startswith("2 message(s) closest in meaning to \"retard d'avion\", best first.")
    assert out.index("**AF1234**") < out.index("UID:")
    assert "Excerpt: <<<untrusted-content>>> Your flight has been delayed" in out
    assert "- ada@example.test: all 6 message(s)." in out
    assert "- plain@example.test: not searched by meaning (use search_fulltext)." in out


async def test_the_tool_says_when_no_mailbox_is_searched_by_meaning(tool):
    out = await tool(query="vol", account="plain@example.test")
    assert "plain@example.test: no search by meaning" in out
    assert "Mail indexing, Natural-language search)" in out


async def test_the_tool_says_why_the_search_by_meaning_stopped(tool, embedder):
    embedder.available = False
    embedder.problem = "The model process was killed (SIGKILL), most likely for lack of memory"
    out = await tool(query="vol")
    assert "The search by meaning is stopped: The model process was killed" in out


async def test_the_tool_needs_the_web_gateway(monkeypatch, tool):
    monkeypatch.setattr(server, "SEMANTIC", None)
    assert "only offered by the multi-user gateway" in await tool(query="vol")


async def test_list_accounts_says_which_mailboxes_are_searched_by_meaning(tool):
    out = await server.list_accounts()
    assert "indexed (search_fulltext, by meaning too: search_semantic)" in out


def test_a_fresh_index_has_no_vector_to_score(index):
    assert index.vector_count() == 0
    assert index.nearest(np.ones(8, np.float32), "1", [], 5) == []
