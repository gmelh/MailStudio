"""Command line: `campaign serve | worker | migrate | backup | create-api-key | ...`."""

from __future__ import annotations

import argparse
import sqlite3
import sys

from .auth import SCOPES, create_key, parse_scopes
from .config import Settings, env
from .db import connect, migrate, now, transaction


def _serve(args: argparse.Namespace) -> int:

    import uvicorn

    # Behind the installer's Caddy, the app is only reachable through the proxy, so it
    # trusts the proxy's X-Forwarded-For (for signup limits and consent records).
    trusted = env("TRUSTED_PROXIES", "127.0.0.1")
    uvicorn.run(
        "studioapps.campaign.app:create_app",
        factory=True,
        host=args.host,
        port=args.port,
        # Behind StudioHub the app checks the gateway's own address first, then believes its
        # X-Forwarded-For (STUDIO_GATEWAY_IPS), so uvicorn mustn't rewrite the address before that.
        proxy_headers=not Settings.from_env().hub,
        forwarded_allow_ips=trusted,
    )
    return 0


def _backup(args: argparse.Namespace) -> int:
    """Everything (logins, accounts, their images) in one archive, while the app keeps running."""
    from pathlib import Path

    from .backup import create_archive

    settings = Settings.from_env()
    target = (
        Path(args.path)
        if args.path
        else settings.backup_dir / f"campaign-{now()[:19].replace(':', '')}.tar.gz"
    )
    print(create_archive(settings, target))
    return 0


def _restore(args: argparse.Namespace) -> int:
    """Replace all data with a backup. Stop the app first."""
    from pathlib import Path

    from .backup import restore_archive

    settings = Settings.from_env()
    try:
        kind = restore_archive(settings, Path(args.path))
    except (ValueError, OSError) as exc:
        print(f"Couldn't restore: {exc}", file=sys.stderr)
        return 1
    print(f"Restored ({kind}).")
    return 0


def _account_for_key(conn: sqlite3.Connection, wanted: str | None) -> str | None:
    rows = conn.execute("SELECT id, name FROM accounts ORDER BY created_at").fetchall()
    if wanted:
        match = [r for r in rows if r["id"] == wanted or (r["name"] or "").casefold() == wanted.casefold()]
        if len(match) == 1:
            return str(match[0]["id"])
        print(f"No single account matches {wanted!r}. Accounts:", file=sys.stderr)
    elif len(rows) == 1:
        return str(rows[0]["id"])
    else:
        print("Say which account the key is for, with --account. Accounts:", file=sys.stderr)
    for r in rows:
        print(f"  {r['id']}  {r['name']}", file=sys.stderr)
    return None


def _list_accounts(_: argparse.Namespace) -> int:
    from . import tenancy

    settings = Settings.from_env()
    migrate(settings)
    conn = connect(settings.database_path)
    try:
        rows = conn.execute("SELECT * FROM accounts ORDER BY created_at").fetchall()
        for r in rows:
            info = tenancy.summary(settings, conn, r)
            print(
                f"{r['id']}  {info['name']}  ({r['status']}; owners: {', '.join(info['owners']) or 'none'};"
                f" {info['contacts']} contacts)"
            )
    finally:
        conn.close()
    if not rows:
        print("No accounts yet: set the install up in the web app.")
    return 0


def _worker(_: argparse.Namespace) -> int:
    import logging
    import signal
    import threading

    from .providers import configured_provider
    from .worker import Workers

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    settings = Settings.from_env()
    migrate(settings)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    Workers(settings, configured_provider).run(stop)
    return 0


def _migrate(_: argparse.Namespace) -> int:
    applied = migrate(Settings.from_env())
    print("Applied: " + ", ".join(applied) if applied else "Database is up to date.")
    return 0


def _create_key(args: argparse.Namespace) -> int:
    try:
        scopes = parse_scopes(args.scopes)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    settings = Settings.from_env()
    migrate(settings)
    conn = connect(settings.database_path)
    try:
        account_id = _account_for_key(conn, args.account)
        if account_id is None:
            return 2
        with transaction(conn):
            key = create_key(conn, account_id, args.name, scopes)
    finally:
        conn.close()
    print(f"Created API key {key.id} ({' '.join(sorted(scopes))})\n")
    print(f"    {key.token}\n")
    print("Copy it now: it won't be shown again.")
    return 0


