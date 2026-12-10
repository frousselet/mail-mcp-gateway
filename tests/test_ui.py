"""The rendered pages: structure, escaping, and the invariants that keep them safe."""

from __future__ import annotations

import re
from itertools import pairwise

import pytest

from mail_mcp import ui
from mail_mcp.activity import parse_period

PAGES_UNDER_TEST = "all pages this module can render"


def _connection(label: str = "Work", accounts: list | None = None, calendars: list | None = None) -> dict:
    return {
        "connection_id": "con_1",
        "client_id": "mail_abc",
        "label": label,
        "email": "owner@example.test",
        "mcp_url": "https://gateway.test/mcp/con_1",
        "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"],
        "activity": {"last_used": "3 minutes ago", "calls_7d": 12, "errors_7d": 1},
        "accounts": accounts
        if accounts is not None
        else [
            {
                "account_id": "box_1",
                "address": "ada@example.test",
                "imap": "imap.example.test:993 (ssl)",
                "smtp": "smtp.example.test:587 (starttls)",
                "auth": "password",
                "sends_as": ["ada@example.test"],
                "read_only": False,
                "is_default": True,
            }
        ],
        "calendars": calendars if calendars is not None else [],
    }


NOW = 1790000000.0


def _overview(tmp: str | None = None):
    import tempfile
    from pathlib import Path

    from mail_mcp.activity import ActivityEntry, ActivityLog, overview

    log = ActivityLog(str(Path(tmp or tempfile.mkdtemp()) / "a.jsonl"), retention="1y")
    for index in range(30):
        log.append(ActivityEntry(
            ts=NOW - index * 5000, tool=["search_messages", "send_message"][index % 2],
            status="error" if index == 3 else "ok", owner_id="u",
            connection_id="con_1", connection_label="Work",
            account="ada@example.test", duration_ms=100 + index,
            detail="IMAP login rejected" if index == 3 else "",
        ))
    return overview(log, "u", now=NOW)


def _home(connections, **kwargs) -> str:
    return ui.home_page(
        "owner@example.test", connections=connections, overview=_overview(),
        now=NOW, **kwargs,
    )


def _every_page() -> dict[str, str]:
    """One of each page, so the invariants below are checked across the module."""
    entry = {
        "ts": 1790000000.0,
        "when": "2026-09-22 16:00:00 UTC",
        "tool": "send_message",
        "status": "ok",
        "account": "ada@example.test",
        "connection_id": "con_1",
        "connection_label": "Work",
        "arguments": {"to": "bob@example.test", "subject": "Devis"},
        "detail": "",
        "duration_ms": 120,
    }
    return {
        "register": ui.register_page(),
        "register_signed_in": ui.register_page(signed_in=True),
        "login": ui.login_page(),
        "connectors": ui.connectors_page("owner@example.test", [_connection()]),
        "home": _home([_connection(), _connection(label="Idle", accounts=[])]),
        "home_empty": _home([]),
        "mailbox_form": ui.mailbox_form_page(_connection()),
        "calendar_form": ui.calendar_form_page(_connection()),
        "credentials": ui.credentials_page("https://gateway.test", _connection(), "s3cr3t"),
        "confirm": ui.confirm_page(
            title="Remove this mailbox",
            question="Remove ada@example.test?",
            detail="The agent loses access.",
            action="/mailboxes/delete",
            fields={"connection_id": "con_1", "account_id": "box_1"},
            confirm_label="Remove mailbox",
        ),
        "account": ui.account_page(
            "owner@example.test",
            [
                {
                    "credential_id": "abc",
                    "short_id": "abc...",
                    "created_at": 1790000000,
                    "added": "2026-09-22 16:00 UTC",
                    "last_used": "3 minutes ago",
                }
            ],
        ),
        "logs": ui.live_log_page(
            "owner@example.test",
            [entry],
            connections=[("con_1", "Work")],
            tools=["send_message"],
            accounts=["ada@example.test"],
            filters={"q": "", "connection_id": "", "account": "", "tool": "", "status": ""},
            limit=100,
            cursor="1.2",
            more=False,
            last_24h=1,
            recorded=1,
        ),
        "log_statistics": ui.logs_page(
            "owner@example.test",
            stats={"total": 1, "errors": 0, "last_24h": 1, "tools": ["send_message"],
                   "accounts": ["ada@example.test"], "median_ms": 120, "p95_ms": 120},
            period=parse_period("7d", "", "", now=NOW, oldest=None),
            recorded=1,
            buckets=[],
            timings=[{"tool": "send_message", "calls": 1, "failed": 0, "median_ms": 120,
                      "p95_ms": 120, "max_ms": 120}],
            tools=[("send_message", 1)],
            grid=[[0] * 24 for _ in range(7)],
        ),
        "new_connector": ui.new_connector_page("owner@example.test"),
        "not_found": ui.not_found_page("owner@example.test"),
    }


