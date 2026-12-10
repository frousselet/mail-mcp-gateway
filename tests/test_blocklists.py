"""Community lists of fraudulent domains: reading them, matching mail, keeping them."""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace

import pytest

from mail_mcp import blocklists as bl
from mail_mcp.accounts import AccountConfigError
from mail_mcp.imap_client import ImapClient
from mail_mcp.rules import compile_rules
from mail_mcp.store import ConnectionStore
from mail_mcp.watch import Watcher

PHISHING = bl.BY_KEY["phishing-database"]
OPENPHISH = bl.BY_KEY["openphish"]
DISPOSABLE = bl.BY_KEY["disposable"]


def _lists(**texts: str) -> dict[str, bl.Entries]:
    return {key.replace("_", "-"): bl.parse(bl.BY_KEY[key.replace("_", "-")], text)
            for key, text in texts.items()}


# --- reading a list ----------------------------------------------------------

def test_a_list_of_domains_keeps_domains_only():
    entries = bl.parse(PHISHING, "\n".join([
        "# comment", "", "Evil.Example.", "%20mandrillapp.com", "40.70.42.104?rid=1",
        "under_score.example.net", "docs.google.com", "xn--80ak6aa92e.com", "bücher.example",
        "203.0.113.7", "nodot",
    ]))
    assert entries.domains == frozenset({
        "evil.example", "under_score.example.net", "xn--80ak6aa92e.com",
        "xn--bcher-kva.example", "203.0.113.7",
    })
    # A whole shared service is set aside: every Google Docs link would be caught.
    assert "docs.google.com" not in entries.domains and not entries.links


def test_a_list_of_links_keeps_their_hosts_and_on_shared_hosts_the_links():
    entries = bl.parse(OPENPHISH, "\n".join([
        "https://login-bank.example/secure/", "http://Sign.Workers.Dev/a",
        "https://docs.google.com/forms/d/e/abc/viewform", "not a link",
    ]))
    assert entries.domains == frozenset({"login-bank.example", "sign.workers.dev"})
    assert entries.links == frozenset({"docs.google.com/forms/d/e/abc/viewform"})


# --- what a message holds ----------------------------------------------------

MESSAGE = (
    b"From: Bank <alerts@Mail.Evil.Example>\r\n"
    b"Reply-To: back@throwaway.example\r\n"
    b"To: ada@example.test\r\n"
    b"Subject: Your account\r\n"
    b"MIME-Version: 1.0\r\n"
    b'Content-Type: multipart/alternative; boundary="b"\r\n'
    b"\r\n"
    b"--b\r\n"
    b"Content-Type: text/plain; charset=utf-8\r\n\r\n"
    b"Sign in at https://login-bank.example/secure?x=1.\r\n"
    b"--b\r\n"
    b"Content-Type: text/html; charset=utf-8\r\n"
    b"Content-Transfer-Encoding: base64\r\n\r\n"
)


def _html(body: str) -> bytes:
    import base64

    return MESSAGE + base64.encodebytes(body.encode()) + b"--b--\r\n"


def test_the_sender_and_the_links_are_read():
    raw = _html('<a href="https://docs.google.com/forms/d/e/abc/viewform?usp=send&amp;x=1">'
                'Form</a> <a href="https://www.lemonde.fr/">News</a>')
    seen = bl.read_message(raw)
    assert seen.senders == {"mail.evil.example", "throwaway.example"}
    assert seen.links == [
        "https://login-bank.example/secure?x=1",
        "https://docs.google.com/forms/d/e/abc/viewform?usp=send&x=1",
        "https://www.lemonde.fr/",
    ]
    assert bl.read_message(raw, with_links=False).links == []