def _reset_password(args: argparse.Namespace) -> int:
    import secrets

    from .accounts import end_other_sessions, hash_password
    from .schemas import normalise_email

    settings = Settings.from_env()
    migrate(settings)
    conn = connect(settings.database_path)
    password = secrets.token_urlsafe(12)
    with transaction(conn):
        row = conn.execute("SELECT id FROM users WHERE email = ?", (normalise_email(args.email),)).fetchone()
        if row:
            conn.execute(
                "UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(password), row["id"])
            )
            end_other_sessions(conn, row["id"], None)
    conn.close()
    if not row:
        print("No user with that email address.", file=sys.stderr)
        return 1
    print(
        f"New password for {args.email}:\n\n    {password}\n\nThey've been logged out everywhere. "
        "Ask them to change it after logging in."
    )
    return 0


def _list_keys(_: argparse.Namespace) -> int:
    settings = Settings.from_env()
    migrate(settings)
    conn = connect(settings.database_path)
    rows = conn.execute(
        "SELECT k.*, a.name AS account FROM api_keys k JOIN accounts a ON a.id = k.account_id ORDER BY k.id"
    ).fetchall()
    conn.close()
    for r in rows:
        state = (
            f"revoked {r['revoked_at']}" if r["revoked_at"] else f"last used {r['last_used_at'] or 'never'}"
        )
        print(f"{r['id']}  {r['prefix']}…  {r['scopes']:<16}  {r['name']}  [{r['account']}]  ({state})")
    if not rows:
        print("No API keys yet. Create one with: campaign create-api-key --name <name>")
    return 0


def _revoke_key(args: argparse.Namespace) -> int:
    settings = Settings.from_env()
    conn = connect(settings.database_path)
    with transaction(conn):
        changed = conn.execute(
            "UPDATE api_keys SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL", (now(), args.key_id)
        ).rowcount
    conn.close()
    print("Revoked." if changed else "No active key with that ID.")
    return 0 if changed else 1


def campaign_schema() -> str:
    """The JSON Schema for campaign documents, as committed in schema/campaign.schema.json."""
    import json

    from .document import Document

    schema = Document.model_json_schema(by_alias=True)
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://mailstudio.email/schema/campaign.schema.json",
        **schema,
        "title": "Campaign document",
    }
    return json.dumps(schema, indent=2, ensure_ascii=False) + "\n"


def template_schema() -> str:
    """The JSON Schema for template files, as committed in schema/template.schema.json."""
    import json

    from .gallery import Template

    schema = Template.model_json_schema(by_alias=True)
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://mailstudio.email/schema/template.schema.json",
        **schema,
        "title": "Campaign email template",
    }
    return json.dumps(schema, indent=2, ensure_ascii=False) + "\n"


def _export_schema(args: argparse.Namespace) -> int:
    from pathlib import Path

    Path(args.path).write_text(campaign_schema(), encoding="utf-8")
    print(f"Wrote {args.path}")
    templates = Path(args.path).with_name("template.schema.json")
    templates.write_text(template_schema(), encoding="utf-8")
    print(f"Wrote {templates}")
    return 0


def _check_templates(args: argparse.Namespace) -> int:
    """Validate template files and render each, light and dark, the way the app will."""
    import json
    from pathlib import Path

    from . import gallery, render
    from .document import Brand, check_sections
    from .errors import ProblemError
    from .sections import load

    library = load(Settings.from_env().sections_dir)
    paths: list[Path] = []
    for arg in args.paths:
        paths += sorted(Path(arg).glob("*.json")) if Path(arg).is_dir() else [Path(arg)]
    paths = [p for p in paths if p.name != "index.json"]
    failed = 0
    for path in paths:
        try:
            template = gallery.parse(json.loads(path.read_text(encoding="utf-8")))
            document = gallery.apply(template, Brand(), "Your Company", "Your business address", "template")
            check_sections(document, library)
            for scheme in ("light", "dark"):
                html = render.render(
                    document,
                    library,
                    subject=template.subject,
                    preheader=template.preheader,
                    business=render.Business(name="Your Company", address="Your business address"),
                    scheme=scheme,
                    asset_base=getattr(args, "asset_base", None),
                ).html
                if args.out:
                    Path(args.out).mkdir(parents=True, exist_ok=True)
                    Path(args.out, f"{template.id}-{scheme}.html").write_text(html, encoding="utf-8")
            print(f"ok    {path.name}  {template.name} ({template.category})")
        except (ValueError, ProblemError) as exc:
            failed += 1
            detail = getattr(exc, "extra", {}).get("errors") or str(exc)
            print(f"FAIL  {path.name}  {detail}")
    print(f"{len(paths) - failed} of {len(paths)} templates OK")
    return 1 if failed else 0


