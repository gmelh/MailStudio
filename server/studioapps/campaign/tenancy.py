"""Accounts: the customers of an install.

An account is one mailing setup: its own contacts, lists, campaigns, settings and sending
service, kept in a folder of its own, data/accounts/<account id>/ (database and images), so
it can be backed up, moved or deleted as a whole.

People belong to accounts with a role:

    owner   runs the account: Settings, the sending service, the domain, and its people;
    user    writes and sends campaigns and looks after contacts and lists.

A person can belong to several accounts, and switches between them. The install's
administrator (`users.is_admin`, the first login) can see every account.

Public links (unsubscribe, web versions, sign-up forms, images, webhooks) carry the account:
/a/<account id>/u/... An account carried over from a single-account install (before 0.9)
keeps plain links (/u/...), so links in emails already sent keep working.

(The module is called tenancy because `accounts.py` was already logins and sessions.)
"""

from __future__ import annotations

import logging
import shutil
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .config import Place, Settings, valid_account_id
from .db import connect, migrate_account, now, transaction
from .errors import ProblemError, not_found
from .ids import new_id

log = logging.getLogger("studioapps.campaign")

ROLES = ("owner", "user")


# ---------------------------------------------------------------------------
# Where accounts live

# The account carried over from a single-account install, per data folder (it never changes).
_LEGACY: dict[Path, str | None] = {}


def legacy_account(settings: Settings) -> str | None:
    if settings.data_dir not in _LEGACY:
        found = None
        if settings.database_path.exists():
            conn = connect(settings.database_path)
            try:
                if _has_table(conn, "accounts"):
                    row = conn.execute("SELECT id FROM accounts WHERE legacy = 1 LIMIT 1").fetchone()
                    found = row["id"] if row else None
            finally:
                conn.close()
        if found is None:
            return None  # not cached: an upgrade may still be about to make one
        _LEGACY[settings.data_dir] = found
    return _LEGACY[settings.data_dir]


def place(settings: Settings, account_id: str) -> Place:
    if settings.hub:
        from .hub import known_name

        known_name(settings, account_id)  # its folder is named after the hub account
        return settings.place(account_id)
    return settings.place(account_id, legacy=account_id == legacy_account(settings))


def places(settings: Settings) -> list[Place]:
    """Every account on the install, active or not."""
    if not settings.database_path.exists():
        return []
    conn = connect(settings.database_path)
    try:
        if not _has_table(conn, "accounts"):
            return []
        ids = [row["id"] for row in conn.execute("SELECT id FROM accounts ORDER BY created_at, id")]
    finally:
        conn.close()
    return [place(settings, account_id) for account_id in ids]


def active_places(main: sqlite3.Connection, settings: Settings) -> list[Place]:
    ids = [r["id"] for r in main.execute("SELECT id FROM accounts WHERE status = 'active' ORDER BY id")]
    return [place(settings, account_id) for account_id in ids]


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone()
    return row is not None


# ---------------------------------------------------------------------------
# Accounts and their people


def get(main: sqlite3.Connection, account_id: str) -> sqlite3.Row:
    row: sqlite3.Row | None = main.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
    if row is None:
        raise not_found("Account", account_id)
    return row


def role_of(main: sqlite3.Connection, user_id: str, account_id: str) -> str | None:
    row = main.execute(
        "SELECT role FROM account_members WHERE user_id = ? AND account_id = ?", (user_id, account_id)
    ).fetchone()
    return row["role"] if row else None


def for_user(main: sqlite3.Connection, user_id: str) -> list[dict[str, Any]]:
    """The accounts someone can open, by name."""
    rows = main.execute(
        "SELECT a.id, a.name, a.status, m.role FROM accounts a"
        " JOIN account_members m ON m.account_id = a.id WHERE m.user_id = ?",
        (user_id,),
    ).fetchall()
    found = [
        {"id": r["id"], "name": r["name"] or "Untitled account", "status": r["status"], "role": r["role"]}
        for r in rows
    ]
    return sorted(found, key=lambda a: a["name"].lower())


