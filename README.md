# MailStudio

Self-hosted email campaigns without the marketing machinery.
One container, SQLite, a section-based editor, and a complete API.
MIT licensed. [mailstudio.email](https://mailstudio.email)

| Folder | Contents |
| --- | --- |
| [`server/`](server/README.md) | API and sending worker (Python, FastAPI, SQLite) |
| [`web/`](web/README.md) | The web app (Preact + TypeScript), served by the server |
| [`sections/`](sections/README.md) | Section types and their MJML templates, shared by server and editor |
| [`install/`](install/README.md) | The one-line installer for a server, and the `mailstudio` command it adds |
| [`schema/`](schema/) | JSON Schema for campaign documents (generated) |

## Install

On a fresh Ubuntu or Debian server, with a domain pointed at it:

```sh
curl -fsSL https://getstudioapps.com/mail | sudo bash
```

Then open the address it gives you and follow **Get set up**. See [install/](install/README.md).

## Behind StudioHub

MailStudio can also run as one of the Studio Apps behind
[StudioHub](https://getstudioapps.com), which installs it from Account > Apps. StudioHub then
signs people in, and its accounts and roles (Owner and User) are MailStudio's. Set
`STUDIO_HUB=on` and MailStudio:

- serves everything under `STUDIO_BASE_PATH` (e.g. `/mail`), with StudioHub's bar on top;
- takes the account and person from the gateway's `X-Studio-*` headers, and believes them, and
  `X-Forwarded-For`, only from `STUDIO_GATEWAY_IPS`. Its own login, sign-up, invitations, account
  switching and Users screen are off; people are added, removed and given roles in StudioHub;
- keeps each account's data in StudioHub's account folder, `MAILSTUDIO_DATA_DIR/<account>/mail/`,
  and its main database (people, accounts, API keys) in `MAILSTUDIO_DATA_DIR/_apps/mail/`.
  A StudioHub account is a MailStudio account with the same id. Public links need no
  `/a/<account id>`: the gateway says which account they're for. `MAILSTUDIO_BASE_URL` may hold
  `{account}` for hosted addresses;
- answers StudioHub at `/_studio/…` (manifest, health, provisioning, people, sync, and moving
  MailStudio logins over), checking the hub's signed token against `STUDIO_HUB_URL`'s keys, and
  uses `STUDIO_APP_CREDENTIAL` to fetch the user list and report its version.

| Variable | Meaning |
| --- | --- |
| `STUDIO_HUB` | `on` behind StudioHub; otherwise MailStudio runs on its own, exactly as before |
| `STUDIO_BASE_PATH` | Where the hub serves it, e.g. `/mail` |
| `STUDIO_GATEWAY_IPS` | The gateway's addresses, comma-separated (the shared Caddy: `172.31.250.2`) |
| `STUDIO_HUB_URL` | The hub's internal address, e.g. `http://studiohub-app:8090` |
| `STUDIO_APP_CREDENTIAL` | This install's credential for the hub's API |

StudioHub sets all of these when it installs MailStudio. API keys still work, each on its own
account, through `/mail/api/v1/`.

## Working on MailStudio

See [VS Code Setup](VS%20Code%20Setup.md): setting up, running and debugging in VS Code, local
test email, the checks, and how the project fits together.

## Status

Phase 1 (sending core), done:

- [x] Project foundation: SQLite with automatic, backed-up migrations; API keys with scopes;
      standard errors, cursor pagination and idempotency keys
- [x] Contacts, lists, tags, consent history, suppressions, CSV import
- [x] Campaigns: drafts, audience counts, preview, test sends; settings and brand profile
- [x] Rendering: shared MJML section templates via mrml, plain-text part, merge tags
- [x] Signed unsubscribe page and RFC 8058 one-click unsubscribe
- [x] Send queue and worker: scheduling, rate limit, retries, pause/resume/cancel, crash-safe, never sends twice
      (gate test: 5,000 contacts, crash midway, zero duplicates)
- [x] Sending through Postmark, Mailgun, SMTP2GO, AuthSMTP (or any SMTP server) or Amazon SES; bounces, complaints and unsubscribes into suppressions; domain checks

**Phase 1 is complete.**

Phase 2 (web app and v1.0):

- [x] Logins: first-run setup, login, sessions with CSRF protection, password change
- [x] Accounts: several separate mailing setups on one install, each in its own folder, with owners and users;
      an account switcher, and an administrator's list of every account
- [x] Sign-up (closed, by invitation or open), email confirmation, forgotten passwords, and invitations by email
- [x] App shell: navigation, read-only campaigns, contacts and lists, light and dark themes
- [x] Editor in the app: shared sections, live preview, image uploads, dark mode, style presets, formatting, autosave
- [x] Everyday screens: contacts, lists, import, campaigns, send flow, reports, settings
- [x] Signup form and double opt-in
- [x] Setup wizard and one-line installer with automatic HTTPS
- [ ] Docs and the stranger test

## Credits

Social icons are made from [Font Awesome Free](https://fontawesome.com) icons by Fonticons, Inc.,
licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/); see `sections/social/README.md`.
