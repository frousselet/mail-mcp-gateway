# Connectors

Resources, prompts, and the tools each connector shows.

## Resources and prompts

Besides its tools, the gateway serves MCP resources and prompts.

**Resources**: every folder of every mailbox of the connector is listed as a
resource, to attach to a conversation (in Claude, from the connector's entry in
the attachment menu; in Claude Code, with `@`). A folder reads as its 25 most
recent messages, whole, newest first; one message has its own address.

| URI                                         | What it reads                                       |
| ------------------------------------------- | --------------------------------------------------- |
| `mail://{account}/folders/{folder}{?limit}` | The `limit` most recent messages (25 by default)    |
| `mail://{account}/messages/{folder}/{uid}`  | One message                                         |

`{account}` is the mailbox's id and `{folder}` its name, percent-encoded
(`Archives/2026` is `Archives%2F2026`). Bodies are cut at 8,000 characters, as
`get_message` does by default. Messages stay unread, and each read shows in
the activity log as `read_resource`.

**Prompts**: routines to start from. Each one names the tools to use and asks
the user before anything is sent, moved or deleted.

| Prompt   | Arguments                                   | What it does                                          |
| -------- | ------------------------------------------- | ----------------------------------------------------- |
| `triage` | `account`, `folder`                         | Sorts unread mail: answer, read, file, drop            |
| `unread` | `account`, `folder`                         | One line per unread message, questions and deadlines first |
| `today`  | none                                        | Events, mail to answer and tasks due today             |
| `reply`  | `uid` (required), `folder`, `account`, `intent` | Writes a reply and shows it with `dry_run` first   |

## Tools per connector

A connector shows the tools, prompts, resources and instructions of what it
holds, and nothing else: a connector with a mailbox alone shows the 30 mail
tools, one with a calendar account alone the 16 calendar and task tools.

| The connector holds                 | Shown                                             |
| ----------------------------------- | ------------------------------------------------- |
| anything, or nothing yet            | `list_accounts`                                   |
| a mailbox                           | the 29 mail tools, the `triage`, `unread` and `reply` prompts, the folders |
| a mailbox with filters (Sieve)      | `list_filters`, `get_filter`, `set_filter`, `delete_filter` |
| a calendar account                  | the 10 event tools and the 6 task tools           |
| an address book                     | `search_contacts`, `get_contact`                  |
| a file share                        | `list_files`, `find_files`, `search_files`, `get_file`, `save_attachment`, `put_file`, `make_folder`, `move_file`, `delete_file` |
| a FreshRSS account                  | `list_feeds`, `list_articles`, `search_articles`, `get_article`, `mark_articles`, `mark_all_read`, `subscribe_feed` |
| a mailbox or a calendar account     | the `today` prompt                                |

A call to a tool the connector does not show answers `Unknown tool`, with what
the connector lacks. When an account is added or removed, the gateway sends
`notifications/tools/list_changed` (and the same for prompts and resources) to
the clients listening on `subscriptions/listen` (MCP 2026-07-28). Claude may
keep the list it read when the conversation started: a new conversation, or
the connector reconnected in Claude's settings, shows the change.