def create(settings: Settings, main: sqlite3.Connection, name: str, owner_id: str | None) -> str:
    """A new, empty account, owned by `owner_id`. Its database is ready to use."""
    account_id = new_id("account")
    with transaction(main):
        main.execute(
            "INSERT INTO accounts (id, name, created_at, created_by) VALUES (?, ?, ?, ?)",
            (account_id, name.strip(), now(), owner_id),
        )
        if owner_id:
            add_member(main, account_id, owner_id, "owner")
    where = settings.place(account_id)
    try:
        migrate_account(settings, where.database_path, account_id)
        if name.strip():
            _name_business(where, name.strip())
    except Exception:
        with transaction(main):
            main.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
        shutil.rmtree(where.folder, ignore_errors=True)
        raise
    log.info("Created account %s (%s)", account_id, name)
    return account_id


def _name_business(where: Place, name: str) -> None:
    """A new account's business name starts as the account's name (Settings can change it)."""
    from .repositories.settings import Business, put_group

    conn = connect(where.database_path)
    try:
        with transaction(conn):
            put_group(conn, "business", Business(name=name, address=""))
    finally:
        conn.close()


def add_member(main: sqlite3.Connection, account_id: str, user_id: str, role: str) -> None:
    """Call inside a transaction. Changes the role if they're already a member."""
    if role not in ROLES:
        raise ValueError(f"Unknown role {role!r}")
    main.execute(
        "INSERT INTO account_members (account_id, user_id, role, created_at) VALUES (?, ?, ?, ?)"
        " ON CONFLICT (account_id, user_id) DO UPDATE SET role = excluded.role",
        (account_id, user_id, role, now()),
    )


def owner_count(main: sqlite3.Connection, account_id: str) -> int:
    count: int = main.execute(
        "SELECT COUNT(*) FROM account_members WHERE account_id = ? AND role = 'owner'", (account_id,)
    ).fetchone()[0]
    return count


