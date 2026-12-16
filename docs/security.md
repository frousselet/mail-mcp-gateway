# Security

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
  `idempotentHint`, `openWorldHint`), so a client can let the 36 reading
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
  limits (see [Sending guardrails](guardrails.md)).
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
  [File shares (SMB and WebDAV)](files.md). The index of
  their files is a SQLCipher database on disk: nothing of the files in clear
  ([File index](files.md#file-index)).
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
