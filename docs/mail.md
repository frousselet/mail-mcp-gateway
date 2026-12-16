# Mail

The mail tools: reading, writing, sending as another address and mailing lists.

## Reading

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

## Writing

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

## Sending as another address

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

## Mailing lists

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
