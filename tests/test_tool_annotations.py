"""Every tool tells the client what it can do (MCP tool annotations)."""

from __future__ import annotations

from mail_mcp import server

READ_ONLY = {
    "list_accounts", "check_account", "list_folders", "folder_status",
    "list_messages", "search_messages", "search_fulltext", "search_spam",
    "search_trash", "get_message", "search_contacts", "get_contact",
    "get_thread", "get_attachment", "get_raw_message", "list_calendars", "list_events",
    "search_events", "get_event", "find_free_time", "list_filters", "get_filter",
    "list_subscriptions", "get_rules", "list_tasks", "get_task", "search_semantic",
    "search_calendars", "list_files", "find_files", "search_files", "get_file",
    "list_feeds", "list_articles", "search_articles", "get_article",
}
SENDS = {"send_message", "reply_message", "forward_message", "send_draft", "unsubscribe"}
DESTRUCTIVE = {
    "edit_message", "update_draft", "move_messages", "delete_messages",
    "update_event", "delete_event", "set_filter", "delete_filter", "set_rules",
    "delete_folder", "update_task", "delete_task", "put_file", "move_file", "delete_file",
    "mark_all_read",
}


async def test_every_tool_says_what_it_can_do():
    tools = {tool.name: tool for tool in await server.mcp.list_tools()}
    assert len(tools) == 67
    for name, tool in tools.items():
        hints = tool.annotations
        assert hints is not None, name
        for value in (
            hints.read_only_hint,
            hints.destructive_hint,
            hints.idempotent_hint,
            hints.open_world_hint,
        ):
            assert value is not None, name
        assert hints.read_only_hint is (name in READ_ONLY), name
        assert hints.destructive_hint is (name in DESTRUCTIVE), name
    for name in SENDS:
        assert tools[name].annotations.open_world_hint is True, name
    for name in READ_ONLY:
        assert tools[name].annotations.open_world_hint is False, name


async def test_the_annotations_reach_the_wire():
    tools = await server.mcp.list_tools()
    wire = next(t for t in tools if t.name == "delete_messages").model_dump(
        by_alias=True, exclude_none=True
    )
    assert wire["annotations"] == {
        "readOnlyHint": False,
        "destructiveHint": True,
        "idempotentHint": False,
        "openWorldHint": False,
    }
