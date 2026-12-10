"""The /logs view, fed by real MCP tool calls."""

from __future__ import annotations

import httpx
import pytest
from asgi_lifespan import LifespanManager
from conftest import FormClient

from mail_mcp import server, web
from mail_mcp.accounts import MailAccount
from mail_mcp.activity import ActivityLog

OWNER = "usr_logs"


@pytest.fixture
def activity_log(tmp_path, monkeypatch) -> ActivityLog:
    """A log of this test's own, so entries cannot leak between tests."""
    log = ActivityLog(str(tmp_path / "activity.jsonl"), retention="1y")
    monkeypatch.setattr(server, "ACTIVITY", log)
    return log


@pytest.fixture
async def connection(imap_server, activity_log):
    store = server.STORE
    connection = await store.create_connection(owner_id=OWNER, label="Logged connector")
    await store.add_account(
        connection.connection_id,
        MailAccount(
            address=imap_server.state.username,
            imap_host=imap_server.host,
            imap_port=imap_server.port,
            imap_security="none",
            smtp_host="127.0.0.1",
            smtp_port=1,
            smtp_security="none",
            secret=imap_server.state.password,
            verify_ssl=False,
            timeout=10,
        ),
        owner_id=OWNER,
    )
    yield store.get_connection(connection.connection_id)
    await store.delete_connection(connection.connection_id)


@pytest.fixture
async def client():
    async with LifespanManager(web.build_app()) as manager:
        transport = httpx.ASGITransport(app=manager.app)
        async with FormClient(
            transport=transport, base_url="https://gateway.test", follow_redirects=False
        ) as http:
            yield http


def _listed(page: str) -> str:
    """The rows of the live list, without the filters above them."""
    return page.split('id="live-list"', 1)[1].split("</ul>\n", 1)[0]


async def _run_tools(client, connection, calls):
    """Drive real MCP calls so the middleware records them."""
    from tests.test_web_oauth import _call, _mcp_session, _token

    token = await _token(client, connection)
    session_id = await _mcp_session(client, token)
    for name, arguments in calls:
        await _call(client, token, session_id, name, arguments)


async def test_logs_require_a_session(client):
    assert (await client.get("/logs")).status_code == 303


async def test_tool_calls_show_up_in_the_view(
    client, connection, activity_log, monkeypatch
):
    await _run_tools(
        client,
        connection,
        [
            ("list_folders", {}),
            ("search_messages", {"subject": "Invoice"}),
            ("get_message", {"uid": 9999}),  # fails: no such message
        ],
    )

    monkeypatch.setattr(web, "_uid", lambda request: OWNER)
    response = await client.get("/logs")
    assert response.status_code == 200
    body = response.text

    assert "list_folders" in body
    assert "search_messages" in body
    assert "subject=Invoice" in body
    assert "Logged connector" in body
    assert "ada@example.test" in body
    assert 'aria-label="Succeeded"' in body and 'aria-label="Failed"' in body
    assert body.count('<details class="call">') == 3
    assert 'id="live-list"' in body and 'data-cursor="' in body


async def test_filters_narrow_the_view(client, connection, activity_log, monkeypatch):
    await _run_tools(
        client, connection, [("list_folders", {}), ("list_messages", {"limit": 2})]
    )
    monkeypatch.setattr(web, "_uid", lambda request: OWNER)

    only = await client.get("/logs", params={"tool": "list_folders"})
    listed = _listed(only.text)
    assert "<code>list_folders</code>" in listed
    assert "<code>list_messages</code>" not in listed

    words = await client.get("/logs", params={"q": "LIMIT 2"})
    assert "<code>list_messages</code>" in _listed(words.text)
    assert "<code>list_folders</code>" not in _listed(words.text)

    failures = await client.get("/logs", params={"status": "error"})
    assert "No call matches these filters" in failures.text
    assert 'id="live-reset"' in failures.text

    other_connector = await client.get(
        "/logs", params={"connection_id": "con_somebody_else"}
    )
    assert "No call matches these filters" in other_connector.text


