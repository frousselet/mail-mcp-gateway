"""The small language model that names the themes no listed theme fits."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time

import pytest

from mail_mcp import namer
from mail_mcp.namer import Namer, NamerError, NamerInfo

# A stand-in for llama-cpp-python: it answers with the first word of the
# first subject it is shown, and says which prompt format it was given.
FAKE_LLAMA = '''
import json, os, re

class Llama:
    def __init__(self, model_path, **kw):
        assert os.path.getsize(model_path) == 4
        self.kw = kw

    def _first(self, text):
        return re.search(r"\\n- (\\S+)", text).group(1)

    def __call__(self, prompt, **kw):
        assert prompt.endswith("<think>\\n\\n</think>\\n\\n") and kw["temperature"] == 0
        if self._first(prompt) == "Offered":  # what the group was offered
            return {"choices": [{"text": re.search(r"tel quel : ([^.]+)\\.", prompt).group(1)}]}
        return {"choices": [{"text": self._first(prompt)}]}

    def create_chat_completion(self, messages, **kw):
        return {"choices": [{"message": {"content": "Chat " + self._first(messages[0]["content"])
                                          + "\\nmore"}}]}
'''


def _model(tmp_path, template="chatml"):
    directory = tmp_path / "namer"
    directory.mkdir()
    (directory / "model.gguf").write_bytes(b"GGUF")
    (directory / "namer.json").write_text(json.dumps({
        "name": "unsloth/Some-Model-GGUF", "revision": "abc", "file": "m.gguf",
        "licence": "apache-2.0", "template": template,
    }))
    return directory


@pytest.fixture
def fake_llama(tmp_path, monkeypatch):
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "llama_cpp.py").write_text(FAKE_LLAMA)
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(lib), *sys.path]))
    monkeypatch.syspath_prepend(str(lib))
    monkeypatch.delitem(sys.modules, "llama_cpp", raising=False)


def test_the_manifest_says_which_model_and_how_to_ask_it(tmp_path):
    with pytest.raises(NamerError, match="no language model"):
        NamerInfo.load(tmp_path)
    directory = _model(tmp_path)
    info = NamerInfo.load(directory)
    assert (info.short_name, info.template, info.licence) == ("Some-Model-GGUF", "chatml",
                                                               "apache-2.0")
    (directory / "namer.json").write_text(json.dumps({"name": "x", "template": "other"}))
    with pytest.raises(NamerError, match="prompt format"):
        NamerInfo.load(directory)
    (directory / "model.gguf").unlink()
    with pytest.raises(NamerError, match=r"model\.gguf is missing"):
        NamerInfo.load(directory)


def test_without_a_model_the_namer_is_unavailable(tmp_path):
    missing = Namer(tmp_path / "none")
    assert not missing.available and "no language model" in missing.problem
    with pytest.raises(NamerError):
        missing.name_groups([["a"]], [[]])
    assert missing.name_groups([], []) == []


def test_the_question_shows_the_subjects_and_offers_the_list():
    text = namer.question(["Votre  facture\nEDF", "x" * 300], ["Factures", "Voyages"])
    assert "- Votre facture EDF\n" in text
    assert "- " + "x" * namer.SUBJECT_CHARS + "\n" in text
    assert "reprends-le tel quel : Factures, Voyages." in text
    assert "Réponds seulement par le nom." in text
    assert "reprends-le" not in namer.question(["a"], [])


@pytest.mark.parametrize("template", ["chatml", "chat"])
def test_the_model_runs_in_a_child_process_and_names_each_group(tmp_path, fake_llama, template):
    named = Namer(_model(tmp_path, template), threads=3)
    names = named.name_groups(
        [["Voyages à Lisbonne", "x"], ["Factures EDF"]], [["Factures"], ["Factures", "Voyages"]]
    )
    expected = ["Voyages", "Factures"] if template == "chatml" else ["Chat Voyages", "Chat Factures"]
    assert names == expected
    assert named.named == 2 and named.available and named.problem == ""


def test_each_group_is_offered_its_own_names_of_the_list(tmp_path, fake_llama):
    named = Namer(_model(tmp_path), threads=1)
    names = named.name_groups([["Offered"], ["Offered"], ["Courses"]],
                              [["Factures", "Voyages"], ["Santé"], []])
    assert names == ["Factures, Voyages", "Santé", "Courses"]


def test_a_model_that_fails_is_tried_again_an_hour_later(tmp_path, monkeypatch):
    named = Namer(_model(tmp_path))
    # No llama-cpp-python here: the child says so, and the namer waits.
    monkeypatch.setenv("PYTHONPATH", "")
    with pytest.raises(NamerError, match="llama_cpp"):
        named.name_groups([["a"]], [[]])
    assert not named.available and "llama_cpp" in named.problem
    named._failed_at = time.time() - namer.RETRY_SECONDS - 1
    assert named.available


def test_an_illegal_instruction_stops_it_for_good(tmp_path, monkeypatch):
    named = Namer(_model(tmp_path))

    def crashed(*args, **kwargs):
        return subprocess.CompletedProcess(args, -signal.SIGILL, b"", b"")

    monkeypatch.setattr(namer.subprocess, "run", crashed)
    with pytest.raises(NamerError, match="SIGILL"):
        named.name_groups([["a"]], [[]])
    named._failed_at = time.time() - namer.RETRY_SECONDS - 1
    assert not named.available


def test_a_model_too_slow_is_given_up(tmp_path, monkeypatch):
    named = Namer(_model(tmp_path))

    def slow(command, **kwargs):
        assert kwargs["timeout"] == namer.LOAD_SECONDS + 2 * namer.GROUP_SECONDS
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(namer.subprocess, "run", slow)
    with pytest.raises(NamerError, match="too long"):
        named.name_groups([["a"], ["b"]], [[], []])


@pytest.mark.parametrize("child", [False, True])
def test_the_check_names_two_groups(tmp_path, fake_llama, capsys, monkeypatch, child):
    monkeypatch.setattr(namer.os, "nice", lambda increment: 0)  # not the test run's own
    assert namer.check(_model(tmp_path), child=child) == 0
    out = capsys.readouterr().out
    assert "names 'Votre' for 'Votre facture EDF de novembre'" in out
    assert namer.check(tmp_path / "none") == 1


def test_the_batch_under_way_and_the_last_one_are_known(tmp_path, monkeypatch):
    named = Namer(_model(tmp_path))
    seen = []

    def answer(command, **kwargs):
        seen.append((named.running_since > 0, named.running_groups))
        return subprocess.CompletedProcess(command, 0, json.dumps(
            {"names": ["A", "B"], "seconds": 4, "load_seconds": 1}).encode(), b"")

    monkeypatch.setattr(namer.subprocess, "run", answer)
    assert not named.running_since and not named.last_finished_at
    assert named.name_groups([["a"], ["b"]], [[], []]) == ["A", "B"]
    assert seen == [(True, 2)]  # while the model runs
    assert named.running_since == 0 and named.running_groups == 0
    assert named.last_finished_at > 0 and named.last_groups == 2 and named.last_seconds >= 0


def test_a_batch_that_fails_is_no_longer_under_way(tmp_path, monkeypatch):
    named = Namer(_model(tmp_path))

    def slow(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(namer.subprocess, "run", slow)
    with pytest.raises(NamerError):
        named.name_groups([["a"]], [[]])
    assert named.running_since == 0 and named.last_groups == 1