# ---------------------------------------------------------------------------
# Invariants that hold for every page
# ---------------------------------------------------------------------------


def test_no_inline_event_handlers_or_styles():
    """A strict CSP forbids both; a page that needs them would break silently."""
    for name, html in _every_page().items():
        assert " onclick=" not in html, name
        assert " onchange=" not in html, name
        assert " onsubmit=" not in html, name
        assert " style=" not in html, name
        assert "<style" not in html, name
        assert "javascript:" not in html, name


def test_every_page_has_its_own_title_and_landmarks():
    seen: set[str] = set()
    for name, html in _every_page().items():
        title = re.search(r"<title>(.*?)</title>", html).group(1)
        assert title.endswith("- Mail MCP Gateway"), name
        seen.add(title)
        assert '<main id="main">' in html, name
        assert 'class="skip" href="#main"' in html, name
        assert "<h1>" in html, name
    assert len(seen) >= 8, "pages must be distinguishable by their tab title"


def test_pages_link_the_versioned_assets_and_inline_nothing():
    for name, html in _every_page().items():
        assert '<link rel="stylesheet" href="/assets/app.css?v=' in html, name
        assert '<script src="/assets/app.js?v=' in html, name
        assert "<script>" not in html, name


def test_headings_do_not_skip_levels():
    for name, html in _every_page().items():
        levels = [int(level) for level in re.findall(r"<h([1-6])[ >]", html)]
        assert levels[0] == 1, name
        for previous, current in pairwise(levels):
            assert current <= previous + 1, f"{name}: h{previous} -> h{current}"


def test_tables_are_labelled_and_scoped():
    for name, html in _every_page().items():
        for table in re.findall(r"<table.*?</table>", html, re.S):
            assert "<caption" in table, name
            assert "<thead>" in table, name
            headers = re.findall(r"<th\b[^>]*>", table)  # <thead> must not count
            for header in headers:
                assert 'scope="col"' in header or 'scope="row"' in header, (name, header)


def test_no_button_nested_in_a_link():
    for name, html in _every_page().items():
        assert not re.search(r"<a\b[^>]*>\s*<button", html), name


# ---------------------------------------------------------------------------
# Escaping
# ---------------------------------------------------------------------------


EVIL = "a'+alert(document.domain)+'b@x.io"


def test_user_values_are_escaped_everywhere():
    html = ui.connectors_page(
        "<script>alert(1)</script>",
        [_connection(label="<img src=x onerror=alert(1)>")],
    )
    assert "<script>alert(1)</script>" not in html
    assert "<img src=x" not in html
    assert "&lt;script&gt;" in html


def test_an_address_with_an_apostrophe_cannot_reach_a_script_context():
    """The old confirm() handler decoded &#x27; back into a quote and broke out."""
    html = ui.connectors_page(
        "owner@example.test",
        [_connection(accounts=[{
            "account_id": "box_1", "address": EVIL, "imap": "i", "smtp": "s",
            "auth": "password", "sends_as": [EVIL], "read_only": False,
            "is_default": True,
        }])],
    )
    assert "alert(document.domain)" not in html.replace("&#x27;", "'").replace(
        "&amp;#x27;", "'"
    ) or "confirm(" not in html
    # Stronger: there is no script context on the page at all.
    assert "confirm(" not in html
    assert "<script>" not in html
    assert EVIL not in html  # it is present, but escaped
    assert "a&#x27;+alert" in html


# ---------------------------------------------------------------------------
# Page content
# ---------------------------------------------------------------------------


def test_register_and_login_pages_drive_the_passkey_flow():
    register = ui.register_page()
    assert 'data-action="register"' in register
    assert 'id="email"' in register
    assert 'role="alert"' in register
    assert 'data-action="login"' in ui.login_page()


def test_register_page_asks_for_the_invite_code_only_when_one_is_required():
    assert 'id="code"' in ui.register_page(invite_required=True)
    assert 'id="code"' not in ui.register_page(invite_required=False)