async def test_another_user_sees_nothing(client, connection, activity_log, monkeypatch):
    await _run_tools(client, connection, [("list_folders", {})])

    monkeypatch.setattr(web, "_uid", lambda request: "usr_intruder")
    response = await client.get("/logs")
    assert response.status_code == 200
    assert "Logged connector" not in response.text
    assert "ada@example.test" not in response.text
    assert "Nothing recorded yet" in response.text


async def test_message_bodies_are_not_in_the_log(
    client, connection, activity_log, monkeypatch
):
    # Sending fails (no SMTP server in the fixture), but the call is recorded.
    await _run_tools(
        client,
        connection,
        [
            (
                "send_message",
                {
                    "to": "bob@example.test",
                    "subject": "Invoice 42",
                    "body": "Confidential payment details",
                },
            )
        ],
    )
    monkeypatch.setattr(web, "_uid", lambda request: OWNER)
    body = (await client.get("/logs")).text

    assert "send_message" in body
    assert "to=bob@example.test" in body
    assert "Invoice 42" in body
    assert "Confidential payment details" not in body


async def test_read_only_refusals_are_recorded_as_denied(
    client, connection, activity_log, monkeypatch
):
    stored = server.STORE.get_connection(connection.connection_id)
    account = stored.accounts[0]
    account.read_only = True
    await server.STORE.add_account(
        connection.connection_id, account, owner_id=OWNER
    )

    await _run_tools(
        client,
        connection,
        [("send_message", {"to": "bob@example.test", "subject": "x", "body": "y"})],
    )
    monkeypatch.setattr(web, "_uid", lambda request: OWNER)
    body = (await client.get("/logs")).text
    assert "Refused" in body
    assert "read-only" in body


async def test_the_view_escapes_recorded_values(
    client, connection, activity_log, monkeypatch
):
    await _run_tools(
        client,
        connection,
        [("search_messages", {"subject": '<script>alert("xss")</script>'})],
    )
    monkeypatch.setattr(web, "_uid", lambda request: OWNER)
    body = (await client.get("/logs")).text
    assert "<script>alert" not in body
    assert "&lt;script&gt;" in body


async def test_the_period_bounds_every_figure(client, connection, activity_log, monkeypatch):
    import datetime as dt
    import time

    from mail_mcp.activity import ActivityEntry

    now = time.time()
    for days, tool in ((40, "old_tool"), (3, "recent_tool"), (0, "today_tool")):
        activity_log.append(ActivityEntry(ts=now - days * 86400, tool=tool, owner_id=OWNER))
    monkeypatch.setattr(web, "_uid", lambda request: OWNER)

    week = (await client.get("/logs", params={"view": "stats"})).text  # 7 days by default
    assert 'Calls</div><div class="stat-value">2</div>' in week
    assert "old_tool" not in week and "recent_tool" in week
    assert "<span>Calls per day</span><span class=\"sub\">Last 7 days</span>" in week
    assert "When agents call" in week and "Time per tool" in week

    day = (await client.get("/logs", params={"period": "24h"})).text
    assert "<span>Calls per hour</span><span class=\"sub\">Last 24 hours</span>" in day
    assert "recent_tool" not in day

    start = dt.date.fromtimestamp(now - 41 * 86400).isoformat()
    end = dt.date.fromtimestamp(now - 39 * 86400).isoformat()
    picked = (
        await client.get("/logs", params={"period": "custom", "since": start, "until": end})
    ).text
    assert "old_tool" in picked and "today_tool" not in picked
    assert f'value="{start}"' in picked

    empty = (await client.get("/logs", params={"period": "custom", "since": "2020-01-01",
                                                  "until": "2020-01-31"})).text
    assert "No call in this period." in empty
    assert "The log keeps 3 calls" in empty

    wrong = (await client.get("/logs", params={"period": "custom", "since": "tomorrow"})).text
    assert "Enter dates as YYYY-MM-DD." in wrong


# --- the live log ----------------------------------------------------------------


