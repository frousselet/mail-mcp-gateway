"""Mailing lists: the ranking, the List-Unsubscribe reader and the two tools."""

from __future__ import annotations

import datetime
import email.utils

import httpx
import pytest
from fake_imap import Mailbox

from mail_mcp import netguard, server, smtp_client
from mail_mcp import unsubscribe as lists
from mail_mcp.accounts import AccountSet

NOW = datetime.datetime.now(datetime.UTC)


def _newsletter(
    number: int,
    sender: str,
    *,
    list_id: str = "",
    unsub: str = "",
    one_click: bool = False,
    extra: tuple[str, ...] = (),
) -> bytes:
    lines = [
        f"From: {sender}",
        "To: ada@example.test",
        f"Subject: Issue {number}",
        f"Date: {email.utils.format_datetime(NOW)}",
        f"Message-ID: <issue{number}@lists.example.test>",
    ]
    if list_id:
        lines.append(f"List-Id: {list_id}")
    if unsub:
        lines.append(f"List-Unsubscribe: {unsub}")
    if one_click:
        lines.append("List-Unsubscribe-Post: List-Unsubscribe=One-Click")
    lines += list(extra)
    return ("\r\n".join(lines) + "\r\n\r\nHello.\r\n").encode()


ACME = dict(
    list_id="Acme News <news.acme.example>",
    unsub="<mailto:leave@acme.example?subject=stop>, <https://acme.example/u/tok123>",
    one_click=True,
)


# ---------------------------------------------------------------------------
# Reading the headers
# ---------------------------------------------------------------------------


def test_methods():
    found = lists.methods(
        "<mailto:leave@acme.example?subject=stop>,\r\n <https://acme.example/u/t>, "
        "<http://plain.example/u>",
        "List-Unsubscribe=One-Click",
    )
    assert found.https == ["https://acme.example/u/t"]
    assert found.mailto == ["mailto:leave@acme.example?subject=stop"]
    assert found.one_click and found.describe() == "one click"
    assert lists.methods("<https://a.example/u>").describe() == "web page only"
    assert lists.methods("<mailto:x@a.example>", "List-Unsubscribe=One-Click").describe() == (
        "by email"
    )
    assert not lists.methods("<http://only.plain.example/u>")


def test_mailto_parts():
    assert lists.mailto_parts("mailto:leave@acme.example?subject=Stop%20it&body=bye") == (
        "leave@acme.example",
        "Stop it",
        "bye",
    )
    assert lists.mailto_parts("mailto:x%40a.example") == ("x@a.example", "", "")


def test_only_the_receiving_servers_dkim_result_counts():
    header = lists.parse_header(
        b"Authentication-Results: mx.example; dkim=fail header.d=acme.example\r\n"
        b"Authentication-Results: forged; dkim=pass\r\n\r\n"
    )
    assert lists.dkim_verdict(header) == "fail"
    assert lists.dkim_verdict(lists.parse_header(b"From: a@b\r\n\r\n")) == ""


def test_rank_groups_by_list_and_counts_unread():
    def entry(uid, raw, seen=False, stamp=0.0):
        return {"uid": uid, "raw": raw, "flags": ["\\Seen"] if seen else [], "internal_date": stamp}

    entries = [
        ("INBOX", entry(1, _newsletter(1, "Acme <news@acme.example>", **ACME), seen=True, stamp=1)),
        ("INBOX", entry(2, _newsletter(2, "Acme <promo@acme.example>", **ACME), stamp=3)),
        ("Promos", entry(7, _newsletter(3, "Acme <news@acme.example>", **ACME), stamp=2)),
        # The same message under a second Gmail label counts once.
        ("Other", entry(9, _newsletter(3, "Acme <news@acme.example>", **ACME), stamp=2)),
        ("INBOX", entry(4, _newsletter(4, "Shop <deals@shop.example>",
                                       unsub="<https://shop.example/u>"), stamp=5)),
        # Mail from a person is not a list.
        ("INBOX", entry(5, _newsletter(5, "Bob <bob@example.test>"), stamp=6)),
    ]
    ranked = lists.rank(entries)
    assert [s.key for s in ranked] == ["news.acme.example", "deals@shop.example"]
    acme = ranked[0]
    assert (acme.count, acme.unread, acme.uid, acme.folder) == (3, 2, 2, "INBOX")
    assert acme.name == "Acme" and acme.address == "promo@acme.example"
    assert acme.methods.one_click
    assert ranked[1].methods.describe() == "web page only"


# ---------------------------------------------------------------------------
# The tools
# ---------------------------------------------------------------------------


@pytest.fixture
def tools(monkeypatch, account, imap_server):
    monkeypatch.setattr(server, "_MULTITENANT", False)
    monkeypatch.setattr(server, "_ENV_ACCOUNTS", AccountSet([account], account.account_id))
    server._ENV_CLIENTS.clear()
    inbox = imap_server.state.folders["INBOX"]
    for number in range(10, 13):
        inbox.add(_newsletter(number, "Acme <news@acme.example>", **ACME), received=NOW)
    inbox.add(
        _newsletter(20, "Shop <deals@shop.example>", unsub="<https://shop.example/u/1>"),
        {"\\Seen"},
        received=NOW,
    )
    inbox.add(
        _newsletter(30, "Club <club@club.example>", unsub="<mailto:off@club.example>"),
        received=NOW,
    )
    yield server
    server._ENV_CLIENTS.clear()