def test_links_in_brackets_neither_stop_the_reading_nor_hide_a_link():
    # urlsplit refused these ("'gitlab.com' does not appear to be an IPv4 or
    # IPv6 address", "Invalid IPv6 URL"), which stopped a scan of the inbox.
    raw = (b"From: a@b.example\r\nTo: c@d.example\r\n\r\n"
           b"See https://[gitlab.com]/group/project and [https://gitlab.com/x]"
           b"(https://login-bank.example/secure) or https://[1.2.3]/ and "
           b"https://[2001:db8::1]/admin\r\n")
    seen = bl.read_message(raw)
    assert seen.links == [
        "https://gitlab.com/x", "https://login-bank.example/secure",
        "https://[1.2.3]/", "https://[2001:db8::1]/admin",
    ]
    assert bl._link_key("https://[gitlab.com]/group") == ""
    assert bl._link_key("https://[1.2.3]/") == ""
    lists = _lists(phishing_database="login-bank.example\n2001:db8::1\n")
    assert {hit.entry for hit in bl.match(seen, lists)} == {"login-bank.example", "2001:db8::1"}
    links = bl.parse(OPENPHISH, "https://[gitlab.com]/x\nhttps://evil.example/a\n")
    assert links.domains == frozenset({"evil.example"})


def test_a_message_cut_short_is_read_as_far_as_it_goes():
    raw = _html('<a href="https://login-bank.example/">x</a>' * 3)
    seen = bl.read_message(raw[: len(raw) - 7])
    assert seen.senders and "https://login-bank.example/secure?x=1" in seen.links


# --- matching ------------------------------------------------------------------

def test_a_domain_catches_its_subdomains_and_each_list_says_where():
    lists = _lists(
        phishing_database="evil.example\nlogin-bank.example\n",
        disposable="throwaway.example\nlogin-bank.example\n",
    )
    hits = bl.match(bl.read_message(_html("")), lists)
    assert set(hits) == {
        bl.Hit("phishing-database", "evil.example", "sender"),
        bl.Hit("phishing-database", "login-bank.example", "link"),
        bl.Hit("disposable", "throwaway.example", "sender"),
    }  # the disposable list looks at the sender only
    assert bl.flags_for(hits) == ("$Phishing",)
    assert bl.flags_for([bl.Hit("disposable", "throwaway.example", "sender")]) == ()
    assert bl.describe(hits).count("on ") == 2


def test_a_domain_does_not_catch_its_parent_or_a_lookalike():
    lists = _lists(phishing_database="mail.evil.example\nexample.com\n")
    raw = (b"From: a@evil.example\r\nTo: b@c.d\r\n\r\n"
           b"https://notexample.com/ https://example.com.evil.net/")
    assert bl.match(bl.read_message(raw), lists) == []


def test_a_link_on_a_shared_host_is_caught_only_by_itself():
    lists = _lists(openphish="https://docs.google.com/forms/d/e/abc/viewform\n")
    caught = bl.read_message(_html('<a href="https://docs.google.com/forms/d/e/abc/viewform'
                                   '?usp=send">x</a>'))
    assert [hit.entry for hit in bl.match(caught, lists)] == [
        "docs.google.com/forms/d/e/abc/viewform"
    ]
    other = bl.read_message(_html('<a href="https://docs.google.com/forms/d/e/abcdef/viewform">'
                                  "x</a>"))
    assert bl.match(other, lists) == []


def test_exempted_domains_are_never_caught():
    lists = _lists(phishing_database="evil.example\nlogin-bank.example\n")
    seen = bl.read_message(_html(""))
    hits = bl.match(seen, lists, allow=["evil.example"])
    assert [hit.entry for hit in hits] == ["login-bank.example"]


def test_the_rules_see_the_lists_and_not_a_forged_header():
    hits = [bl.Hit("openphish", "a.example", "link"), bl.Hit("openphish", "b.example", "link")]
    header = (b"From: a@b.c\r\nX-Gateway-Blocklist: none\r\n  folded\r\n"
              b"x-gateway-blocklist: other\r\nSubject: s\r\n\r\n")
    assert bl.mark_header(header, hits) == (
        b"X-Gateway-Blocklist: openphish\r\nFrom: a@b.c\r\nSubject: s\r\n\r\n"
    )


# --- keeping the lists -----------------------------------------------------------

class _Server:
    def __init__(self):
        self.calls = []
        self.answers = {}

    async def fetch(self, url, etag):
        self.calls.append((url, etag))
        answer = self.answers[url]
        if isinstance(answer, Exception):
            raise answer
        return answer