def test_connectors_page_says_what_the_agent_may_do_in_words():
    writable = ui.connectors_page("owner@example.test", [_connection()])
    assert "Can send and delete" in writable

    read_only = _connection(accounts=[{
        "account_id": "box_1", "address": "ada@example.test", "imap": "i", "smtp": "s",
        "auth": "password", "sends_as": ["ada@example.test"], "read_only": True,
        "is_default": True,
    }])
    assert "Read only" in ui.connectors_page("owner@example.test", [read_only])


def test_connectors_page_shows_last_use_and_flags_an_unfinished_connector():
    assert "3 minutes ago" in ui.connectors_page("owner@example.test", [_connection()])
    empty = ui.connectors_page("owner@example.test", [_connection(accounts=[])])
    assert "Nothing attached yet" in empty


def test_the_home_page_is_a_dashboard():
    html = _home([_connection()])
    title = html.split("<h1>", 1)[1].split("</h1>", 1)[0]
    assert title == "Dashboard"
    # What the agents changed, in words; the rest as one count.
    changes = html.split('id="changes"', 1)[1].split("</section>", 1)[0]
    assert "Sent a message" in changes and "search_messages" not in changes
    assert "Reads and searches this week: 16. They changed nothing." in changes
    assert "Agent actions" in html and "in 7 days: sent messages 14" in html
    # Nothing about the machinery: no call counts, no response time.
    for gone in ("Calls, 24 hours", "Response time", "Calls per day", "Latest calls",
                 "Everything is working."):
        assert gone not in html, gone
    assert 'aria-current="page"><svg' in html.split('aria-label="Main"', 1)[1]


def test_failed_calls_stay_in_the_activity_log():
    # _overview() has failed calls, and the connector failed one this week.
    html = _home([_connection()])
    assert "IMAP login rejected" not in html
    assert "Needs attention" not in html and "Some calls failed" not in html

    unfinished = _home([_connection(), _connection(label="Empty", accounts=[])])
    attention = unfinished.split('id="attention"', 1)[1].split("</section>", 1)[0]
    assert "Empty" in attention and "Attach a mailbox" in attention
    assert 'class="ico sm tone-warn"' in unfinished


def test_the_dashboard_says_what_the_agents_changed_in_words():
    import tempfile
    from pathlib import Path

    from mail_mcp.activity import ActivityEntry, ActivityLog, overview

    log = ActivityLog(str(Path(tempfile.mkdtemp()) / "a.jsonl"), retention="1y")
    calls = [
        ("send_message", {"to": "bob@example.test", "subject": "Devis <b>", "body": "x"}, "ok"),
        ("move_messages", {"uids": [4, 5, 6], "destination": "Archives"}, "ok"),
        ("move_messages", {"uids": [str(n) for n in range(20)], "destination": "Old"}, "ok"),
        ("delete_messages", {"uids": [9]}, "ok"),
        ("set_filter", {"name": "spam", "script": "...", "dry_run": True}, "ok"),  # shown only
        ("send_message", {"to": "x@example.test", "subject": "Lost"}, "error"),  # failed
        ("search_messages", {"query": "invoice"}, "ok"),
        ("unsubscribe", {"uid": 12}, "ok"),
        ("create_event", {"summary": "Lunch"}, "ok"),
    ]
    for index, (tool, arguments, status) in enumerate(calls):
        log.append(ActivityEntry(ts=NOW - 100 * (len(calls) - index), tool=tool, status=status,
                                 owner_id="u", account="ada@example.test", arguments=arguments))
    log.append(ActivityEntry(ts=NOW - 8 * 86400, tool="delete_messages", owner_id="u",
                             arguments={"uids": [1]}))  # older than a week
    o = overview(log, "u", now=NOW)
    assert o.change_counts == {"sent": 1, "moved": 2, "deleted": 1, "unsubscribed": 1, "events": 1}
    assert o.reads_7d == 3  # the search, the dry run and the failed send
    html = ui.home_page("owner@example.test", connections=[_connection()], overview=o, now=NOW)
    changes = html.split('id="changes"', 1)[1].split("</section>", 1)[0]
    assert "Sent “Devis &lt;b&gt;” to bob@example.test" in changes
    assert "Moved 3 messages to Archives" in changes and "Moved 20+ messages to Old" in changes
    assert "Deleted 1 message" in changes and "Created the event “Lunch”" in changes
    assert "Asked to unsubscribe from a mailing list" in changes
    assert "spam" not in changes and "Lost" not in changes and "x\"" not in changes
    assert "Reads and searches this week: 3." in changes
    # The latest first.
    assert changes.index("Lunch") < changes.index("Devis")
    assert "in 7 days: moves 2, deletions 1, calendar changes 1" in html


