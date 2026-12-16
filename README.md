# Mail MCP Gateway

An [MCP](https://modelcontextprotocol.io) gateway that connects **mailboxes,
calendars, address books, file shares and news feeds** to an AI agent, through
**68 tools**. Any IMAP + SMTP server works (Gmail, Microsoft 365, iCloud,
Fastmail, Exchange, Dovecot, Proton through its Bridge), any CalDAV and CardDAV
server, SMB and WebDAV shares, and FreshRSS.

It is built to be run once and shared:

- **many users** sign in with passkeys and only see their own things;
- **many connectors**, one MCP URL each, so an agent can get one connection per
  address;
- **many accounts per connector** (work, personal, a shared box), picked with
  the `account` argument of every tool.

## Tools

| Area | Tools | Details |
| --- | --- | --- |
| Mail, reading | `list_accounts`, `check_account`, `list_folders`, `folder_status`, `list_messages`, `search_messages`, `get_message`, `get_thread`, `get_attachment`, `get_raw_message` | [mail](docs/mail.md) |
| Mail, writing | `send_message`, `reply_message`, `forward_message`, `save_draft`, `update_draft`, `send_draft`, `edit_message`, `mark_messages`, `move_messages`, `delete_messages`, `create_folder`, `delete_folder` | [mail](docs/mail.md) |
| Mailing lists | `list_subscriptions`, `unsubscribe` | [mail](docs/mail.md#mailing-lists) |
| Mail index | `search_fulltext`, `search_semantic`, `search_spam`, `search_trash` | [search](docs/search.md) |
| Sieve filters | `list_filters`, `get_filter`, `set_filter`, `delete_filter` | [filters](docs/filters.md) |
| Gateway rules | `get_rules`, `set_rules` | [filters](docs/filters.md#rules-in-the-gateway-sieve-on-any-mail-service) |
| Calendars | `list_calendars`, `list_events`, `search_events`, `search_calendars`, `get_event`, `find_free_time`, `create_event`, `update_event`, `delete_event`, `respond_to_event` | [calendars](docs/calendars.md) |
| Tasks | `list_tasks`, `get_task`, `create_task`, `update_task`, `complete_task`, `delete_task` | [calendars](docs/calendars.md#tasks-caldav) |
| Contacts | `search_contacts`, `get_contact` | [calendars](docs/calendars.md#contacts-carddav) |
| File shares | `list_files`, `find_files`, `search_files`, `get_file`, `save_attachment`, `put_file`, `make_folder`, `move_file`, `delete_file` | [files](docs/files.md) |
| News feeds | `list_feeds`, `list_articles`, `search_articles`, `get_article`, `mark_articles`, `mark_all_read`, `subscribe_feed` | [feeds](docs/feeds.md) |

A connector shows only the tools of what it holds. It also serves its folders
as MCP resources and four prompts (`triage`, `unread`, `today`, `reply`): see
[connectors](docs/connectors.md).

## Safeguards

- **Access levels** per mailbox: *Send and delete*, *Drafts only* or *Read
  only*; a connector sends nothing until *Allow sending* is on.
- **Before sending**: allowed recipients, limits per day and per minute, and a
  confirmation form shown to the user where the client supports MCP
  elicitation. Invitations go through the same checks.
- **DLP**: IBAN, card numbers, private keys, API tokens, one-time codes and
  passwords are found in what goes out, and logged, warned or blocked. A
  connector can also mask them in what the agent reads, and keep folders out
  of its reach. See [guardrails](docs/guardrails.md).
- **Untrusted content**: bodies, events and articles come back fenced as
  untrusted text; attachments are read in a confined process (Landlock,
  seccomp, CPU and memory limits).
- **Encryption at rest**: secrets with Fernet under a key kept off the data
  volume, indexes with SQLCipher, statistics and logs with AES-256-GCM.

The full list is in [security](docs/security.md).

## Web interface

Passkey sign-in, connector and account management, a dashboard, statistics per
mailbox and calendar, an administration page, background tasks and an activity
log of every tool call. It follows the system's light or dark setting, works
down to a phone's width and speaks 14 languages. See
[web interface](docs/web-ui.md).

## Quick start

```bash
mkdir mail-mcp-gateway && cd mail-mcp-gateway
curl -fsSLO https://raw.githubusercontent.com/frousselet/mail-mcp-gateway/main/docker-compose.yml
mkdir secrets && sudo chown 65532:65532 secrets
MAIL_PUBLIC_URL=http://localhost:8000 docker compose up -d
```

`MAIL_PUBLIC_URL` is required: the origin the gateway is reached at. The
encryption key is generated in `./secrets/secret.key`: keep a copy, since the
stored passwords cannot be read without it. The image runs as user 65532, so
the key folder must belong to it.

Open `http://localhost:8000/`, create your account with a passkey (the first
account is the owner's; sign-up closes after it), create a connector, add a
mailbox, then paste the connector's URL, client ID and client secret in Claude
under **Settings, Connectors, Add custom connector**.

For anything public, put an HTTPS reverse proxy in front and set
`MAIL_PUBLIC_URL` to its `https://` origin. Create your account before the
gateway becomes reachable, or set `MAIL_ONBOARD_CODE`.

Updates: `docker compose pull && docker compose up -d`. Details, provider
passwords, XOAUTH2 and the single-mailbox mode (stdio, no web interface) are
in [setup](docs/setup.md); every variable is in `.env.example`.

## Documentation

- [Setup](docs/setup.md): install, update, mailboxes, XOAUTH2, single-mailbox mode
- [Mail](docs/mail.md): reading, writing, sending addresses, mailing lists
- [Guardrails](docs/guardrails.md): sending checks, DLP, masking, protected folders
- [Connectors](docs/connectors.md): resources, prompts, tools per connector
- [Calendars](docs/calendars.md): events, calendar index, tasks, contacts, iCloud
- [Files](docs/files.md): SMB and WebDAV shares, file index
- [Feeds](docs/feeds.md): FreshRSS, article index, full articles
- [Filters](docs/filters.md): Sieve filters, gateway rules, rules form, blocklists
- [Search](docs/search.md): full-text index, OCR, search by meaning
- [Web interface](docs/web-ui.md): dashboard, statistics, administration, tasks, activity log
- [Architecture](docs/architecture.md): request flow and modules
- [Security](docs/security.md)

## Development

```bash
uv venv && uv pip install -e ".[dev]"
uv run pytest
uv run ruff check src tests
```

The tests drive the real protocol code against in-process servers
(`tests/fake_imap.py`, `tests/fake_caldav.py`) and the whole OAuth flow.

## License

MIT