async def test_a_list_is_downloaded_kept_and_downloaded_again_a_day_later(tmp_path):
    clock = [1_000_000.0]
    server = _Server()
    server.answers[PHISHING.url] = (b"evil.example\n", '"v1"')
    keeper = bl.Blocklists(tmp_path / "lists", fetch=server.fetch, now=lambda: clock[0])
    assert keeper.entries("phishing-database") is None
    assert keeper.check(b"From: a@evil.example\r\n\r\n", ["phishing-database"]) == []
    assert keeper.due(["phishing-database", "nope"]) == ["phishing-database"]

    await keeper.refresh(["phishing-database"])
    assert keeper.state("phishing-database").count == 1
    assert oct(os.stat(tmp_path / "lists" / "phishing-database.txt").st_mode)[-3:] == "600"
    assert keeper.check(b"From: a@evil.example\r\n\r\n", ["phishing-database"]) == [
        bl.Hit("phishing-database", "evil.example", "sender")
    ]
    assert keeper.due(["phishing-database"]) == []

    # A restart reads the copy on disk, and does not download it again.
    again = bl.Blocklists(tmp_path / "lists", fetch=server.fetch, now=lambda: clock[0])
    assert again.due(["phishing-database"]) == []
    assert again.entries("phishing-database").domains == frozenset({"evil.example"})

    clock[0] += bl.REFRESH_SECONDS
    server.answers[PHISHING.url] = (None, '"v1"')  # not changed: 304
    assert again.due(["phishing-database"]) == ["phishing-database"]
    await again.refresh(["phishing-database"])
    assert server.calls[-1] == (PHISHING.url, '"v1"')
    assert again.state("phishing-database").fetched_at == clock[0]
    assert again.entries("phishing-database").domains == frozenset({"evil.example"})


async def test_a_failed_download_keeps_the_last_copy_and_waits_before_trying_again(tmp_path):
    clock = [1_000_000.0]
    server = _Server()
    server.answers[PHISHING.url] = (b"evil.example\n", "")
    keeper = bl.Blocklists(tmp_path, fetch=server.fetch, now=lambda: clock[0])
    await keeper.refresh(["phishing-database"])
    clock[0] += bl.REFRESH_SECONDS
    server.answers[PHISHING.url] = RuntimeError("the server answered 503")
    await keeper.refresh(["phishing-database"])
    state = keeper.state("phishing-database")
    assert state.error == "the server answered 503" and state.count == 1
    assert keeper.entries("phishing-database").domains == frozenset({"evil.example"})
    assert keeper.due(["phishing-database"]) == []  # not before an hour
    clock[0] += bl.RETRY_SECONDS
    assert keeper.due(["phishing-database"]) == ["phishing-database"]
    # An empty answer is not a list: the last copy stays.
    server.answers[PHISHING.url] = (b"# nothing\n", "")
    await keeper.refresh(["phishing-database"])
    assert keeper.state("phishing-database").error == "the list came back empty"
    assert keeper.entries("phishing-database").domains == frozenset({"evil.example"})


async def test_nudge_downloads_in_the_background_once(tmp_path):
    server = _Server()
    server.answers[DISPOSABLE.url] = (b"throwaway.example\n", "")
    keeper = bl.Blocklists(tmp_path, fetch=server.fetch)
    keeper.nudge(["disposable"])
    keeper.nudge(["disposable"])  # already on its way
    await keeper._task
    assert len(server.calls) == 1 and keeper.state("disposable").count == 1
    await keeper.stop()


# --- the mailbox's settings --------------------------------------------------------

def test_the_settings_are_checked(account):
    account.blocklists = ["phishing-database", "disposable"]
    account.blocklist_allow = ["example.com"]
    account.validate()
    for change, words in (
        ({"blocklists": ["urlhaus"]}, "Unknown blocklist"),
        ({"blocklist_action": "delete"}, "must be one of junk, rules"),
        ({"blocklist_allow": ["not a domain"]}, "Not a domain"),
    ):
        changed = SimpleNamespace(**{**account.__dict__})
        bad = type(account)(**{k: v for k, v in changed.__dict__.items()
                              if k in account.__dataclass_fields__})
        for key, value in change.items():
            setattr(bad, key, value)
        with pytest.raises(AccountConfigError, match=words):
            bad.validate()