@pytest.fixture
def requests(monkeypatch):
    """Answer one-click requests here instead of on the network."""
    seen: list[httpx.Request] = []
    answer = {"status": 200}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(answer["status"], headers={"Location": "https://elsewhere.example/"})

    async def no_check(url):
        return None

    monkeypatch.setattr(lists, "check_target", no_check)
    monkeypatch.setattr(
        netguard, "pinned_transport", lambda **kw: httpx.MockTransport(handler)
    )
    return seen, answer


@pytest.fixture
def sent(monkeypatch):
    captured: list[dict] = []

    async def fake_send(mail_account, message, recipients, sender=None):
        captured.append({"recipients": recipients, "raw": message})
        return {"accepted": list(recipients), "refused": {}}

    monkeypatch.setattr(smtp_client, "send", fake_send)
    return captured


async def test_list_subscriptions_ranks_the_lists(tools):
    out = await tools.list_subscriptions()
    assert "3 list(s)" in out
    acme = out.index("**Acme <news@acme.example>**")
    assert acme < out.index("deals@shop.example") and acme < out.index("club@club.example")
    assert "List: news.acme.example" in out
    assert "3 message(s), 0.7 a week, 3 unread" in out
    assert "Unsubscribe: one click | Latest: UID `6` in INBOX" in out
    assert "Unsubscribe: web page only" in out and "Unsubscribe: by email" in out
    assert "Invoice" not in out and "bob@example.test" not in out
    assert "1 or more" in await tools.list_subscriptions(days=0)
    # No ceiling on how far back: 400 days reads the same folders, further back.
    assert "over the last 400 day(s): 3 list(s)" in await tools.list_subscriptions(days=400)


async def test_one_click(tools, requests, imap_server):
    seen, _ = requests
    preview = await tools.unsubscribe(uid=6, dry_run=True)
    assert preview.startswith("Dry run: nothing was sent.") and "acme.example" in preview
    assert seen == []

    out = await tools.unsubscribe(uid=6)
    assert out.startswith("Unsubscribed from Acme <news@acme.example>")
    assert "accepted the request (HTTP 200)" in out
    (request,) = seen
    assert request.method == "POST" and str(request.url) == "https://acme.example/u/tok123"
    assert request.content == b"List-Unsubscribe=One-Click"
    assert request.headers["content-type"] == "application/x-www-form-urlencoded"
    assert "cookie" not in request.headers and "authorization" not in request.headers
    # Nothing was marked read.
    assert "\\Seen" not in imap_server.state.folders["INBOX"].messages[6][1]


async def test_a_redirect_is_not_followed(tools, requests):
    seen, answer = requests
    answer["status"] = 302
    out = await tools.unsubscribe(uid=6)
    assert out.startswith("Error:") and "redirect (HTTP 302)" in out
    assert 'method="email"' in out
    assert len(seen) == 1


async def test_by_email(tools, sent, requests, imap_server):
    seen, _ = requests
    out = await tools.unsubscribe(uid=6, method="email")
    assert "by email to leave@acme.example" in out
    assert sent[0]["recipients"] == ["leave@acme.example"]
    assert b"Subject: stop" in sent[0]["raw"]
    assert seen == []
    assert imap_server.state.appended and imap_server.state.appended[-1][0] == "Sent"

    club = await tools.unsubscribe(uid=8)
    assert "by email to off@club.example" in club
    assert b"Subject: unsubscribe" in sent[1]["raw"]


async def test_email_follows_the_sending_rules(tools, sent, account):
    account.drafts_only = True
    out = await tools.unsubscribe(uid=8)
    assert "drafts only" in out and sent == []


async def test_a_web_page_is_left_to_the_person(tools, requests):
    seen, _ = requests
    out = await tools.unsubscribe(uid=7)
    assert "only offers a web page" in out and "https://shop.example/u/1" in out
    assert seen == []
    refused = await tools.unsubscribe(uid=7, method="one_click")
    assert "does not offer one-click" in refused


async def test_refusals(tools, requests, imap_server, account):
    seen, _ = requests
    inbox = imap_server.state.folders["INBOX"]
    forged = inbox.add(
        _newsletter(
            40, "Bank <news@bank.example>", **ACME,
            extra=("Authentication-Results: mx.example; dkim=fail header.d=bank.example",),
        ),
        received=NOW,
    )
    assert "DKIM signature fail" in await tools.unsubscribe(uid=forged)
    plain = await tools.unsubscribe(uid=2)
    assert "no List-Unsubscribe header" in plain

    junk = Mailbox("Junk", "\\HasNoChildren \\Junk")
    imap_server.state.folders["Junk"] = junk
    spam = junk.add(_newsletter(50, "Win <win@spam.example>", **ACME), received=NOW)
    server._ENV_CLIENTS.clear()
    assert "in Junk" in await tools.unsubscribe(uid=spam, folder="Junk")

    account.read_only = True
    assert "read-only" in await tools.unsubscribe(uid=6)
    assert seen == []


async def test_private_addresses_are_refused_whatever_the_operator_allowed():
    result = await lists.one_click("https://127.0.0.1/unsubscribe")
    assert not result.ok and result.status == 0
    assert "127.0.0.1" in result.message
