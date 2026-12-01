"""Signing up, forgotten passwords and invitations: everything done by an emailed link.

Who can sign up is the administrator's choice (All accounts → Sign-up):

    closed   only people already here, and people owners add (the default);
    invite   people the administrator invites to start an account of their own;
    open     anyone, after confirming their email address.

Signing up makes a login and an account of the person's own, which they own. Owners invite
people into their account by email; someone who can already log in here is simply added.

Links go out through the install's own email settings (an SMTP server the administrator sets
up, separate from any account's sending service). Without them nobody can sign up or reset a
password by email, and owners add people with a starting password as before.

Links last: sign-up confirmation 24 hours, password reset 1 hour, invitations 7 days.
Asking for a link never reveals whether an address has a login.
"""

from __future__ import annotations

import hashlib
import html
import json
import secrets
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import Field

from . import accounts, mailer, tenancy
from .config import Settings
from .db import now, transaction
from .errors import ProblemError
from .repositories.settings import Smtp

MODES = ("closed", "invite", "open")
LIFETIMES = {"verify": timedelta(hours=24), "reset": timedelta(hours=1), "invite": timedelta(days=7)}
ROLE_NAMES = {"owner": "an owner", "user": "a user"}


class InstallEmail(Smtp):
    """The install's own email: sign-up confirmations, password resets, invitations."""

    from_name: str = Field("StudioApps Campaign", max_length=200)
    from_email: str = Field("", max_length=320)

    @property
    def configured(self) -> bool:
        return bool(self.host and self.from_email)


# ---------------------------------------------------------------------------
# Install settings (main database)


def _get(main: sqlite3.Connection, key: str) -> Any:
    row = main.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return json.loads(row["value"]) if row else None


def _put(main: sqlite3.Connection, key: str, value: Any) -> None:
    main.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)"
        " ON CONFLICT (key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (key, json.dumps(value), now()),
    )


def install_email(main: sqlite3.Connection) -> InstallEmail:
    return InstallEmail.model_validate(_get(main, "email") or {})


def save_install_email(main: sqlite3.Connection, value: InstallEmail) -> None:
    _put(main, "email", value.model_dump())


def email_ready(main: sqlite3.Connection) -> bool:
    return install_email(main).configured


def mode(main: sqlite3.Connection) -> str:
    value = _get(main, "registration")
    return value if value in MODES else "closed"


def set_mode(main: sqlite3.Connection, value: str) -> None:
    if value not in MODES:
        raise ValueError(value)
    if value != "closed" and not email_ready(main):
        raise ProblemError(
            409, "email-not-set-up", "Set up email first", "Sign-up and invitations are confirmed by email."
        )
    _put(main, "registration", value)


# ---------------------------------------------------------------------------
# Links


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _issue(
    main: sqlite3.Connection,
    purpose: str,
    email: str,
    *,
    user_id: str | None = None,
    data: dict[str, Any] | None = None,
    created_by: str | None = None,
) -> str:
    """Make a link token (inside a write transaction). Earlier unused ones of the same kind
    for the same address stop working."""
    token = secrets.token_urlsafe(32)
    moment = datetime.now(UTC)
    main.execute("DELETE FROM email_tokens WHERE expires_at < ?", (_iso(moment),))
    main.execute(
        "UPDATE email_tokens SET used_at = ? WHERE email = ? AND purpose = ? AND used_at IS NULL",
        (_iso(moment), email, purpose),
    )
    main.execute(
        "INSERT INTO email_tokens (token_hash, purpose, email, user_id, data, created_by, created_at,"
        " expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            _hash(token),
            purpose,
            email,
            user_id,
            json.dumps(data or {}),
            created_by,
            _iso(moment),
            _iso(moment + LIFETIMES[purpose]),
        ),
    )
    return token


def peek(main: sqlite3.Connection, token: str, purpose: str) -> sqlite3.Row:
    """A link that's still good (not used, not expired), or a 410."""
    row = main.execute(
        "SELECT * FROM email_tokens WHERE token_hash = ? AND purpose = ?", (_hash(token), purpose)
    ).fetchone()
    if row is None or row["used_at"] or datetime.fromisoformat(row["expires_at"]) < datetime.now(UTC):
        raise ProblemError(
            410,
            "link-expired",
            "That link has expired or been used",
            "Ask whoever invited you to send another." if purpose == "invite" else "Ask for a new one.",
        )
    found: sqlite3.Row = row
    return found


def _use(main: sqlite3.Connection, token: str, purpose: str) -> sqlite3.Row:
    row = peek(main, token, purpose)
    main.execute("UPDATE email_tokens SET used_at = ? WHERE token_hash = ?", (now(), row["token_hash"]))
    return row