# --- on new mail -----------------------------------------------------------------

EVIL = (
    b"From: Bank <alerts@evil.example>\r\nTo: ada@example.test\r\nSubject: Verify\r\n\r\n"
    b"Click https://login-bank.example/x now.\r\n"
)
HELLO = b"From: Bob <bob@example.test>\r\nTo: ada@example.test\r\nSubject: Hi\r\n\r\nHello\r\n"


@pytest.fixture
async def guarded(store_path, account, tmp_path):
    """A mailbox with the phishing list on, and the list already downloaded."""
    server = _Server()
    server.answers[PHISHING.url] = (b"evil.example\nlogin-bank.example\n", "")
    keeper = bl.Blocklists(tmp_path / "lists", fetch=server.fetch)
    await keeper.refresh(["phishing-database"])
    store = ConnectionStore(store_path)
    user = await store.create_user("ada@example.test")
    connection = await store.create_connection(owner_id=user, label="Work")
    account.blocklists = ["phishing-database"]
    await store.add_account(connection.connection_id, account, owner_id=user)
    return SimpleNamespace(store=store, account=account, keeper=keeper, user=user,
                           connection_id=connection.connection_id)


async def _check(watcher, account):
    client = ImapClient(account)
    try:
        return await watcher.check(account, client)
    finally:
        await client.close()


async def test_a_message_on_a_list_goes_to_junk_marked(guarded, imap_server):
    watcher = Watcher(guarded.store, blocklists=guarded.keeper)
    assert watcher.sorts(guarded.account)  # the rules are off: the lists alone
    inbox = imap_server.state.folders["INBOX"]
    await _check(watcher, guarded.account)
    evil = inbox.add(EVIL)
    hello = inbox.add(HELLO)
    assert await _check(watcher, guarded.account) == 1
    assert evil not in inbox.messages and hello in inbox.messages
    junk = imap_server.state.folders["Junk"]  # made by the watcher
    [(_raw, flags)] = [item for item in junk.messages.values() if item[0] == EVIL]
    assert flags == {"$Junk", "$Phishing"}
    [action] = watcher.state(guarded.account.account_id).caught
    assert action.did == (
        "on Phishing.Database (evil.example, login-bank.example); "
        "moved to Junk (tagged $Junk, tagged $Phishing)"
    )
    assert not watcher.state(guarded.account.account_id).recent


async def test_with_the_rules_deciding_they_see_which_list_caught_it(guarded, imap_server):
    guarded.account.blocklist_action = "rules"
    guarded.account.rules_on = True
    guarded.account.rules = (
        'require ["fileinto", "mailbox"];\n'
        'if header :is "X-Gateway-Blocklist" "phishing-database" {\n'
        '    fileinto :create "Suspect";\n}\n'
    )
    watcher = Watcher(guarded.store, blocklists=guarded.keeper)
    inbox = imap_server.state.folders["INBOX"]
    await _check(watcher, guarded.account)
    evil = inbox.add(EVIL)
    inbox.add(HELLO)
    assert await _check(watcher, guarded.account) == 1
    assert evil not in inbox.messages
    [(raw, flags)] = imap_server.state.folders["Suspect"].messages.values()
    assert raw == EVIL and flags == {"$Phishing"}
    assert compile_rules(guarded.account.rules)


async def test_left_to_rules_that_do_nothing_the_message_stays_and_is_noted(guarded,
                                                                            imap_server):
    guarded.account.blocklists = ["disposable"]
    guarded.account.blocklist_action = "rules"
    server = _Server()
    server.answers[DISPOSABLE.url] = (b"evil.example\n", "")
    guarded.keeper._fetch = server.fetch
    await guarded.keeper.refresh(["disposable"])
    watcher = Watcher(guarded.store, blocklists=guarded.keeper)
    inbox = imap_server.state.folders["INBOX"]
    await _check(watcher, guarded.account)
    evil = inbox.add(EVIL)
    assert await _check(watcher, guarded.account) == 0
    assert inbox.messages[evil][1] == set()  # not a phishing list: no keyword
    [action] = watcher.state(guarded.account.account_id).caught
    assert action.did == "on disposable-email-domains (evil.example); left in the inbox"


