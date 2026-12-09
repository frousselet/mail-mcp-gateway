"""Names for groups of mail, given by a small language model on this server.

The themes of the mail (:mod:`mail_mcp.themes`) are groups of messages; the
ones no theme of the list fits are named here, from the subjects closest to
their middle. A small instruction model in GGUF format, run by llama.cpp
(through llama-cpp-python) on the processor, reads them and answers with a
name of a few words, in French; the themes of the list closest to the group
are offered, so that a group about one of them takes it.

The model runs in a child process (``python -m mail_mcp.namer --serve``),
started for one batch of groups and gone after it: the memory it takes (the
model file, mapped, and its context) comes back at once. It runs at low
priority (``nice``) on :data:`DEFAULT_THREADS` threads, and never reaches the
network: the subjects go to it through a pipe, and nothing else leaves.

The model and its manifest (``namer.json``: name, revision, file, licence,
prompt format) are in :data:`MODEL_DIR` in the Docker image
(``MAIL_THEMES_MODEL`` points elsewhere). Without them, the themes take
their names from the list only. The image builds llama.cpp for processors
with AVX, F16C and FMA, without AVX2 (an A10-7850K, say); an image build
checks it on an emulated processor without AVX2.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger("mail-mcp.namer")

MODEL_DIR = "/opt/mail-mcp/namer"
DEFAULT_THREADS = 2
MAX_THREADS = 16
NICE = 10
CONTEXT = 2048  # tokens: a prompt of twelve subjects and the list fits
ANSWER_TOKENS = 16
SUBJECT_CHARS = 120  # of each subject shown
LOAD_SECONDS = 300.0  # to load the model
GROUP_SECONDS = 180.0  # to name one group, on a slow processor
RETRY_SECONDS = 3600.0  # after the model process failed


class NamerError(Exception):
    """The language model cannot run, and why, in words for the owner."""


@dataclass(frozen=True)
class NamerInfo:
    """What ``namer.json`` says about the model next to it."""

    directory: Path
    name: str
    revision: str
    file: str
    licence: str = ""
    template: str = "chatml"  # "chatml": Qwen's, thinking turned off; "chat": the file's own

    @property
    def path(self) -> Path:
        return self.directory / "model.gguf"

    @property
    def short_name(self) -> str:
        return self.name.rpartition("/")[2] or self.name

    @classmethod
    def load(cls, directory: str | Path) -> NamerInfo:
        path = Path(directory)
        manifest = path / "namer.json"
        if not manifest.is_file():
            raise NamerError(f"no language model in {path} (MAIL_THEMES_MODEL)")
        if not (path / "model.gguf").is_file():
            raise NamerError(f"model.gguf is missing from {path}")
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            info = cls(
                directory=path,
                name=str(data["name"]),
                revision=str(data.get("revision", "")),
                file=str(data.get("file", "")),
                licence=str(data.get("licence", "")),
                template=str(data.get("template", "chatml")),
            )
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise NamerError(f"{manifest} cannot be read: {e}") from e
        if info.template not in ("chatml", "chat"):
            raise NamerError(f"{manifest} gives a prompt format this gateway does not know")
        return info


def question(subjects: list[str], offered: list[str]) -> str:
    """What the model is asked about one group; ``offered``: names of the
    list it may take."""
    lines = "\n".join(f"- {' '.join(subject.split())[:SUBJECT_CHARS]}" for subject in subjects)
    text = (
        "Voici les sujets de messages d'un même groupe d'une boîte mail.\n"
        f"{lines}\n\n"
        "Donne le thème de ce groupe : un nom court de 1 à 3 mots, en français, comme le "
        "nom d'un dossier de classement."
    )
    if offered:
        text += f" Si l'un de ces thèmes convient, reprends-le tel quel : {', '.join(offered)}."
    return text + " Réponds seulement par le nom."


def _answer(llm: Any, info: NamerInfo, text: str) -> str:
    if info.template == "chatml":
        # Qwen's chat format; an empty thinking block turns thinking off.
        prompt = (
            f"<|im_start|>user\n{text}<|im_end|>\n"
            "<|im_start|>assistant\n<think>\n\n</think>\n\n"
        )
        out = llm(prompt, max_tokens=ANSWER_TOKENS, temperature=0, stop=["\n", "<|im_end|>"])
        return str(out["choices"][0]["text"])
    out = llm.create_chat_completion(
        messages=[{"role": "user", "content": text}], max_tokens=ANSWER_TOKENS, temperature=0
    )
    content = str(out["choices"][0]["message"]["content"] or "")
    return content.strip().splitlines()[0] if content.strip() else ""


def _serve(request: dict[str, Any], directory: str, threads: int) -> dict[str, Any]:
    """The child process: load the model, name every group, say how long it took."""
    from llama_cpp import Llama

    with contextlib.suppress(OSError, AttributeError):
        os.nice(NICE)
    info = NamerInfo.load(directory)
    began = time.monotonic()
    llm = Llama(
        model_path=str(info.path), n_ctx=CONTEXT, n_threads=threads, n_threads_batch=threads,
        n_batch=256, verbose=False,
    )
    loaded = time.monotonic() - began
    names = [
        _answer(
            llm,
            info,
            question(
                [str(s) for s in group.get("subjects", [])],
                [str(name) for name in group.get("offered", [])],
            ),
        )
        for group in request.get("groups", [])
    ]
    return {"names": names, "load_seconds": loaded, "seconds": time.monotonic() - began}


def _child_main(directory: str, threads: str) -> int:
    """``python -m mail_mcp.namer --serve DIR THREADS``: a JSON request on
    stdin, the JSON answer on stdout; anything else llama.cpp writes goes to
    stderr, with the gateway's logs."""
    request = json.loads(sys.stdin.read() or "{}")
    answer_to = os.dup(1)
    os.dup2(2, 1)  # llama.cpp's own output, if any, goes to the logs
    try:
        answer = _serve(request, directory, int(threads))
    except Exception as e:
        answer = {"error": " ".join(str(e).split())[:300] or type(e).__name__}
    with os.fdopen(answer_to, "w", encoding="utf-8") as out:
        json.dump(answer, out)
    return 0


