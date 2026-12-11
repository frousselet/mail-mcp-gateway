"""A connector shows the tools, prompts and resources of what it holds."""

from __future__ import annotations

import asyncio

import pytest
from mcp.server.subscriptions import PromptsListChanged, ResourcesListChanged, ToolsListChanged
from test_web_oauth import _call, _mcp_session, _sse_payload, _token, client  # noqa: F401

from mail_mcp import server, toolsets
from mail_mcp.accounts import AccountSet, MailAccount
from mail_mcp.calendars import CalendarAccount
from mail_mcp.contacts import ContactsAccount
from mail_mcp.shares import ShareAccount

HEADERS = {"Accept": "application/json, text/event-stream"}

MAIL_TOOLS = {name for name, kind in toolsets.TOOLS.items() if kind == toolsets.MAIL}
CALENDAR_TOOLS = {name for name, kind in toolsets.TOOLS.items() if kind == toolsets.CALENDARS}
SHARE_TOOLS = {name for name, kind in toolsets.TOOLS.items() if kind == toolsets.SHARES}


def _mailbox(imap_server, **settings) -> MailAccount:
    return MailAccount(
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
        **settings,
    )


def _calendar() -> CalendarAccount:
    return CalendarAccount(
        address="agenda@example.test", url="https://caldav.example.test", secret="x"
    )


@pytest.fixture
async def owner():
    return await server.STORE.create_user("kinds@example.test")


@pytest.fixture
async def mail_only(imap_server, owner):
    """A connector with one mailbox and nothing else."""
    store = server.STORE
    connection = await store.create_connection(owner_id=owner, label="Mail only")
    await store.add_account(connection.connection_id, _mailbox(imap_server), owner_id=owner)
    yield store.get_connection(connection.connection_id)
    await store.delete_connection(connection.connection_id)


@pytest.fixture
async def calendar_only(owner):
    """A connector with one calendar account and nothing else."""
    store = server.STORE
    connection = await store.create_connection(owner_id=owner, label="Calendar only")
    await store.add_calendar(connection.connection_id, _calendar(), owner_id=owner)
    yield store.get_connection(connection.connection_id)
    await store.delete_connection(connection.connection_id)


@pytest.fixture
async def share_only(owner):
    """A connector with one file share and nothing else."""
    store = server.STORE
    connection = await store.create_connection(owner_id=owner, label="Share only")
    await store.add_share(
        connection.connection_id,
        ShareAccount(host="nas.test", share="docs", username="mmg", secret="x"),
        owner_id=owner,
    )
    yield store.get_connection(connection.connection_id)
    await store.delete_connection(connection.connection_id)


async def _rpc(client, token, session_id, method, params=None):  # noqa: F811
    response = await client.post(
        "/mcp",
        headers={**HEADERS, "Authorization": f"Bearer {token}", "mcp-session-id": session_id},
        json={"jsonrpc": "2.0", "id": 5, "method": method, "params": params or {}},
    )
    assert response.status_code == 200, response.text
    return _sse_payload(response)


async def _listed(client, token, session_id, method, key):  # noqa: F811
    payload = await _rpc(client, token, session_id, method)
    return {item["name"] for item in payload["result"][key]}


async def _instructions(client, token) -> str:  # noqa: F811
    response = await client.post(
        "/mcp",
        headers={**HEADERS, "Authorization": f"Bearer {token}"},
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "1.0"},
            },
        },
    )
    assert response.status_code == 200, response.text
    return _sse_payload(response)["result"]["instructions"]


# --- the map ---------------------------------------------------------------------------


async def test_every_tool_prompt_and_template_has_a_kind():
    # Outside a request, everything is shown: the full list of the server.
    assert {tool.name for tool in await server.mcp.list_tools()} == set(toolsets.TOOLS)
    assert {prompt.name for prompt in await server.mcp.list_prompts()} == set(toolsets.PROMPTS)
    templates = await server.mcp.list_resource_templates()
    assert {template.name for template in templates} == set(toolsets.RESOURCE_TEMPLATES)
    assert set(toolsets.TOOLS.values()) - {toolsets.ACCOUNTS} == set(toolsets.MISSING)