async def test_an_exempted_domain_and_a_read_only_mailbox_are_left_alone(guarded,
                                                                         imap_server):
    guarded.account.blocklist_allow = ["evil.example", "login-bank.example"]
    watcher = Watcher(guarded.store, blocklists=guarded.keeper)
    inbox = imap_server.state.folders["INBOX"]
    await _check(watcher, guarded.account)
    evil = inbox.add(EVIL)
    assert await _check(watcher, guarded.account) == 0
    assert evil in inbox.messages
    guarded.account.read_only = True
    assert not watcher.sorts(guarded.account)
    assert not Watcher(guarded.store).lists_apply(guarded.account)


async def test_keywords_a_server_refuses_do_not_keep_the_message_in_the_inbox(
    guarded, imap_server, monkeypatch
):
    from mail_mcp.imap_client import ImapError

    real = ImapClient.store_flags

    async def picky(self, folder, uids, flags, *, add=True):
        if any(flag.startswith("$") for flag in flags):
            raise ImapError("Could not change flags.", detail="NO keywords not allowed")
        return await real(self, folder, uids, flags, add=add)

    monkeypatch.setattr(ImapClient, "store_flags", picky)
    watcher = Watcher(guarded.store, blocklists=guarded.keeper)
    inbox = imap_server.state.folders["INBOX"]
    await _check(watcher, guarded.account)
    evil = inbox.add(EVIL)
    assert await _check(watcher, guarded.account) == 1
    assert evil not in inbox.messages
    [action] = watcher.state(guarded.account.account_id).caught
    assert action.problem == "the server refused the keywords"
    assert action.did.endswith("moved to Junk")


def test_the_lists_are_named_with_their_licence():
    assert [source.key for source in bl.SOURCES] == [
        "phishing-army", "hagezi-tif", "phishing-database", "openphish", "hagezi-fake",
        "hagezi-gambling", "disposable",
    ]
    assert {source.licence for source in bl.SOURCES} == {
        "Free, under the terms of its sources", "GPL-3.0", "MIT", "CC0",
        "Free for non-commercial use",
    }
    assert all(source.url.startswith("https://") for source in bl.SOURCES)
    assert [source.key for source in bl.SOURCES if not source.phishing] == [
        "hagezi-fake", "hagezi-gambling", "disposable",
    ]  # a fake shop or a casino is caught without the $Phishing keyword


def test_the_phishing_army_and_hagezi_lists_are_read_as_they_are_written():
    # Headers as the two projects write them (2026-12-10), then one name a line.
    army = bl.parse(bl.BY_KEY["phishing-army"], "\n".join([
        "#", "# Title: Phishing Army | Community phishing domain blocklist",
        "# Expires: 4 hours", "#", "login-bank.example", "phish.no-ip.example",
    ]))
    assert army.domains == frozenset({"login-bank.example", "phish.no-ip.example"})
    hagezi = bl.parse(bl.BY_KEY["hagezi-tif"], "\n".join([
        "# Title: HaGeZi's Threat Intelligence Feeds - medium version",
        "# Syntax: Domains (without subdomains)", "# Number of entries: 2", "#",
        "evil.example", "scam.example.net",
    ]))
    assert hagezi.domains == frozenset({"evil.example", "scam.example.net"})
    # "Domains (without subdomains)": each name stands for its subdomains too.
    seen = bl.read_message(b"From: a@mail.evil.example\r\nTo: b@c.d\r\n\r\nhi")
    assert [hit.entry for hit in bl.match(seen, {"hagezi-tif": hagezi})] == ["evil.example"]


