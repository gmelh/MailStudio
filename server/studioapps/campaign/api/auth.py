"""/api/v1/auth: first-run setup, login, logout, and the current user.

All of this is in the main database. The first person to set up an install becomes its
administrator and the owner of its first account."""

from __future__ import annotations

import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, Cookie, Request, Response
from pydantic import EmailStr, Field

from .. import accounts, registration, tenancy
from ..config import Settings
from ..db import transaction
from ..deps import MainDb, UserPrincipal
from ..errors import ProblemError
from ..schemas import Strict, normalise_email

router = APIRouter(prefix="/auth", tags=["Login"])
Password = Annotated[str, Field(min_length=1, max_length=200)]
SessionCookie = Annotated[str | None, Cookie(alias=accounts.SESSION_COOKIE)]


class Setup(Strict):
    name: Annotated[str, Field(min_length=1, max_length=200)]
    email: EmailStr
    password: Password
    account: Annotated[str, Field(max_length=200)] = ""
    """A name for the first account, usually the business (it can be changed later)."""


class Login(Strict):
    email: EmailStr
    password: Password


Token = Annotated[str, Field(min_length=20, max_length=100)]
Name = Annotated[str, Field(min_length=1, max_length=200)]


class RegisterIn(Strict):
    name: Name
    email: EmailStr
    password: Password
    account: Annotated[str, Field(max_length=200)] = ""
    """What to call their account (usually the business). Default: their name."""


class TokenIn(Strict):
    token: Token


class ForgotIn(Strict):
    email: EmailStr


class ResetIn(Strict):
    token: Token
    password: Password


class AcceptIn(Strict):
    token: Token
    name: Name
    password: Password
    account: Annotated[str, Field(max_length=200)] = ""
    """For an invitation to start an account: what to call it."""


class PasswordChange(Strict):
    current_password: Password
    new_password: Password


def _set_cookie(response: Response, request: Request, token: str) -> None:
    app: Settings = request.app.state.settings
    response.set_cookie(
        accounts.SESSION_COOKIE,
        token,
        max_age=int(accounts.SESSION_LIFETIME.total_seconds()),
        httponly=True,
        secure=app.secure_cookies,
        samesite="lax",
        path="/",
    )


def me_for(main: sqlite3.Connection, user_id: str, csrf_token: str, account_id: str | None) -> dict[str, Any]:
    """The logged-in person, the accounts they can open, and the one that's open."""
    row = main.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    mine = tenancy.for_user(main, user_id)
    current = next((a for a in mine if a["id"] == account_id), None)
    return {"user": accounts.public_user(row), "csrf_token": csrf_token, "accounts": mine, "account": current}


def _session_me(main: sqlite3.Connection, token: str) -> dict[str, Any]:
    session = accounts.load_session(main, token)
    assert session is not None
    return me_for(main, session.user_id, session.csrf_token, session.account_id)


@router.get("/status", summary="Is setup needed, and who is logged in?")
def status(conn: MainDb, request: Request, ms_session: SessionCookie = None) -> dict[str, Any]:
    """Public. The web app calls this first to choose between the setup, login and main screens."""
    if getattr(request.state, "hub_account_id", None) is not None:
        from ..hub import principal

        person = principal(request, conn)
        return {
            "setup_required": False,
            "hub": True,
            "user": me_for(conn, person.id, person.csrf_token or "", person.account_id) if person else None,
            "signup": "closed",
            "email": registration.email_ready(conn),
        }
    session = accounts.load_session(conn, ms_session) if ms_session else None
    return {
        "setup_required": accounts.user_count(conn) == 0,
        "hub": False,
        "user": me_for(conn, session.user_id, session.csrf_token, session.account_id) if session else None,
        "signup": registration.mode(conn),
        "email": registration.email_ready(conn),
    }


@router.post("/setup", summary="Set up the install: its administrator and first account")
def setup(body: Setup, request: Request, response: Response, conn: MainDb) -> dict[str, Any]:
    """Only works while the install has nobody who can log in. The first person becomes the
    install's administrator and owns its first account (or, after an upgrade from a single
    account install that had nobody yet, that account)."""
    email = normalise_email(body.email)
    problem = accounts.password_problem(body.password, email)
    if problem:
        raise ProblemError(422, "weak-password", "Choose a stronger password", problem)
    app: Settings = request.app.state.settings
    with transaction(conn):
        if accounts.user_count(conn):
            raise ProblemError(
                409, "already-set-up", "Already set up", "This install already has someone who can log in."
            )
        user_id = accounts.create_user(
            conn, email=email, name=body.name, password=body.password, is_admin=True
        )
        orphans = [r["id"] for r in conn.execute("SELECT id FROM accounts")]
        for account_id in orphans:
            tenancy.add_member(conn, account_id, user_id, "owner")
    if not orphans:
        tenancy.create(app, conn, body.account.strip() or "My account", user_id)
    with transaction(conn):
        token = accounts.start_session(conn, user_id)
    _set_cookie(response, request, token)
    return _session_me(conn, token)