def test_the_kinds_of_a_connector(imap_server):
    box = _mailbox(imap_server)
    assert toolsets.kinds([box], [], []) == {toolsets.ACCOUNTS, toolsets.MAIL}
    box.sieve = True
    assert toolsets.kinds([box], [], []) == {toolsets.ACCOUNTS, toolsets.MAIL, toolsets.FILTERS}
    book = ContactsAccount(address="a@example.test")
    assert toolsets.kinds([], [_calendar()], [book]) == {
        toolsets.ACCOUNTS, toolsets.CALENDARS, toolsets.CONTACTS,
    }
    assert toolsets.kinds([], [], []) == {toolsets.ACCOUNTS}
    share = ShareAccount(host="nas.test", share="docs")
    assert toolsets.kinds([], [], [], [share]) == {toolsets.ACCOUNTS, toolsets.SHARES}


async def test_the_stored_kinds_match_the_accounts(mail_only, owner):
    store = server.STORE
    await store.add_calendar(mail_only.connection_id, _calendar(), owner_id=owner)
    connection = store.get_connection(mail_only.connection_id)
    from_accounts = toolsets.kinds(
        connection.accounts, connection.calendars, connection.address_books
    )
    assert store.connection_kinds()[mail_only.connection_id] == from_accounts
    assert from_accounts == {toolsets.ACCOUNTS, toolsets.MAIL, toolsets.CALENDARS}


# --- over MCP ------------------------------------------------------------------------------


async def test_a_mailbox_alone_shows_the_mail_tools_alone(client, mail_only):  # noqa: F811
    token = await _token(client, mail_only)
    session_id = await _mcp_session(client, token)
    tools = await _listed(client, token, session_id, "tools/list", "tools")
    assert tools == MAIL_TOOLS | {"list_accounts"}
    assert len(tools) == 30
    prompts = await _listed(client, token, session_id, "prompts/list", "prompts")
    assert prompts == {"triage", "unread", "today", "reply"}
    templates = await _listed(
        client, token, session_id, "resources/templates/list", "resourceTemplates"
    )
    assert templates == {"folder", "message"}

    instructions = await _instructions(client, token)
    assert "`list_messages`" in instructions
    assert "list_calendars" not in instructions
    assert "search_contacts" not in instructions
    assert "list_filters" not in instructions
    assert instructions.startswith("Read and send email (IMAP/SMTP) for the accounts")

    today = await _rpc(client, token, session_id, "prompts/get", {"name": "today"})
    text = today["result"]["messages"][0]["content"]["text"]
    assert "search_messages" in text
    assert "list_events" not in text and "list_tasks" not in text


async def test_the_filters_come_with_a_mailbox_that_has_them(client, mail_only, owner):  # noqa: F811
    store = server.STORE
    box = mail_only.accounts[0]
    box.sieve = True
    box.secret = ""  # unchanged
    assert await store.update_account(mail_only.connection_id, box, owner_id=owner)
    token = await _token(client, mail_only)
    session_id = await _mcp_session(client, token)
    tools = await _listed(client, token, session_id, "tools/list", "tools")
    assert {"list_filters", "get_filter", "set_filter", "delete_filter"} <= tools
    assert len(tools) == 34


async def test_a_calendar_alone_shows_no_mail_tool(client, calendar_only):  # noqa: F811
    token = await _token(client, calendar_only)
    session_id = await _mcp_session(client, token)
    tools = await _listed(client, token, session_id, "tools/list", "tools")
    assert tools == CALENDAR_TOOLS | {"list_accounts"}
    prompts = await _listed(client, token, session_id, "prompts/list", "prompts")
    assert prompts == {"today"}
    templates = await _listed(
        client, token, session_id, "resources/templates/list", "resourceTemplates"
    )
    assert templates == set()

    instructions = await _instructions(client, token)
    assert "list_messages" not in instructions
    assert "Writing to a calendar is real" in instructions

    today = await _rpc(client, token, session_id, "prompts/get", {"name": "today"})
    text = today["result"]["messages"][0]["content"]["text"]
    assert "list_events" in text and "search_messages" not in text
    refused = await _rpc(client, token, session_id, "prompts/get", {"name": "triage"})
    assert "error" in refused


