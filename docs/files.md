# File shares (SMB and WebDAV)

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

## File index

`find_files` walks the folders on every call and matches names only. Tick
**Index this share** in the **File indexing** part of a share's settings (off
by default) and the gateway keeps its own index of every file of the share:
its name, its folders, and the text of text, PDF, Word, Excel, PowerPoint and
OpenDocument files, read by the confined reader of the attachments (see
[Security](security.md)). `search_files` searches all of it at once, case and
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
