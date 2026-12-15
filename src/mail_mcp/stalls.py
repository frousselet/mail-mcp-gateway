"""What makes the gateway slow, in its own log.

Every page, every MCP call, every round of the indexers runs on one event
loop: a piece of code that keeps it for seconds makes all of them wait. Two
things say where the time goes, without a profiler on the server:

- :class:`LoopWatch`: a thread that notices when the event loop has not
  turned for :data:`STALL` seconds, and logs what the loop thread is running
  at that moment (its stack), then how long the stall lasted.
- :class:`Timing`: an ASGI middleware that adds ``Server-Timing`` to every
  HTTP response (the browser shows it in its network tab) and logs the
  requests that took more than :data:`SLOW` seconds.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import sys
import threading
import time
import traceback
from typing import Any

logger = logging.getLogger("mail-mcp.stalls")


def _seconds(name: str, default: float) -> float:
    try:
        return max(0.0, float(os.environ.get(name, "") or default))
    except ValueError:
        return default


STALL = _seconds("MAIL_STALL_SECONDS", 1.0)  # 0: no watch
SLOW = _seconds("MAIL_SLOW_REQUEST_SECONDS", 2.0)  # 0: no log of slow requests
BEAT = 0.2  # seconds between two beats of the loop
FRAMES = 20  # innermost frames of the stack logged


class LoopWatch:
    """Logs the stack of the event loop thread when the loop stalls."""

    def __init__(self, stall: float = STALL) -> None:
        self.stall = stall
        self._beat = time.monotonic()
        self._loop_thread: int | None = None
        self._task: asyncio.Task | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.stalls = 0  # stalls seen since the start
        self.longest = 0.0  # seconds, the longest of them

    async def start(self) -> None:
        if not self.stall or self._task is not None:
            return
        self._loop_thread = threading.get_ident()
        self._beat = time.monotonic()
        self._stop.clear()
        self._task = asyncio.create_task(self._beats())
        self._thread = threading.Thread(target=self._watch, name="loop-watch", daemon=True)
        self._thread.start()

    async def stop(self) -> None:
        self._stop.set()
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _beats(self) -> None:
        while True:
            self._beat = time.monotonic()
            await asyncio.sleep(BEAT)

    def _stack(self) -> tuple[str, str]:
        """``(where, stack)``: the innermost frames of the gateway and of all,
        on one line (a grep shows it), then the innermost frames, innermost
        last."""
        frame = sys._current_frames().get(self._loop_thread or 0)
        if frame is None:
            return "(no stack)", ""
        frames = traceback.extract_stack(frame)
        ours = [f for f in frames if "mail_mcp" in f.filename and "stalls.py" not in f.filename]
        here = [ours[-1]] if ours else []
        if frames and (not here or frames[-1] is not here[0]):
            here.append(frames[-1])
        where = " < ".join(
            f"{f.filename.rsplit('/', 1)[-1]}:{f.lineno} {f.name}" for f in reversed(here)
        )
        return where, "".join(traceback.format_list(frames[-FRAMES:])).rstrip()

    def _watch(self) -> None:
        stalled_since: float | None = None
        while not self._stop.wait(BEAT):
            late = time.monotonic() - self._beat - BEAT
            if late >= self.stall and stalled_since is None:
                stalled_since = self._beat + BEAT
                where, stack = self._stack()
                logger.warning(
                    "Event loop blocked for %.1f s so far, in %s\n%s", late, where, stack
                )
            elif late < self.stall and stalled_since is not None:
                lasted = self._beat - stalled_since
                self.stalls += 1
                self.longest = max(self.longest, lasted)
                logger.warning("Event loop blocked for %.1f s in all.", lasted)
                stalled_since = None


WATCH = LoopWatch()


class Timing:
    """``Server-Timing`` on every HTTP response, and a line in the log for
    the requests slower than :data:`SLOW` seconds."""

    def __init__(self, app: Any, slow: float = SLOW) -> None:
        self.app = app
        self.slow = slow

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        began = time.perf_counter()

        async def timed(message: Any) -> None:
            if message["type"] == "http.response.start":
                spent = (time.perf_counter() - began) * 1000
                message.setdefault("headers", []).append(
                    (b"server-timing", f"app;dur={spent:.0f}".encode())
                )
            await send(message)

        try:
            await self.app(scope, receive, timed)
        finally:
            spent = time.perf_counter() - began
            # /mcp streams answers for as long as the client listens: not a page.
            path = scope.get("path", "")
            if self.slow and spent >= self.slow and not path.startswith("/mcp"):
                logger.warning(
                    "Slow request: %s %s took %.1f s", scope.get("method", ""), path, spent
                )
