# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Mail MCP Gateway is a multi-user MCP server that connects mailboxes (IMAP, SMTP, ManageSieve), calendars and tasks (CalDAV), address books (CardDAV), file shares (SMB, WebDAV) and news feeds (FreshRSS) to an AI agent. One Python process (Python 3.12, async, the `mcp` SDK, Starlette and uvicorn) serves on one port: the web interface (passkey sign-in, connectors, dashboard, administration), the OAuth 2.1 authorization server and the MCP endpoint `/mcp/<connector id>`. It ships as one Docker image, `ghcr.io/frousselet/mail-mcp-gateway`, built to run on an AMD A10-7850K (no AVX2).

## Development Commands

### Environment

```bash
uv sync --frozen --extra dev       # The locked versions, as CI and the image install them
```

### Running Tests

```bash
uv run pytest                                  # Whole suite (more than 10 minutes on a small machine)
uv run pytest tests/test_rules.py              # One file
uv run pytest -k "test_name"                   # One test by name
uv run ruff check src tests                    # Lint
```

The OCR tests need Tesseract (`libtesseract5`, `tesseract-ocr-fra`, `tesseract-ocr-eng`). The suite drives the real protocol code against in-process fake servers (`tests/fake_imap.py`, `fake_caldav.py`, `fake_carddav.py`, `fake_sieve.py`, `fake_webdav.py`, `fake_freshrss.py`) and runs the OAuth flow through the app: test a tool end to end, never by mocking the client. When the whole suite is too long for the session, run the files that cover the change and let CI run the rest.

### Running the gateway

```bash
MAIL_PUBLIC_URL=http://localhost:8000 docker compose -f docker-compose.dev.yml up -d --build
uv run mail-mcp-web                # Multi-user web app and MCP endpoint (needs MAIL_PUBLIC_URL)
uv run mail-mcp                    # Single mailbox from the environment, over stdio
```

### Checks of the image

```bash
python -m mail_mcp.semantic --check   # The embedding model loads and ranks
python -m mail_mcp.ocr --check        # OCR reads a picture and a scanned page
python -m mail_mcp.cipherdb --check   # SQLCipher files: make, search, rekey, refuse
python -m mail_mcp.namer --check      # The theme namer (Qwen) names two groups
python -m mail_mcp.i18n               # Texts a catalog lacks or no longer needs
```

## Architecture

### Modules (`src/mail_mcp/`)

| Area | Modules |
| ---- | ------- |
| MCP | `server.py` (the 68 tools, resources, prompts, how a request resolves to an account), `toolsets.py` (the kind of each tool: what a connector shows), `formatting.py` (tool results as Markdown, untrusted-content markers) |
| Web | `web.py` (Starlette app, routes, security headers, CSP), `ui.py` (pages rendered server-side), `assets.py` (stylesheet, script, fonts), `charts.py` (server-rendered SVG charts), `icons.py` (Lucide), `i18n.py` with `locales/*.json` |
| Identity and storage | `store.py` (encrypted store: users, connectors, accounts, OAuth state), `oauth.py`, `config.py`, `sealed.py` (state kept between restarts), `cipherdb.py` (SQLCipher files) |
| Mail | `imap_client.py`, `idle.py`, `smtp_client.py`, `xoauth2.py`, `message.py`, `bodystructure.py`, `composer.py`, `search.py`, `mutf7.py`, `discovery.py`, `accounts.py` |
| Rules and filters | `rules.py` (gateway rules, Sieve subset), `rulebuilder.py` (rules as a form), `sieve.py` (ManageSieve), `watch.py` (new mail: rules, index), `habits.py`, `unsubscribe.py`, `blocklists.py` |
| Calendars, tasks, contacts | `caldav_client.py`, `calendars.py`, `events.py`, `tasks.py`, `calendar_index.py`, `carddav_client.py`, `contacts.py` |
| Files | `shares.py`, `smb_client.py`, `webdav_client.py`, `file_index.py` |
| News feeds | `feeds.py`, `freshrss_client.py`, `feed_index.py`, `article_page.py` |
| Indexes and models | `fulltext.py` (mail index), `extract.py` (attachment reader in a confined child), `ocr.py`, `pictures.py`, `semantic.py` (e5-small embeddings), `themes.py`, `namer.py` (Qwen through llama.cpp) |
| Security | `netguard.py` (no private targets), `dlp.py`, `protected.py` |
| Figures and operations | `activity.py`, `responses.py`, `admin.py`, `jobs.py`, `health.py`, `stalls.py`, `mailstats.py`, `calstats.py`, `feedstats.py`, `sharestats.py`, `growth.py` |

