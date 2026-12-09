"""The server checks behind the home page's "Not answering" tile."""

from __future__ import annotations

import asyncio
import dataclasses
import socket
from types import SimpleNamespace

import httpx
import pytest
from asgi_lifespan import LifespanManager
from conftest import FormClient

from mail_mcp import health, server, web
from mail_mcp.activity import ActivityLog
from mail_mcp.store import ConnectionStore, MailboxRegistry


def _service(probe, *, account_id="box_1", kind="imap", identity="a") -> health.Service:
    return health.Service(
        account_id=account_id, kind=kind, address="ada@example.test",
        host="imap.example.test:993", owner_id="usr_1", connection_id="con_1",
        probe=probe, identity=identity,
    )


def _answers(*outcomes):
    """A probe that fails or answers in this order, then keeps the last outcome."""
    calls = {"n": 0}

    async def probe():
        outcome = outcomes[min(calls["n"], len(outcomes) - 1)]
        calls["n"] += 1
        if isinstance(outcome, BaseException):
            raise outcome

    probe.calls = calls
    return probe


async def test_a_server_that_answers_is_up():
    monitor = health.HealthMonitor(interval=600, confirm=0)
    service = _service(_answers(None))
    state = await monitor.check(service, now=lambda: 100.0)
    assert state.ok is True and state.ok_at == 100.0 and not state.problem
    assert monitor.state(service) is state


async def test_a_blip_is_tried_again_before_it_counts():
    monitor = health.HealthMonitor(interval=600, confirm=0)
    probe = _answers(ConnectionRefusedError("refused"), None)
    state = await monitor.check(_service(probe))
    assert state.ok is True and probe.calls["n"] == 2


async def test_a_server_down_twice_is_down_since_the_first_check():
    monitor = health.HealthMonitor(interval=600, confirm=0)
    service = _service(_answers(ConnectionRefusedError("Connection refused")))
    first = await monitor.check(service, now=lambda: 100.0)
    assert first.ok is False and first.problem == "Connection refused"
    assert first.down_since == 100.0
    again = await monitor.check(service, now=lambda: 700.0)
    assert again.down_since == 100.0 and again.checked_at == 700.0

    service.probe = _answers(None)  # back
    back = await monitor.check(service, now=lambda: 1300.0)
    assert back.ok is True and back.down_since == 0.0 and back.problem == ""


async def test_no_answer_in_time_is_a_failure():
    async def hangs():
        await asyncio.sleep(10)

    monitor = health.HealthMonitor(interval=600, confirm=0, timeout=0.05)
    state = await monitor.check(_service(hangs))
    assert state.ok is False and state.problem.startswith("No answer within")


async def test_new_settings_start_over():
    monitor = health.HealthMonitor(interval=600, confirm=0)
    await monitor.check(_service(_answers(OSError("down"))))
    assert monitor.state(_service(None, identity="a")).ok is False
    assert monitor.state(_service(None, identity="b")) is None  # another server now
    monitor.forget("box_1")
    assert monitor.state(_service(None, identity="a")) is None


async def test_a_round_checks_every_service_and_drops_the_ones_gone():
    monitor = health.HealthMonitor(interval=600, confirm=0, concurrency=2)
    services = [_service(_answers(None), account_id=f"box_{n}") for n in range(5)]
    await monitor.round(services)
    assert all(monitor.state(s).ok for s in services)
    await monitor.round(services[:2])
    assert monitor.state(services[4]) is None and monitor.state(services[0]).ok


async def test_zero_turns_the_checks_off(monkeypatch):
    monkeypatch.setenv("MAIL_HEALTH_INTERVAL", "0")
    monitor = health.HealthMonitor()
    assert not monitor.enabled
    await monitor.start(lambda: [_service(_answers(None))])
    assert monitor._task is None
    monkeypatch.setenv("MAIL_HEALTH_INTERVAL", "nonsense")
    assert health.HealthMonitor().interval == health.INTERVAL


# --- on the home page -----------------------------------------------------------


def _closed_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
async def gateway(store_path, tmp_path, monkeypatch):
    store = ConnectionStore(store_path)
    owner = await store.create_user("owner@example.test")
    await store.add_credential(owner, "cred-owner", "pk", 0)
    monkeypatch.setattr(server, "STORE", store)
    monkeypatch.setattr(server, "REGISTRY", MailboxRegistry(store))
    monkeypatch.setattr(server, "ACTIVITY", ActivityLog(str(tmp_path / "log.jsonl"), "1y"))
    monitor = health.HealthMonitor(interval=600, confirm=0, timeout=5, first_delay=3600)
    monkeypatch.setattr(web, "HEALTH", monitor)
    monkeypatch.setattr(web, "_uid", lambda request: owner)
    return SimpleNamespace(store=store, owner=owner, monitor=monitor)


@pytest.fixture
async def client(gateway):
    async with LifespanManager(web.build_app()) as manager, FormClient(
        transport=httpx.ASGITransport(app=manager.app),
        base_url="https://gateway.test",
        follow_redirects=False,
    ) as http:
        yield http


async def test_the_home_page_names_the_server_that_does_not_answer(client, gateway, account):
    connection = await gateway.store.create_connection(owner_id=gateway.owner, label="Mail")
    port = _closed_port()
    working = dataclasses.replace(account, account_id="", read_only=True)
    broken = dataclasses.replace(account, account_id="", read_only=True,
                                 address="gone@example.test", imap_port=port)
    await gateway.store.add_account(connection.connection_id, working)
    await gateway.store.add_account(connection.connection_id, broken)

    services = web._every_service()
    assert [s.kind for s in services] == ["imap", "imap"]  # read only: no SMTP
    await gateway.monitor.round(services)

    page = await client.get("/")
    assert "<h1>A server is not answering.</h1>" in page.text
    outage = page.text.split('id="outage"', 1)[1].split("</section>", 1)[0]
    assert f"{account.imap_host}:{port}" in outage
    assert "Incoming mail of gone@example.test" in outage
    assert f"{account.imap_host}:{account.imap_port}" not in outage
    assert "1/2" in page.text

    # Fixed: the new settings are checked again, and the alarm goes.
    fixed = dataclasses.replace(broken, imap_port=account.imap_port)
    await gateway.store.update_account(connection.connection_id, fixed)
    gateway.monitor.forget(fixed.account_id)
    await gateway.monitor.round(web._every_service())
    page = await client.get("/")
    assert 'id="outage"' not in page.text
    assert "<h1>Everything is working.</h1>" in page.text


async def test_a_refused_password_counts_as_down(client, gateway, account):
    connection = await gateway.store.create_connection(owner_id=gateway.owner, label="Mail")
    wrong = dataclasses.replace(account, account_id="", read_only=True, secret="wrong")
    await gateway.store.add_account(connection.connection_id, wrong)
    await gateway.monitor.round(web._every_service())
    page = await client.get("/")
    assert "<h1>A server is not answering.</h1>" in page.text
