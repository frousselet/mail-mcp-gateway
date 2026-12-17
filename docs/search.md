# Full-text index and search by meaning

## Full-text index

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
  in its own reader process with its own limits (see [Security](security.md)), so the worst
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

## Search by meaning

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
