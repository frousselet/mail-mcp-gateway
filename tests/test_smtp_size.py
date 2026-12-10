"""The largest message is the SMTP server's to say (SIZE, RFC 1870)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from mail_mcp import smtp_client
from mail_mcp.accounts import MailAccount
from mail_mcp.smtp_client import SmtpError, largest_message


class FakeServer:
    """What smtp_client asks of a connection once it is logged in."""

    def __init__(self, size: str | None) -> None:
        self.esmtp_features = {"size": size} if size is not None else {}
        self.sent: list[bytes] = []
        self.quit_called = False

    def sendmail(self, sender, recipients, message):
        self.sent.append(message)
        return {}

    def quit(self):
        self.quit_called = True

    def close(self):
        pass


@pytest.fixture
def account() -> MailAccount:
    return MailAccount(
        address="ada@example.test", imap_host="imap.example.test",
        smtp_host="smtp.example.test", secret="x",
    )


def _connect_to(monkeypatch, fake: FakeServer) -> None:
    monkeypatch.setattr(smtp_client, "_connect", lambda account, context: fake)
    monkeypatch.setattr(smtp_client, "_authenticate", lambda server, account, token: None)


def test_the_size_comes_from_the_ehlo_answer():
    assert largest_message(SimpleNamespace(esmtp_features={"size": "20971520"})) == 20971520
    assert largest_message(SimpleNamespace(esmtp_features={"size": ""})) == 0  # no number
    assert largest_message(SimpleNamespace(esmtp_features={})) == 0  # no SIZE at all


async def test_a_message_above_the_servers_size_is_not_sent(monkeypatch, account):
    fake = FakeServer("1000")
    _connect_to(monkeypatch, fake)
    with pytest.raises(SmtpError, match=r"smtp\.example\.test takes 1000 bytes at most"):
        await smtp_client.send(account, b"x" * 1001, ["bob@example.test"])
    assert fake.sent == [] and fake.quit_called


async def test_a_message_within_the_servers_size_goes(monkeypatch, account):
    fake = FakeServer("1000")
    _connect_to(monkeypatch, fake)
    result = await smtp_client.send(account, b"x" * 1000, ["bob@example.test"])
    assert result["accepted"] == ["bob@example.test"] and len(fake.sent) == 1


async def test_without_size_the_gateway_sets_no_ceiling(monkeypatch, account):
    fake = FakeServer(None)
    _connect_to(monkeypatch, fake)
    await smtp_client.send(account, b"x" * (30 * 1024 * 1024), ["bob@example.test"])
    assert len(fake.sent) == 1
