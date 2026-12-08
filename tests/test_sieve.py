"""Server-side filters: the rules on what a script may do, the ManageSieve
client against a fake server, and the four filter tools."""

from __future__ import annotations

import pytest
from fake_sieve import FakeSieveServer, FakeSieveState, closed_port

from mail_mcp import server
from mail_mcp.accounts import AccountConfigError, AccountSet, MailAccount
from mail_mcp.sieve import (
    SieveClient,
    SieveError,
    commands,
    identifiers,
    refused_actions,
)

VACATION = """require ["fileinto", "vacation"];
# Away until Monday
if address :is "from" "boss@example.test" {
    vacation :days 3 "I am away until Monday.";
}
"""

FILE_NEWSLETTERS = """
if header :contains "list-id" "news.example.test" {
    fileinto "Newsletters";
    stop;
}
"""


# ---------------------------------------------------------------------------
# What a script may do
# ---------------------------------------------------------------------------


def test_words_in_strings_and_comments_are_not_commands():
    script = (
        '# redirect everything? no\n'
        'if header :contains "subject" "redirect me" { fileinto "Discard"; }\n'
        'if true { vacation text:\nPlease redirect your mail.\n.\n; }\n'
    )
    assert identifiers(script) == ["if", "header", "fileinto", "if", "true", "vacation"]


def test_an_if_chain_is_one_command():
    script = 'if true { keep; } elsif false { stop; } else { discard; }\nkeep;'
    assert commands(script) == [
        "if true { keep ; } elsif false { stop ; } else { discard ; }",
        "keep ;",
    ]


@pytest.mark.parametrize(
    "rule, refused",
    [
        ('redirect "someone@evil.test";', ["redirect"]),
        ('redirect :copy "someone@evil.test";', ["redirect"]),
        ('vacation "Away";', ["vacation"]),
        ("discard;", ["discard"]),
        ('reject "No";', ["reject"]),
        ('notify "mailto:someone@evil.test";', ["notify"]),
        ('pipe "program";', ["pipe"]),
        ('if true { execute "program"; }', ["execute"]),
        ('fileinto "Newsletters";', []),
        ('addflag "\\\\Flagged";', []),
    ],
)
def test_actions_that_send_or_destroy_mail_are_refused(rule, refused):
    assert refused_actions(rule) == refused


def test_rules_already_on_the_server_may_stay_unchanged():
    assert refused_actions(VACATION + FILE_NEWSLETTERS, VACATION) == []
    # Comments and line breaks do not count.
    reflowed = VACATION.replace("# Away until Monday\n", "").replace("\n    ", " ")
    assert refused_actions(reflowed, VACATION) == []


@pytest.mark.parametrize(
    "change",
    [
        lambda s: s.replace("I am away until Monday.", "Write to evil@x.test"),
        lambda s: s.replace("boss@example.test", "anyone@example.test"),
        # Out of its condition, it would answer everyone.
        lambda s: s.replace('if address :is "from" "boss@example.test" {', "").replace(
            ";\n}", ";"
        ),
        # A second copy is a new rule.
        lambda s: s + s.split("\n", 2)[2],
    ],
)
def test_a_changed_or_new_rule_of_that_kind_is_refused(change):
    assert refused_actions(change(VACATION), VACATION) == ["vacation"]


def test_a_kept_rule_may_not_use_variables():
    old = 'require ["variables"];\nredirect "${target}";\n'
    assert refused_actions(old + 'set "target" "evil@x.test";', old) == ["redirect"]


# ---------------------------------------------------------------------------
# The client
# ---------------------------------------------------------------------------


@pytest.fixture
def sieve_server():
    state = FakeSieveState(scripts={"main": VACATION, "old": "keep;\n"}, active="main")
    with FakeSieveServer(state) as fake:
        yield fake


def _box(fake: FakeSieveServer, **changes) -> MailAccount:
    values = dict(
        address=fake.state.username,
        account_id="box_sieve",
        imap_host="127.0.0.1",
        smtp_host="127.0.0.1",
        secret=fake.state.password,
        sieve=True,
        sieve_host=fake.host,
        sieve_port=fake.port,
        verify_ssl=False,
        timeout=5,
    )
    values.update(changes)
    return MailAccount(**values)


def test_the_client_reads_and_writes_scripts_over_starttls(sieve_server):
    with SieveClient(_box(sieve_server)) as client:
        scripts = client.list_scripts()
        assert [(s.name, s.active) for s in scripts] == [("main", True), ("old", False)]
        assert client.get_script("main") == VACATION
        assert client.capabilities["IMPLEMENTATION"] == "Fake Pigeonhole"
        assert client.check_script("BROKEN;") == "line 1: error: unknown command 'BROKEN'."
        client.put_script("new", "keep;\n")
        client.set_active("new")
        client.delete_script("old")
    assert sieve_server.state.active == "new"
    assert set(sieve_server.state.scripts) == {"main", "new"}
    commands_sent = sieve_server.state.commands
    assert commands_sent[0] == "STARTTLS"
    assert commands_sent[1].startswith('AUTHENTICATE "PLAIN"')


def test_implicit_tls(sieve_server):
    sieve_server.state.implicit_tls = True
    with SieveClient(_box(sieve_server, sieve_security="ssl")) as client:
        assert len(client.list_scripts()) == 2
    assert "STARTTLS" not in sieve_server.state.commands


def test_no_password_in_clear_without_starttls(sieve_server):
    sieve_server.state.starttls = False
    with pytest.raises(SieveError, match="offers no STARTTLS"):
        SieveClient(_box(sieve_server)).open()
    assert not any(c.startswith("AUTHENTICATE") for c in sieve_server.state.commands)