def test_the_dashboard_shows_the_next_events_and_what_is_late():
    from mail_mcp import calstats

    calendar = calstats.CalendarStats(
        invitations=1,
        coming=[
            calstats.Coming(start=NOW - 600, end=NOW + 600, summary="Started"),
            calstats.Coming(start=NOW + 3600, end=NOW + 7200, summary="Board", calendar="Work",
                            invitation=True),
            calstats.Coming(start=NOW + 86400, all_day=True, summary="Holiday"),
        ],
        todo=[
            calstats.Todo(summary="Pay the bill", due=NOW - 86400 * 2, due_day="2026-09-19"),
            calstats.Todo(summary="Call back", due=NOW - 60),
            calstats.Todo(summary="Plan", due=NOW + 86400 * 3),
            calstats.Todo(summary="Someday"),
        ],
    )
    figures = {"mailboxes": 0, "calendars": 1, "calendar": calendar, "pending": False}
    html = _home([_connection()], figures=figures)
    agenda = html.split('id="agenda"', 1)[1].split("</section>", 1)[0]
    assert "Started" not in agenda  # under way: no longer to come
    assert "Board" in agenda and "To answer" in agenda and "All day" in agenda
    assert agenda.index("Board") < agenda.index("Holiday")
    assert 'data-ts-part="relday"' in agenda and 'data-ts-part="time"' in agenda
    assert agenda.count("Overdue, due") == 2 and "No due date" in agenda
    kpis = html.split('class="bento home-kpis"', 1)[1].split('<section', 1)[0]
    assert "Invitations to answer" in kpis and "Board" in kpis
    assert "Overdue tasks" in kpis and "Pay the bill, Call back" in kpis
    assert "Unread" not in kpis  # no mailbox


def _services(**down):
    rows = []
    for kind, host in (("imap", "imap.example.test:993"), ("smtp", "smtp.example.test:587"),
                       ("caldav", "dav.example.test")):
        rows.append({
            "kind": kind, "address": "ada@example.test", "host": host,
            "ok": kind not in down, "problem": down.get(kind, ""),
            "down_since": NOW - 900 if kind in down else 0.0, "checked_at": NOW - 60,
            "edit": f"/mailboxes/edit?connection_id=con_1&account_id=box_1&k={kind}",
        })
    return {"enabled": True, "services": rows, "interval": 600}


def test_a_server_that_does_not_answer_comes_first():
    html = _home([_connection()], services=_services(smtp="Cannot reach the SMTP server."))
    outage = html.split('id="outage"', 1)[1].split("</section>", 1)[0]
    assert html.index('id="outage"') < html.index('class="bento home-kpis"')
    assert "smtp.example.test:587" in outage and "Outgoing mail of ada@example.test" in outage
    assert "Cannot reach the SMTP server." in outage and "15 min" in outage
    assert "imap.example.test" not in outage
    assert "k=smtp" in outage  # the way to fix it

    two = _home([_connection()], services=_services(smtp="x", caldav="y"))
    assert two.split('id="outage"', 1)[1].count("<li>") >= 2

    # When every server answers, the page says nothing about them.
    fine = _home([_connection()], services=_services())
    assert 'id="outage"' not in fine and "3/3" not in fine
    assert "Everything is working." not in fine


def test_the_dashboard_names_what_each_connector_needs():
    html = _home([_connection(label="Empty", accounts=[])])
    attention = html.split('id="attention"', 1)[1].split("</section>", 1)[0]
    assert "Empty" in attention and "Attach a mailbox, a calendar or an address book" in attention
    assert "/connections/con_1" in html


def test_the_dashboard_warns_about_open_sign_up_only_when_it_is_open():
    assert "MAIL_ONBOARD_CODE" in _home([_connection()], open_registration=True)
    assert "MAIL_ONBOARD_CODE" not in _home([_connection()], open_registration=False)


def test_a_first_visit_gets_a_guided_start():
    html = _home([])
    assert "Create a connector" in html and 'href="/connectors/new"' in html


