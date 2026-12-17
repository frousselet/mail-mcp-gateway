# Filters, rules and blocklists

Sieve filters on the mail server, rules run by the gateway, and blocklists of fraudulent domains.

## Filters on the mail server (Sieve)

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

## Rules in the gateway (Sieve, on any mail service)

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

## Rules as a form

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

## Blocklists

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