async def test_the_feed_sends_the_calls_made_since_the_page_loaded(
    client, connection, activity_log, monkeypatch
):
    import re
    import time

    from mail_mcp.activity import ActivityEntry

    monkeypatch.setattr(web, "_uid", lambda request: OWNER)
    activity_log.append(ActivityEntry(ts=time.time() - 60, tool="list_folders", owner_id=OWNER))
    page = (await client.get("/logs")).text
    cursor = re.search(r'data-cursor="([^"]+)"', page).group(1)

    # Nothing new: the answer says so once it has waited.
    monkeypatch.setattr(web, "LIVE_WAIT", 0.2)
    monkeypatch.setattr(web, "LIVE_STEP", 0.05)
    quiet = await client.get("/logs/feed", params={"cursor": cursor, "wait": "1"})
    assert quiet.json() == {"html": "", "cursor": cursor, "added": 0}
    assert quiet.headers["cache-control"] == "no-store"

    activity_log.append(ActivityEntry(ts=time.time(), tool="get_message", owner_id=OWNER,
                                      arguments={"uid": 7}))
    activity_log.append(ActivityEntry(ts=time.time(), tool="secret_tool", owner_id="usr_other"))
    activity_log.append(ActivityEntry(ts=time.time(), tool="list_messages", owner_id=OWNER))
    fresh = (await client.get("/logs/feed", params={"cursor": cursor})).json()
    assert fresh["added"] == 2
    assert fresh["html"].index("list_messages") < fresh["html"].index("get_message")
    assert "secret_tool" not in fresh["html"] and "list_folders" not in fresh["html"]
    assert fresh["cursor"] != cursor

    # The filters apply to what arrives too.
    only = (await client.get(
        "/logs/feed", params={"cursor": cursor, "tool": "get_message"}
    )).json()
    assert only["added"] == 1 and "list_messages" not in only["html"]

    # Asked again from the new cursor: nothing twice.
    again = (await client.get("/logs/feed", params={"cursor": fresh["cursor"]})).json()
    assert again["added"] == 0


async def test_the_feed_starts_over_when_the_log_is_rewritten(
    client, connection, activity_log, monkeypatch
):
    import time

    from mail_mcp.activity import ActivityEntry

    monkeypatch.setattr(web, "_uid", lambda request: OWNER)
    activity_log.append(ActivityEntry(ts=time.time(), tool="list_folders", owner_id=OWNER))
    cursor = activity_log.cursor()
    activity_log.append(ActivityEntry(ts=time.time() - 400 * 86400, tool="ancient",
                                      owner_id=OWNER))
    activity_log.prune(force=True)  # a new file, without the call older than a year
    answer = (await client.get("/logs/feed", params={"cursor": cursor})).json()
    assert answer == {"reset": True}

    newest = (await client.get("/logs/feed")).json()
    assert "list_folders" in newest["html"] and newest["more"] is False


async def test_older_calls_come_by_page(client, connection, activity_log, monkeypatch):
    import time

    from mail_mcp.activity import ActivityEntry

    monkeypatch.setattr(web, "_uid", lambda request: OWNER)
    now = time.time()
    for minutes in range(5, 0, -1):
        activity_log.append(ActivityEntry(ts=now - minutes * 60, tool=f"tool_{minutes}",
                                          owner_id=OWNER))
    first = await client.get("/logs", params={"limit": 2})
    listed = _listed(first.text)
    assert "tool_1" in listed and "tool_2" in listed and "tool_3" not in listed
    assert 'id="live-more" href="/logs?limit=102"' in first.text
    older = (await client.get(
        "/logs/feed", params={"before": str(now - 2 * 60), "limit": 2}
    )).json()
    assert "tool_3" in older["html"] and "tool_4" in older["html"]
    assert "tool_2" not in older["html"] and older["more"] is True


async def test_the_feed_needs_a_session(client):
    response = await client.get("/logs/feed")
    assert response.status_code == 401


