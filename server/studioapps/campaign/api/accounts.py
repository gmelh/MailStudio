"""/api/v1/accounts, /api/v1/account and /api/v1/admin: the accounts on this install.

An account is one mailing setup, in a folder of its own. People switch between the accounts
they belong to; owners rename or delete theirs; the install's administrator sees every
account and can start, suspend or delete them.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Cookie, Request, Response
from pydantic import EmailStr, Field

from .. import accounts, registration, tenancy
from ..config import Settings
from ..db import transaction
from ..deps import AdminPrincipal, MainDb, OwnerKey, ReadKey, UserPrincipal, place_of
from ..errors import ProblemError
from ..schemas import Strict, normalise_email
from .auth import me_for

router = APIRouter(tags=["Accounts"])
SessionCookie = Annotated[str | None, Cookie(alias=accounts.SESSION_COOKIE)]
Name = Annotated[str, Field(min_length=1, max_length=200)]


class AccountIn(Strict):
    name: Name


class AccountDelete(Strict):
    confirm: Annotated[str, Field(max_length=200)]
    """The account's name, typed out, to show they mean it."""


class AccountStatus(Strict):
    status: Literal["active", "suspended"]


def _app(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def _session(token: str | None) -> str:
    if not token:
        raise ProblemError(401, "unauthorized", "Please log in", None)
    return token


@router.get("/accounts", summary="The accounts you can open")
def list_accounts(main: MainDb, person: UserPrincipal) -> dict[str, Any]:
    return {"data": tenancy.for_user(main, person.id), "open": person.account_id}


@router.post("/accounts/{account_id}/open", summary="Switch to another account")
def open_account(
    account_id: str, main: MainDb, person: UserPrincipal, ms_session: SessionCookie = None
) -> dict[str, Any]:
    if tenancy.role_of(main, person.id, account_id) is None:
        raise ProblemError(403, "not-a-member", "You don't belong to that account", None)
    tenancy.check_open(main, account_id)
    with transaction(main):
        accounts.open_account(main, _session(ms_session), person.id, account_id)
    assert person.csrf_token is not None
    return me_for(main, person.id, person.csrf_token, account_id)


@router.get("/account", summary="The open account")
def get_account(request: Request, main: MainDb, who: ReadKey) -> dict[str, Any]:
    assert who.account_id is not None
    row = tenancy.get(main, who.account_id)
    return {
        "id": row["id"],
        "name": row["name"],
        "status": row["status"],
        "created_at": row["created_at"],
        "role": who.role,
        "public_base": place_of(request).public_base,
        "people": len(tenancy.members(main, who.account_id)),
    }


@router.patch("/account", summary="Rename the open account (owners)")
def rename_account(body: AccountIn, request: Request, main: MainDb, who: OwnerKey) -> dict[str, Any]:
    assert who.account_id is not None
    with transaction(main):
        main.execute("UPDATE accounts SET name = ? WHERE id = ?", (body.name.strip(), who.account_id))
    return get_account(request, main, who)


@router.delete("/account", summary="Delete the open account permanently (owners)")
def delete_account(
    body: AccountDelete,
    request: Request,
    main: MainDb,
    who: OwnerKey,
    ms_session: SessionCookie = None,
) -> dict[str, Any]:
    """Everything in it goes: contacts, lists, campaigns, reports, images and settings. A
    final copy is kept in the server's backups folder for its administrator."""
    assert who.account_id is not None
    if who.kind != "user":
        raise ProblemError(403, "people-only", "Only a person can delete an account", None)
    row = tenancy.get(main, who.account_id)
    if body.confirm.strip().casefold() != (row["name"] or "").strip().casefold():
        raise ProblemError(
            422, "confirm-name", "Type the account's name to delete it", f"It's called “{row['name']}”."
        )
    tenancy.delete(_app(request), main, who.account_id)
    next_account = accounts.first_account(main, who.id)
    with transaction(main):
        accounts.open_account(main, _session(ms_session), who.id, next_account)
    assert who.csrf_token is not None
    return me_for(main, who.id, who.csrf_token, next_account)


# ---------------------------------------------------------------------------
# The install's administrator


@router.get("/admin/accounts", summary="Every account on this install (administrator)")
def admin_accounts(request: Request, main: MainDb, _: AdminPrincipal) -> dict[str, Any]:
    rows = main.execute("SELECT * FROM accounts ORDER BY created_at, id").fetchall()
    return {"data": [tenancy.summary(_app(request), main, r) for r in rows]}


@router.post("/admin/accounts", status_code=201, summary="Start a new account (administrator)")
def admin_create(
    body: AccountIn, request: Request, main: MainDb, person: AdminPrincipal, ms_session: SessionCookie = None
) -> dict[str, Any]:
    """The administrator owns it and it opens straight away; they can then add its people."""
    account_id = tenancy.create(_app(request), main, body.name, person.id)
    with transaction(main):
        accounts.open_account(main, _session(ms_session), person.id, account_id)
    assert person.csrf_token is not None
    return me_for(main, person.id, person.csrf_token, account_id)


@router.patch("/admin/accounts/{account_id}", summary="Suspend or reactivate an account (administrator)")
def admin_status(
    account_id: str, body: AccountStatus, request: Request, main: MainDb, _: AdminPrincipal
) -> dict[str, Any]:
    """A suspended account can't be opened and sends nothing; people can still unsubscribe."""
    tenancy.get(main, account_id)
    with transaction(main):
        main.execute("UPDATE accounts SET status = ? WHERE id = ?", (body.status, account_id))
    return tenancy.summary(_app(request), main, tenancy.get(main, account_id))


@router.delete("/admin/accounts/{account_id}", status_code=204, summary="Delete an account (administrator)")
def admin_delete(
    account_id: str, body: AccountDelete, request: Request, main: MainDb, _: AdminPrincipal
) -> Response:
    row = tenancy.get(main, account_id)
    if body.confirm.strip().casefold() != (row["name"] or "").strip().casefold():
        raise ProblemError(
            422, "confirm-name", "Type the account's name to delete it", f"It's called “{row['name']}”."
        )
    tenancy.delete(_app(request), main, account_id)  # its sessions are left with no account open
    return Response(status_code=204)


# ---------------------------------------------------------------------------
# The install's email, sign-up rule and invitations (administrator)


class EmailIn(Strict):
    host: Annotated[str, Field(max_length=255)] = ""
    port: Annotated[int, Field(ge=1, le=65535)] = 587
    username: Annotated[str, Field(max_length=255)] = ""
    password: Annotated[str | None, Field(max_length=1000)] = None
    """Leave out to keep the saved one."""
    security: Literal["starttls", "tls", "none"] = "starttls"
    from_name: Annotated[str, Field(max_length=200)] = "StudioApps Campaign"
    from_email: Annotated[str, Field(max_length=320)] = ""


class SignupIn(Strict):
    mode: Literal["closed", "invite", "open"]


class InviteIn(Strict):
    email: EmailStr
    name: Annotated[str, Field(max_length=200)] = ""


def _email_out(main: Any) -> dict[str, Any]:
    config = registration.install_email(main)
    return {
        **config.model_dump(exclude={"password"}),
        "password_set": bool(config.password),
        "configured": config.configured,
    }


@router.get("/admin/email", summary="The install's own email (administrator)")
def get_email(main: MainDb, _: AdminPrincipal) -> dict[str, Any]:
    """An SMTP server for sign-up confirmations, password resets and invitations. Separate
    from each account's sending service."""
    return _email_out(main)


@router.put("/admin/email", summary="Set the install's own email (administrator)")
def put_email(body: EmailIn, main: MainDb, _: AdminPrincipal) -> dict[str, Any]:
    current = registration.install_email(main)
    values = body.model_dump()
    if values["password"] is None:
        values["password"] = current.password
    with transaction(main):
        registration.save_install_email(main, registration.InstallEmail.model_validate(values))
        if not registration.email_ready(main):
            registration.set_mode(main, "closed")  # sign-up needs email
    return _email_out(main)


@router.post("/admin/email/test", summary="Send a test from the install's email (administrator)")
def test_email(main: MainDb, person: AdminPrincipal) -> dict[str, Any]:
    row = main.execute("SELECT email FROM users WHERE id = ?", (person.id,)).fetchone()
    registration.send(
        main,
        row["email"],
        "Campaign's email works",
        "This came from your Campaign install's own email settings, which send sign-up confirmations,"
        " password resets and invitations.",
    )
    return {"sent_to": row["email"]}


@router.get("/admin/signup", summary="Who can sign up (administrator)")
def get_signup(main: MainDb, _: AdminPrincipal) -> dict[str, Any]:
    return {"mode": registration.mode(main), "email": registration.email_ready(main)}


@router.put("/admin/signup", summary="Choose who can sign up (administrator)")
def put_signup(body: SignupIn, main: MainDb, _: AdminPrincipal) -> dict[str, Any]:
    """closed: only people owners add; invite: people you invite start their own account;
    open: anyone, after confirming their email."""
    with transaction(main):
        registration.set_mode(main, body.mode)
    return get_signup(main, _)


@router.post(
    "/admin/invitations", status_code=202, summary="Invite someone to start an account (administrator)"
)
def invite_account(body: InviteIn, request: Request, main: MainDb, person: AdminPrincipal) -> dict[str, Any]:
    email = normalise_email(body.email)
    registration.invite_account(
        main, _app(request).base_url.rstrip("/"), person.id, email=email, name=body.name.strip()
    )
    return {"email": email}
