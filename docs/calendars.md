# Calendars, tasks and contacts

CalDAV calendars and tasks, the calendar index, CardDAV address books.

## Calendars (CalDAV)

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

## Calendar index

CalDAV has no full-text search, so `search_events` reads a window of dates and
filters it. Tick **Index events and tasks** on a calendar account (off by
default) and the gateway keeps its own index of every event and task of every
calendar and task list, whatever their dates: `search_calendars` searches the
titles, places, categories, organizer, attendees and notes at once, case and
accents ignored. Tick **Natural-language search** and it also finds them by what
they are about, with the model of the mail's search by meaning (see
[Search by meaning](search.md#search-by-meaning)).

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

## Tasks (CalDAV)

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

## Contacts (CardDAV)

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

## Apple iCloud calendars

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
