# Sending guardrails and DLP

What the gateway checks before anything goes out, and what it hides from the agent.

## Sending guardrails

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

## DLP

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

### Masking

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

### Protected folders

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