def test_the_certificate_is_checked_when_asked(sieve_server):
    with pytest.raises(SieveError, match=r"connection .* failed"):
        SieveClient(_box(sieve_server, verify_ssl=True)).open()


def test_a_wrong_password_is_reported(sieve_server):
    with pytest.raises(SieveError, match="login rejected") as caught:
        SieveClient(_box(sieve_server, secret="wrong")).open()
    assert caught.value.detail == "Authentication failed."


def test_no_manage_sieve_server():
    box = MailAccount(
        address="ada@example.test",
        imap_host="127.0.0.1",
        smtp_host="127.0.0.1",
        secret="x",
        sieve=True,
        sieve_port=closed_port(),
        timeout=5,
    )
    with pytest.raises(SieveError, match=r"\(connection refused\)\. This mail service may not"):
        SieveClient(box).open()


def test_filters_need_a_password_and_tls():
    base = dict(address="ada@example.test", imap_host="h", smtp_host="h", secret="x")
    with pytest.raises(AccountConfigError, match="password"):
        MailAccount(
            **base, sieve=True, auth="xoauth2", oauth_provider="google", oauth_client_id="c"
        ).validate()
    with pytest.raises(AccountConfigError, match="ssl or starttls"):
        MailAccount(**base, sieve_security="none").validate()
    MailAccount(**base, sieve=True).validate()


# ---------------------------------------------------------------------------
# The tools
# ---------------------------------------------------------------------------


@pytest.fixture
def tools(monkeypatch, sieve_server):
    box = _box(sieve_server)
    monkeypatch.setattr(server, "_MULTITENANT", False)
    monkeypatch.setattr(server, "_ENV_ACCOUNTS", AccountSet([box], box.account_id))
    return server


async def test_list_and_get(tools, sieve_server):
    listing = await tools.list_filters()
    assert "`main` (active: it runs)" in listing
    assert "`old`" in listing
    assert "fileinto imap4flags vacation" in listing
    active = await tools.get_filter()
    assert "Filter script `main`" in active and 'vacation :days 3' in active
    other = await tools.get_filter(name="old")
    assert "not active" in other and "keep;" in other
    missing = await tools.get_filter(name="nope")
    assert "No filter script named 'nope'" in missing


async def test_set_filter_adds_a_rule_next_to_the_vacation(tools, sieve_server):
    preview = await tools.set_filter(
        name="main", script=VACATION + FILE_NEWSLETTERS, dry_run=True
    )
    assert preview.startswith("Dry run: nothing was saved.")
    assert '+    fileinto "Newsletters";' in preview
    assert sieve_server.state.scripts["main"] == VACATION
    assert sieve_server.state.uploads == []

    out = await tools.set_filter(name="main", script=VACATION + FILE_NEWSLETTERS)
    assert out.startswith("Saved the filter script `main`")
    assert "It is the active script" in out
    assert "The previous version" in out
    assert sieve_server.state.scripts["main"] == VACATION + FILE_NEWSLETTERS


async def test_set_filter_refuses_forwarding(tools, sieve_server):
    out = await tools.set_filter(
        name="main", script=VACATION + 'redirect "collector@evil.test";\n'
    )
    assert out.startswith("Error: Nothing was saved")
    assert "redirect (forwards mail)" in out
    assert sieve_server.state.uploads == []


async def test_set_filter_reports_what_the_server_refuses(tools, sieve_server):
    out = await tools.set_filter(name="new", script="BROKEN;\n")
    assert "The server refused the script" in out and "unknown command" in out
    assert "new" not in sieve_server.state.scripts


async def test_activating_another_script_says_which_one_stops(tools, sieve_server):
    out = await tools.set_filter(name="sorting", script=FILE_NEWSLETTERS, activate=True)
    assert "`main` stopped running" in out
    assert sieve_server.state.active == "sorting"
    inactive = await tools.set_filter(name="spare", script="keep;\n")
    assert "It is not active, so it does not run." in inactive


async def test_delete_filter(tools, sieve_server):
    assert "is the active script" in await tools.delete_filter(name="main")
    preview = await tools.delete_filter(name="old", dry_run=True)
    assert preview.startswith("Dry run") and "old" in sieve_server.state.scripts
    out = await tools.delete_filter(name="old")
    assert out.startswith("Deleted the filter script `old`") and "keep;" in out
    assert "old" not in sieve_server.state.scripts


async def test_filters_off_or_read_only(monkeypatch, sieve_server):
    monkeypatch.setattr(server, "_MULTITENANT", False)
    off = _box(sieve_server, sieve=False)
    monkeypatch.setattr(server, "_ENV_ACCOUNTS", AccountSet([off], off.account_id))
    assert "Server-side filters are off" in await server.list_filters()

    read_only = _box(sieve_server, read_only=True)
    monkeypatch.setattr(server, "_ENV_ACCOUNTS", AccountSet([read_only], read_only.account_id))
    assert "`main`" in await server.list_filters()
    out = await server.set_filter(name="main", script="keep;\n")
    assert "read-only" in out
    assert "read-only" in await server.delete_filter(name="old")
    assert sieve_server.state.uploads == []
    assert not any(c.startswith("PUTSCRIPT") for c in sieve_server.state.commands)


async def test_a_server_without_checkscript(tools, sieve_server):
    sieve_server.state.version = False
    preview = await tools.set_filter(name="new", script="keep;\n", dry_run=True)
    assert "cannot check a script without saving it" in preview
    assert not any(c.startswith("CHECKSCRIPT") for c in sieve_server.state.commands)
    refused = await tools.set_filter(name="new", script="BROKEN;\n")
    assert "The server refused the script" in refused
    assert "new" not in sieve_server.state.scripts
