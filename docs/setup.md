# Setup

Install, update, set up mailboxes, and run without the web interface.

## Quick start

```bash
mkdir mail-mcp-gateway && cd mail-mcp-gateway
curl -fsSLO https://raw.githubusercontent.com/frousselet/mail-mcp-gateway/main/docker-compose.yml
mkdir secrets && sudo chown 65532:65532 secrets
MAIL_PUBLIC_URL=http://localhost:8000 docker compose up -d
```

The image runs as the user nonroot (65532), never root, on a distroless base
(no shell, no package manager): the key folder, and any data folder made by
hand, must belong to that user. An image older than December 2026 ran as
root: once, before updating, give its folders away
(`sudo chown -R 65532:65532 secrets`, and the same for the data volume,
under `docker volume inspect --format '{{.Mountpoint}}' <volume>`); the
gateway otherwise stops at start-up and names the folder.

The compose file runs the web service alone (add as many mailboxes as you like
in its web UI) from the published image,
`ghcr.io/frousselet/mail-mcp-gateway:latest`, which GitHub Actions rebuilds at
every push to `main` (a `vX.Y.Z` tag also publishes `X.Y.Z` and `X.Y`), and
every Monday from a freshly pulled base image, so system security fixes arrive
even without a commit; the Python packages stay those of `uv.lock`. Update
with `docker compose pull && docker compose up -d`: the models, Tesseract and
the Python packages sit in layers that stay the same, byte for byte, from one
build to the next, so a new version of the code alone downloads about 3 MB of
the 1.5 GB; `docker image prune` then removes the older images. To run your own changes
instead, build from a checkout with the development compose file, which keeps
its data volume and its key (`./secrets-dev`) apart:

```bash
git clone https://github.com/frousselet/mail-mcp-gateway
cd mail-mcp-gateway
MAIL_PUBLIC_URL=http://localhost:8000 docker compose -f docker-compose.dev.yml up -d --build
```

`MAIL_PUBLIC_URL` is the one required setting: the origin the gateway is
reached at. It refuses to start without it. The encryption key is generated in
`./secrets/secret.key`, outside the data volume: keep a copy somewhere safe,
since the stored passwords cannot be read without it.

Open `http://localhost:8000/`, create your account with a passkey (the first
account is the owner's; sign-up closes after it), then:

1. **Create a connector**: a guide in three steps (name, mailbox, connect).
   Give it a name, then add its first mailbox (step 2, which can be skipped),
   and step 3 shows its own MCP URL (`/mcp/con_…`), its OAuth client ID and
   its client secret, each with a copy button. The secret is shown once; to
   see it again, confirm with your passkey.
2. **Add a mailbox**: type the address, hit *Detect settings*, enter the
   password, hit *Test connection*. The mailbox is only saved once IMAP **and**
   SMTP actually answered.
   **Add a calendar** the same way: the CalDAV server is known for iCloud,
   Fastmail and Google, and *Test connection* lists the calendars it found. It
   is only saved once the server answered. When the connector's default mailbox
   signs in with a password, *Same password as …* uses that password for the
   calendar too: the store keeps no second copy, and the calendar follows the
   mailbox when its password changes. Removing that mailbox, or switching it to
   OAuth, leaves the calendar its own copy of the last password.
3. In Claude, **Settings → Connectors → Add custom connector** and paste the
   three values. Repeat step 1 for a second connector, or add more mailboxes to
   the same one. Claude refuses two connectors with the same URL, which is why
   each connector has its own; a token only works at its own connector's URL.
   The shared `/mcp` still answers, for agents connected before, and there the
   token alone picks the connector.

For anything public, put an HTTPS reverse proxy in front and set
`MAIL_PUBLIC_URL` to its `https://` origin: passkeys require HTTPS outside
localhost. Create your account before the gateway becomes reachable, or set
`MAIL_ONBOARD_CODE`, since the first visitor becomes the owner.

## Setting up a mailbox

*Detect settings* looks the domain up the way mail clients do: a short local
table of well-known providers first, then the
[Mozilla ISPDB](https://wiki.mozilla.org/Thunderbird:Autoconfiguration)
(`autoconfig.thunderbird.net`), then the domain's own
`autoconfig`/`.well-known` endpoints. Whatever comes back is editable, and
nothing is trusted until the connection test passes.

A mailbox already attached can be changed later with **Edit** on the Connectors
page: servers, ports, security, usernames, password, display name, sending
addresses, access level, authentication. The form starts from the current
settings; the password field left empty keeps the stored password, so fixing a
port does not mean typing it again. The new settings are saved only once IMAP
and SMTP both answer with them, and the agent uses them from its next call.

Most large providers refuse your normal password over IMAP:

| Provider            | What to use                                                          |
| ------------------- | --------------------------------------------------------------------- |
| Gmail               | An App Password (needs 2-Step Verification), or XOAUTH2               |
| Microsoft 365       | XOAUTH2 on most tenants; basic auth is disabled                       |
| iCloud              | An app-specific password from appleid.apple.com                       |
| Fastmail, Yahoo     | An app password                                                       |
| Proton Mail         | Proton Mail Bridge on the same host, its generated password, TLS verification off |
| Dovecot, Exchange   | The normal account password, or whatever your admin set up            |

### XOAUTH2

For Google and Microsoft the gateway stores a **refresh token** and exchanges it
for an access token when it connects. Obtain the refresh token once, out of
band, with the scopes:

- Google: `https://mail.google.com/`
- Microsoft: `offline_access https://outlook.office.com/IMAP.AccessAsUser.All https://outlook.office.com/SMTP.Send`

then choose *OAuth 2 (XOAUTH2)* in the mailbox form and paste the token, the
client ID and, where the app is confidential, the client secret.

## Single-mailbox mode

For a local agent that spawns the server itself, skip the web UI entirely.
This mode has **no authentication**: over HTTP it only listens on loopback
unless `MAIL_INSECURE_HTTP=1` is set, and the `single` profile of
`docker-compose.dev.yml` is published on `127.0.0.1` only (the `stdio` profile
of that file runs it over stdio).

```bash
export MAIL_ADDRESS=you@example.com MAIL_PASSWORD=app-password
export MAIL_IMAP_HOST=imap.example.com MAIL_SMTP_HOST=smtp.example.com
uvx --from . mail-mcp                 # stdio
```

```json
{
  "mcpServers": {
    "mail": {
      "command": "mail-mcp",
      "env": {
        "MAIL_ADDRESS": "you@example.com",
        "MAIL_PASSWORD": "app-password",
        "MAIL_IMAP_HOST": "imap.example.com",
        "MAIL_SMTP_HOST": "smtp.example.com"
      }
    }
  }
}
```

Several mailboxes in this mode: point `MAIL_ACCOUNTS_FILE` at a JSON list of
account objects (same field names, plus `password`). See `.env.example` for
every variable.