def _exit_reason(code: int | None) -> tuple[str, bool]:
    """``(reason, for good)`` for a model process that ended with ``code``."""
    if code == -signal.SIGILL:
        return (
            "the language model stopped on an instruction this processor lacks (SIGILL)",
            True,
        )
    if code == -signal.SIGKILL:
        return "the language model was killed (SIGKILL), most likely for lack of memory", False
    return f"the language model process stopped (exit code {code})", False


class Namer:
    """Names groups of mail in a child process, one batch at a time."""

    def __init__(self, directory: str | Path = MODEL_DIR, threads: int = DEFAULT_THREADS):
        self.directory = Path(directory)
        self.threads = max(1, min(MAX_THREADS, int(threads)))
        self.info: NamerInfo | None = None
        self.problem = ""
        try:
            self.info = NamerInfo.load(self.directory)
        except NamerError as e:
            self.problem = str(e)
        self._failed_at = 0.0
        self._for_good = False
        self.named = 0  # groups named since the gateway started
        self.busy_seconds = 0.0
        self.last_seconds_per_group = 0.0
        # What the admin page shows: the batch under way, then the last one.
        self.running_since = 0.0  # when the batch under way started, 0: none
        self.running_groups = 0
        self.last_finished_at = 0.0
        self.last_groups = 0
        self.last_seconds = 0.0
        self._one_at_a_time = threading.Lock()  # one model in memory, whoever asks

    @property
    def available(self) -> bool:
        if self.info is None or self._for_good:
            return False
        return not self._failed_at or time.time() - self._failed_at >= RETRY_SECONDS

    def name_groups(self, groups: list[list[str]], offered: list[list[str]]) -> list[str]:
        """One answer of the model per group of subjects, in order, offered
        the names of the list in ``offered`` (one list per group; blocking:
        run it in a thread). Raises :class:`NamerError` when the model
        cannot run."""
        if not groups:
            return []
        if self.info is None or not self.available:
            raise NamerError(self.problem or "the language model is not available")
        request = json.dumps(
            {
                "groups": [
                    {"subjects": subjects, "offered": names}
                    for subjects, names in zip(groups, offered, strict=False)
                ]
            }
        )
        with self._one_at_a_time:
            return self._run(request, len(groups))

    def _run(self, request: str, groups: int) -> list[str]:
        assert self.info is not None
        started = time.monotonic()
        self.running_since, self.running_groups = time.time(), groups
        try:
            done = subprocess.run(
                [sys.executable, "-m", "mail_mcp.namer", "--serve", str(self.directory),
                 str(self.threads)],
                input=request.encode("utf-8"),
                capture_output=True,
                timeout=LOAD_SECONDS + GROUP_SECONDS * groups,
                check=False,
            )
        except subprocess.TimeoutExpired as e:
            self._fail("the language model took too long", for_good=False)
            raise NamerError(self.problem) from e
        except OSError as e:
            self._fail(f"the language model could not start: {e}", for_good=False)
            raise NamerError(self.problem) from e
        finally:
            took = time.monotonic() - started
            self.busy_seconds += took
            self.last_finished_at, self.last_groups, self.last_seconds = time.time(), groups, took
            self.running_since, self.running_groups = 0.0, 0
        if done.returncode != 0:
            reason, for_good = _exit_reason(done.returncode)
            self._fail(reason, for_good=for_good)
            raise NamerError(reason)
        try:
            answer = json.loads(done.stdout.decode("utf-8", errors="replace"))
        except ValueError as e:
            self._fail("the language model gave no answer", for_good=False)
            raise NamerError(self.problem) from e
        if "error" in answer:
            self._fail(f"the language model failed: {answer['error']}", for_good=False)
            raise NamerError(self.problem)
        names = [str(name) for name in answer.get("names", [])]
        self.named += len(names)
        self.last_seconds_per_group = float(answer.get("seconds", 0)) / groups
        self.problem = ""
        logger.info(
            "Named %d group(s) of mail with %s in %.0f s (%.0f s to load).",
            len(names), self.info.short_name, float(answer.get("seconds", 0)),
            float(answer.get("load_seconds", 0)),
        )
        return names

    def _fail(self, reason: str, *, for_good: bool) -> None:
        self.problem = reason
        self._failed_at = time.time()
        self._for_good = self._for_good or for_good
        again = "" if for_good else "; trying again in an hour"
        logger.warning("Theme names: %s%s.", reason, again)