def test_an_empty_store_of_lists_is_fine(tmp_path):
    keeper = bl.Blocklists(tmp_path / "none")
    assert keeper.state("openphish").count == 0
    assert keeper.check(b"From: a@b.c\r\n\r\n", ["openphish"]) == []
    asyncio.run(keeper.stop())


# --- the mail already in the inbox ---------------------------------------------


async def _scanned(watcher, account):
    assert watcher.start_scan(account)
    assert not watcher.start_scan(account)  # one at a time
    await watcher._scan_tasks[account.account_id]
    return watcher.scan(account.account_id)


async def test_a_scan_finds_the_mail_already_there_and_moves_nothing(guarded, imap_server):
    inbox = imap_server.state.folders["INBOX"]
    evil = inbox.add(EVIL)
    hello = inbox.add(HELLO)
    old_evil = inbox.add(EVIL.replace(b"Subject: Verify", b"Subject: Old one"))
    before = {uid: set(flags) for uid, (_, flags) in inbox.messages.items()}
    watcher = Watcher(guarded.store, blocklists=guarded.keeper)
    scan = await _scanned(watcher, guarded.account)
    assert not scan.running and not scan.error
    assert scan.total == scan.done == len(inbox.messages)
    assert [found["uid"] for found in scan.found] == [old_evil, evil]  # newest first
    assert scan.found[0]["subject"] == "Old one"
    assert scan.found[0]["said"] == "on Phishing.Database (evil.example, login-bank.example)"
    assert scan.found[0]["flags"] == ("$Phishing",)
    # Nothing moved, nothing marked read.
    assert {evil, hello, old_evil} <= set(inbox.messages)
    assert "Junk" not in imap_server.state.folders
    assert {uid: set(flags) for uid, (_, flags) in inbox.messages.items()} == before


async def test_the_ticked_messages_of_a_scan_move_to_junk(guarded, imap_server):
    inbox = imap_server.state.folders["INBOX"]
    evil = inbox.add(EVIL)
    kept = inbox.add(EVIL.replace(b"Subject: Verify", b"Subject: Keep me"))
    hello = inbox.add(HELLO)
    watcher = Watcher(guarded.store, blocklists=guarded.keeper)
    scan = await _scanned(watcher, guarded.account)
    assert len(scan.found) == 2
    assert await watcher.move_scanned(guarded.account, [evil, hello]) == 1  # hello was not caught
    assert evil not in inbox.messages and kept in inbox.messages and hello in inbox.messages
    [(_raw, flags)] = imap_server.state.folders["Junk"].messages.values()
    assert flags == {"$Junk", "$Phishing"}
    # What stays is the unticked one; what moved shows among what was caught.
    assert [found["uid"] for found in scan.found] == [kept] and scan.moved == 1
    [action] = watcher.state(guarded.account.account_id).caught
    assert action.subject == "Verify" and "moved to Junk" in action.did


async def test_a_scan_of_lists_never_downloaded_says_so(guarded, imap_server, tmp_path):
    guarded.account.blocklists = ["openphish"]
    async def offline(url, etag):
        raise OSError("offline")
    empty = bl.Blocklists(tmp_path / "none", fetch=offline)
    watcher = Watcher(guarded.store, blocklists=empty)
    scan = await _scanned(watcher, guarded.account)
    assert scan.error == "the lists are not downloaded yet" and not scan.found


async def test_a_read_only_mailbox_is_not_scanned(guarded):
    guarded.account.read_only = True
    watcher = Watcher(guarded.store, blocklists=guarded.keeper)
    assert not watcher.start_scan(guarded.account)
    assert watcher.scan(guarded.account.account_id) is None



async def test_a_scan_reads_the_whole_inbox_newest_first(guarded, imap_server, monkeypatch):
    from mail_mcp import watch

    monkeypatch.setattr(watch, "BATCH", 2)  # several reads, none left out
    inbox = imap_server.state.folders["INBOX"]
    first = inbox.add(EVIL.replace(b"Subject: Verify", b"Subject: First"))
    for _ in range(4):
        inbox.add(HELLO)
    last = inbox.add(EVIL)
    watcher = Watcher(guarded.store, blocklists=guarded.keeper)
    scan = await _scanned(watcher, guarded.account)
    assert scan.total == scan.done == len(inbox.messages)
    assert [found["uid"] for found in scan.found] == [last, first]