def send(main: sqlite3.Connection, to: str, subject: str, text: str) -> None:
    """Send one plain message through the install's email."""
    config = install_email(main)
    if not config.configured:
        raise ProblemError(409, "email-not-set-up", "Email isn't set up on this install", None)
    paragraphs = "".join(
        f"<p>{html.escape(part).replace(chr(10), '<br>')}</p>" for part in text.split("\n\n")
    )
    body = (
        '<!doctype html><html><body style="font:16px/1.5 -apple-system,Segoe UI,Arial,sans-serif;'
        f'color:#2f2a22;max-width:560px;margin:24px auto;padding:0 16px">{paragraphs}</body></html>'
    )
    message = mailer.build(
        mailer.Message(
            to=to,
            from_name=config.from_name,
            from_email=config.from_email,
            reply_to="",
            subject=subject,
            html=body,
            text=text,
            unsubscribe_url="",
        )
    )
    try:
        mailer.send_smtp(config, [message])
    except mailer.SmtpError as exc:
        raise ProblemError(502, "email-failed", "The email couldn't be sent", str(exc)) from None


# ---------------------------------------------------------------------------
# Signing up


def register(
    main: sqlite3.Connection, base: str, *, name: str, email: str, password: str, account_name: str = ""
) -> None:
    """Email a link to confirm the address. Nothing is made until it's followed. Someone who
    already has a login is told so by email instead, so this never reveals who's here."""
    if mode(main) != "open":
        raise ProblemError(
            403, "signup-closed", "Sign-up isn't open here", "Ask whoever runs it for an invitation."
        )
    problem = accounts.password_problem(password, email)
    if problem:
        raise ProblemError(422, "weak-password", "Choose a stronger password", problem)
    if main.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
        send(
            main,
            email,
            "You already have a Campaign login",
            "Someone (hopefully you) tried to sign up with this address, but it already has a login.\n\n"
            f"Log in at {base}/ - or if you've forgotten the password, reset it there.",
        )
        return
    with transaction(main):
        token = _issue(
            main,
            "verify",
            email,
            data={"name": name, "password_hash": accounts.hash_password(password), "account": account_name},
        )
    send(
        main,
        email,
        "Confirm your email to finish signing up",
        f"Hi {name},\n\nFollow this link to confirm your email address and start using Campaign:\n\n"
        f"{base}/verify?token={token}\n\n"
        "The link works for 24 hours. If you didn't sign up, ignore this email.",
    )


def verify(settings: Settings, main: sqlite3.Connection, token: str) -> str:
    """Follow a sign-up link: the login and an account of their own. Returns the user's id."""
    with transaction(main):
        row = _use(main, token, "verify")
        data = json.loads(row["data"])
        if main.execute("SELECT 1 FROM users WHERE email = ?", (row["email"],)).fetchone():
            raise ProblemError(409, "already-signed-up", "Already signed up", "Log in instead.")
        user_id = accounts.create_user(
            main, email=row["email"], name=data["name"], password=secrets.token_hex(8)
        )
        main.execute("UPDATE users SET password_hash = ? WHERE id = ?", (data["password_hash"], user_id))
    tenancy.create(settings, main, data.get("account") or data["name"], user_id)
    return user_id


# ---------------------------------------------------------------------------
# Forgotten passwords


def forgot(main: sqlite3.Connection, base: str, email: str) -> None:
    """Email a reset link if the address has a login (and say nothing either way)."""
    if not email_ready(main):
        raise ProblemError(
            409,
            "email-not-set-up",
            "Can't send reset links here",
            "Ask whoever runs this Campaign install to reset it (campaign reset-password).",
        )
    user = main.execute("SELECT id, name FROM users WHERE email = ?", (email,)).fetchone()
    if user is None:
        return
    with transaction(main):
        token = _issue(main, "reset", email, user_id=user["id"])
    send(
        main,
        email,
        "Reset your Campaign password",
        f"Hi {user['name'] or 'there'},\n\nFollow this link to choose a new password:\n\n"
        f"{base}/reset?token={token}\n\n"
        "It works for an hour. If you didn't ask, ignore this email: your password hasn't changed.",
    )


def reset(main: sqlite3.Connection, token: str, password: str) -> str:
    """Set the new password. Every session of that login ends."""
    with transaction(main):
        row = _use(main, token, "reset")
        problem = accounts.password_problem(password, row["email"])
        if problem:
            raise ProblemError(422, "weak-password", "Choose a stronger password", problem)
        main.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (accounts.hash_password(password), row["user_id"]),
        )
        main.execute("DELETE FROM sessions WHERE user_id = ?", (row["user_id"],))
    return str(row["user_id"])