def _build_gallery(args: argparse.Namespace) -> int:
    """Turn a folder of template files into a gallery folder for mailstudio.email: each
    template, an HTML preview of it, and the index.json the app reads."""
    import json
    import shutil
    from pathlib import Path

    from . import gallery

    previews = argparse.Namespace(
        paths=[args.source], out=str(Path(args.out) / "previews"), asset_base=args.site
    )
    if _check_templates(previews):
        print("Not building the gallery: fix the templates above first.")
        return 1
    out = Path(args.out)
    (out / "templates").mkdir(parents=True, exist_ok=True)
    entries = []
    for path in sorted(Path(args.source).glob("*.json")):
        template = gallery.parse(json.loads(path.read_text(encoding="utf-8")))
        shutil.copyfile(path, out / "templates" / f"{template.id}.json")
        entries.append(
            {
                "id": template.id,
                "name": template.name,
                "description": template.description,
                "category": template.category,
                "tags": template.tags,
                "author": template.author,
                "file": f"templates/{template.id}.json",
                "preview": f"previews/{template.id}-light.html",
            }
        )
    # The online gallery keeps the pre-rename tag (and its template files keep
    # "mailstudio-template") so installs older than 0.10, which accept only those, can still read it.
    index = {"format": "mailstudio-gallery", "version": 1, "templates": entries}
    (out / "index.json").write_text(json.dumps(index, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote {out / 'index.json'} with {len(entries)} templates")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="campaign", description="StudioApps Campaign server")
    commands = parser.add_subparsers(dest="command", required=True)

    serve = commands.add_parser("serve", help="Run the web server and sending worker (applies migrations)")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8080)
    serve.set_defaults(run=_serve)

    commands.add_parser("migrate", help="Apply database migrations").set_defaults(run=_migrate)
    backup = commands.add_parser(
        "backup", help="Back up everything to one archive while the app runs; prints the path"
    )
    backup.add_argument("path", nargs="?", help="Where to write it (default: the data folder's backups/)")
    backup.set_defaults(run=_backup)
    restore = commands.add_parser("restore", help="Replace all data with a backup (stop the app first)")
    restore.add_argument("path")
    restore.set_defaults(run=_restore)
    commands.add_parser("list-accounts", help="List the accounts on this install").set_defaults(
        run=_list_accounts
    )
    commands.add_parser(
        "worker", help="Run only the sending worker (when serve runs with CAMPAIGN_WORKER=0)"
    ).set_defaults(run=_worker)

    create = commands.add_parser("create-api-key", help="Create an API key and print it once")
    create.add_argument("--name", required=True, help="What the key is for, e.g. 'website signup form'")
    create.add_argument("--account", help="The account's id or name (needed when there's more than one)")
    create.add_argument(
        "--scopes", default="read write", help=f"Any of: {' '.join(SCOPES)} (default: read write)"
    )
    create.set_defaults(run=_create_key)

    commands.add_parser("list-api-keys", help="List API keys").set_defaults(run=_list_keys)

    reset = commands.add_parser(
        "reset-password", help="Set a new random password for a user who is locked out"
    )
    reset.add_argument("--email", required=True)
    reset.set_defaults(run=_reset_password)

    revoke = commands.add_parser("revoke-api-key", help="Revoke an API key")
    revoke.add_argument("key_id")
    revoke.set_defaults(run=_revoke_key)

    export = commands.add_parser("export-schema", help="Write the campaign document JSON Schema")
    export.add_argument("path", nargs="?", default="../schema/campaign.schema.json")
    export.set_defaults(run=_export_schema)

    check = commands.add_parser("check-templates", help="Validate template files and render them")
    check.add_argument("paths", nargs="+", help="Template files or folders of them")
    check.add_argument("--out", help="Also write each rendered template here, light and dark")
    check.set_defaults(run=_check_templates)

    build = commands.add_parser("build-gallery", help="Build the template gallery for a website")
    build.add_argument("source", nargs="?", default="../sections/gallery", help="Folder of template files")
    build.add_argument(
        "--out", default="gallery-site/gallery", help="Where to write index.json and the files"
    )
    build.add_argument(
        "--site",
        default="https://mailstudio.email",
        help="The website's address; previews load social icons from its /social/ folder",
    )
    build.set_defaults(run=_build_gallery)

    args = parser.parse_args(argv)
    result: int = args.run(args)
    return result


if __name__ == "__main__":
    sys.exit(main())