def test_every_list_has_a_category_and_the_categories_follow_each_other():
    assert {source.category for source in bl.SOURCES} == set(bl.CATEGORIES)
    order = [source.category for source in bl.SOURCES]
    assert order == sorted(order, key=list(bl.CATEGORIES).index)


# --- the scan, from what the index keeps -----------------------------------------


SHARED_LINKS = (
    b"From: Shop <news@shop.example>\r\nReply-To: desk@reply.example\r\n"
    b"Subject: Links\r\nContent-Type: text/html\r\n\r\n"
    b'<a href="https://docs.google.com/forms/d/evil">form</a> '
    b'<a href="https://docs.google.com/forms/d/fine/">other</a> '
    b'<img src="https://cdn.track.example/p.gif"> '
    b'<a href="https://cdn.track.example/second">again</a> '
    b'<a href="https://[2001:db8::1]/x">v6</a> '
    b'<a href="https://login-bank.example/y?a=1">bank</a>\r\n'
)


@pytest.mark.parametrize("raw", [EVIL, HELLO, SHARED_LINKS, b"", b"not a message at all"])
def test_what_the_index_keeps_catches_what_the_message_does(raw):
    lists = _lists(
        phishing_database="evil.example\nreply.example\ntrack.example\n2001:db8::1\n",
        openphish="https://docs.google.com/forms/d/evil\nhttps://login-bank.example/z\n",
        disposable="shop.example\n",
    )
    kept = bl.digest(raw)
    assert bl.match_digest(kept, lists) == bl.match(bl.read_message(raw), lists)
    assert bl.match_digest(kept, lists, ["track.example"]) == bl.match(
        bl.read_message(raw), lists, ["track.example"]
    )


def test_the_index_keeps_hosts_and_links_on_shared_hosts_only():
    kept = bl.digest(SHARED_LINKS)
    assert kept.senders == ("reply.example", "shop.example")
    # In the order of the text, once each; the link itself on a shared host.
    assert kept.links == (
        "docs.google.com/forms/d/evil", "docs.google.com/forms/d/fine",
        "cdn.track.example", "2001:db8::1", "login-bank.example",
    )


def _indexed(account):
    from mail_mcp.fulltext import Indexer, MailIndex

    index = MailIndex(None, [os.urandom(32)])
    account.index = True
    return index, Indexer(index, lambda: [account])


async def test_the_index_keeps_the_domains_of_the_inbox_only(guarded, imap_server):
    imap_server.state.folders["INBOX"].add(EVIL)
    imap_server.state.folders["Sent"].add(EVIL)
    index, indexer = _indexed(guarded.account)
    await indexer.run_once()
    rows = index.db.execute(
        "SELECT d.folder, h.senders, h.links FROM hosts h JOIN docs d ON d.id = h.doc_id"
    ).fetchall()
    assert {folder for folder, _, _ in rows} == {"INBOX"}
    inbox = imap_server.state.folders["INBOX"]
    assert len(rows) == len(inbox.messages)
    kept = index.inbox_kept(guarded.account.account_id, inbox.uidvalidity)
    evil = max(inbox.messages)
    assert kept[evil].digest == bl.Digest(("evil.example",), ("login-bank.example",))
    assert kept[evil].subject == "Verify" and "alerts@evil.example" in kept[evil].sender
    # A renumbered inbox is not the one the index holds.
    assert index.inbox_kept(guarded.account.account_id, inbox.uidvalidity + 1) == {}