def members(main: sqlite3.Connection, account_id: str) -> list[dict[str, Any]]:
    rows = main.execute(
        "SELECT u.id, u.email, u.name, u.created_at, u.last_login_at, m.role FROM account_members m"
        " JOIN users u ON u.id = m.user_id WHERE m.account_id = ? ORDER BY m.created_at, u.email",
        (account_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def size_of(where: Place) -> int:
    """Bytes on disk: the database and images."""
    if not where.folder.is_dir():
        return 0
    return sum(f.stat().st_size for f in where.folder.rglob("*") if f.is_file())


def summary(settings: Settings, main: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    """For the administrator's list."""
    where = place(settings, row["id"])
    owners = [
        r["email"]
        for r in main.execute(
            "SELECT u.email FROM account_members m JOIN users u ON u.id = m.user_id"
            " WHERE m.account_id = ? AND m.role = 'owner' ORDER BY u.email",
            (row["id"],),
        )
    ]
    people: int = main.execute(
        "SELECT COUNT(*) FROM account_members WHERE account_id = ?", (row["id"],)
    ).fetchone()[0]
    contacts = campaigns = 0
    if where.database_path.exists():
        conn = connect(where.database_path)
        try:
            contacts = conn.execute("SELECT COUNT(*) FROM contacts").fetchone()[0]
            campaigns = conn.execute("SELECT COUNT(*) FROM campaigns").fetchone()[0]
        finally:
            conn.close()
    return {
        "id": row["id"],
        "name": row["name"] or "Untitled account",
        "status": row["status"],
        "created_at": row["created_at"],
        "owners": owners,
        "people": people,
        "contacts": contacts,
        "campaigns": campaigns,
        "bytes": size_of(where),
        "public_base": where.public_base,
    }


def delete(settings: Settings, main: sqlite3.Connection, account_id: str) -> Path | None:
    """Remove an account and all its data for good. A final backup of its folder goes to the
    backups folder first (for the server's administrator; the app can't bring it back)."""
    row = get(main, account_id)
    where = place(settings, account_id)
    final: Path | None = None
    if where.folder.is_dir():
        settings.backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        base = settings.backup_dir / f"deleted-account-{account_id}-{stamp}"
        if where.database_path.exists():
            conn = connect(where.database_path)
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                conn.close()
        final = Path(shutil.make_archive(str(base), "gztar", root_dir=where.folder))
    with transaction(main):
        main.execute("UPDATE users SET last_account_id = NULL WHERE last_account_id = ?", (account_id,))
        main.execute("DELETE FROM accounts WHERE id = ?", (account_id,))  # members, keys go too
    shutil.rmtree(where.folder, ignore_errors=True)
    if row["legacy"]:
        _LEGACY.pop(settings.data_dir, None)
    log.info("Deleted account %s (final backup %s)", account_id, final)
    return final


def check_open(main: sqlite3.Connection, account_id: str) -> None:
    row = get(main, account_id)
    if row["status"] != "active":
        raise ProblemError(
            403, "account-suspended", "This account is suspended", "Ask the person who runs this install."
        )


# ---------------------------------------------------------------------------
# Upgrading a single-account install (0.7 and 0.8)


def upgrade_single(settings: Settings) -> list[str]:
    """Before 0.9 everything lived in data/mailstudio.db, with images in data/assets. Move
    them into data/accounts/<new id>/ and start a main database with the logins, sessions
    and API keys, so everyone carries on as before: every existing login owns the account,
    and the first one becomes the install's administrator. Links already sent keep working:
    the account keeps the install's plain public address.

    A copy of the old database goes to the backups folder first."""
    path = settings.database_path
    if not path.exists():
        return []
    old = connect(path)
    try:
        if not _has_table(old, "contacts"):
            return []  # already the main database
        old.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        settings.backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        copy = sqlite3.connect(settings.backup_dir / f"before-upgrade-to-0.9-{stamp}.db")
        try:
            old.backup(copy)
        finally:
            copy.close()
        users = (
            old.execute("SELECT * FROM users ORDER BY created_at").fetchall()
            if _has_table(old, "users")
            else []
        )
        sessions = old.execute("SELECT * FROM sessions").fetchall() if _has_table(old, "sessions") else []
        keys = old.execute("SELECT * FROM api_keys").fetchall() if _has_table(old, "api_keys") else []
        name_row = (
            old.execute("SELECT value FROM settings WHERE key = 'business'").fetchone()
            if _has_table(old, "settings")
            else None
        )
    finally:
        old.close()

    import json

    name = ""
    if name_row:
        try:
            name = str(json.loads(name_row["value"]).get("name") or "")
        except (ValueError, AttributeError):
            name = ""

    account_id = new_id("account")
    where = settings.place(account_id, legacy=True)
    where.folder.mkdir(parents=True)
    path.replace(where.database_path)
    for suffix in ("-wal", "-shm"):
        Path(f"{path}{suffix}").unlink(missing_ok=True)
    if settings.assets_dir.is_dir():
        settings.assets_dir.replace(where.assets_dir)

    from .db import migrate_main

    migrate_main(settings)
    main = connect(settings.database_path)
    try:
        with transaction(main):
            main.execute(
                "INSERT INTO accounts (id, name, legacy, created_at) VALUES (?, ?, 1, ?)",
                (account_id, name or "My account", now()),
            )
            for index, user in enumerate(users):
                main.execute(
                    "INSERT INTO users (id, email, name, password_hash, is_admin, created_at, last_login_at,"
                    " last_account_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        user["id"],
                        user["email"],
                        user["name"],
                        user["password_hash"],
                        1 if index == 0 else 0,
                        user["created_at"],
                        user["last_login_at"],
                        account_id,
                    ),
                )
                add_member(main, account_id, user["id"], "owner")
            for s in sessions:
                main.execute(
                    "INSERT INTO sessions (token_hash, user_id, account_id, csrf_token, created_at,"
                    " expires_at, last_seen_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        s["token_hash"],
                        s["user_id"],
                        account_id,
                        s["csrf_token"],
                        s["created_at"],
                        s["expires_at"],
                        s["last_seen_at"],
                    ),
                )
            for k in keys:
                main.execute(
                    "INSERT INTO api_keys (id, account_id, name, prefix, key_hash, scopes, created_at,"
                    " last_used_at, revoked_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        k["id"],
                        account_id,
                        k["name"],
                        k["prefix"],
                        k["key_hash"],
                        k["scopes"],
                        k["created_at"],
                        k["last_used_at"],
                        k["revoked_at"],
                    ),
                )
    finally:
        main.close()
    _LEGACY[settings.data_dir] = account_id
    log.info("Moved this install's data into account %s", account_id)
    return [account_id]


def account_id_from(value: str) -> str:
    """An account id from a URL, or a 404."""
    try:
        return valid_account_id(value)
    except ValueError:
        raise not_found("Account", value) from None