def test_dashboard_values_are_escaped():
    html = _home([_connection(label="<img src=x onerror=alert(1)>")])
    assert "<img src=x" not in html


def test_connectors_page_without_connectors_explains_what_one_is():
    html = ui.connectors_page("owner@example.test", [])
    assert "No connector yet" in html
    assert 'href="/connectors/new"' in html


def test_mailbox_form_has_the_fields_the_script_reads():
    html = ui.mailbox_form_page(_connection())
    for field in (
        "address", "secret", "imap_host", "imap_port", "imap_security",
        "smtp_host", "smtp_port", "smtp_security", "auth", "verify_ssl",
        "oauth_provider", "oauth_client_id", "from_address", "aliases", "access_read",
    ):
        assert f'id="{field}"' in html, field
    assert 'data-action="detect"' in html
    assert 'data-action="test-mailbox"' in html


def test_the_secret_input_is_a_sibling_of_its_label():
    """The script retitles the label; an input inside it would be destroyed."""
    html = ui.mailbox_form_page(_connection())
    label = re.search(r'<label for="secret" id="secret_label">.*?</label>', html, re.S)
    assert label is not None
    assert "<input" not in label.group(0)
    assert 'id="secret_label_text"' in label.group(0)


def test_read_only_is_not_buried_in_advanced():
    for html, field in (
        (ui.mailbox_form_page(_connection()), 'id="access_read"'),
        (ui.calendar_form_page(_connection()), 'id="read_only"'),
    ):
        assert field in html
        for folded in re.findall(r"<details.*?</details>", html, re.S):
            assert field not in folded


@pytest.mark.parametrize(
    "page_function", [ui.mailbox_form_page, ui.calendar_form_page]
)
def test_forms_give_back_what_was_typed_except_the_password(page_function):
    typed = {
        "address": "ada@example.test",
        "imap_host": "imap.example.test",
        "smtp_host": "smtp.example.test",
        "url": "https://dav.example.test",
        "timezone": "America/Chicago",
        "read_only": "1",
        "secret": "hunter2",
    }
    html = page_function(_connection(), error="Login rejected.", values=typed)
    assert "ada@example.test" in html
    assert "Login rejected." in html
    if page_function is ui.mailbox_form_page:
        # The mailbox form asks for one access level: read only comes back chosen.
        assert 'name="access" value="read" checked' in html
    else:
        assert 'name="read_only" value="1" checked' in html
    assert "hunter2" not in html
    assert "type it again" in html


def test_calendar_form_does_not_preselect_a_timezone():
    """A prefilled Europe/Paris silently books a Chicago user three hours off."""
    html = ui.calendar_form_page(_connection())
    timezone_input = re.search(r'<input id="timezone"[^>]*>', html).group(0)
    assert 'value=""' in timezone_input
    assert "placeholder=" in timezone_input


def test_credentials_page_shows_or_hides_the_secret():
    html = ui.credentials_page("https://gateway.test", _connection(), "s3cr3t")
    assert "s3cr3t" in html
    assert '<code id="mcp-url">https://gateway.test/mcp/con_1</code>' in html
    assert 'data-copy="client-secret"' in html
    assert "Your passkey shows it again" in html

    hidden = ui.credentials_page("https://gateway.test", _connection(), None)
    assert 'id="client-secret"' not in hidden
    assert 'data-action="reveal-secret"' in hidden
    assert 'data-action="copy" data-copy="client-id"' in hidden


def test_confirm_page_carries_the_fields_and_says_what_happens():
    html = ui.confirm_page(
        title="Delete this connector",
        question="Delete 'Work'?",
        detail="Any agent connected through it loses access immediately.",
        action="/connections/delete",
        fields={"connection_id": "con_1"},
        confirm_label="Delete connector",
    )
    assert 'name="confirm" value="yes"' in html
    assert 'name="connection_id" value="con_1"' in html
    assert 'action="/connections/delete"' in html
    assert "loses access immediately" in html
    assert "Cancel, keep it" in html


def test_account_page_warns_while_there_is_only_one_passkey():
    single = ui.account_page("owner@example.test", [{
        "credential_id": "abc", "short_id": "abc...", "created_at": 1790000000,
        "added": "2026-09-22 16:00 UTC", "last_used": "never",
    }])
    assert "Only one passkey" in single
    assert "Add a passkey" in single

    two = ui.account_page("owner@example.test", [
        {"credential_id": "a", "short_id": "a...", "created_at": 1, "added": "x", "last_used": "never"},
        {"credential_id": "b", "short_id": "b...", "created_at": 2, "added": "y", "last_used": "never"},
    ])
    assert "Only one passkey" not in two
    assert two.count("Remove") >= 2