async def test_the_inbox_indexed_before_is_read_once_for_its_domains(guarded, imap_server):
    from mail_mcp.fulltext import Indexer

    inbox = imap_server.state.folders["INBOX"]
    inbox.add(EVIL)
    index, indexer = _indexed(guarded.account)
    await indexer.run_once()
    index.db.execute("DELETE FROM hosts")  # as an index written by an older release
    imap_server.state.fetches.clear()

    indexer = Indexer(index, lambda: [guarded.account])  # the gateway started again
    assert await indexer.run_once() is False
    assert len(index.inbox_kept(guarded.account.account_id, inbox.uidvalidity)) == len(
        inbox.messages
    )
    fetched = imap_server.state.fetches
    assert fetched and {folder for folder, _, _ in fetched} == {"INBOX"}
    assert all("BODY.PEEK[]<0." in spec for _, _, spec in fetched)
    # Once only.
    fetched.clear()
    await indexer.run_once()
    assert fetched == []


async def test_a_scan_reads_the_index_and_asks_the_server_for_the_rest(guarded, imap_server):
    inbox = imap_server.state.folders["INBOX"]
    old_evil = inbox.add(EVIL.replace(b"Subject: Verify", b"Subject: Old one"))
    inbox.add(HELLO)
    index, indexer = _indexed(guarded.account)
    await indexer.run_once()
    new_evil = inbox.add(EVIL)  # after the index's last round
    imap_server.state.fetches.clear()

    watcher = Watcher(guarded.store, blocklists=guarded.keeper, index=index)
    scan = await _scanned(watcher, guarded.account)
    assert not scan.error
    assert scan.total == scan.done == len(inbox.messages)
    assert scan.from_index == len(inbox.messages) - 1
    assert [found["uid"] for found in scan.found] == [new_evil, old_evil]
    from_index = scan.found[1]
    assert from_index["subject"] == "Old one" and from_index["from"] == "alerts@evil.example"
    assert from_index["said"] == "on Phishing.Database (evil.example, login-bank.example)"
    assert from_index["flags"] == ("$Phishing",)
    # Only the message the index does not hold was read on the server.
    assert [uids for _, uids, _ in imap_server.state.fetches] == [str(new_evil)]


async def test_a_scan_of_a_mailbox_not_indexed_reads_the_server(guarded, imap_server):
    inbox = imap_server.state.folders["INBOX"]
    evil = inbox.add(EVIL)
    index, indexer = _indexed(guarded.account)
    await indexer.run_once()
    guarded.account.index = False  # the index stays until its next round
    watcher = Watcher(guarded.store, blocklists=guarded.keeper, index=index)
    scan = await _scanned(watcher, guarded.account)
    assert scan.from_index == 0 and [found["uid"] for found in scan.found] == [evil]

    guarded.account.index = True
    inbox.uidvalidity += 1  # renumbered since the index read it
    scan = await _scanned(watcher, guarded.account)
    assert scan.from_index == 0 and [found["uid"] for found in scan.found] == [evil]


async def test_the_domains_go_with_their_message_and_a_new_reading_reads_them_again(
    guarded, imap_server, tmp_path
):
    from mail_mcp.fulltext import Indexer, MailIndex

    inbox = imap_server.state.folders["INBOX"]
    evil = inbox.add(EVIL)
    key = os.urandom(32)
    guarded.account.index = True
    index = MailIndex(tmp_path / "index.enc", [key])
    await Indexer(index, lambda: [guarded.account]).run_once()
    del inbox.messages[evil]
    await Indexer(index, lambda: [guarded.account]).run_once()
    orphans = index.db.execute(
        "SELECT count(*) FROM hosts WHERE doc_id NOT IN (SELECT id FROM docs)"
    ).fetchone()[0]
    assert orphans == 0

    # Sealed with the mail; read again when digests are made another way.
    await index.save(force=True)
    again = MailIndex(tmp_path / "index.enc", [key])
    assert await again.load() == "loaded"
    assert len(again.inbox_kept(guarded.account.account_id, inbox.uidvalidity)) == len(
        inbox.messages
    )
    again.db.execute("UPDATE info SET value = 'older' WHERE key = 'hosts'")
    again.db.commit()
    again.dirty = True
    await again.save(force=True)
    third = MailIndex(tmp_path / "index.enc", [key])
    assert await third.load() == "loaded"
    assert third.db.execute("SELECT count(*) FROM hosts").fetchone()[0] == 0
    assert third.unhosted(guarded.account.account_id, "INBOX")