@router.post("/login", summary="Log in")
def login(body: Login, request: Request, response: Response, conn: MainDb) -> dict[str, Any]:
    throttle: accounts.LoginThrottle = request.app.state.login_throttle
    email = normalise_email(body.email)
    keys = (f"email:{email}", f"ip:{request.client.host if request.client else '-'}")
    if throttle.blocked(*keys):
        raise ProblemError(429, "too-many-attempts", "Too many attempts", "Wait 15 minutes and try again.")
    user = accounts.authenticate_password(conn, email, body.password)
    if user is None:
        throttle.failed(*keys)
        raise ProblemError(401, "bad-login", "Wrong email or password", None)
    throttle.succeeded(keys[0])
    with transaction(conn):
        token = accounts.start_session(conn, user["id"])
    _set_cookie(response, request, token)
    return _session_me(conn, token)


@router.post("/logout", status_code=204, summary="Log out")
def logout(
    request: Request, response: Response, conn: MainDb, _: UserPrincipal, ms_session: SessionCookie = None
) -> None:
    if ms_session:
        with transaction(conn):
            accounts.end_session(conn, ms_session)
    response.delete_cookie(accounts.SESSION_COOKIE, path="/")


@router.get("/me", summary="The logged-in user, their accounts and the open one")
def me(conn: MainDb, person: UserPrincipal) -> dict[str, Any]:
    assert person.csrf_token is not None
    return me_for(conn, person.id, person.csrf_token, person.account_id)


@router.post("/password", status_code=204, summary="Change your password")
def change_password(
    body: PasswordChange, conn: MainDb, person: UserPrincipal, ms_session: SessionCookie = None
) -> None:
    """Also logs out every other session of this login."""
    row = conn.execute("SELECT email, password_hash FROM users WHERE id = ?", (person.id,)).fetchone()
    if not accounts.check_password(body.current_password, row["password_hash"]):
        raise ProblemError(422, "bad-password", "Current password is wrong", None)
    problem = accounts.password_problem(body.new_password, row["email"])
    if problem:
        raise ProblemError(422, "weak-password", "Choose a stronger password", problem)
    with transaction(conn):
        conn.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (accounts.hash_password(body.new_password), person.id),
        )
        accounts.end_other_sessions(conn, person.id, ms_session)


# ---------------------------------------------------------------------------
# Signing up, forgotten passwords and invitations (see registration.py)


def _base(request: Request) -> str:
    app: Settings = request.app.state.settings
    return app.base_url.rstrip("/")


def _limit(request: Request, what: str) -> None:
    """Counts every request from an address, so these can't be used to send floods of email."""
    throttle: accounts.LoginThrottle = request.app.state.login_throttle
    key = f"{what}:{request.client.host if request.client else '-'}"
    if throttle.blocked(key):
        raise ProblemError(429, "too-many-attempts", "Too many attempts", "Wait 15 minutes and try again.")
    throttle.failed(key)


def _signed_in(
    request: Request, response: Response, conn: sqlite3.Connection, user_id: str
) -> dict[str, Any]:
    with transaction(conn):
        token = accounts.start_session(conn, user_id)
    _set_cookie(response, request, token)
    return _session_me(conn, token)


@router.post("/register", status_code=202, summary="Sign up (when sign-up is open)")
def register(body: RegisterIn, request: Request, conn: MainDb) -> dict[str, Any]:
    """Emails a link to confirm the address; nothing is made until it's followed."""
    _limit(request, "register")
    email = normalise_email(body.email)
    registration.register(
        conn,
        _base(request),
        name=body.name.strip(),
        email=email,
        password=body.password,
        account_name=body.account,
    )
    return {"email": email}


@router.post("/verify", summary="Confirm a sign-up and log in")
def verify(body: TokenIn, request: Request, response: Response, conn: MainDb) -> dict[str, Any]:
    user_id = registration.verify(request.app.state.settings, conn, body.token)
    return _signed_in(request, response, conn, user_id)


@router.post("/forgot", status_code=202, summary="Email a link to reset a forgotten password")
def forgot(body: ForgotIn, request: Request, conn: MainDb) -> dict[str, Any]:
    """Says the same whether or not the address has a login."""
    _limit(request, "forgot")
    email = normalise_email(body.email)
    registration.forgot(conn, _base(request), email)
    return {"email": email}


@router.post("/reset", status_code=204, summary="Choose a new password from a reset link")
def reset(body: ResetIn, conn: MainDb) -> None:
    """Every session of that login ends; log in with the new password."""
    registration.reset(conn, body.token, body.password)


@router.get("/invitation", summary="What an invitation link is for")
def invitation(token: Token, conn: MainDb) -> dict[str, Any]:
    return registration.invitation(conn, token)


@router.post("/accept", summary="Accept an invitation and log in")
def accept(body: AcceptIn, request: Request, response: Response, conn: MainDb) -> dict[str, Any]:
    user_id = registration.accept(
        request.app.state.settings, conn, body.token, body.name.strip(), body.password, body.account.strip()
    )
    return _signed_in(request, response, conn, user_id)
