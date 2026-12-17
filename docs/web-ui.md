# Web interface

Dashboard, statistics, administration, background tasks and activity log.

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
phone's width: a side bar with the name of each section from 1200 px, a rail
with the name under each icon on a tablet, a bar at the bottom on a phone. Its
typeface is [Inter](https://rsms.me/inter/), with tabular figures so that
numbers and times line up, and
[Atkinson Hyperlegible Mono](https://github.com/googlefonts/atkinson-hyperlegible-next-mono)
for hosts, tool names and credentials: it keeps 0 and O, 1, l and I apart,
which matters on a page of client IDs and secrets you copy by eye. Both are
served by the gateway itself (`src/mail_mcp/fonts/`, SIL Open Font License), so
the strict Content-Security-Policy needs no outside origin. An address that
matches no page shows the same *Page not found* page as a missing object.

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
mail server's share. A refresh token presented twice (see [Security](security.md)) is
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
