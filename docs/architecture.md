# Architecture

```
                 ┌──────────────────────────────────────────┐
   passkey ─────▶│  web UI        users, connectors,        │
   login         │  (/, /login)   mailboxes                 │
                 ├──────────────────────────────────────────┤
   agent ───────▶│  OAuth 2.1     /authorize  /token        │
   (OAuth)       │                                          │
                 ├──────────────────────────────────────────┤
                 │  /mcp/<id>     68 tools, per-request     │───▶ IMAP
                 │                account resolution        │───▶ SMTP
                 │                                          │───▶ CalDAV
                 │                                          │───▶ CardDAV
                 │                                          │───▶ ManageSieve
                 └──────────────────────────────────────────┘
              encrypted store (Fernet), sealed full-text index
```

One process serves everything on one port. A tool call arrives with an OAuth
access token, the token names a connector, the connector names its mailboxes
and calendar accounts, and the `account` argument (or the connector's default)
picks the one to act on.

| Module              | Role                                                       |
| ------------------- | ---------------------------------------------------------- |
| `server.py`         | The MCP tools and how a request resolves to a mailbox      |
| `activity.py`       | The activity log behind `/logs`, and what it redacts       |
| `responses.py`      | The responses kept with each call, cut and sealed          |
| `admin.py`          | The admin pages' figures, and the background mail counts   |
| `jobs.py`           | The background tasks behind `/jobs`, kept in memory        |
| `health.py`         | The server checks behind the home page's outage tile       |
| `mailstats.py`      | A mailbox's last 30 days: arrivals, spam, files, tops      |
| `calstats.py`       | A calendar account's year: events, hours, people           |
| `web.py`            | Onboarding UI, connector management, the ASGI app          |
| `store.py`          | Encrypted store: users, connectors, mailboxes, OAuth state |
| `oauth.py`          | OAuth 2.1 authorization server (PKCE, rotating refresh)    |
| `imap_client.py`    | One long-lived IMAP connection per mailbox, async-friendly |
| `caldav_client.py`  | CalDAV discovery, queries and conditional writes           |
| `carddav_client.py` | CardDAV discovery and reading, with cards cached by ETag   |
| `contacts.py`       | Address book accounts, the vCard reader, contact search    |
| `feeds.py`          | FreshRSS accounts, feeds and articles                      |
| `freshrss_client.py`| FreshRSS's Google Reader compatible API                    |
| `feed_index.py`     | The index of the FreshRSS articles (SQLCipher FTS5)        |
| `article_page.py`   | The page of an article whose feed gives an excerpt         |
| `events.py`         | iCalendar parsing and building, and time parsing           |
| `smtp_client.py`    | SMTP submission                                            |
| `sieve.py`          | ManageSieve client, and what a filter script may do        |
| `unsubscribe.py`    | Mailing list ranking, List-Unsubscribe and one-click POST  |
| `rules.py`          | The gateway's rules: a Sieve subset, checked and evaluated |
| `watch.py`          | Watches each inbox: the gateway's rules, the index told    |
| `habits.py`         | When mail usually arrives, and so how often to look        |
| `idle.py`           | IMAP IDLE on a connection of its own, to hear of new mail  |
| `message.py`        | Parsing: encoded headers, multipart, HTML, attachments     |
| `composer.py`       | Building new mail, replies and forwards                    |
| `search.py`         | IMAP SEARCH criteria from named filters                    |
| `fulltext.py`       | The full-text index, its encrypted file and its rounds     |
| `cipherdb.py`       | SQLite files encrypted page by page (SQLCipher)            |
| `sealed.py`         | Files sealed with AES-256-GCM, kept between restarts       |
| `semantic.py`       | Search by meaning: the model process and the vectors       |
| `extract.py`        | Text of attached files, PDF and office in a confined child |
| `bodystructure.py`  | IMAP BODYSTRUCTURE parsing, to fetch only those files      |
| `discovery.py`      | Provider settings lookup                                   |
| `mutf7.py`          | Modified UTF-7 for non-ASCII folder names                  |
