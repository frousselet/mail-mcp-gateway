# News feeds (FreshRSS)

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