### Key Patterns

**Request flow**: a tool call carries an OAuth access token, the token names a connector, the connector names its accounts, and the `account` argument (or the connector's default) picks the one to act on. `MAIL_MULTITENANT=1` (what `mail-mcp-web` sets) resolves per request; single-mailbox mode reads the environment and has no authentication.

**Tools by kind** (`toolsets.py`): every tool belongs to one kind (`mail`, `filters`, `calendars`, `contacts`, `shares`, `feeds`, `accounts`); a connector lists only the tools, prompts and resources of what it holds.

**Indexes**: mail, calendars, files and articles each have an index in a SQLCipher file under a key derived from the store's key, read through a second `query_only` connection off the event loop (`MailIndex.reading`).

**Pages**: server-rendered HTML from `ui.py`, one stylesheet and one script from `assets.py`, no build step, no JavaScript framework.

**i18n**: every text of the pages is written in English inside `tr()` (or `trn()` for a count); the English text is the key of `locales/<code>.json` (13 catalogs beside English). What the agent reads (tool descriptions and results) stays in English.

### CI/CD

GitHub Actions has one workflow, `.github/workflows/docker-image.yml` (Docker image):

- `tests`: `uv sync --frozen --extra dev`, Tesseract, `pytest -q`, then `ruff check src tests`.
- `image`: builds the image, starts it under the Compose confinement (nonroot 65532, no capability, read-only, `no-new-privileges`) and asks for its OAuth metadata, then runs the `--check` of the search by meaning, OCR, encrypted indexes, attachment reader confinement and theme namer, natively and on a QEMU `Opteron_G5` processor without AVX2 (the namer without AVX2 only when its build or code changes on a pull request).
- Pushes to `main` publish `latest`, `main` and `sha-<commit>`; tags `vX.Y.Z` publish `X.Y.Z` and `X.Y`; pull requests build and test without pushing; every Monday `main` is rebuilt without cache.

Ruff config lives in `pyproject.toml` (line length 100).

## Development Guidelines

- **MCP tools**: a new tool is registered with `@mcp.tool(annotations=...)` in `server.py`, gets its kind in `toolsets.TOOLS`, its annotations in `tests/test_tool_annotations.py` (which counts the tools) and an end-to-end test against a fake server. Its description and parameters are in English and say exactly what it does. A tool that sends or deletes takes `dry_run`, which shows what would happen without doing it.
- **Content from outside is data**: everything a tool returns that someone else wrote (mail, events, contacts, files, articles) goes between the untrusted-content markers of `formatting.py`, and no tool acts on what such content asks.
- **Safe by default**: the secure behaviour is the one an unconfigured gateway has; anything riskier is an explicit setting. Hosts typed by a user go through `netguard.py` (no private, loopback or link-local target unless `MAIL_ALLOW_PRIVATE_TARGETS=1`). Secrets are encrypted at rest, never logged, never shown back in a page. Parsing of attachments runs in the confined child of `extract.py` (Landlock and seccomp), never in the gateway process.
- **Fix security issues autonomously**: when a security problem is found (injection, information exposure, open redirect, XSS, a missing check), fix it without asking, as long as the tests still pass.
- **Never block the event loop**: everything runs on one asyncio loop, and a blocked loop makes every page and every tool call wait (the Compose health check fails after 5 s). Index reads, figures and CPU-heavy work go through `asyncio.to_thread` or the index's reading connection; a long write loop yields (`await asyncio.sleep(0)`) every few rows. `stalls.py` logs any block over `MAIL_STALL_SECONDS`.
- **No AVX2**: the production server is an AMD A10-7850K (AVX, F16C, FMA, no AVX2). Any native code, model or wheel added must run there; the CI checks under QEMU `Opteron_G5` are what prove it.
- **Pages run under a strict Content Security Policy** (`web.CSP`): no inline `<script>`, no inline `style` attribute, no `on*` attribute, nothing loaded from another origin. Styles go in `assets.APP_CSS`, behaviour in the script of `assets.py`.
- **UI in both themes and on a phone**: every page must render in light and dark mode (`prefers-color-scheme`) and on a phone (bottom bar under 37.5rem), with the tokens of `assets.APP_CSS` (accent blue `#1b64be`, dark `#6aabf1`; no violet), Inter for the text and Atkinson Hyperlegible Mono for identifiers, and Lucide icons. Contrast meets WCAG 2.2 AA.
- **Every text is the exact word**: a title, a label, a button or a menu entry names the thing in one or two words (*Changes*, *Rights*, *Defaults*), never a sentence, a definition or a periphrasis. Sentences are kept for messages (errors, confirmations, help under a field). The design explains itself: never add a caption to explain how to read a screen. Errors of calls stay discreet (in the details and tooltips); a server that does not answer shows on the home page.
- **Systematic translations**: every new text of the pages goes through `tr()` or `trn()` and gets its entry in every catalog of `locales/`; `tests/test_i18n.py` fails on a missing text, and French puts a no-break space (U+00A0 or U+202F) before `:`, `?` and `!`, never a plain space.
- **Dependencies are locked**: everything installs from `uv.lock` (`uv sync --frozen`). Add a dependency in `pyproject.toml` with a comment naming its licence, run `uv lock`, commit both. The `uv` version in the `Dockerfile` is pinned and raised by hand. Python stays on the version shared by the `Dockerfile` and the workflow (3.12).
- **The image stays small and stable**: layers go from what changes least (models, Python, Tesseract) to what changes most (the code); files copied between stages have their dates set to 1970 so that the same files make the same layer. The image is distroless and runs as nonroot (65532): no shell, no package manager at run time.
- **Deployment changes**: a new or changed environment variable, volume or port updates `docker-compose.yml`, `docker-compose.dev.yml` and `.env.example` together. When describing a deployment change to the user, give the whole `docker-compose.yml`, never an excerpt to add.
- **Keep the documentation current**: a change to a feature, a tool, a setting or the security model updates its page under `docs/` (`setup`, `mail`, `guardrails`, `connectors`, `calendars`, `files`, `feeds`, `filters`, `search`, `web-ui`, `architecture`, `security`) and `.env.example` for a setting, in the same commit. `README.md` stays short (overview, the table of tools, protections, quick start, contents): a new feature takes one line there at most.
- **Branch workflow**: never commit on `main`. One session = one branch: create it at the first commit and keep committing to it for every later change of the session. Push after each commit (`git push -u origin <branch>` the first time).
- **Whole commits**: commit coherent, verified units of work, never "wip" or "fix typo" trails. Fix a bad commit of the session's own branch by amending or rebasing it and pushing with `--force-with-lease`; never rewrite `main` or a merged commit.
- **Pull requests are merged once green**: open the pull request as soon as the branch is pushed, and merge it (merge commit) as soon as every check is green, unless the user asked to review it first.
- **English for written deliverables**: commit messages, pull request titles and descriptions, code, comments and docstrings are in English, whatever the language of the conversation. The pull request title becomes the merge commit, so it is in English too. Only the texts of the pages are translated.
- **Git author**: all commits are authored as `Claude <noreply@anthropic.com>` (`git commit --author="Claude <noreply@anthropic.com>"`).
- **No em dash character**: never use the em dash (U+2014) in code, strings, documentation or commit messages. Use `:`, `,` or parentheses instead.
- **The name stays Mail MCP Gateway**: `mail-mcp-gateway` for the repository and the image, `mail_mcp` for the package; never `multi-mcp-gateway`.
- **Persistent instructions**: when the user asks to "always do something" or to "remember something" about this repository, add it to this `CLAUDE.md` file so it persists across sessions.
