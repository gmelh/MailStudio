# Campaign server

The API and the sending worker. Python 3.12+, FastAPI, SQLite, and
[mrml](https://github.com/jdrouet/mrml) for rendering email from the shared [`sections/`](../sections/README.md).

## Run it locally

```sh
cd server
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"

campaign serve            # http://127.0.0.1:8080: set up your login and first account
campaign create-api-key --name "local dev" --scopes "read write send"
```

### Accounts and where data lives

An install holds one or more **accounts**. Each is a separate mailing setup (its own
contacts, lists, campaigns, settings and sending service), kept in a folder of its own:

```
data/                       (CAMPAIGN_DATA_DIR)
  campaign.db             the main database: logins, sessions, accounts and their people, API keys
  accounts/<account id>/
    campaign.db           the account's own data
    assets/                 its uploaded images
  backups/
```

People belong to accounts as an **owner** (Settings, the sending service, the domain and the
people) or a **user** (campaigns, contacts and lists). A person can belong to several
accounts and switches between them; the first login is the install's **administrator**,
who sees every account and can start, suspend or delete them. An API key works on one
account (`campaign create-api-key --account <id or name>` when there's more than one).

**Signing up and invitations** use the install's own email (an SMTP server the administrator
sets under All accounts, separate from every account's sending service). The administrator
chooses who can sign up: nobody but the people owners add (the default), people they invite
to start an account, or anyone who confirms their email address, which suits a demo site.
Owners can invite people into their account by email instead of giving them a starting
password, and with email set up the login screen offers "Forgotten your password?". Links
last 24 hours (sign-up), an hour (password reset) or 7 days (invitations), work once, and
never reveal whether an address has a login.

Public pages carry their account: `/a/<account id>/u/...` for unsubscribing, and likewise
`/v/` (web versions), `/f/` and `/c/` (sign-up forms), `/assets/` (images) and `/webhooks/`.
An account carried over from a single-account install keeps the plain addresses (`/u/...`),
so links in emails already sent keep working.

Upgrading from 0.8 or earlier happens on the first start: the old database and images move
into an account folder (a copy goes to `data/backups/` first), every existing login owns it,
the first becomes the administrator, and sessions and API keys carry on.

Migrations run automatically on start, for the main database and each account; a database
is copied to `data/backups/` first whenever a new migration is about to be applied.
`campaign backup [PATH]` writes one archive of everything while the app runs, and
`campaign restore PATH` puts one back (stop the app first). The installer's `campaign`
command uses both; `campaign list-accounts` lists the accounts.

### Environment

| Variable | Default | Purpose |
| --- | --- | --- |
| `CAMPAIGN_DATA_DIR` | `./data` | Database, backups and assets |
| `CAMPAIGN_TRUSTED_PROXIES` | `127.0.0.1` | Proxies whose `X-Forwarded-For` is trusted (the installer sets `*`: only Caddy can reach the app) |
| `CAMPAIGN_BASE_URL` | `http://localhost:8080` | The install's public address, used in unsubscribe links |
| `CAMPAIGN_WEB_DIR` | `../web/dist` | The built web app, served at `/` |
| `CAMPAIGN_WORKER` | `1` | Run the sending worker inside `campaign serve`; set `0` and run `campaign worker` separately if preferred |
| `CAMPAIGN_GALLERY_URL` | `https://mailstudio.email/gallery/index.json` | The online template gallery offered under New campaign; set it empty to turn the gallery off |
| `CAMPAIGN_ALLOW_SMTP_SENDING` | unset | Development only: with no sending service chosen, send campaigns over the test-email SMTP in Settings (e.g. Mailpit) |

## Choosing a sending service

Campaigns go through one service, chosen in Settings (`"provider": {"active": "…"}`):

| `active` | Service | Sends with | Bounces, complaints and unsubscribes arrive by |
| --- | --- | --- | --- |
| `postmark` | Postmark | `POST /email` on a Broadcasts message stream | Webhook: Bounce, SpamComplaint, SubscriptionChange |
| `mailgun` | Mailgun (US or EU) | `POST /v3/<domain>/messages.mime` (the finished MIME message) | Webhook, HMAC-signed: failed, complained, unsubscribed |
| `smtp2go` | SMTP2GO | `POST /v3/email/mime` (the finished MIME message) | Webhook (JSON or form): bounce, spam, unsubscribe |
| `authsmtp` / `smtp` | AuthSMTP or any SMTP server | SMTP, with the bounce address as envelope sender | Bounce mailbox read over IMAP every 5 minutes |
| `ses` | Amazon SES | `SendEmail` with the raw message | SNS (see below) |

Installs from before the choice existed keep sending through SES. Credentials go in their own
settings groups (`postmark`, `mailgun`, `smtp2go`, `relay`, `ses`); secrets are write-only.
`POST /api/v1/sending/check` tries the saved credentials for real (and, for SMTP, the bounce
mailbox) and says what to fix.

**Webhooks.** Each service posts to `https://<your address>/webhooks/<service>/<token>`, where the
token is derived from the install's secret, so the address can't be guessed;
`GET /api/v1/sending/account` returns it as `webhook_url`. A wrong token gets 404. Mailgun's
events are also checked against its HTTP webhook signing key when one is saved. Settings shows
bounce handling as working once the first event arrives.

**Postmark and unsubscribes.** Broadcast streams add Postmark's own unsubscribe link and
one-click headers unless Postmark support has switched on "Manage unsubscribes on your own".
Until then Campaign leaves its List-Unsubscribe headers out (two sets break one-click
unsubscribe) and takes Postmark's unsubscribes from the SubscriptionChange webhook. Once it's
on, tick `postmark.own_unsubscribes` and Campaign's headers are sent.

**SMTP bounces.** SMTP can't report bounces, so relays send with `relay.bounce_address` as the
SMTP envelope sender (AuthSMTP needs it authorised, like the from address), and the worker
reads that mailbox (`relay.imap_*`) every 5 minutes. Delivery status reports (RFC 3464),
spam reports (ARF) and old-style "Returned mail" bounces that name one address are applied
and marked read; anything else stays unread for a person. The original Message-ID in the
report links a bounce to its campaign.

Problems that would stop every message (bad credentials, an unverified sender, a refused
sender address) pause the campaign, as for SES, instead of failing each email.

## Connecting Amazon SES

Until the Phase 2 setup wizard automates it, connecting SES takes five steps:

1. **Access key.** In AWS IAM, create a user for Campaign with an access key and a policy
   allowing `ses:SendEmail`, `ses:SendRawEmail`, `ses:GetAccount`, `ses:GetEmailIdentity`
   and `ses:CreateEmailIdentity`.
2. **Settings.** `PATCH /api/v1/settings` with
   `{"ses": {"region": "ap-southeast-2", "access_key_id": "…", "secret_access_key": "…"}}`.
   The secret is write-only.
3. **Domain.** `POST /api/v1/sending/domain {"domain": "acme.com.au"}` returns the DKIM and
   DMARC records to add. `GET /api/v1/sending/domain/acme.com.au` re-checks them live;
   `ready` turns true once SES has verified the domain.
4. **Bounces and complaints.** Create an SNS topic, set it as the domain identity's bounce,
   complaint (and optionally delivery) notification topic in SES, and put its ARN in
   Settings as `ses.notification_topic_arn`. Then subscribe `https://<your address>/webhooks/ses`
   to the topic (HTTPS); Campaign confirms the subscription itself.
5. **Production access.** New SES accounts start in the sandbox. `GET /api/v1/sending/account`
   warns until production access is granted, and also if the sending rate in Settings is
   above the account's limit.

Notifications are trusted only when their SNS signature verifies against an Amazon
certificate *and* they come from the configured topic, since anyone can make SNS send
signed messages from their own AWS account. Permanent bounces and complaints suppress the
address everywhere; soft bounces are recorded only.

Or with Docker, from the repository root: `docker compose up --build`.

## Checks

```sh
pytest
ruff check . && ruff format --check .
mypy
```

## API at a glance

All endpoints are under `/api/v1`. Integrations send `Authorization: Bearer <key>`; the web
app uses a session cookie instead, and must send the session's `X-CSRF-Token` header on
every change. Both reach the same endpoints, in one account: the key's, or the one open in
the session. **owner** means the `write` scope and, for a session, the owner role in that
account (keys are made by the server's administrator, so they count as owners).
Interactive docs: `/api/docs`. OpenAPI: `/api/v1/openapi.json`.

| Method | Path | Scope | Does |
| --- | --- | --- | --- |
| GET | `/health` | none | Health check |
| GET | `/me` | read | Describe the current key |
| GET | `/auth/status` | none | Whether setup is needed, and who is logged in |
| POST | `/auth/setup` | none | Set up the install: its administrator and first account (only while nobody can log in) |
| POST | `/auth/login` · `/auth/logout` | none · session | Log in (10 failures per 15 min per email/address, then blocked) / out |
| GET | `/auth/me` | session | Current user, their accounts, the open account, and the CSRF token |
| POST | `/auth/password` | session | Change password; logs out the account's other sessions |
| GET | `/accounts` | session | The accounts you can open |
| POST | `/accounts/{id}/open` | session | Switch to another account |
| GET / PATCH / DELETE | `/account` | read / owner / owner | The open account: details, rename, delete (with its name typed to confirm) |
| GET / POST / PATCH / DELETE | `/users`, `/users/{id}` | session; owners change | The people in the open account and their roles (`owner` or `user`) |
| POST | `/auth/register` | none | Sign up (when sign-up is open): emails a link to confirm the address |
| POST | `/auth/verify` | none | Follow the sign-up link: makes the login and an account they own, and logs in |
| POST | `/auth/forgot` · `/auth/reset` | none | Email a password reset link (never says whether the address has a login) / choose the new password |
| GET · POST | `/auth/invitation` · `/auth/accept` | none | What an invitation is for / accept it, choose a password and log in |
| GET / POST | `/admin/accounts` | administrator | Every account on the install / start one |
| GET / PUT | `/admin/email` | administrator | The install's own SMTP email, for sign-up, resets and invitations (password write-only) |
| POST | `/admin/email/test` | administrator | Send yourself a test from it |
| GET / PUT | `/admin/signup` | administrator | Who can sign up: `closed` (default), `invite` or `open` |
| POST | `/admin/invitations` | administrator | Invite someone to start an account of their own |
| PATCH / DELETE | `/admin/accounts/{id}` | administrator | Suspend or reactivate / delete an account |
| GET / POST | `/contacts` | read / write | List (search with `q`; filter by `list_id`, `status`, `tag`, `email`) / create |
| GET / PATCH / DELETE | `/contacts/{id}` | read / write | Get / update / erase |
| GET | `/contacts/{id}/history` | read | Consent history: every subscribe, confirm and unsubscribe, with its source |
| POST | `/contacts/import` | write | CSV import (multipart: `file`, `consent_source`, optional `list_id`, `tags`) |
| GET / POST | `/lists` | read / write | List / create |
| GET / PATCH / DELETE | `/lists/{id}` | read / write | Get / update / delete |
| GET / POST | `/lists/{id}/members` | read / write | List members / subscribe contacts |
| POST | `/lists/{id}/members/{contact_id}/unsubscribe` | write | Unsubscribe |
| GET / POST | `/suppressions` | read / write | List / add a manual suppression |
| GET / DELETE | `/suppressions/{email}` | read / owner | Check / lift a manual suppression |
| GET / PATCH | `/settings` | read / owner | Business details, sender defaults, brand profile, the sending service and its credentials, test-email SMTP (secrets write-only) |
| GET / POST | `/campaigns` | read / write | List / create a draft (defaults to a starter email in the brand) |
| GET / PATCH / DELETE | `/campaigns/{id}` | read / write | Get / update / delete (drafts only) |
| POST | `/campaigns/{id}/preview` | read | Rendered subject, HTML and text, personalised for a contact or sample data |
| POST | `/campaigns/{id}/duplicate` | write | Copy any campaign into a new draft (design, subject, sender, audience) |
| POST | `/campaigns/{id}/test` | send | Send to up to 5 addresses, subject prefixed "[Test]": via the test-email SMTP in Settings if set, otherwise the sending service |
| POST | `/render` | read | Render any campaign document without saving it (the editor's live preview uses this) |
| GET | `/sections` | read | Section types, their fields and defaults, and style presets, from `sections/` |
| POST | `/assets` | write | Upload an image (multipart: `file`): resized to 1200px wide and compressed for email |
| GET / DELETE | `/assets/{id}` | read / write | Image details / delete |
| GET | `/campaigns/{id}/share` | read | A link to a web copy of a sent campaign anyone can open (no personal details) |
| GET | `/campaigns/{id}/checks` | read | Image checks: `problems` (images recipients can't load) stop sending; `warnings` cover descriptions, sharpness, weight and image-only emails |
| POST | `/campaigns/{id}/schedule` | send | Check it's ready (images included), then send now or at `at` (ISO time with offset) |
| POST | `/campaigns/{id}/pause` · `/resume` | send | Pause or resume sending |
| POST | `/campaigns/{id}/cancel` | send | Scheduled → back to draft; sending → stop, skip the rest |
| GET | `/campaigns/{id}/stats` | read | Queued, sent, failed, skipped; delivered, bounced and complained as reported by the service; unsubscribed |
| GET | `/sending/account` | read | The sending service, its bounce handling and webhook address, SES sandbox status and quota, and setup warnings |
| POST | `/sending/check` | owner | Try the sending service's saved credentials (and an SMTP relay's bounce mailbox); says what to fix |
| POST | `/sending/domain` | owner | With SES, register a sending domain and return the DNS records to add; otherwise check DMARC and SPF |
| GET | `/sending/domain/{domain}` | read | Live check of DKIM (SES), DMARC and SPF records, and whether the domain is ready |
| POST | `/sending/notifications` | owner | Create the SNS topic and SES configuration set in your AWS account and subscribe this install (needs https) |
| GET | `/sending/iam-policy` | read | The AWS permissions Campaign needs |
| GET | `/setup` | read | The getting-started checklist: what's done so far |

Public pages (no key): `GET /u/{token}` shows the unsubscribe confirmation;
`POST /u/{token}` unsubscribes, from the page's button or a mail app's one-click
unsubscribe (RFC 8058). A GET never unsubscribes, because mail scanners prefetch links.
`POST /webhooks/ses` receives SES notifications from SNS (see below), and
`POST /webhooks/{postmark|mailgun|smtp2go}/{token}` receives the other services' events.
`GET /assets/{id}.{jpg|png|gif}` serves uploaded images publicly, because mail apps fetch them.
`GET /social/{network}-{circle|plain}-{rrggbb}.png` serves social icons in any colour, made on
first use and kept in the data folder. `GET /v/{token}` is a reader's own web copy of an email
("View in browser", using the same token as unsubscribing), and `GET /v/s/{token}` the shareable
copy, with personal details left out.

### Signup forms and double opt-in

Each list has a `signup` object (`enabled`, `title`, `intro`, `button`, `ask_name`, `thanks`,
`redirect_url`), set with `PATCH /lists/{id}`. When enabled:

- `GET /f/{list_id}` is a hosted signup page in the brand's colours; `POST /f/{list_id}` takes
  ordinary form fields (`email`, `first_name`, `last_name`), so the same form can be pasted
  into any website. A hidden `website` field catches bots, and each client address can sign
  up 20 times an hour.
- With `double_opt_in` on (the default for new lists), people wait as `pending` and get a
  confirmation email. `GET /c/{token}` shows a button; only its POST subscribes them, because
  mail scanners open links. Links work for 14 days. Both the signup and the confirmation are
  recorded in the contact's consent history, with their IP address.
- Everyone sees the same thank-you, whether they're new, already subscribed or blocked, so
  the form can't be used to find out who's on a list. A repeat signup sends at most one
  confirmation email every 10 minutes.
- Signing up again after unsubscribing is allowed: it's the person's own fresh request.

### Designs

- **Preview** and **render** take `"scheme": "light"` or `"dark"` to show the email as mail
  apps in dark mode will. Sent email always contains both: the brand's dark palette goes in a
  `prefers-color-scheme: dark` style block (plus Outlook's `[data-ogsc]` selectors).
- **Formatting** in text fields: `**bold**`, `*italic*`, `[link](https://…)`, a blank line
  between paragraphs, and lines starting `- ` for a list. Everything else is escaped.
- **Merge tags**: `{{first_name}}`, `{{last_name}}`, `{{email}}`, with a fallback:
  `{{first_name|there}}`.

### Conventions

- **IDs** are prefixed and time-sortable: `ctc_…` contacts, `lst_…` lists, `key_…` API keys.
- **Pagination**: `?limit=` (1–200, default 50) and `?cursor=` from the previous page's `next_cursor`.
- **Errors** are RFC 9457 problem details (`application/problem+json`) with a stable `type` URI.
  Validation errors list every problem in `errors`.
- **Idempotency**: send `Idempotency-Key: <unique string>` on POSTs that create things or import.
  Repeating the request within 24 hours returns the original response (marked `Idempotent-Replayed: true`).
- **Every request is one transaction.** A failed request changes nothing.

### Compliance rules built into the API

- Subscribing anyone to a list requires a `consent.source`; every subscription and
  unsubscription is recorded with its source (and IP, when given).
- People who unsubscribed from a list are never re-added by the API or an import
  unless `resubscribe: true` is sent explicitly.
- Suppressed addresses (bounces, complaints, manual) stay suppressed even after
  the contact is erased. Bounce and complaint suppressions can't be lifted.
- Every email gets a working unsubscribe link and the business's postal address:
  if the design has no Footer or Unsubscribe section, the renderer adds one.
- Unsubscribe links are signed, so nobody can unsubscribe others by guessing IDs.

## Sending

`POST /campaigns/{id}/schedule` checks the campaign is ready (business name and
postal address, subject, sender, at least one list, someone to send to, renders
cleanly) and sets it to `scheduled`. The worker then:

1. **Starts it** when due: renders once, freezes the result as the campaign's
   snapshot, and queues one job per recipient, each address once, even across lists.
2. **Sends** at the rate in Settings (`sending.rate_per_second`, default 10), re-checking
   each person just before sending: anyone who unsubscribed or was suppressed since is skipped.
3. **Retries** temporary failures after 1 min, 5 min, 30 min, 2 h and 6 h, then gives up.
   Permanent rejections fail at once.
4. **Marks the campaign sent** when nothing is left.

**Never twice.** Each job is marked `sending` (committed) just before the provider is
called. After a crash, jobs claimed but not yet attempted go back in the queue; the one
being sent at the moment of the crash is marked failed ("delivery unknown") rather than
retried. A crash costs at most one message and can never cause a duplicate. The test
`test_gate_5000_contacts_crash_midway_no_duplicates` proves this on 5,000 contacts.

If no sending provider is connected, or SES stops the account from sending (suspended,
paused, unverified domain, sandbox), the worker pauses the campaign with the reason in
`last_error` and nothing is lost; `resume` continues once it's fixed. SES timeouts after a
request was sent are treated like a crash: marked "delivery unknown", never retried. The
SDK's own retries are switched off for the same reason.

## Rendering

Campaign JSON + brand → section templates (Mustache) → MJML → mrml → HTML, plus an
automatic plain-text part. The result keeps the owner's merge tags
(`{{first_name|there}}`, `{{unsubscribe_url}}`), which are filled per recipient in
one pass with values HTML-escaped. Templates are logic-free, so neither content nor
subscriber data can run code. The campaign document's JSON Schema is generated
from the models: `campaign export-schema` writes `schema/campaign.schema.json` (and
`schema/template.schema.json` for template files), and a test fails if a committed copy
is out of date.

Templates (whole designed emails to start from) are described in
[`sections/gallery/README.md`](../sections/gallery/README.md): the file format, the ones
bundled with the app, and how the online gallery at mailstudio.email is built.

## Logins

Passwords are hashed with scrypt (standard library, 64 MiB cost) and must be at least 10
characters. Sessions last 30 days from last use; the cookie is HttpOnly, SameSite=Lax, and
Secure on https installs. Only a hash of each session token is stored. Locked out?
`campaign reset-password --email you@example.com` prints a new password.

## Code layout

| Path | What's there |
| --- | --- |
| `studioapps/campaign/app.py` | Application factory |
| `studioapps/campaign/accounts.py` | Password hashing, sessions, login throttling |
| `studioapps/campaign/web.py` | Serves the built web app with route fallback |
| `studioapps/campaign/api/` | Endpoints, one module per resource |
| `studioapps/campaign/repositories/` | All SQL. Repositories never open transactions |
| `studioapps/campaign/deps.py` | DB connection, auth, write transactions with idempotency, pagination |
| `studioapps/campaign/schemas.py` | Request/response models and validation rules |
| `studioapps/campaign/importer.py` | CSV import |
| `studioapps/campaign/document.py` | Campaign document models and checks against the section library |
| `studioapps/campaign/render.py` | Rendering, plain text and merge tags |
| `studioapps/campaign/sections.py` | Loads `sections/` |
| `studioapps/campaign/public.py` | Unsubscribe pages |
| `studioapps/campaign/tokens.py` | Signed unsubscribe tokens |
| `studioapps/campaign/mailer.py` | Message building and SMTP (test sends) |
| `studioapps/campaign/worker.py` | The sending worker |
| `studioapps/campaign/providers.py` | Provider interface, choosing the provider, and SMTP sending (relays and development) |
| `studioapps/campaign/esp.py` | Postmark, Mailgun and SMTP2GO over HTTPS (standard library only), and their connection checks |
| `studioapps/campaign/ses.py` | Amazon SES: sending, account, domain identity |
| `studioapps/campaign/notifications.py` | SNS signature checks; SES, Postmark, Mailgun and SMTP2GO events into suppressions |
| `studioapps/campaign/bounces.py` | The SMTP bounce mailbox: IMAP polling and DSN/ARF parsing |
| `studioapps/campaign/domain.py` | DNS checks for the sending domain |
| `studioapps/campaign/social.py` | Social icons, coloured on demand from `sections/social` |
| `studioapps/campaign/images.py` | Image checks before sending, and pointing Campaign's own images at the install's address |
| `studioapps/campaign/db.py` | Connection settings, transactions, migrations (main database and each account) |
| `studioapps/campaign/tenancy.py` | Accounts: their folders and public addresses, people and roles, the upgrade from one account |
| `studioapps/campaign/backup.py` | Backing up and restoring the whole install |
| `studioapps/campaign/registration.py` | Signing up, password resets and invitations by emailed link; the install's own email |
| `studioapps/campaign/migrations_main/` | Numbered SQL migrations for the main database |
| `studioapps/campaign/migrations/` | Numbered SQL migrations for each account's database |
| `studioapps/campaign/cli.py` | `campaign` command |