def _entries(activity_log, rows):
    """Calls written straight to the log: (tool, account, status), newest last."""
    import time

    from mail_mcp.activity import ActivityEntry

    now = time.time()
    for index, (tool, account, status) in enumerate(rows):
        activity_log.append(ActivityEntry(
            ts=now - (len(rows) - index), tool=tool, account=account, status=status,
            connection_id="con_logs", connection_label="Logs", owner_id=OWNER,
        ))


def test_a_filter_takes_several_values_and_counts_the_others():
    from mail_mcp import activity
    from mail_mcp.activity import ActivityEntry

    entries = [
        ActivityEntry(ts=3, tool="get_message", account="ada@x.test", status="ok"),
        ActivityEntry(ts=2, tool="search_fulltext", account="bob@x.test", status="error"),
        ActivityEntry(ts=1, tool="list_folders", account="ada@x.test", status="weird"),
    ]
    both = activity.select(entries, tool=["get_message", "search_fulltext"], limit=None)
    assert [entry.tool for entry in both] == ["get_message", "search_fulltext"]
    assert activity.select(entries, tool=[], limit=None) == entries
    # An unknown outcome counts, and filters, as a failure.
    assert [e.tool for e in activity.select(entries, status="error", limit=None)] == [
        "search_fulltext", "list_folders"]
    counts = activity.facets(entries, account=["ada@x.test"])
    # The accounts are counted as if none were picked, the rest within ada's calls.
    assert counts["account"] == {"ada@x.test": 2, "bob@x.test": 1}
    assert counts["tool"] == {"get_message": 1, "list_folders": 1}
    assert counts["status"] == {"ok": 1, "error": 1}
    narrow = activity.facets(entries, account="ada@x.test", tool="get_message")
    assert narrow["account"] == {"ada@x.test": 1}
    assert narrow["tool"] == {"get_message": 1, "list_folders": 1}


async def test_the_filters_are_boxes_with_their_counts(client, activity_log, monkeypatch):
    monkeypatch.setattr(web, "_uid", lambda request: OWNER)
    _entries(activity_log, [
        ("get_message", "ada@x.test", "ok"), ("get_message", "bob@x.test", "ok"),
        ("search_fulltext", "ada@x.test", "error"),
        *((f"tool_{n:02}", "ada@x.test", "ok") for n in range(9)),
    ])
    page = await client.get("/logs", params=[("tool", "get_message"), ("tool", "tool_08")])
    listed = _listed(page.text)
    assert "<code>get_message</code>" in listed and "<code>tool_08</code>" in listed
    assert "<code>search_fulltext</code>" not in listed
    assert '<input type="checkbox" name="tool" value="get_message" checked>' in page.text
    assert '<input type="checkbox" name="tool" value="search_fulltext">' in page.text
    # The biggest first; past eight, behind "Show all", opened for a box picked there.
    tools = page.text.split("<legend>Tool</legend>", 1)[1].split("</fieldset>", 1)[0]
    assert tools.index('value="get_message"') < tools.index('value="search_fulltext"')
    assert '<details class="facet-more" open><summary>Show all</summary>' in tools
    # Accounts counted within the two tools picked: ada 2 (get_message, tool_08), bob 1.
    accounts = page.text.split("<legend>Account</legend>", 1)[1].split("</fieldset>", 1)[0]
    assert 'title="ada@x.test">ada@x.test</span><span class="facet-count">2</span>' in accounts
    assert 'title="bob@x.test">bob@x.test</span><span class="facet-count">1</span>' in accounts
    assert '<span class="facet-picked">2</span>' in page.text
    assert "tool=get_message&amp;tool=tool_08" in page.text  # "Older calls" keeps them
    # The feed sends the counts along with the rows.
    feed = (await client.get("/logs/feed", params={"status": "error"})).json()
    assert feed["counts"]["tool"] == {"search_fulltext": 1}
    assert feed["counts"]["status"] == {"ok": 11, "error": 1}
    # The call opens beside the list, in the same grid.
    assert '<dialog id="call-panel" class="drawer docked"' in page.text
