# Mail MCP Gateway

An [MCP](https://modelcontextprotocol.io) gateway that connects **any mailbox,
any calendar and any address book** to an AI agent. Point it at an IMAP/SMTP
account, a CalDAV server and a CardDAV server and the agent can read, search,
sort and send mail, leave mailing lists, read and write calendars and tasks, find
people and sort arriving mail with the server's own filters or with rules the
gateway runs itself, through **61 tools**.

It is built to be run once and shared:

- **many users** sign in with passkeys and only ever see their own things (sign-up
  closes after the owner's account unless `MAIL_OPEN_REGISTRATION` opens it);
- **many connectors**, so you can hand an agent one MCP connection per address;
- **many mail servers**, because a connector can serve several mailboxes at
  once (work, personal, a shared box) and every tool takes an `account`
  argument to pick one.

Any IMAP + SMTP server works: Gmail, Microsoft 365, iCloud, Fastmail, a company
Exchange, a self-hosted Dovecot, or Proton through its local Bridge. Calendars
speak CalDAV, so **Apple iCloud**, Fastmail, Nextcloud, Radicale and the rest
all work, with the same credentials as the mailbox where the provider shares
them.

## Features

### Reading

| Tool               | Description                                                     |
| ------------------ | --------------------------------------------------------------- |
| `list_accounts`    | List the mailboxes this connector serves                        |
| `check_account`    | Test IMAP login, folders and SMTP login for one mailbox         |
| `list_folders`     | List folders with their role (sent, drafts, trash, junk...)     |
| `folder_status`    | Message counts for a folder, plus quota when the server reports it |
| `list_messages`    | The most recent messages in a folder, newest first              |
| `search_messages`  | Search by sender, recipient, subject, body, date, flags, size   |
| `search_fulltext`  | Search the gateway's own index: every folder, accents ignored   |
| `search_semantic`  | Search the same index by meaning, with a local model             |
| `search_spam`      | Search Junk in the same index, or list its newest messages      |
| `search_trash`     | Search Trash in the same index, or list its newest messages     |
| `get_message`      | Read one message in full, with its attachment list              |
| `get_thread`       | The other messages of a conversation, here and in Sent          |
| `get_attachment`   | Read one attachment: pictures (JPEG, PNG, GIF, WebP) as pictures, PDF and office files as their text (OCR for scans), text files inline, anything else base64 (`raw` for base64 always); up to `MAIL_ATTACHMENT_MAX_BYTES`, 10 MB by default |
| `get_raw_message`  | Download one message whole, as a .eml file (`message/rfc822`), without marking it read; same ceiling as attachments |

### Writing

| Tool               | Description                                                     |
| ------------------ | --------------------------------------------------------------- |
| `send_message`     | Send a new message, with Cc, Bcc, HTML and attachments          |
| `reply_message`    | Reply (or reply-all), threaded and quoted, with more Cc and Bcc |
| `forward_message`  | Forward, carrying the original as a `.eml` attachment, Cc, Bcc  |
| `save_draft`       | Write to Drafts without sending, for the user to finish         |
| `update_draft`     | Revise a draft in place: only the fields you pass change        |
| `send_draft`       | Send a draft as it stands, Bcc honoured and stripped            |
| `edit_message`     | Modify any stored message (received, sent, archived) in place   |
| `mark_messages`    | Mark read, unread, flagged, unflagged, answered                 |
| `move_messages`    | Move messages to another folder                                 |
| `delete_messages`  | Move to Trash, or expunge permanently when asked                |
| `create_folder`    | Create a folder                                                 |
| `delete_folder`    | Delete a folder, only if the server shows it empty; `dry_run`   |

Outgoing mail is copied to the Sent folder, and replies keep `In-Reply-To` and
`References` so threads hold together. Each mailbox gets one of three access
levels: **Send and delete** (everything), **Drafts only** (everything but
sending: you send the drafts yourself) or **Read only** (never send, move or
delete mail).

Folders can be created, and deleted when empty, at every access level, *Read
only* included: an empty folder holds no mail to lose. Just before deleting,
`delete_folder` counts the folder's messages on the server and lists its
subfolders; if it holds any, nothing is deleted and the agent is told how
many, to move them out first. The inbox and the folders with a role (Sent,
Drafts, Trash, Junk, Archive) are never deleted.

### Sending guardrails

Before anything goes out, four checks, in this order:

1. **The connector may send.** A new connector starts with sending off
   (*Allow sending* on its card turns it on); drafts still work. Connectors
   made before this setting existed keep sending.
2. **The mailbox is not drafts only.** A drafts-only mailbox lets the agent
   write drafts, never send them.
3. **Every recipient is allowed.** A mailbox can list the addresses and
   domains (`@example.com`) mail may go to; To, Cc and Bcc must all match.
   Empty means anyone.
4. **The mailbox is under its limits**, per day and per minute (`0`: no
   limit). A new mailbox's form proposes 50 a day and 5 a minute; mailboxes
   added before keep no limit until you set one. Messages are counted in the
   store, so a restart does not reset them.

A refusal sends nothing and says what to change; `dry_run=true` goes through
the same checks, so a preview never promises a message that would be refused.

After the checks, where the client shows forms (MCP elicitation, protocol
2026-07-28, as in Claude chats), the gateway asks the user itself: a form
with the sender, the recipients (Bcc included), the subject, the number of
attachments and the text. The message goes out only on *accept*; a decline
or no answer sends nothing. The answer covers that message only: the request
state carries a digest of it, so a call with other recipients or another text
asks again. `send_message`, `reply_message`, `forward_message`, `send_draft`
and `unsubscribe` (by mail) ask; clients without forms (older protocol,
scheduled runs) get the checks above alone.

**Invitations are messages too.** Saving an event that names attendees makes
the calendar server write to them itself, title and notes included
("implicit scheduling", RFC 6638), so an agent misled by mail it read could
otherwise copy private data into an invitation. `create_event` with
attendees, and `update_event` on an event the account organizes that has
attendees, go through the checks above: the connector may send, and the
mailbox with the calendar's address (the one whose password it shares, else
the one that sends as that address) is not drafts only, allows every
attendee and is under its limits; an invitation counts as one message. Then
the form, with the attendees, the title, the time, the place and the notes.
A refusal saves nothing. An event without attendees, or a change to an
event someone else organizes, writes to nobody and is not checked.

When a mail or calendar server refuses a password and the client
shows links, the call returns a link to the mailbox's or calendar's page in
the gateway, where the user types the password again; the password never goes
through the conversation. A second refusal returns the error itself.

### DLP

Before anything goes out (`send_message`, `reply_message`, `forward_message`,
`send_draft`, and invitations), the gateway reads what it carries, on this
server only: the subject, the text, the messages it forwards and the attached
files (read as the index reads them, in the same sandbox; pictures with OCR
when the mailbox has it on). It looks for:

| Kind | How |
| --- | --- |
| IBAN | the pattern and its check digits (ISO 13616) |
| Card number | a known network's first digits and the Luhn digit |
| NIR | a French social security number and its key |
| Private key | a PEM or OpenSSH private key block |
| API token | the prefixes of GitHub, GitLab, AWS, Anthropic, OpenAI, Slack, Stripe and Google keys |
| One-time code | 4 to 8 digits after words that announce one ("code de vérification", "verification code", "OTP"...) |
| Password | a value after "password:" or "mot de passe :" |
| Unknown recipient | an address the mailbox never wrote to nor heard from (in its index, Junk left out) and in none of the connector's address books; without an index or an address book, nobody is unknown |

The check digits keep false positives down, as Microsoft Purview does for the
same numbers. SIREN and SIRET numbers are not looked for: the Sirene register
is open data. Check digits are read by python-stdnum (LGPL 2.1 or later).

Each mailbox chooses, kind by kind, in its settings (*DLP*): **Ignore**, **Log**
(the call's entry on the Activity page lists what was found, masked: `FR76
•••• 0189`, never the whole value), **Warn** (the confirmation form lists it;
where the client shows no form, the message is saved to Drafts instead of
sent, a draft stays where it is, and an invitation is not saved) or **Block**
(nothing goes out, `dry_run` included). The strictest action found wins. A
new mailbox proposes *Warn* for every kind; mailboxes added before keep *Log*
until you choose. An invitation follows the DLP of the mailbox whose
guardrails it uses (see above), and only logs when there is none.

#### Masking

The other way round, a connector can mask what the agent reads (*Masking* on
the connector's page): one-time codes, sign-in and password reset links, card
numbers and IBAN come back as `••••••`, `https://accounts.example.com/••••`,
`•••• 1111`, `FR76 •••• 0189`, in tool answers and resources alike. A mail
that talks the agent into sending them cannot: it never read them (private
data, untrusted content and a way out, in one agent, is what Simon Willison
calls the lethal trifecta). Through a masking connector, `get_raw_message`,
and `get_attachment` and `get_file` with `raw`, refuse a message or file that holds any of them,
since its bytes would carry them unmasked, and a picture that holds one, read
by OCR, comes back as its masked text instead of the picture. A picture OCR
cannot read is shown as it is. A new connector masks; connectors created
before keep reading everything until you turn it on. The Activity page counts
what each call masked. In single-mailbox mode, `MAIL_MASKING=true` does the
same.

#### Protected folders

A mailbox can keep folders from the agent altogether (*Protected folders* in
its *DLP* settings, one a line, as the mail client shows them, or a role such
as `sent`). A folder covers its subfolders. The agent does not see them in
`list_folders` nor in the resources, and a tool that names one (to list, read,
search, mark, move into or out of, delete, create below) is refused, saying
the folder is protected. Searches of the index leave their messages out, and
`get_thread` leaves a protected Sent out. The gateway itself still reads
them: its rules, the index, the statistics, and the copy of a sent message,
which it keeps in Sent even when Sent is protected. In single-mailbox mode,
`MAIL_PROTECTED_FOLDERS` takes them separated by commas.

### Sending as another address

The address you sign in with is not always the address you write from. An
iCloud+ custom domain is the common case: you authenticate with your Apple ID
and send as `you@your-domain`. A mailbox therefore carries a **Send from**
address and a list of **other sending addresses**; `list_accounts` reports them,
and every sending tool takes `from_address` to pick one.

An address that is not on that list is refused before anything leaves the
machine, so an agent acting on a message it just read cannot send as someone
else. Replies default to whichever of your addresses the original was sent to,
so mail to `contact@` is answered by `contact@`.

IMAP cannot edit a message in place, so `update_draft` writes the revised draft
and removes the old one, carrying over every field and attachment you did not
change, and returns the new UID. A draft keeps its Bcc recipients in the
message, the way mail clients do; `send_draft` honours them in the envelope and
strips them from what goes out.

The gateway sets no size of its own for attachments: the SMTP server says the
largest message it takes (`SIZE` in its EHLO answer, RFC 1870; 20 MB at iCloud),
and a message above it is refused before it is sent, with both sizes. A reply
quotes the whole original.

`edit_message` does the same for any other message, in any folder: subject,
recipients, body or attachments. The modified version keeps the original's
Message-ID (it stays in its conversation), date, flags and every other header,
and the original goes to Trash unless `keep_original` is set. Only the copy in
the mailbox changes: whoever already received the message keeps the original.

### Resources and prompts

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

### Tools per connector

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

### Calendars (CalDAV)

| Tool                | Description                                                      |
| ------------------- | ---------------------------------------------------------------- |
| `list_calendars`    | List an account's calendars and whether they are writable        |
| `list_events`       | Events in a time window, earliest first                          |
| `search_events`     | Events matching text in title, location, notes or attendees      |
| `search_calendars`  | Every event and task of the indexed accounts, any date, by words or meaning |
| `get_event`         | One event in full, with its attendees and their answers          |
| `find_free_time`    | Gaps with nothing booked, within working hours                   |
| `create_event`      | Create an event, with attendees, recurrence and all-day support  |
| `update_event`      | Change only the fields you pass, on a conditional write          |
| `delete_event`      | Delete an event                                                  |
| `respond_to_event`  | Answer an invitation: accept, decline or tentative               |

Writes are conditional: an event is re-read before being changed and the `PUT`
carries the `ETag` it was read with, so a change someone made meanwhile is
reported instead of being silently overwritten. Updates keep the properties the
agent knows nothing about (alarms, scheduling state, custom fields) rather than
rewriting the event from scratch, and keep the whole resource: the modified
occurrences of a recurring event and its timezone definitions are written back
untouched. A calendar account can also be attached **read-only**.

Recurring events are expanded for reading, so a daily meeting appears (and is
busy for `find_free_time`) on every day of the window, with moved and cancelled
occurrences applied. For an all-day event, `end` is the last day, inclusive.

Times are forgiving on input: `2026-09-24T10:00`, `2026-09-24`, `today`,
`tomorrow`, `+7d`. A time written without an offset is read in the calendar
account's own timezone, which is set per account. A time with an offset
(`2026-12-09T10:00-05:00`) is converted to that timezone before it is saved.

Times are shown in the account's timezone. An event set in another zone shows
both: `2026-12-09 16:00 to 16:30, Europe/Paris time (set as 2026-12-09 10:00
to 10:30 in America/New_York)`. An event with no zone at all (a floating time)
is said to be one. The organizer and the attendees are shown by name and
address, never by the server path some calendars (iCloud) use for them.

### Calendar index

CalDAV has no full-text search, so `search_events` reads a window of dates and
filters it. Tick **Index events and tasks** on a calendar account (off by
default) and the gateway keeps its own index of every event and task of every
calendar and task list, whatever their dates: `search_calendars` searches the
titles, places, categories, organizer, attendees and notes at once, case and
accents ignored. Tick **Natural-language search** and it also finds them by what
they are about, with the model of the mail's search by meaning (see below).

The index is a file encrypted like the mail's index (SQLCipher, under a key
derived from the store's key: `calendar_index.db` next to the store), so a
restart reads neither the entries nor their vectors again. Each change is
written as it is made; an account that leaves the index takes its entries out
of the file at once; a file the key cannot open is set aside and the index is
read again from the CalDAV server. It is brought up to date every
`MAIL_INDEX_INTERVAL` seconds (900 by default), right after the agent changes
an event or a task, and right after the calendar account is changed. A round
lists the entries of each calendar with their ETags (`PROPFIND`, depth 1) and
reads only the new and changed ones, 100 at a time (`calendar-multiget`, or
one `GET` each on a server that lacks it).

### Tasks (CalDAV)

| Tool                | Description                                                      |
| ------------------- | ---------------------------------------------------------------- |
| `list_tasks`        | Open (or done) tasks of a list, or of every list, soonest due first |
| `get_task`          | One task in full, with its notes                                 |
| `create_task`       | Add a task: due day or time, start, priority, notes, repeat rule |
| `update_task`       | Change only the fields you pass, on a conditional write          |
| `complete_task`     | Tick a task off, or open it again                                |
| `delete_task`       | Delete a task (`dry_run` shows which one)                        |

Tasks are the `VTODO` entries of the calendar accounts: a task list is a CalDAV
collection whose `supported-calendar-component-set` takes `VTODO` (Nextcloud
Tasks, Thunderbird, Radicale, DAVx⁵ with an Android task app). Without
a name, the tools use the account's **default task list** (set on the calendar
form, which lists the task lists the server has), else the first list that
holds only tasks. A read-only calendar account cannot change tasks either.

A due date given as a day (`2026-12-15`, `tomorrow`, `+3d`) stays a day, as task
apps write it; one with a time stays a time. Priorities are `high` (1), `medium`
(5), `low` (9) or a number from 1 to 9 (RFC 5545). Completing a repeating task
completes this occurrence: its dates move to the next one and it stays open;
once its rule has no next occurrence, it is completed for good. Changes keep
what the agent does not know about (alarms, categories, sub-task links).

### Contacts (CardDAV)

| Tool                | Description                                                      |
| ------------------- | ---------------------------------------------------------------- |
| `search_contacts`   | Find people by name, email, phone, company or city, in every address book |
| `get_contact`       | One person in full: addresses, numbers, birthday, notes          |

Attach an address book account to a connector with **Add an address book**: the
CardDAV server is known for iCloud (`contacts.icloud.com`) and Fastmail; for
Infomaniak, use `https://sync.infomaniak.com` with the username shown on
config.infomaniak.com. As for calendars, *Same password as …* reuses the
password of the connector's default mailbox. Discovery follows RFC 6764
(`/.well-known/carddav`, principal, `addressbook-home-set`).

The search runs in the gateway, not on the server, because CardDAV servers do
not agree on what `addressbook-query` can filter: every card is read once with
`addressbook-multiget` and kept in memory, then only the cards whose ETag
changed are read again, and an address book whose CTag did not move is not
listed again at all. Case and accents are ignored, all the words must match,
and a phone number matches whatever its format (the last nine digits are
compared). Photos are not kept. The agent can find and read contacts, never
change them; a card's note is shown as untrusted text, since shared and
imported cards are written by others.

### News feeds (FreshRSS)

| Tool              | Description                                                         |
| ----------------- | ------------------------------------------------------------------- |
| `list_feeds`      | The feeds, by category, with their unread counts                    |
| `list_articles`   | Articles of everything, one feed or one category: unread (default), all, read or starred, newest first, page by page |
| `search_articles` | Words in the title, text, feed, author or labels: every article from the gateway's index (by meaning too where it is on), else the newest articles |
| `get_article`     | One article in full, as text, with its link (from its page where the feed gives an excerpt and **Full articles** is on) |
| `mark_articles`   | Read or unread, starred or not (not on a read-only account)         |
| `mark_all_read`   | A feed, a category or everything, with `dry_run` (not on a read-only account) |
| `subscribe_feed`  | Subscribe to a feed (or to the feed a site's page names), in a category, under a name, with `dry_run` (not on a read-only account) |

Attach a FreshRSS account with **Add FreshRSS**: the address of FreshRSS (the
API path is added), the username and the **API password**, set in FreshRSS
under Settings, Profile, API management, once an administrator has allowed API
access (Settings, Authentication). The gateway speaks FreshRSS's [Google Reader
compatible API](https://freshrss.github.io/FreshRSS/en/developers/06_GoogleReader_API.html)
(`/api/greader.php`): the API password is exchanged for a token once, and the
token signs every request. Redirects are not followed, so a sign-in page in
front of FreshRSS (a reverse proxy with its own sign-in) must leave
`/api/greader.php` open. The account is read-only by default: the agent lists
and reads articles; marking them, and subscribing to a feed, take the switch
turned off. `subscribe_feed` uses `subscription/quickadd` (FreshRSS fetches
the address itself, and finds the feed a site's page names), then
`subscription/edit` for the category (made when missing) and the name; a feed
already there is said so and left alone. The API has no
search, so `search_articles` reads the newest articles (1000 by default, 5000
at most) and keeps those holding every word, case and accents ignored, unless
the account is indexed (below). Reading an article does not mark it read. Its text is shown as untrusted text: feeds
are written by others. FreshRSS follows the network rule of the mail and
calendar servers (no private address in multi-user mode unless
`MAIL_ALLOW_PRIVATE_TARGETS=1`).

**Article indexing.** With **Index the articles** on, the gateway keeps its own
index of every article FreshRSS keeps (title, feed, author, labels, link,
date, read and starred, and the text, 100,000 characters at most), and
`search_articles` answers from it, best first, whatever the age of the
article. It lives in a SQLite FTS5 database on disk, `feed_index.db` next to
the store, encrypted page by page by SQLCipher under a key derived from the
store's key, like the other indexes. The first round reads every article; then,
every `MAIL_INDEX_INTERVAL` (15 minutes by default) and right after the agent
marks articles, a round reads the articles FreshRSS added or changed since the
last one (`ot`), drops those FreshRSS purged (the ids of
`stream/items/ids` compared with those of the index) and reads the states again
(the ids of the unread and starred articles). An article read again unchanged
keeps its vector. **Natural-language search** adds the vectors of the model of
the mail (computed on the server, newest articles first), and the search by
meaning fused with the words. Turning the index off deletes the account's
articles from the file. The state of the index is on the account's row
(**Indexed**), in **Administration, Article indexing** and on the tasks page.

**Full articles.** Many feeds give an excerpt: the first lines, then "…" or
"Read more". With **Full articles** on (off by default), `get_article` reads
the article's page instead, when the feed's text looks cut:

- always when it is empty, ends with an ellipsis or a "Read more", "Lire la
  suite", "Weiterlesen"... (several languages), ends with a link to the
  article itself, or holds fewer than 60 words;
- when it holds fewer than 400 words, unless the last three articles of that
  feed read this way were whole already (the feed is then left alone for a
  week), or its last three pages could not be read (for a day);
- never when it holds 400 words or more and does not end as above.

The page's text wins only when it is clearly longer and is the same article
(the start of the feed's text, or its title, is on the page), so a paywall,
a cookie wall or a page of comments leaves the feed's text in place; the
answer says where the text comes from. The page is fetched like an
unsubscribe link: public addresses only (whatever `MAIL_ALLOW_PRIVATE_TARGETS`
says), each redirect checked the same way (5 at most), 3 MB at most, HTML only,
no cookie kept. Its article is found by
[trafilatura](https://github.com/adbar/trafilatura) (Apache 2.0) in the
sandboxed reader of the attachments (no network, no file, CPU and memory
limits), and the result is kept in memory for 6 hours. The index keeps the
feed's text. FreshRSS can also fetch whole articles itself, per feed
(Subscription management, the feed, Content retrieval, **Article CSS selector on
original website**): the feed's text is then whole, and the gateway reads no
page.

### File shares (SMB and WebDAV)

| Tool                | Description                                                      |
| ------------------- | ---------------------------------------------------------------- |
| `list_files`        | List a folder of a share: folders, then files, with sizes and dates; `pattern` (`*.pdf`), paging |
| `find_files`        | Find files and folders by name, from a folder down: words (case and accents aside) or a pattern |
| `search_files`      | Search the names, folders and text of every file of the indexed shares at once, from the gateway's index; by meaning too where it is on; `path` to stay under a folder |
| `get_file`          | Read one file, as `get_attachment` reads an attachment: pictures as pictures, PDF and office files as their text, text inline, anything else base64; same ceiling |
| `save_attachment`   | Save an attachment of a message in a share, straight from the mail server; never replaces a file; `dry_run` |
| `put_file`          | Save a file (text, or base64): a new one, or in place of a file with `replace`; `dry_run` |
| `make_folder`       | Create a folder and the missing folders above it; `dry_run`      |
| `move_file`         | Rename or move a file or a folder inside the share, never over anything there; `dry_run` |
| `delete_file`       | Delete one file, link or empty folder, for good; `dry_run`       |

The gateway is a client: it signs in to a share and never serves files
itself. Two protocols, the same tools:

- **SMB**: a share that a Samba server, a NAS, a Mac or a Windows machine
  serves. Attach it with **Add a share**, **SMB**: the server (from the list
  below), the share's name, and the account.
- **WebDAV**: a folder of Nextcloud, ownCloud, a NAS or any WebDAV server, over
  HTTPS. **Add a share**, **WebDAV**: the folder's address and the account.
  For Nextcloud the address is `https://<server>/remote.php/dav/files/<user>/`
  (Files settings, WebDAV), with an app password ([Nextcloud
  documentation](https://docs.nextcloud.com/server/stable/user_manual/en/files/access_webdav.html)).

Either way, a folder inside it if the agent should see only that folder. A share is **Read only** by default: the agent finds
and reads files, and never saves one. Turned off, the agent may also save,
replace, create folders, move and delete there.

**Exclusions** (under **Rights**): what the gateway never indexes and never
shows the agent, whatever the tool (listing, search, reading, attaching to a
message, saving, moving, deleting). One pattern a line, with `*` and `?`,
case and accents aside: without `/`, a file or folder name anywhere in the
share (`.*`, `*.kdbx`); with `/`, a path from the share's folder
(`Documents/Taxes`). A folder excluded takes everything under it. A new share
starts with hidden files and folders (`.ssh`, `.aws`, `.env`, shell
histories...), SSH private keys (`id_rsa*`, `id_ed25519*`...), `*.pem`,
`*.p12`, `*.pfx` and `*.kdbx`; a share saved before the list existed gets
the same. A folder that holds a file named `.nommg` (empty: `touch .nommg`)
is excluded too, with everything under it, whatever the list says; the
gateway checks for it at most every minute, and the index follows a marker
that an SMB server reports within seconds, otherwise at its next round.

SMB has no trash (Nextcloud keeps deleted files in its own), so the writing
tools are careful: `save_attachment` and
`move_file` never replace anything; `put_file` replaces a file only with
`replace=true`, and writes the new content beside it first, then swaps the
two in one step, so a lost connection leaves the old file whole; `delete_file`
deletes one file, one link (never what it points to) or one empty folder, and
never a folder with something in it (WebDAV deletes a folder with everything
in it, so the gateway lists it first). All of them take `dry_run`.

A file of a share can go out as an attachment: `send_message`,
`reply_message`, `save_draft`, `edit_message` and `update_draft` take
`{"share": "Docs", "path": "Invoices/2026/march.pdf"}` among their
attachments, and the gateway reads the file itself, so it does not pass
through the agent. Before reading it, the gateway compares its size with the
largest message the mail server takes (its `SIZE`, RFC 1870), and refuses a
file the server would refuse anyway. The confirmation shown before sending
covers the file's content.

For SMB, the administrator lists the file servers users may open, by name or
address, in `MAIL_SMB_HOSTS` (commas or spaces between them). With no list,
the form offers WebDAV alone. The gateway connects to those servers alone,
whatever their addresses, and `MAIL_ALLOW_PRIVATE_TARGETS` stays off: a file
server sits on the local network, where that switch would open every other
address too. Microsoft advises blocking SMB (TCP 445) to and from the
Internet; list servers of your own network only.

The connection is SMB 3 and encrypted, signed in with NTLM
([smbprotocol](https://github.com/jborean93/smbprotocol), MIT): a server that
cannot encrypt is refused rather than read in the clear. Paths are names
inside the share's folder, `/` between them; `..`, a stream (`name:stream`) or
a character SMB forbids is refused before anything reaches the server. A link
is listed, never followed or read, and a DFS referral to another server is
refused. The folder is a boundary the gateway keeps, not the server: for a
hard one, give the gateway an account that can open only that folder (with
Samba, `valid users` and `read only` on the share).

WebDAV follows the rule of the mail and calendar servers: in multi-user mode,
no private or local address unless `MAIL_ALLOW_PRIVATE_TARGETS` allows it,
the name resolved once and the connection made to the address checked.
Redirects are not followed, so the password goes only to the address typed.
The requests are those of RFC 4918: `PROPFIND`, `GET` with a range, `PUT`
with `If-None-Match: *` (never over a file), `MOVE` with `Overwrite: F`,
`MKCOL`, `DELETE`.

### File index

`find_files` walks the folders on every call and matches names only. Tick
**Index this share** in the **File indexing** part of a share's settings (off
by default) and the gateway keeps its own index of every file of the share:
its name, its folders, and the text of text, PDF, Word, Excel, PowerPoint and
OpenDocument files, read by the confined reader of the attachments (see
[Security](#security)). `search_files` searches all of it at once, case and
accents ignored. **OCR** reads pictures and scanned PDF pages too; **Natural-
language search** also finds files by what they are about, with the model of
the mail's search by meaning. A file larger than `MAIL_ATTACHMENT_MAX_BYTES`,
or of another kind (an archive, a video), is found by its name and folders
only.

The index is not held in memory: a share holds far more than a mailbox. It is
a SQLite database on disk, `file_index.db` next to the store, encrypted page
by page by [SQLCipher](https://www.zetetic.net/sqlcipher/) (AES-256 with an
HMAC per page; its write-ahead log too) under a key derived from the store's
key, like the sealed files. Memory holds an 8 MB page cache, whatever the
size of the shares, and a search by meaning reads the vectors by chunks. A
database the key cannot open is set aside (`file_index.db.unreadable`) and
the shares are read again; when no share is indexed any more, the file is
deleted.

It is brought up to date every hour, right after the agent writes a file
through the gateway, and right after the share is changed. A round lists
every folder (links are never entered; hidden folders, recycle bins and
snapshots are left out) and compares each file's size and date with the
index. A new file with the name, size and date of exactly one file already
read (moved or copied there) takes its text and vector without being read;
the other new and changed files are read, newest first, a few at a time so
that the other shares get their turn. A folder that cannot be listed
keeps what the index holds of it. A file or folder the agent moves or
deletes with `move_file` or `delete_file` is followed in the index at once,
without a round. `search_files` checks that each file it found is still in
the share: one that is gone leaves the answer and the index (a share that
cannot be reached keeps its results).

An SMB share is also watched: the gateway keeps a connection of its own to
the server and asks it to tell every change under the share's folder (SMB2
`CHANGE_NOTIFY`, the whole tree). A file created, changed, moved or deleted by
another SMB client is in the index about two seconds later, without a round;
a folder moved keeps the text of its files. Samba tells only the changes
made through SMB, and those made on its own disk in the share's top folder:
a file written straight to the server's disk in a subfolder (by another
program of the server) waits for the round of the hour. A watch lost (the
server restarted, the network) is opened again, and the share listed again.
WebDAV has no such notifications: its shares wait for their round.

The round shows on the **Tasks** page, and
each share's figures in the administration's **File indexing** section.

### Mailing lists

| Tool                 | Description                                                    |
| -------------------- | -------------------------------------------------------------- |
| `list_subscriptions` | The lists and newsletters that sent the most, unread counts, how to leave each |
| `unsubscribe`        | Leave a list in one call, from one of its messages; `dry_run`  |

`list_subscriptions` reads only header fields (From, List-Id, List-Unsubscribe,
List-Unsubscribe-Post, Precedence, Message-ID) of what arrived over the last
30 days, or as many days as asked: the inbox, archives and the person's own folders, not
Junk, Trash, Sent or Drafts. Bulk mail (List-Unsubscribe, List-Id or
`Precedence: bulk`) is grouped by List-Id, else by sender, and the lists that
sent the most come first, with how many of their messages are still unread
and the latest one's UID and folder. A message under two Gmail labels counts
once. Nothing is marked read.

`unsubscribe` follows the message's `List-Unsubscribe` (RFC 2369):

- **one click** (RFC 8058) when the sender offers it: one POST of
  `List-Unsubscribe=One-Click` to its HTTPS address, without cookie or login,
  redirects not followed;
- else **by email** to its `mailto:` address, sent from the mailbox like any
  message, so the sending rules (connector, drafts only, allowed recipients,
  limits) apply and a copy goes to Sent;
- a sender that only gives a **web page** gets its link back, for the person
  to open: the gateway does not fill in forms.

`method="email"` or `"one_click"` picks one, for instance after a one-click
request failed. Messages in Junk are refused (answering spam confirms the
address), and so is a message whose DKIM signature the receiving server
recorded as anything but `pass` in its `Authentication-Results`, since its
unsubscribe address may be a forger's. A read-only mailbox cannot unsubscribe.

### Filters on the mail server (Sieve)

| Tool             | Description                                                      |
| ---------------- | ---------------------------------------------------------------- |
| `list_filters`   | The filter scripts on the server, which one runs, its extensions |
| `get_filter`     | Read a script (the active one by default)                        |
| `set_filter`     | Write a whole script, checked by the server first; `dry_run`     |
| `delete_filter`  | Delete a script that is not active; `dry_run`                    |

Tick **Sieve filters** in a mailbox's
settings to use them. The gateway reaches the server's ManageSieve service
(RFC 5804, port 4190, STARTTLS or SSL/TLS, never in clear) with the mailbox's
password; the server is the IMAP server unless another one is given. Dovecot
and the services built on it speak ManageSieve; iCloud and Gmail do not, and
a mailbox that signs in with OAuth cannot use it. *Test connection* checks it.
The mailbox's **Filters** page, from its row on Connectors or its statistics,
shows every script as it is on the server, which one runs and the extensions
the server knows. **Edit** opens a script in the rules form (see
[Rules as a form](#rules-as-a-form)); **Create a script** starts one when the
server has none, and can make it the active script. The server checks the
script before it is saved, the same rules as for the agent apply (no new
rule that sends mail away or destroys it), and a mailbox connected *Read
only* shows the scripts without these buttons.

A filter runs on every message that arrives, without anyone looking, so the
agent may sort, file, copy and flag, but not write rules that send mail away
or destroy it: `redirect`, `vacation`, `notify`, `report`, `reject`,
`ereject`, `discard`, and Dovecot's `pipe`, `filter` and `execute`. Such rules
that the script on the server already holds may stay, if they come back
exactly as they were, conditions included, and use no variables; that is
what lets the agent add a rule to a script that also holds the owner's
automatic reply. The server checks every script (`CHECKSCRIPT`) before it is
saved, and `set_filter` returns the previous version. The size of a script is
the server's to limit (`QUOTA/MAXSIZE`, RFC 5804; 1 MiB by default in Dovecot):
its refusal is passed on as it is. Only one script runs at
a time: activating another one stops the one that ran, and the tool says so.
With *Read only*, the agent can read the filters but not change them.

### Rules in the gateway (Sieve, on any mail service)

| Tool        | Description                                                        |
| ----------- | ------------------------------------------------------------------ |
| `get_rules` | The rules, how the gateway watches the inbox, what they did lately |
| `set_rules` | Replace the rules; `dry_run` tries them on the whole inbox         |

Many services give a client no filters to write (iCloud, Gmail, and every
server without ManageSieve). Tick **Gateway rules** in a
mailbox's settings and the gateway sorts the mail itself: it watches the
inbox, reads each new message's header (without marking it read), runs the
rules and carries out what they decide with IMAP. You write the rules on the
mailbox's **Filters** page (with a button to try them on the whole inbox
first: it runs in the background, the page shows how far it has read, then
the messages the rules would act on), or the agent writes them with `set_rules`.

- **When**: with IMAP IDLE, on a second connection to the server, the gateway
  hears of new mail the moment it arrives; a server without IDLE is asked at
  the mailbox's own pace, from every minute when its mail usually pours in to
  every hour when it does not (every two minutes until a few days of history
  are known). The last message the rules saw is kept per mailbox, so
  mail that arrives while the gateway is stopped is sorted when it starts
  again, and no message is sorted twice. Rules apply to mail that arrives
  after they are saved, never to mail already in the inbox; rules turned off
  and on again start from the mail that arrives then.
- **The language** is Sieve (RFC 5228), so the rules also read as Sieve
  anywhere else, limited to what IMAP can do: `fileinto` (with `:copy` to keep
  the message in the inbox too, `:create` to make the folder, `:flags`),
  `keep`, `stop`, `addflag`, `setflag`, `removeflag`; tests `header`,
  `address` (`:all`, `:localpart`, `:domain`), `exists`, `size`, `allof`,
  `anyof`, `not`, `true`, `false`, `mailboxexists`, with `:is`, `:contains` or
  `:matches` and the comparators `i;ascii-casemap`, `i;octet` and
  `i;unicode-casemap`. Rules that forward, answer, bounce or delete for good
  (`redirect`, `vacation`, `reject`, `discard`, `\Deleted`...) are refused,
  and so are `envelope` and `body` tests: the gateway sees mail once it is
  delivered, and reads only its header. A refused script says why, with the
  line.
- **Limits**: the rules see the inbox only (mail a server filter already put
  elsewhere is not sorted again), they sort a message moments after it
  arrives rather than before any other client sees it, and a mailbox
  connected *Read only* cannot have them. A rule naming a folder that does
  not exist leaves the message in the inbox, and the Filters page says so.

### Rules as a form

The Filters page shows the rules in the gateway, and a server script opened
with **Edit**, as a form rather than as Sieve: one card per rule, with its
name, the comment above it, its conditions (all of them, any of them, or
every message), its actions, whether the rules below still run on the
message, and its *Else if* and *Otherwise* branches. A condition reads the
sender, the recipients (To, Cc or either), the subject, the mailing list
(`List-Id`), other headers by their names (separated by commas), or the
size; it compares with *contains*, *is*, *starts with*, *ends with*,
*matches* (with `*` and `?`), their opposites, *has the domain* on an
address, *is present* or *is absent* on a header, *is over* or *is under* on
the size. A condition can hold several values, one box each: one of them is
enough. On the sender and the recipients, *contains* and *matches* read the
name and the address; the other comparisons read the address alone. An
action moves or copies the message to a folder (the mailbox's folders are
offered), marks it read, flags it, adds a tag or keeps it in the inbox.
Buttons add, remove and move rules, branches, conditions, values and
actions; they need scripting in the browser, and without it **Edit as Sieve
text** still works.

The form writes ordinary Sieve, readable by any other client, and reads back
any script, every command a card: an `if` with its `elsif` and `else`, or
commands that run on every message. A test or a command the form does not
know (`vacation`, `redirect`, a nested `if`, `:comparator`...) stays as Sieve
text, in its place in its card, and can still be changed there; *Sieve test*
and *Sieve command* add new ones. A card is shown only if writing it again
gives the same tests and actions, so opening a script and saving it never
changes what it does; one that would not stays whole as Sieve text. Comments
are kept (those inside a rule move above it); a rule's name is written as
Roundcube writes it, `# rule:[Name]`, so both read the same names.
**Edit as Sieve text** and **Open in the form** switch between the two.

### Blocklists

The **Blocklists** part of a mailbox's Filters page checks each new message of
the inbox against community lists of fraudulent domains, much as a DNS filter
does for web pages. Each list is turned on per mailbox. The page shows them by
category (Phishing, Scams, Gambling, Throwaway addresses); a category only groups the lists, and
a message caught does the same whatever its list:

| List | What it holds | Checked against | Licence |
| ---- | ------------- | --------------- | ------- |
| [Phishing Army](https://phishing.army/) | Phishing host names from PhishTank, OpenPhish, CERT Polska and others, shared platforms never listed whole (about 150,000) | sender and links | free, under the terms of its sources |
| [HaGeZi Threat Intelligence Feeds](https://github.com/hagezi/dns-blocklists#tifmedium), medium version | Domains used for phishing, malware and scams (about 260,000) | sender and links | GPL-3.0 |
| [Phishing.Database](https://github.com/Phishing-Database/Phishing.Database) | Domains used for phishing, still active (about 390,000) | sender and links | MIT |
| [OpenPhish](https://openphish.com/) community feed | Phishing links of the last days, updated every 12 hours | sender and links | free for non-commercial use |
| [HaGeZi Fake](https://github.com/hagezi/dns-blocklists#fake) | Fake shops and streaming sites, rip-offs, subscription traps (about 10,000) | sender and links | GPL-3.0 |
| [HaGeZi Gambling](https://github.com/hagezi/dns-blocklists#gamblingmedium), medium version | Gambling sites found on the lists of most visited sites (about 117,000) | sender and links | GPL-3.0 |
| [disposable-email-domains](https://github.com/disposable-email-domains/disposable-email-domains) | Throwaway address services (about 10,000) | sender only | CC0 |

- **What is checked**: the domains of `From`, `Sender` and `Reply-To`, and
  those of the links in the text and HTML parts (the first 512 KiB of the
  message, 500 links at most). A domain on a list also catches its
  subdomains. Hosts that anyone can publish on (`docs.google.com`,
  `firebasestorage.googleapis.com`, `pastebin.com`, IPFS gateways...) are
  never caught by their domain alone; a link list still catches the exact
  link on them. **Ignored domains** exempts domains of your own.
- **What it does**: by default the message moves to Junk, with the
  `$Junk` keyword, and `$Phishing` (the IANA keyword for likely phishing)
  when a phishing list caught it. With **Leave in the inbox**,
  the rules in the gateway decide: they read which list caught the message
  in an added header, `X-Gateway-Blocklist: phishing-database`, for example
  `if header :is "X-Gateway-Blocklist" "openphish" { fileinto "Suspect"; }`.
  A header of that name already in the message is dropped first, so a sender
  cannot forge it. The mail server never sees that header: it exists only
  while the gateway's rules run. The Filters page lists what was caught lately.
- **Mail already there**: the lists check new mail as it arrives. **Scan the
  inbox** reads all the mail already in it, newest first, without marking it
  read, in the background, with a progress bar, and lists what
  the lists caught, each ticked. Nothing moves until **Move to Junk**: untick a message to keep it. Moved messages get the
  same keywords as new mail caught by the lists.
- **Scan from the index**: for a mailbox with the full-text index, the index
  keeps what the lists look at in each message of the inbox: the domains of
  the sender (From, Sender, Reply-To), the hosts of the links, and on shared
  hosts the links themselves (a few hundred bytes per message, sealed with
  the index). The scan reads that and asks the server only for the messages
  the index does not hold yet, instead of downloading the whole inbox. The links
  are read in the first 256 KiB of each message, as the index reads it (512
  KiB for a message read from the server). The inbox indexed before this
  release is read once more, in the background, at the pace of the index.
  On Gmail the index reads All Mail, not the inbox: the scan reads the server.
- **Downloads**: a list is downloaded the first time a mailbox turns it on,
  then once a day (with `If-None-Match`, so an unchanged list costs one
  request). A failed download keeps the last copy in use and says so on the
  page. The lists live in `blocklists/` beside the store (`/data/blocklists`
  in the compose file, or `MAIL_BLOCKLISTS_DIR`), and in memory once a mailbox
  uses them (about 100 MB for Phishing.Database; the other lists are smaller).
- **Limits**: like the rules, the lists see the inbox only, a few moments
  after a message arrives, and a mailbox connected *Read only* cannot use
  them. The lists are written by their projects, not by the gateway: a
  legitimate domain can appear on one, and Junk is the place to look for a
  message that went missing.

### Full-text index

`search_messages` asks the mail server, one folder at a time, and IMAP SEARCH is
only as good as each provider makes it: some do not fold accents, some do not
search bodies, some read every message again for each query. Tick **Index this
mailbox** on a mailbox (off by default) and the gateway keeps its own index of
it, which `search_fulltext` searches: every folder at once, case and accents
ignored, ranked by relevance, with an excerpt of the text around the match.

- **What is indexed**: for every message, the subject, the addresses, the
  attachment names and up to 20,000 characters of text. Only the first 256 KiB
  of each message is fetched, read-only, so attachments mostly stay on the
  server and nothing is marked read. On Gmail, "All Mail" is indexed with Trash
  and Spam, since it already holds every other message once.
- **Trash and Junk, apart**: they are indexed with their role, including the
  folders a mailbox names as its Trash and Junk. `search_fulltext` leaves them
  out unless its `folder` names one; `search_trash` and `search_spam` search
  them (or list their newest messages), across every indexed mailbox. Results
  from Junk come with a warning that their senders may be forged and their
  links and attachments malicious, and the files attached to spam are never
  read, even with the option below: only their names are indexed. The charts of
  the mailbox page (arrivals, sizes, dates) leave Trash and Junk out.
- **Attachments, if you want them**: a second option, **Index attachments
  too**, adds up to 50,000 characters per message read from the attached files.
  Only an allow-list is read: text files (plain text, CSV, Markdown, HTML,
  calendars, contact cards, JSON, XML), PDF with a text layer, Word, Excel and
  PowerPoint (`.docx`, `.xlsx`, `.pptx`) and OpenDocument files, up to 10 MB
  each and ten per message. Without OCR (below), scans and pictures give
  nothing; legacy `.doc`/`.xls`/`.ppt` files are not read either. Encrypted files (PDF
  with an `/Encrypt` dictionary, encrypted Office or OpenDocument files, PGP
  and S/MIME) are skipped, and programs, scripts and documents with macros are
  refused by name, declared type and first bytes. In a large message,
  `BODYSTRUCTURE` says where those files are and only they are fetched.
  Changing the option reads the mailbox again. Files are read one at a time by
  default; `MAIL_INDEX_WORKERS` (1 to 16) sets how many are read at once, each
  in its own reader process with its own limits (see Security), so the worst
  case is that many times 1 GiB.
- **Scans and pictures, if you want them**: a third option, **Read scans and
  pictures too (OCR)**, reads attached PNG, JPEG and TIFF pictures of 20 KB or
  more (smaller ones are logos and icons; a TIFF gives its first page) and the
  first 5 pages of a PDF that carry no text (fewer than 20 characters), drawn
  at 300 dpi. [Tesseract](https://github.com/tesseract-ocr/tesseract) 5
  (Apache 2.0) reads them in French and English, on this server, through its
  library: the image carries `libtesseract5` and the `tesseract-ocr-fra` and
  `tesseract-ocr-eng` models from Debian (about 50 MB), and
  [pypdfium2](https://github.com/pypdfium2-team/pypdfium2) (Apache 2.0, BSD)
  draws the PDF pages. Tesseract picks its instructions when it starts (AVX2,
  else AVX and SSE), and every image build reads a picture and a scanned page
  on an emulated processor without AVX2. It costs far more than reading a
  text layer: on GitHub's runners, half a page of text took 0.3 s, and an
  older processor takes longer. Each file is read in its own reader process,
  like the other files, with 90 s of CPU and 120 s in all. Changing the option
  reads the mailbox again, but the vectors of the search by meaning are kept,
  since they do not read the files.
- **Where it lives**: in a SQLite FTS5 file encrypted page by page by
  SQLCipher 4 (AES-256, an HMAC-SHA512 per page), under a key derived with HKDF
  from the store's key, which lives off the data volume. No page reaches the
  disk in clear, the write-ahead log included, and sorts stay in memory. The
  file is `MAIL_INDEX_PATH` (`/data/mail_index.db` in the compose file; a name
  ending in `.enc`, as in the compose files of older releases, gives the same
  name ending in `.db`).
- **What it costs**: disk, about twice the text it holds (a few hundred MB for
  tens of thousands of messages); in memory, a cache of 32 MB of pages and the
  vectors of the search by meaning (384 bytes a message). Each change is
  written as it is made, so a restart, even an abrupt one, loses at most the
  last commits. The file also keeps which folders were read in full and their
  `STATUS` then: after a restart, only the folders that changed are listed
  again. Releases before this one held the index in memory with a sealed
  snapshot (`mail_index.enc`): it is copied into the file at the first start,
  then deleted.
- **Stopping in time**: Docker kills a container 10 seconds after asking it to
  stop. The gateway answers the requests that wait for news (the live
  activity page) at once, gives the other open requests 3 seconds, then
  closes the indexes and writes the counts before it closes its connections. A round cut short gets 3 seconds to end.
- **How it stays current**: the inbox is watched with IMAP IDLE, on a
  connection of its own, so new mail is indexed the moment the server
  announces it. Every folder is also looked at, each mailbox at its own pace:
  the gateway notes when its mail arrived over the last four weeks, and looks
  every minute in the half hours that usually bring fifteen messages or more,
  every fifteen minutes for one an hour, every hour when nothing comes (and
  sooner during a burst, or just before the usual rush). Until a mailbox has
  three days and ten messages of history, and for a server without IDLE, the
  pace is `MAIL_INDEX_INTERVAL` seconds (900 by default). A look costs one
  STATUS per folder: only a folder whose next UID, message count or
  UIDVALIDITY changed is listed again; its new UIDs are fetched (500 messages
  per mailbox and per round until the backlog is read), vanished UIDs are
  dropped, a new UIDVALIDITY re-reads it. Adding, changing or removing a
  mailbox brings the index up to date at once.
- **Turning it off** deletes that mailbox's mail from the file at once
  (deleted pages are overwritten; the file is made again when no mailbox is
  indexed). A file the key cannot open is set aside (`mail_index.db.unreadable`)
  and the index is rebuilt from the mail servers: it is a cache, so it can be
  left out of backups.

The connectors page shows, under each indexed mailbox, how many messages the
index holds, what is left to read, when it last ran and its pace at this time
of day. The pace follows the gateway's time zone (`TZ`), and only arrival times
are kept for it, in memory.

### Search by meaning

`search_fulltext` finds the words of a query. Tick **Natural-language search** on
an indexed mailbox (off by default) and `search_semantic` also finds messages
by what they are about, whatever their words: "facture EDF à payer" finds
"Votre facture d'électricité de novembre est disponible", "réunion des
copropriétaires" a reminder of the co-owners' general meeting.

Write the query in the language of the messages you are looking for. Across
languages the model is weaker: among 14 test messages, "retard d'avion" put a
French message about a late train first and "Your flight has been delayed"
fourth, where "flight delayed" put it first.

- **The model**: [multilingual-e5-small](https://huggingface.co/intfloat/multilingual-e5-small)
  (MIT licence, multilingual, French included), in the ONNX conversion
  [quantized to 8 bits by Xenova](https://huggingface.co/Xenova/multilingual-e5-small)
  (118 MB), run with ONNX Runtime on the processor: no GPU, no service
  outside, nothing sent anywhere. The image carries it, fetched at build time at
  a pinned commit and checked against its SHA-256; `MAIL_SEMANTIC_MODEL`
  (`/opt/mail-mcp/model`) points elsewhere if you build your own.
- **What it reads**: for each message, the first 256 tokens of its subject and
  text, turned into one vector of 384
  numbers stored one byte each, in the full-text index and sealed with it.
  Trash and Junk are left out. A search compares the query with every vector
  of the mailboxes asked, then fuses that ranking with the words' ranking
  (reciprocal rank fusion), so a message both close in meaning and holding
  the words comes first.
- **Where it runs**: in a child process of its own (`python -m
  mail_mcp.semantic --serve`), at low priority (nice 10), on
  `MAIL_SEMANTIC_THREADS` threads (2 by default, 1 to 16). The gateway never
  loads the model itself: if that process crashes, for example on a processor
  that lacks an instruction the engine needs, only the search by meaning stops,
  and the admin page and the connectors page say why. It starts again an hour
  later, except after an illegal instruction.
- **How long it takes**: the vectors are computed in the background, newest
  messages first, as the full-text index reads them, so new mail goes to the
  front of the queue. The connectors page and `search_semantic` itself say how
  much of each mailbox is covered so far. Turning the option off drops the
  vectors; a new model computes them all again.
- **Older processors**: every image build runs the model on an emulated AMD
  Piledriver (QEMU's `Opteron_G5`: AVX, no AVX2) and checks its answers, so a
  home server of that age keeps working.

## Dashboard

The home page answers two questions: is everything working, and what have the
agents been doing? It has three views, as tabs at the top.

- **Overview** opens on a one-line verdict: *Everything is working.*, a
  connector that is not finished, or a server that does not answer (see
  Server checks below), which then gets a tile of its own with its address, the
  reason and since when. A failed tool call never changes the verdict: a wrong
  argument is not an outage, and failures stay in the activity log. Then four
  tiles (calls in the last 24 hours against the day before, the servers that
  answer, the median response time, the connectors). Right under them, **Mail
  activity**: the last year day by day, a week a column and a day a cell, as on
  GitHub, from the date of every message your mailboxes hold. Five shades split
  the days that have mail into fifths, so one flood does not leave the other
  days pale; each day's count is in its tooltip, and on a phone the grid scrolls,
  opening on the latest weeks. Then the calls per day, the
  most used tools (or an unfinished connector, or open sign-up), each
  connector with its fortnight as a sparkline (Working, Waiting for the agent,
  Not finished, Idle), and the latest calls. Below, **Mail**
  and **Calendars** in four figures each, and the themes of your mail (see
  below).
- **Mail** adds up every mailbox of the signed-in user, in the same sections
  as a mailbox's own page (see Statistics): Volume, Senders, Spam and
  Attachments, with one curve for all the messages they hold.
- **Calendars** adds up every calendar account the same way.
- **Articles**, once a FreshRSS account is attached, adds up every FreshRSS
  account: Feeds (and categories), Articles (and unread), Favorites, Received
  in the last 30 days; the articles day by day over a year and by month (Age);
  the busiest feeds of the last 30 days, the feeds with the most unread, the
  articles by category, the feeds that brought nothing in 30 days (Inactive
  feeds), the Read rate of each feed (its articles of the last 30 days already
  read, the least read first), its Trend (articles by week over 13 weeks, and
  the last 4 weeks against the 4 before), the Unread age (less than a day, a
  week, a month, older), the articles the agents read with `get_article`, by
  feed (Read by the agent, as far back as the activity log keeps calls), and
  the FreshRSS tools the agents called. FreshRSS's API gives the
  feeds, their unread counts and the ids of the articles of each feed
  (`stream/items/ids`): an id is the moment FreshRSS added the article, so no
  article is read. Where the account is indexed (Article indexing), the index
  adds Publication times (weekday by hour, the last 12 months), Authors,
  Themes (the words of the titles) and Excerpts (the share of each feed's
  articles whose feed text is cut, judged as for Full articles), over the last
  90 days, read in a worker thread on a second connection to the index. The
  figures are kept for an hour, sealed in
  `feed_stats.enc` next to the store, and the count is on the Tasks page
  (Article count).

The page reloads itself once a first reading is in. Charts carry no table of
numbers: each bar, cell and point gives its exact value in a tooltip.

The pages are reached from a floating bar of icons: on the left, centred, on a
computer, and at the bottom on a phone. The name of each page shows on hover.
The avatar at its end opens the account menu (Passkeys, Language, Sign out).

### Languages

The pages speak English, French, Spanish, Italian, Portuguese (Brazil and
Portugal), Breton, Arabic (right to left), Hindi, Chinese (simplified and
traditional), Japanese, Korean and Vietnamese. By default they follow the
language of the browser (its `Accept-Language` header, which follows the
system's): the first of these it prefers, English when it prefers none of
them. A browser that asks for Chinese without a script or region gets
simplified Chinese, and traditional for `zh-TW`, `zh-HK`, `zh-MO` or
`zh-Hant`; one that asks for Portuguese without a region gets the Brazilian
catalog, and the European one for `pt-PT` and the other regions. **Language** in the account menu overrides that for the
person, on every browser they sign in from; *Browser language* goes back to
the default. Numbers, percentages, months and days follow the language too.

What the agent reads (tool descriptions, results and errors, over MCP) stays in
English whatever the setting.

The texts are written in English in the code, inside `tr()` (or `trn()` when
they depend on a count), and translated in `src/mail_mcp/locales/<code>.json`,
keyed by the English text. `python -m mail_mcp.i18n` lists what a catalog
lacks or no longer needs; a test fails on the same.

Long pages (the Mail view, a mailbox's statistics, the administration page)
keep an index of their sections at the top of the window while scrolling, with
the section on screen marked. Pages further down (a mailbox form, a statistics
page, a user) show the way back up above their title: Connectors, then the
connector, for instance.

### Server checks

Every 10 minutes the gateway signs in to the servers of every attached
mailbox (IMAP, and SMTP when the agent may send), calendar account (CalDAV)
and address book (CardDAV), reads nothing and signs out. A server that does not
answer, or refuses the login, is tried again 30 seconds later before it
counts. A server added or edited is checked the next time its owner opens the
home page. The results stay in memory; the log gets one line when a server
stops answering and one when it answers again. `MAIL_HEALTH_INTERVAL` sets the
pause in seconds (600 by default); `0` turns the checks off.

### Themes of your mail

On the dashboard, a cloud shows what all your mail received is about,
whatever its age: one name per theme, up to 40, the bigger the more messages
(the size follows the square root of a theme's share of the biggest, so the
area of a name follows its count), the biggest in the middle; the count and
share of each theme are in its tooltip. It uses the vectors of the search by
meaning, so only the mailboxes with **Natural-language search** count, and only
the mail received (Sent, Drafts, Junk and Trash left out).

- **Your list of themes**: the names come first from a list of 20 themes, in
  French (Factures, Banque, Commandes et livraisons, Voyages, Santé,
  Logement, Travail, Développement, Serveurs, Lettres d'information,
  Promotions, Sécurité des comptes and so on), each with a few French and
  English words that describe it. **Edit the themes**, under the cloud, opens
  it: one theme a line, `Name : words ; more words`, as many as you like. Each person
  has their own list; **Use the default list** brings the gateway's back.
- **The groups**: the messages are grouped by meaning and by the words of
  their subjects, weighed alike (spherical k-means, as many groups as the
  square root of the number of messages, 60 at most). A group takes a theme
  of the list when at least half of its messages are closest to that theme
  (their vectors and the theme's, the mailbox's mean taken away, at a cosine
  of 0.06 at least).
- **The groups no theme fits**: a small language model on the server reads
  the 12 subjects closest to the middle of the group and answers with a name
  of one to three words, in French. It is offered the three themes of the
  list closest to the group, so a group about one of them takes its name.
  Groups with the same name are one theme. A group keeps its name as long as
  its middle hardly moves (cosine 0.92), so the model is only asked about new
  groups, after a restart too: the names and the middles of their groups are
  kept in the full-text index, encrypted with the mail they come from, and dropped
  with it when a mailbox leaves the index or the search by meaning. A group
  left without a name goes to "Other", out of the cloud.
- **The language model**: [Qwen3.5-2B](https://huggingface.co/Qwen/Qwen3.5-2B)
  (Apache 2.0 licence) in 4 bits, in the GGUF conversion
  [by Unsloth](https://huggingface.co/unsloth/Qwen3.5-2B-GGUF) (Q4_K_M,
  1.3 GB), run by llama.cpp (through llama-cpp-python) on the processor: no
  GPU, no service outside, nothing sent anywhere. The image carries it,
  fetched at build time at a pinned commit and checked against its SHA-256;
  `MAIL_THEMES_MODEL` (`/opt/mail-mcp/namer`) points elsewhere. It runs in a
  child process (`python -m mail_mcp.namer --serve`) started for one batch of
  groups and gone after it, so its memory comes back at once, at low priority
  (nice 10), on `MAIL_THEMES_THREADS` threads (2 by default, 1 to 16), one
  batch at a time whoever asks. If it
  fails, it is tried again an hour later, except after an illegal
  instruction; without it, the themes take their names from the list only.
  The image builds llama.cpp for processors with AVX, F16C and FMA, without
  AVX2, and every published image runs it first on an emulated AMD Piledriver
  (QEMU's `Opteron_G5`); a pull request runs it there only when the
  Dockerfile, `uv.lock`, `pyproject.toml`, `docker/`, `namer.py` or the
  workflow change.

How well it works: on a made-up mailbox of 20 topics in French and English
(540 messages), the real model of the search by meaning put 80% of the
messages closest to the right theme of the list. Of 17 made-up groups of
subjects, the language model gave the right theme of the list to 12 when it
was offered the whole list, and named a group of hiking-club mail
"Randonnée", a theme the list does not have. It took 11 seconds a group on 2
threads of the build server (an AMD EPYC); an older processor takes longer.

The cloud first shows the names of the list, with "Naming more themes" while
the model works, then its names. It needs 40 messages with a vector. With
more than 6,000, the groups are made on 6,000 of them drawn at random, and
every message then joins the closest group. The index is read 5,000 messages
at a time, and the work runs in a thread, at most once an hour per user, or
when the list changes; the page shows the last result. While the search by
meaning is still reading older mail, the cloud says so.

## Statistics

Every mailbox and calendar account has a **Statistics** page, from its row on
`/connectors` (its address or the Statistics button); administrators open any
mailbox's page from `/admin`. The page links to the settings of what it
describes (**Edit settings**).

- **Mailboxes**: four figures (messages and their change over 7 days, unread
  mail, mail received in 30 days with its share of spam, storage), then four
  sections. **Volume**: the curve of how many messages it held over time, mail
  received (with spam stacked on top) and sent per day, when mail arrives, and
  for an indexed mailbox the mail received per month and where it sits.
  **Senders**: top senders and sender domains over 30 days and, for an indexed
  mailbox, over all its mail; the people and domains written to. **Spam**:
  what Junk holds and how much of it is unread, the top spam senders and
  domains. **Attachments**: files received and sent by type (PDF, images,
  documents, spreadsheets, archives, calendar invitations...), with their size.
  For an indexed mailbox, the people and domains written to, the spam and the
  attachments cover all its mail, whatever its age: the recipients of Sent and
  the senders of Junk come from the index, and the files from the structure of
  each message (`BODYSTRUCTURE`, never the file), fetched with the message
  when it is indexed. Mail indexed before this release has only its structure
  fetched again, 5,000 messages per mailbox and round, and the page says how
  many are counted so far. Junk, Trash and Drafts are left out of the files.
  Servers keep no spam outside Junk, so the spam is what Junk holds now.
  Otherwise these cover the last 30 days, read from the mail server itself:
  one `SEARCH SINCE` per folder, then the envelope, flags and structure of each
  message found, never a body. Received mail counts the inbox, archives and
  folders of one's own (every folder, every message of the 30 days), a
  message under several Gmail labels once.
- **Calendar accounts**: every past event and the next 90 days of every calendar,
  recurring events expanded: events in the next 7 and 30 days and the past 30
  with the hours booked, invitations waiting for an answer, events per month
  (per year past three years), hours booked per week, when events start,
  events by calendar and the people met most.
- **Who stays private**: names (senders, recipients, attendees) are shown to
  the mailbox's own user only, never on the admin pages. They are written to
  disk only sealed, with the rest of the figures (see below). Readings run in
  the background, three at a time, and are kept for an hour; the 6-hourly
  count of every mailbox reads its last 30 days too.
- **What a restart keeps**: the last figures of every mailbox and calendar
  account, and the day of every message read for the curve, in
  `mail_stats.enc` and `calendar_stats.enc` next to the store, sealed with
  AES-256-GCM under keys derived from the store's key. They are written ten
  seconds after a reading and when the gateway stops, and read back when it
  starts: the pages show the figures at once, and the next count asks only
  for the messages that arrived since. A mailbox or calendar account removed
  leaves the files; a file the key cannot open is set aside and the figures
  are read again from the servers.
- **How the curve is drawn**: from the date of each message the mailbox holds,
  not from the days it was counted, so it covers its whole history from the
  first reading. The date is the message's own `Date` header (it survives a
  move between servers), or the day the server received it when that header
  is missing, before 1990 or ahead of the reception date. Only the `Date` line
  of each header is downloaded, once: later counts ask only for the messages
  that arrived since, restarts included (the days are kept sealed, see
  above). Mail deleted since does
  not count in the past. A point a day over the last 120 days, a week up to
  three years, a month beyond.

Managing connectors (credentials, mailboxes, calendars, renaming, deletion)
lives on `/connectors`; mailboxes and calendar accounts can both be edited in
place, and an empty password field keeps the stored one. A first visit, with
nothing created yet, gets a three-step guide and the form to create the first
connector instead.

## Administration

Administrators get an **Admin** link to `/admin`: the owner of the gateway
(the first account created on it), who always stays one, and anyone an
administrator made one. Every other account gets a "page not found" there.

- **Users**: each account with its passkeys, last sign-in, connectors,
  mailboxes, calendars, calls over the last 7 days and the number of messages
  it holds. A user's page lists their mailboxes with their messages, inbox and
  unread count, storage used against the quota (when the server reports one)
  and their index.
- **Message counts** come from the mail servers themselves: one IMAP `STATUS`
  per folder, every folder but the virtual ones (Gmail's All Mail and Starred,
  the `\All` and `\Flagged` special-use folders) that repeat mail stored
  elsewhere. They run in the background, three mailboxes at a time, and are
  kept for an hour (sealed on disk too, so a restart shows them at once); the
  page reloads itself once they are in.
  **Count messages again** forces a new count.
- **Mail indexing**: first, in a sentence, what is left (mailboxes waiting
  for their first round or failing, messages left to read, messages left to
  read by meaning) or that it is up to date. Then each indexed mailbox with its
  owner, what it reads (messages only, attachments, attachments and OCR) and
  its folders, a share, a bar and what was done out of the whole for each step
  (**Text**: messages read out of those on the server, 41%, 5,200 / 12,600;
  **Natural language**: messages with a vector, or Off; **Files**: messages
  whose attached files were read), the number of files that gave text, and in
  the tooltip what reading them gave (readers that failed or ran out of time;
  with OCR, pictures and scans in which it found text, those without, OCR that
  failed, and messages left to read), its first and last dates in full, last
  update and state. The files are counted message by message as they are read;
  mail indexed by an earlier release, before the counts, is read again, newest
  first, so that every file is indexed and counted. Below, the
  memory it takes, the encrypted file, the last round and how long it took, the
  round interval, the search by meaning overall, and the files and OCR of every
  mailbox in all. **Update the index now** starts a round. The line of each
  mailbox on the connectors page gives the same figures in a sentence.
- **Calendar indexing**: the same for the events and tasks of each indexed
  calendar account: how many, how many read by meaning, when last read.
- While an index still has something to read, both sections update by
  themselves every 10 seconds (the page asks `/admin/indexes`, the sections
  alone), and stop once nothing is left.
- **Mailbox pages**: each mailbox's address opens its own page. The gateway
  counts every mailbox every 6 hours, page visits or not, and keeps one point a
  day for three years (`mail_counts.json` next to the store: numbers keyed by
  mailbox, no address or folder name), for the change over 7 and 30 days. The
  page also draws how many messages it held over time (see Statistics), unread
  mail, storage and
  average message size. For an indexed mailbox, the index adds mail received
  per month (per year past three years), a weekday by hour grid of when mail
  arrives, how the indexed mail splits between Inbox, Sent, Archive and other
  folders, and the median and largest message.
- **Activity log**: how long it keeps calls, how many it holds, its oldest call
  and the size of its file (see Activity log).
- **Sign-up**: whether it is closed, open with an invite code or open to
  anyone, and which setting changes it.
- **System**: version, Python and SQLite versions, how long the gateway has run,
  its memory, the size of the store and of the count history, the MCP tools it
  offers, the OAuth access and refresh tokens still valid, and the passkeys and
  connectors on it.
- **Add a user**: an email address, and whether they are an administrator.
  Since accounts sign in with passkeys only, the page then shows a link to send
  them, once: opening it lets them create the passkey of that account, even
  with sign-up closed and without the invite code. The link works once, for 7
  days; only its hash is stored, and **Create a new link** replaces it.
- **Change email or rights** edits an account's address and administrator
  rights. The owner always stays an administrator, and nobody removes their
  own rights.
- **Sign out everywhere** closes every browser session of an account (its
  connectors keep working). **Delete this user** removes the account with its
  passkeys, its connectors and their tokens, its mailbox and calendar settings
  and its entries in the activity log; agents using those connectors lose
  access at once. Both ask for confirmation; nobody can delete the owner or
  their own account.

The interface follows the system's light or dark setting and works down to a
phone's width. Its typeface is
[Atkinson Hyperlegible Next](https://github.com/googlefonts/atkinson-hyperlegible-next),
with its Mono companion for hosts, tool names and credentials: it keeps 0 and O,
1, l and I apart, which matters on a page of client IDs and secrets you copy by
eye. Both are served by the gateway itself (`src/mail_mcp/fonts/`, SIL Open
Font License), so the strict Content-Security-Policy needs no outside origin.

## Background tasks

The **Background tasks** page (`/jobs`, in the side menu) lists what the
gateway does on its own: each mailbox's index round, the search by meaning,
the calendar index, the file index of each share, the inbox watch, the inbox scan with the blocklists and
the trial of the rules (both started from the Filters page, run in the
background, and linked to their result), the themes, the mail and calendar
counts, the server checks, the blocklist downloads and the housekeeping.

- Each task sits in one section: **Running** (with a bar, done out of total
  and the folder or step it is on), **Queued** (waiting for its turn), **Failed**
  (the error and when it tries again), **Scheduled** (when it runs next, what
  its last run gave and how long it took) and **Finished** (scans and trials
  that ended or were stopped). Tabs show one section at a time.
- An administrator sees every task, with the user it runs for, and the tasks
  of the gateway itself (housekeeping, blocklist downloads). Everyone else sees
  only the tasks of their own mailboxes, calendars and shares.
- The page updates itself every 5 seconds (it asks `/jobs/list`, the list
  alone).
- The list is kept in memory: it starts empty when the gateway starts, and a
  task appears once it has been planned or run. A recurring task keeps one line
  with its last run; a new scan or trial replaces the previous one.

## Activity log

Every tool call an agent makes is recorded and shown at `/logs`: when it ran,
which connector and mailbox it went through, which tool, the arguments worth
auditing, whether it succeeded, was refused or failed, and how long it took.
Each user only ever sees their own connectors.

The **Live** tab lists the calls as they arrive, without reloading the page:
the newest at the top, grouped by day in the reader's own time zone, with a
search box (tool, mailbox, connector, arguments and error text, accents
ignored) and filters by connector, mailbox, tool and outcome. Clicking a call
opens its detail: arguments, duration, the whole error when there is one, and
the response the agent received (fetched from `/logs/response` when the call
opens, for its owner only).
The *Live* button pauses the list and starts it again; *Older calls* loads
the next 100. The page asks `/logs/feed` for what is new, which waits up to 25
seconds for a call before answering. Without JavaScript, the same filters work
as a plain form.

| Recorded                                              | Never recorded                      |
| ----------------------------------------------------- | ----------------------------------- |
| Subjects, recipients, folders, UIDs, flags, durations | Bodies and HTML given as arguments  |
| Tool name, connector, mailbox, outcome, error text    | Attachment contents                 |
| The first 4,000 characters of each response           | Pictures and files in a response    |
| Timestamps                                            | Passwords, tokens, client secrets   |

A response is what the agent read: a message it opened, or the preview of a
message it was about to send, is in it, up to the first 4,000 characters. For `get_attachment` and `get_raw_message`, only the first line is kept
(name, type and size), never the file. A picture or an embedded file in a
response is named with its type and size, never copied.

The **Statistics** tab covers the period you pick (the last 24 hours, 7, 30
or 90 days, the last year, everything recorded, or dates of your choice). It
leads with the calls, the median duration and the mailboxes used, then plots
the calls in columns of an hour, a day, a week or a month depending on the
length of the period, and the tools the agents actually reach for. Below come a
weekday by hour grid of when agents call, and the time each tool takes: median,
95th percentile and slowest call, measured on the gateway so it includes the
mail server's share. A refresh token presented twice (see Security) is
recorded in the log too.

The charts are server-rendered HTML, not a charting library: the strict CSP
holds, and the labels keep their size on a phone instead of shrinking with the
picture. Magnitudes ride on generated utility classes because `style-src
'self'` forbids inline styles. Every chart names its series in words, carries a
description for screen readers, and gives each exact value in a tooltip.

The log is a JSONL file next to the store, each line sealed with AES-GCM under
a key derived from the store's key (HKDF, like the index); lines written in
clear by an older version are sealed at startup. Responses sit beside it in
`mail_activity_responses.db` (SQLite), each one compressed and sealed with the
same key, bound to its call and its owner, and deleted with its call. An
administrator sets how long it keeps calls in the admin view: none, 24 hours, 7, 30 or 90 days, 1 year or
forever (30 days until someone chooses). Older calls disappear from the page at
once and from the file within the hour; a shorter duration deletes them at
once, after a confirmation, and "None" stops recording and deletes both files.
`MAIL_ACTIVITY_MAX_ENTRIES` is no longer read, except that `0` still starts the
gateway with the log off. The recording point is a server middleware, so a tool
added later is covered without touching it.

## Quick start

```bash
mkdir mail-mcp-gateway && cd mail-mcp-gateway
curl -fsSLO https://raw.githubusercontent.com/frousselet/mail-mcp-gateway/main/docker-compose.yml
mkdir secrets && sudo chown 65532:65532 secrets
MAIL_PUBLIC_URL=http://localhost:8000 docker compose up -d
```

The image runs as the user nonroot (65532), never root, on a distroless base
(no shell, no package manager): the key folder, and any data folder made by
hand, must belong to that user. An image older than December 2026 ran as
root: once, before updating, give its folders away
(`sudo chown -R 65532:65532 secrets`, and the same for the data volume,
under `docker volume inspect --format '{{.Mountpoint}}' <volume>`); the
gateway otherwise stops at start-up and names the folder.

The compose file runs the web service alone (add as many mailboxes as you like
in its web UI) from the published image,
`ghcr.io/frousselet/mail-mcp-gateway:latest`, which GitHub Actions rebuilds at
every push to `main` (a `vX.Y.Z` tag also publishes `X.Y.Z` and `X.Y`), and
every Monday from a freshly pulled base image, so system security fixes arrive
even without a commit; the Python packages stay those of `uv.lock`. Update
with `docker compose pull && docker compose up -d`: the models, Tesseract and
the Python packages sit in layers that stay the same, byte for byte, from one
build to the next, so a new version of the code alone downloads about 3 MB of
the 1.5 GB; `docker image prune` then removes the older images. To run your own changes
instead, build from a checkout with the development compose file, which keeps
its data volume and its key (`./secrets-dev`) apart:

```bash
git clone https://github.com/frousselet/mail-mcp-gateway
cd mail-mcp-gateway
MAIL_PUBLIC_URL=http://localhost:8000 docker compose -f docker-compose.dev.yml up -d --build
```

`MAIL_PUBLIC_URL` is the one required setting: the origin the gateway is
reached at. It refuses to start without it. The encryption key is generated in
`./secrets/secret.key`, outside the data volume: keep a copy somewhere safe,
since the stored passwords cannot be read without it.

Open `http://localhost:8000/`, create your account with a passkey (the first
account is the owner's; sign-up closes after it), then:

1. **Create a connector**: a guide in three steps (name, mailbox, connect).
   Give it a name, then add its first mailbox (step 2, which can be skipped),
   and step 3 shows its own MCP URL (`/mcp/con_…`), its OAuth client ID and
   its client secret, each with a copy button. The secret is shown once; to
   see it again, confirm with your passkey.
2. **Add a mailbox**: type the address, hit *Detect settings*, enter the
   password, hit *Test connection*. The mailbox is only saved once IMAP **and**
   SMTP actually answered.
   **Add a calendar** the same way: the CalDAV server is known for iCloud,
   Fastmail and Google, and *Test connection* lists the calendars it found. It
   is only saved once the server answered. When the connector's default mailbox
   signs in with a password, *Same password as …* uses that password for the
   calendar too: the store keeps no second copy, and the calendar follows the
   mailbox when its password changes. Removing that mailbox, or switching it to
   OAuth, leaves the calendar its own copy of the last password.
3. In Claude, **Settings → Connectors → Add custom connector** and paste the
   three values. Repeat step 1 for a second connector, or add more mailboxes to
   the same one. Claude refuses two connectors with the same URL, which is why
   each connector has its own; a token only works at its own connector's URL.
   The shared `/mcp` still answers, for agents connected before, and there the
   token alone picks the connector.

For anything public, put an HTTPS reverse proxy in front and set
`MAIL_PUBLIC_URL` to its `https://` origin: passkeys require HTTPS outside
localhost. Create your account before the gateway becomes reachable, or set
`MAIL_ONBOARD_CODE`, since the first visitor becomes the owner.

## Setting up a mailbox

*Detect settings* looks the domain up the way mail clients do: a short local
table of well-known providers first, then the
[Mozilla ISPDB](https://wiki.mozilla.org/Thunderbird:Autoconfiguration)
(`autoconfig.thunderbird.net`), then the domain's own
`autoconfig`/`.well-known` endpoints. Whatever comes back is editable, and
nothing is trusted until the connection test passes.

A mailbox already attached can be changed later with **Edit** on the Connectors
page: servers, ports, security, usernames, password, display name, sending
addresses, access level, authentication. The form starts from the current
settings; the password field left empty keeps the stored password, so fixing a
port does not mean typing it again. The new settings are saved only once IMAP
and SMTP both answer with them, and the agent uses them from its next call.

Most large providers refuse your normal password over IMAP:

| Provider            | What to use                                                          |
| ------------------- | --------------------------------------------------------------------- |
| Gmail               | An App Password (needs 2-Step Verification), or XOAUTH2               |
| Microsoft 365       | XOAUTH2 on most tenants; basic auth is disabled                       |
| iCloud              | An app-specific password from appleid.apple.com                       |
| Fastmail, Yahoo     | An app password                                                       |
| Proton Mail         | Proton Mail Bridge on the same host, its generated password, TLS verification off |
| Dovecot, Exchange   | The normal account password, or whatever your admin set up            |

### Apple iCloud calendars

iCloud Calendar speaks CalDAV, and the **same app-specific password** that
unlocks iCloud Mail over IMAP unlocks it: create one at
[appleid.apple.com](https://appleid.apple.com) under Sign-In and Security, then
add the calendar with your `@icloud.com` address (tick *Same password as …*
when the iCloud mailbox is the connector's default). The server is filled in
automatically; discovery then finds your principal and your calendar home the
way a mail client does (RFC 6764), so nothing else needs configuring.

Apple offers no other public route: CloudKit does not expose system calendars
and EventKit is local to a device. CalDAV is the supported path.

Answering an invitation sets your participation status on the event; iCloud
implements CalDAV scheduling, so it relays the reply to the organizer.

iCloud answers any `calendar-query` that filters on a UID with `412`
([python-caldav issue 783](https://github.com/python-caldav/caldav/issues/783)),
so the gateway finds an event by UID another way: it reads `<UID>.ics` (the
name it gives the events it creates), and otherwise lists the UIDs of the calendar once and reads the entry that matches. Once a
server has refused the filter, it is not asked again.

### XOAUTH2

For Google and Microsoft the gateway stores a **refresh token** and exchanges it
for an access token when it connects. Obtain the refresh token once, out of
band, with the scopes:

- Google: `https://mail.google.com/`
- Microsoft: `offline_access https://outlook.office.com/IMAP.AccessAsUser.All https://outlook.office.com/SMTP.Send`

then choose *OAuth 2 (XOAUTH2)* in the mailbox form and paste the token, the
client ID and, where the app is confidential, the client secret.

## Architecture

```
                 ┌──────────────────────────────────────────┐
   passkey ─────▶│  web UI        users, connectors,        │
   login         │  (/, /login)   mailboxes                 │
                 ├──────────────────────────────────────────┤
   agent ───────▶│  OAuth 2.1     /authorize  /token        │
   (OAuth)       │                                          │
                 ├──────────────────────────────────────────┤
                 │  /mcp/<id>     50 tools, per-request     │───▶ IMAP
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

## Security

- Mailbox passwords, OAuth refresh tokens and connector client secrets are
  encrypted at rest with Fernet. The key is kept off the data volume, in
  `MAIL_SECRET_KEY_FILE` (the compose file uses `./secrets/secret.key`), so a
  copy of the volume, a backup for instance, opens nothing. A key an earlier
  release left next to the store is moved there and deleted from the volume.
  If the key file is missing while the store holds secrets, the gateway stops
  instead of starting over with a new key. `MAIL_SECRET_KEY` can hold the key
  itself, or a passphrase that is stretched with scrypt (secrets sealed with
  the older SHA-256 derivation are re-encrypted on start). Without either, the
  key is written next to the store and a warning is logged on every start.
- Access tokens, refresh tokens and authorization codes are stored as SHA-256
  hashes, never in usable form.
- Passkeys must verify the person (PIN, fingerprint or face): a security key
  that only proves it is present is refused, at sign-up and at sign-in.
- A connector's client secret is shown once, when it is made or replaced.
  After that the page shows it only within five minutes of a confirmation
  with one of your own passkeys, so a session left open on a shared computer
  is not enough to copy it.
- Every tool carries MCP annotations (`readOnlyHint`, `destructiveHint`,
  `idempotentHint`, `openWorldHint`), so a client can let the thirty-one reading
  tools through and ask before the others. Sending, replying, forwarding,
  unsubscribing and calendar changes are marked open world: people outside
  the mailbox hear about them.
- An unsubscribe link comes from whoever sent the message, so the one-click
  request refuses private, loopback and link-local addresses even where
  `MAIL_ALLOW_PRIVATE_TARGETS` allows them for the owner's own servers, and
  even in single-mailbox mode, and connects to the address it checked.
- Each user only sees and can only delete their own connectors and mailboxes;
  every write checks ownership.
- Deleting a connector, or issuing it a new secret, immediately revokes the
  tokens already handed out.
- Every value that reaches an IMAP command is refused if it carries a control
  character. A carriage return inside a search term would otherwise end the
  command line and let whatever followed run as a command of its own, on the
  authenticated connection: a subject line from a stranger was enough.
- Destructive operations refuse an empty selection instead of treating it as
  "everything", and server capabilities are read from the live connection, so a
  first call cannot fall back to a folder-wide expunge by accident.
- An access token that expires takes nothing with it: the refresh token beside
  it keeps working, so a connector recovers on its own instead of needing to be
  authorized again by hand.
- A store file that cannot be read is set aside rather than overwritten.
- Signing out retires every session cookie already issued to that user, not just
  the one in the browser doing it.
- Connection tests report why they failed without echoing the remote server's
  response, which would otherwise make them a way to read internal pages. The
  one exception is a refused login: the line the mail server answered (for
  example Gmail's `[AUTHENTICATIONFAILED] Invalid credentials`) is shown, cut
  to 300 characters and with the password masked, since only a server that
  completed the IMAP greeting or the SMTP exchange gets that far.
- Sign-up closes once the owner's account exists: `/register` then answers
  that it is closed, and a passkey ceremony started before cannot finish.
  `MAIL_OPEN_REGISTRATION=1` lets other people create accounts; the UI warns
  when that is on without an invite code.
- `MAIL_ONBOARD_CODE` requires an invite code to create an account (the
  owner's first one too). Someone already signed in creates connectors without
  it, and an invitation link from an administrator replaces it. It is compared
  in constant time, and a source that gives five wrong codes waits 15 minutes.
- The session cookie is `Secure` by default, because the documented deployment
  terminates TLS at a reverse proxy and forwards plain HTTP. Set
  `MAIL_INSECURE_COOKIE=1` only for a plain-HTTP LAN address; localhost is
  already treated as a secure origin by browsers.
- The cookie signing key is derived from the store's persisted encryption key,
  never the key itself (even when it comes from `MAIL_SECRET_KEY`), so a
  restart no longer signs everyone out.
- Pages carry no inline script or style and are served under a strict
  Content-Security-Policy (`script-src 'self'`), so an escaping mistake cannot
  become code execution. Destructive actions are confirmed on a server-rendered
  page rather than by a `confirm()` dialog.
- A mailbox can be attached read-only, which is enforced before anything is
  composed, sent or written; only empty folders may still be created or
  deleted. Sending also needs the connector's permission,
  a mailbox that is not drafts only, allowed recipients and room under the
  limits (see *Sending guardrails*).
- The full-text index (off by default, per mailbox) is the only place the
  gateway keeps mail content. It is a file encrypted page by page by SQLCipher
  under a key derived from the store's key, with owner-only permissions, and a
  mailbox taken out of the index is removed from it at once (deleted pages are
  overwritten). The calendar index is kept the same way, under a key of its
  own (`cipherdb.py`). The figures of the statistics (with the names of
  senders, recipients and attendees) are sealed with AES-256-GCM, each file
  under a key of its own (`sealed.py`). Search queries are matched as quoted text, so FTS5 syntax typed
  by an agent (or planted in a message it read) is never run as syntax, and
  results only ever come from the mailboxes of the connector asking. SQLite
  tokenizes text written by strangers there: pull a recent image regularly to
  pick up its security fixes (the image is rebuilt at each push to `main`).
- The model of the search by meaning runs in a process of its own, at low
  priority, which the gateway gives text and which gives back numbers. The
  model files come from a pinned commit and are checked against their SHA-256
  when the image is built; nothing is downloaded while the gateway runs.
- Attached PDF and office files, and pictures with OCR, are parsed in a child
  process started for each file (`python -I -m mail_mcp.extract`), which caps
  its own CPU time (20 s, 90 s with OCR), memory (1 GiB) and file writes (none),
  fences itself in with Landlock before reading the file (it may read the
  files of Python, its packages and the system, nothing else, and writes
  none: not the gateway's data nor its key, although they belong to the same
  user), then shuts itself in with a seccomp filter: no socket of any kind (so
  no network, and no way to the gateway's own port), no other program, no new
  process (threads only), no signal, no look into another process, no new
  namespace, no io_uring, and no way back to more privileges (`no_new_privs`).
  A reader that cannot set both reads nothing, and the gateway says so once in
  its log (a gateway run as root without Landlock still has its readers drop
  root for `nobody`, as before). Landlock needs Linux 5.13 or later with it on
  (Ubuntu turns it on since 22.04) and, in Docker, a seccomp profile that
  allows it (Docker's default one since Docker 23). Each reader runs in
  a process group of its own, killed whole after 30 seconds (120 with OCR):
  a file built to hang or exhaust the
  parser costs that child, not the gateway. These limits apply to each file;
  `MAIL_INDEX_WORKERS` (1 by default) says how many such processes may run at
  once. Office XML is read by pattern, never
  by an XML parser, so entities are never expanded, and archive members are
  read through a 32 MB cap. Nothing attached is ever run.
- The image runs as nonroot (65532) on `gcr.io/distroless/cc-debian13`: no
  shell, no package manager, no program but Python 3.12 (from the official
  image) and the libraries it, Tesseract and the Python packages need. The
  Compose files confine the container itself: `no-new-privileges`, every
  capability dropped, a read-only system with `/tmp` in memory, and limits of
  8 GB of memory and 512 processes. The data folder and the key folder must
  belong to 65532 (Docker makes a new volume so). The image's checks run in
  that confinement before it is published.
- Mail and invitations are written by other people, sometimes to steer the
  agent. Bodies and event descriptions come back fenced between
  `<<<untrusted-content>>>` markers the content cannot forge, one-line fields
  (subject, sender, title) cannot fake a new line of output, and the
  instructions tell the agent to treat all of it as data. The sending and
  deleting tools take `dry_run=true` to show what would happen first.
- SMB shares open only on the file servers listed in `MAIL_SMB_HOSTS`, over
  encrypted SMB 3, to the address resolved once; a DFS referral to another
  server and a path that leaves the share's folder are refused. WebDAV shares
  follow the rule below, without redirects. See
  [File shares (SMB and WebDAV)](#file-shares-smb-and-webdav). The index of
  their files is a SQLCipher database on disk: nothing of the files in clear
  ([File index](#file-index)).
- In multi-user mode the gateway does not connect to loopback, private,
  link-local or shared addresses (IMAP, SMTP, CalDAV with every redirect hop,
  autoconfig), so a signed-in user cannot use it to reach what sits next to it.
  The name is resolved once and the connection goes to the address that was
  checked, so a name that answers a public address to the check and a private
  one to the connection (DNS rebinding) gets nowhere; TLS still checks the
  certificate against the name. `MAIL_ALLOW_PRIVATE_TARGETS=1` allows it, for a mail server on your LAN or a
  Proton Mail Bridge. Connection tests are limited to ten a minute per user.
- Every form carries a per-session anti-forgery token, and state-changing
  requests a browser marks as cross-site or cross-origin are refused.
- `MAIL_PUBLIC_URL` is required, and it alone decides the origin: passkeys,
  the OAuth metadata and the cross-origin check never read a `Host` or
  `X-Forwarded-Host` header, so a forged one changes nothing. It also turns on
  the Host check of the MCP endpoints.
- A connector's MCP URL accepts only the tokens issued to that connector, and
  `/authorize` refuses a `resource` naming another connector's URL
  (`invalid_target`, RFC 8707).
- A refresh token is single use: presenting one a second time revokes every
  token of that authorization (RFC 9700) and shows in the activity log.
- The OAuth client secret of an XOAUTH2 mailbox is encrypted like the rest.
- Expired authorization codes and tokens are purged every five minutes, and
  pending codes are capped per connector, so `/authorize` cannot grow the store.
- Deleting a connector closes its open IMAP and CalDAV sessions at once; idle
  ones close after fifteen minutes.
- Plain `http://` CalDAV URLs are refused (the password travels in every
  request), except for a server on localhost. A write the server redirects is
  reported as not written.

## Single-mailbox mode

For a local agent that spawns the server itself, skip the web UI entirely.
This mode has **no authentication**: over HTTP it only listens on loopback
unless `MAIL_INSECURE_HTTP=1` is set, and the `single` profile of
`docker-compose.dev.yml` is published on `127.0.0.1` only (the `stdio` profile
of that file runs it over stdio).

```bash
export MAIL_ADDRESS=you@example.com MAIL_PASSWORD=app-password
export MAIL_IMAP_HOST=imap.example.com MAIL_SMTP_HOST=smtp.example.com
uvx --from . mail-mcp                 # stdio
```

```json
{
  "mcpServers": {
    "mail": {
      "command": "mail-mcp",
      "env": {
        "MAIL_ADDRESS": "you@example.com",
        "MAIL_PASSWORD": "app-password",
        "MAIL_IMAP_HOST": "imap.example.com",
        "MAIL_SMTP_HOST": "smtp.example.com"
      }
    }
  }
}
```

Several mailboxes in this mode: point `MAIL_ACCOUNTS_FILE` at a JSON list of
account objects (same field names, plus `password`). See `.env.example` for
every variable.

## Development

```bash
uv venv && uv pip install -e ".[dev]"
uv run pytest        # 418 tests, including fake IMAP and CalDAV servers
uv run ruff check src tests
```

The test suite drives the real protocol code paths against in-process servers
(`tests/fake_imap.py` speaks IMAP over a socket, `tests/fake_caldav.py` speaks
CalDAV over ASGI) and exercises the whole OAuth flow through the app, so tool
calls are tested end to end rather than mocked.

## License

MIT