async def test_a_hidden_tool_is_refused(client, calendar_only):  # noqa: F811
    token = await _token(client, calendar_only)
    session_id = await _mcp_session(client, token)
    payload = await _rpc(
        client, token, session_id, "tools/call", {"name": "list_messages", "arguments": {}}
    )
    result = payload["result"]
    assert result["isError"] is True
    assert result["content"][0]["text"] == (
        "Unknown tool: list_messages. This connector has no mailbox."
    )
    # list_accounts is there whatever the connector holds.
    assert "agenda@example.test" in await _call(client, token, session_id, "list_accounts")


async def test_an_added_calendar_shows_its_tools(client, mail_only, owner):  # noqa: F811
    token = await _token(client, mail_only)
    session_id = await _mcp_session(client, token)
    assert not CALENDAR_TOOLS & await _listed(client, token, session_id, "tools/list", "tools")
    await server.STORE.add_calendar(mail_only.connection_id, _calendar(), owner_id=owner)
    tools = await _listed(client, token, session_id, "tools/list", "tools")
    assert tools >= CALENDAR_TOOLS
    assert len(tools) == 46


# --- telling the clients -------------------------------------------------------------------


async def _announced() -> None:
    """Let the announcements already scheduled reach the listeners."""
    await asyncio.gather(*server._ANNOUNCING)


@pytest.fixture
async def heard():
    await _announced()  # those of the fixtures before this one
    events = []
    unsubscribe = server.SUBSCRIPTIONS.subscribe(events.append)
    yield events
    unsubscribe()


async def test_a_change_of_kinds_is_announced(mail_only, owner, heard):
    store = server.STORE
    await store.rename_connection(mail_only.connection_id, "Renamed", owner_id=owner)
    await _announced()
    assert heard == []  # same kinds: nothing to say
    calendar = await store.add_calendar(mail_only.connection_id, _calendar(), owner_id=owner)
    await _announced()
    assert [type(event) for event in heard] == [
        ToolsListChanged, PromptsListChanged, ResourcesListChanged,
    ]
    heard.clear()
    await store.remove_calendar(mail_only.connection_id, calendar.account_id, owner_id=owner)
    await _announced()
    assert len(heard) == 3


# --- single-mailbox mode -------------------------------------------------------------------


async def test_the_single_mailbox_mode_shows_its_mailbox_tools(monkeypatch, account):
    monkeypatch.setattr(server, "_MULTITENANT", False)
    monkeypatch.setattr(server, "_ENV_ACCOUNTS", AccountSet([account], account.account_id))
    monkeypatch.setattr(server, "_ENV_CALENDARS", None)
    tools = {tool.name for tool in await server.mcp.list_tools()}
    assert tools == MAIL_TOOLS | {"list_accounts"}
    assert "list_calendars" not in server.mcp.instructions


async def test_a_share_alone_shows_the_file_tools_alone(client, share_only):  # noqa: F811
    assert server.STORE.connection_kinds()[share_only.connection_id] == {
        toolsets.ACCOUNTS, toolsets.SHARES,
    }
    token = await _token(client, share_only)
    session_id = await _mcp_session(client, token)
    tools = await _listed(client, token, session_id, "tools/list", "tools")
    assert tools == SHARE_TOOLS | {"list_accounts"}
    assert {"list_files", "find_files", "search_files", "get_file", "save_attachment", "put_file",
            "make_folder", "move_file", "delete_file"} <= tools
    prompts = await _listed(client, token, session_id, "prompts/list", "prompts")
    assert prompts == set()

    instructions = await _instructions(client, token)
    assert instructions.startswith("Read and write files of file shares (SMB, WebDAV) for")
    assert "`list_files`" in instructions
    assert "list_messages" not in instructions
    assert "save_draft" not in instructions  # the links with the mail need a mailbox

    refused = await _rpc(
        client, token, session_id, "tools/call", {"name": "list_messages", "arguments": {}}
    )
    assert "This connector has no mailbox." in str(refused)