# ---------------------------------------------------------------------------
# The check run by every image build
# ---------------------------------------------------------------------------

_CHECK_GROUPS = [
    ["Votre facture EDF de novembre", "Facture Free : 29,99 €", "Votre facture n° 4821"],
    ["Votre e-billet TGV Paris - Lyon", "Confirmation de votre vol AF1234",
     "Booking.com : réservation confirmée"],
]


def check(directory: str | Path, threads: int = DEFAULT_THREADS, *, child: bool = False) -> int:
    """Name two made-up groups and print the names and the time; 0 when both
    are names. In this process by default, so that an emulated processor
    runs llama.cpp too (QEMU runs a child process natively); ``child``: in
    the child process, as the themes do."""
    from mail_mcp.themes import clean_name

    namer = Namer(directory, threads)
    if namer.info is None:
        print(f"language model unavailable: {namer.problem}")
        return 1
    offered = [["Factures", "Voyages"]] * len(_CHECK_GROUPS)
    began = time.monotonic()
    try:
        if child:
            names = namer.name_groups(_CHECK_GROUPS, offered)
        else:
            request = {
                "groups": [
                    {"subjects": subjects, "offered": names}
                    for subjects, names in zip(_CHECK_GROUPS, offered, strict=True)
                ]
            }
            names = [str(name) for name in _serve(request, str(directory), threads)["names"]]
    except Exception as e:
        print(f"language model failed: {e}")
        return 1
    print(f"model {namer.info.name} ({namer.info.file})")
    for group, name in zip(_CHECK_GROUPS, names, strict=True):
        print(f"names {clean_name(name)!r} for {group[0]!r}")
    print(f"seconds {time.monotonic() - began:.1f}")
    return 0 if len(names) == len(_CHECK_GROUPS) and all(clean_name(n) for n in names) else 1


def main() -> None:
    args = sys.argv[1:]
    if args[:1] == ["--serve"] and len(args) == 3:
        sys.exit(_child_main(args[1], args[2]))
    if args[:1] == ["--check"]:
        child = "--child" in args
        rest = [arg for arg in args[1:] if arg != "--child"]
        directory = rest[0] if rest else os.environ.get("MAIL_THEMES_MODEL", MODEL_DIR)
        sys.exit(check(directory, child=child))
    sys.exit("usage: python -m mail_mcp.namer --check [--child] [DIR]")


if __name__ == "__main__":
    main()