def _live(entries=(), filters=None, recorded=0):
    return ui.live_log_page(
        "o@x.test", list(entries), connections=[("con_1", "Work")], tools=[], accounts=[],
        filters={"q": "", "connection_id": "", "account": "", "tool": "", "status": "",
                 **(filters or {})},
        limit=100, cursor="1.0", more=False, last_24h=0, recorded=recorded,
    )


def test_logs_page_distinguishes_empty_from_filtered_out():
    nothing = _live()
    assert "Nothing recorded yet" in nothing
    assert 'id="live-reset"' in nothing and "is-hidden" in nothing.split('id="live-reset"')[0][-80:]

    filtered = _live(filters={"tool": "send_message"}, recorded=9)
    assert "No call matches these filters" in filtered
    assert 'is-hidden" href="/logs" id="live-reset"' not in filtered


def test_log_filters_work_without_scripting():
    html = _live()
    assert "this.form.submit()" not in html
    assert 'action="/logs"' in html and "Apply" in html  # the script hides it
    assert 'id="live-toggle"' in html and "hidden" in html.split('id="live-toggle"', 1)[1][:200]


@pytest.mark.parametrize(
    ("values", "chosen"),
    [
        (None, "full"),
        ({"read_only": True}, "read"),
        ({"drafts_only": True}, "drafts"),
        ({"read_only": True, "drafts_only": True}, "read"),
        ({"access": "drafts", "read_only": True}, "drafts"),
        ({"access": "everything"}, "full"),
    ],
)
def test_the_mailbox_form_asks_for_one_access_level(values, chosen):
    html = ui.mailbox_form_page(_connection(), values=values)
    assert html.count('name="access"') == 3
    assert f'name="access" value="{chosen}" checked' in html
    # Sending limits are greyed out, with the reason, when the agent cannot send.
    limits = html.split('id="sending_limits"', 1)[1].split(">", 1)[0]
    note = html.split('id="sending_limits_note"', 1)[1].split(">", 1)[0]
    if chosen == "full":
        assert "data-inactive" not in limits and "hidden" in note
    else:
        assert "data-inactive" in limits and "hidden" not in note


def test_the_mailbox_form_puts_each_server_on_its_own_line():
    html = ui.mailbox_form_page(_connection())
    incoming = html.index("Incoming mail (IMAP)")
    outgoing = html.index("Outgoing mail (SMTP)")
    assert incoming < html.index('id="imap_host"') < html.index('id="imap_security"') < outgoing
    assert outgoing < html.index('id="smtp_host"') < html.index('id="smtp_security"')


def test_attachments_are_greyed_out_until_the_mailbox_is_indexed():
    off = ui.mailbox_form_page(_connection(), values={"index_attachments": True})
    on = ui.mailbox_form_page(_connection(), values={"index": True})
    assert 'id="index_attachments_label" data-inactive' in off
    assert 'id="index_attachments_label">' in on
    # Greyed out, not disabled: the choice is still sent and kept.
    assert 'name="index_attachments" value="1" checked' in off


def test_deep_pages_show_the_way_back_up():
    form = ui.mailbox_form_page(_connection())
    assert '<nav class="crumbs" aria-label="Breadcrumb">' in form
    assert '<a href="/connectors">Connectors</a>' in form
    assert '<a href="/connectors#c-con_1">Work</a>' in form
    assert '<li aria-current="page">Add a mailbox</li>' in form

    rename = ui.rename_connector_page(_connection(label="<b>x</b>"))
    assert "<h1>Rename &lt;b&gt;x&lt;/b&gt;</h1>" in rename

    edit = ui.admin_user_form_page(
        "owner@example.test", user_id="usr_1",
        values={"email": "typed@example.test"}, current_email="on-file@example.test",
    )
    # The way back names the account as it is on file, not as it was retyped.
    assert '<a href="/admin/users/usr_1">on-file@example.test</a>' in edit


def test_the_page_index_links_to_its_sections():
    html = ui._jump([("Spam", "spam"), ("Attachments", "files")])
    assert html == (
        '<nav class="jump" aria-label="On this page">'
        '<a href="#spam">Spam</a><a href="#files">Attachments</a></nav>'
    )
