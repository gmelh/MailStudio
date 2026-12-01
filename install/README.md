# Installing Campaign

On a fresh Ubuntu or Debian server (1 GB of memory is plenty):

```sh
curl -fsSL https://getstudioapps.com/mail | sudo bash
```

Before you run it, point an address at the server: in your domain's DNS settings add an
**A record** for, say, `mail.yourbusiness.com` with the server's IP address. The installer
checks it, installs Docker if needed, starts Campaign behind [Caddy](https://caddyserver.com)
(which gets and renews the HTTPS certificate), and tells you where to create your account.

Then open the address and follow **Get set up** in the app.

## Day to day

| Command | What it does |
| --- | --- |
| `campaign status` | Is it running? |
| `campaign update` | Back up, get the latest version, restart. The database is migrated automatically. |
| `campaign backup` | Back up the database and images to `/opt/campaign/backups` (also runs daily; two weeks are kept) |
| `campaign restore FILE` | Put a backup back (asks first, and backs up the current data before replacing it) |
| `campaign logs [app\|caddy]` | Follow the logs |
| `campaign reset-password EMAIL` | For someone who's locked out |
| `campaign create-api-key NAME` | A key for the API |

Copy `/opt/campaign/backups` off the server now and then (or turn on your hosting
provider's snapshots): a backup on the same server doesn't help if the server is lost.

## What's where

```
/opt/campaign/
  .env          your address and the image version (edit, then `campaign restart`)
  compose.yml   the two containers: Campaign and Caddy (rewritten by the installer)
  Caddyfile     HTTPS settings (rewritten by the installer)
  data/         logins (campaign.db) and each account's data and images (accounts/)
  backups/      daily backups
```

## Servers set up as MailStudio

A server installed before the rename to Campaign (0.10) carries on as it is: `mailstudio
update` moves it to Campaign, with its data, settings and backups, still in `/opt/mailstudio`.
Releases are published under both image names so these servers keep getting them.

To get the `campaign` command, run the installer again once (it finds `/opt/mailstudio` and
stays there). `mailstudio` then still works too, and there's one daily backup, not two.

## Options

```sh
curl -fsSL https://getstudioapps.com/mail | sudo bash -s -- --domain mail.example.com --email you@example.com --yes
```

`--domain`, `--email` (for certificate notices), `--dir`, `--image`, `--yes` (no questions),
`--skip-dns-check`, `--dry-run` (write the files only). Running the installer again keeps
your data and settings.

## For maintainers

### Releasing

```sh
# 1. Set the version in server/pyproject.toml, server/studioapps/campaign/__init__.py and web/package.json
git commit -am "Version 0.8.0" && git push
# 2. Tag it; pushing the tag starts .github/workflows/release.yml
git tag -a v0.8.0 -m "Campaign 0.8.0"
git push origin v0.8.0
```

The release workflow runs all the checks (`ci.yml`), builds the image for amd64 and arm64,
pushes it to `ghcr.io/studioappsorg/campaign` (tags `0.8.0`, `0.8`, `latest`, and from 1.0 on also
the major version, `1`), then creates a GitHub release with `install.sh` and its SHA-256
checksum attached. A tag with a suffix, like `v1.0.0-rc.1`, becomes a pre-release and never
moves `latest`. The first time, make the package public: GitHub → Packages → campaign →
Package settings → Change visibility.

The installer runs `:latest` until 1.0. At 1.0, change `DEFAULT_IMAGE` in `install.sh` to `:1`.
Existing installs keep the image named in their `/opt/campaign/.env` (or `/opt/mailstudio/.env`).

If a release build fails before anyone has installed it, move the tag to the fixed commit:
`git tag -d v0.8.0 && git push origin :refs/tags/v0.8.0`, then tag and push again.

### getstudioapps.com/mail

The install address is a redirect on getstudioapps.com to `install.sh` in the newest GitHub
release, so each release reaches it automatically and nothing has to be uploaded. The redirect
lines for the site's `.htaccess` come from studioappsorg/studio-checks (`check.py htaccess`),
which keeps every Studio Apps address in one list.

Check after changing either:

```sh
curl -sI https://getstudioapps.com/mail                       # 302 to the newest release
curl -fsSL https://getstudioapps.com/mail | grep -c $'\r'     # must print 0
curl -fsSL https://getstudioapps.com/mail | bash -s -- --dry-run --dir /tmp/ms-test --domain mail.example.com
```

Whoever controls getstudioapps.com controls what runs as root on every new install, so keep
that hosting account locked down (two-factor login, WordPress and plugins updated). Each
GitHub release lists the checksum, so people can verify the script independently.
