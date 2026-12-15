"""The log says when the event loop stalls, where, and which requests are slow."""

from __future__ import annotations

import asyncio
import logging
import time

import httpx
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route

from mail_mcp import stalls


def a_long_computation() -> None:
    time.sleep(0.6)


async def test_a_stall_is_logged_with_the_stack_of_the_loop(caplog):
    watch = stalls.LoopWatch(stall=0.3)
    await watch.start()
    try:
        with caplog.at_level(logging.WARNING, logger="mail-mcp.stalls"):
            await asyncio.sleep(0.3)
            a_long_computation()
            await asyncio.sleep(0.6)
    finally:
        await watch.stop()
    text = caplog.text
    assert "Event loop blocked" in text
    assert "a_long_computation" in text
    # The first line names where: a grep of the log shows it.
    first = next(line for line in text.splitlines() if "so far, in" in line)
    assert "a_long_computation" in first
    assert "in all" in text
    assert watch.stalls == 1 and watch.longest >= 0.3


async def test_a_loop_that_turns_logs_nothing(caplog):
    watch = stalls.LoopWatch(stall=0.3)
    await watch.start()
    try:
        with caplog.at_level(logging.WARNING, logger="mail-mcp.stalls"):
            await asyncio.sleep(0.8)
    finally:
        await watch.stop()
    assert "Event loop blocked" not in caplog.text


def _app(slow: float) -> stalls.Timing:
    async def quick(request):
        return PlainTextResponse("ok")

    async def sluggish(request):
        await asyncio.sleep(0.2)
        return PlainTextResponse("late")

    return stalls.Timing(
        Starlette(routes=[Route("/quick", quick), Route("/sluggish", sluggish),
                          Route("/mcp", sluggish)]),
        slow=slow,
    )


async def test_every_response_says_how_long_it_took_and_slow_ones_are_logged(caplog):
    transport = httpx.ASGITransport(app=_app(slow=0.1))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        with caplog.at_level(logging.WARNING, logger="mail-mcp.stalls"):
            quick = await client.get("/quick")
            sluggish = await client.get("/sluggish")
            await client.get("/mcp")
    assert quick.headers["server-timing"].startswith("app;dur=")
    assert int(sluggish.headers["server-timing"].split("=")[1]) >= 200
    assert "Slow request: GET /sluggish" in caplog.text
    assert "/quick" not in caplog.text
    assert "/mcp" not in caplog.text


def test_smbprotocol_says_only_what_goes_wrong():
    from mail_mcp import server  # noqa: F401  (sets the levels)

    assert not logging.getLogger("smbprotocol.open").isEnabledFor(logging.INFO)
    assert logging.getLogger("smbprotocol.open").isEnabledFor(logging.WARNING)