# ---------------------------------------------------------------------------
# Invitations


def invite_member(
    main: sqlite3.Connection,
    base: str,
    inviter_id: str,
    *,
    account_id: str,
    email: str,
    name: str,
    role: str,
) -> dict[str, Any]:
    """Into an account. Someone who can already log in here is simply added (and told by email);
    anyone else gets a link to choose their password."""
    inviter = main.execute("SELECT name, email FROM users WHERE id = ?", (inviter_id,)).fetchone()
    who = inviter["name"] or inviter["email"]
    account_name = tenancy.get(main, account_id)["name"]
    existing = main.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
    if existing:
        if tenancy.role_of(main, existing["id"], account_id):
            raise ProblemError(409, "already-member", "Already in this account", f"{email} is already here.")
        with transaction(main):
            tenancy.add_member(main, account_id, existing["id"], role)
        send(
            main,
            email,
            f"You've been added to {account_name} in Campaign",
            f"{who} has added you to {account_name} as {ROLE_NAMES[role]}.\n\n"
            f"Log in at {base}/ and choose it from the account menu at the top right.",
        )
        return {"user_id": existing["id"], "invited": False}
    with transaction(main):
        token = _issue(
            main,
            "invite",
            email,
            data={
                "kind": "member",
                "account_id": account_id,
                "role": role,
                "name": name,
                "account": account_name,
            },
            created_by=inviter_id,
        )
    send(
        main,
        email,
        f"{who} invited you to {account_name} in Campaign",
        f"Hi {name or 'there'},\n\n{who} has invited you to work on {account_name}'s emails in Campaign"
        f" (as {ROLE_NAMES[role]}).\n\nChoose your password here:\n\n{base}/invite?token={token}\n\n"
        "The link works for 7 days.",
    )
    return {"user_id": None, "invited": True}


def invite_account(main: sqlite3.Connection, base: str, inviter_id: str, *, email: str, name: str) -> None:
    """The administrator invites someone to start an account of their own."""
    if main.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
        raise ProblemError(
            409,
            "already-here",
            "Already has a login",
            "Start an account for them and add them to it instead.",
        )
    inviter = main.execute("SELECT name, email FROM users WHERE id = ?", (inviter_id,)).fetchone()
    who = inviter["name"] or inviter["email"]
    with transaction(main):
        token = _issue(main, "invite", email, data={"kind": "account", "name": name}, created_by=inviter_id)
    send(
        main,
        email,
        "You're invited to StudioApps Campaign",
        f"Hi {name or 'there'},\n\n{who} has invited you to send your email campaigns with "
        "StudioApps Campaign.\n\n"
        f"Set up your login here:\n\n{base}/invite?token={token}\n\nThe link works for 7 days.",
    )


def invitation(main: sqlite3.Connection, token: str) -> dict[str, Any]:
    """What an invitation is for, to show before it's accepted."""
    row = peek(main, token, "invite")
    data = json.loads(row["data"])
    inviter = main.execute("SELECT name, email FROM users WHERE id = ?", (row["created_by"],)).fetchone()
    return {
        "email": row["email"],
        "kind": data["kind"],
        "name": data.get("name", ""),
        "account": data.get("account"),
        "role": data.get("role"),
        "invited_by": (inviter["name"] or inviter["email"]) if inviter else "",
    }


def accept(
    settings: Settings, main: sqlite3.Connection, token: str, name: str, password: str, account_name: str = ""
) -> str:
    """Accept an invitation: the login, and the account they were invited to (or one of their own)."""
    with transaction(main):
        row = _use(main, token, "invite")
        data = json.loads(row["data"])
        problem = accounts.password_problem(password, row["email"])
        if problem:
            raise ProblemError(422, "weak-password", "Choose a stronger password", problem)
        if main.execute("SELECT 1 FROM users WHERE email = ?", (row["email"],)).fetchone():
            raise ProblemError(409, "already-here", "Already has a login", "Log in instead.")
        user_id = accounts.create_user(main, email=row["email"], name=name, password=password)
        if data["kind"] == "member":
            if not main.execute("SELECT 1 FROM accounts WHERE id = ?", (data["account_id"],)).fetchone():
                raise ProblemError(410, "gone", "That account is no longer here", None)
            tenancy.add_member(main, data["account_id"], user_id, data["role"])
    if data["kind"] == "account":
        tenancy.create(settings, main, account_name or name, user_id)
    return user_id
