"""/api/v1/users: the people in the open account, and their roles.

    owner   runs the account: Settings, the sending service, the domain, and its people;
    user    writes and sends campaigns and looks after contacts and lists.

Owners add people by email. Someone who can already log in to this install (perhaps for
another account) is simply added; someone new gets a login with a starting password to pass
on. An account always keeps at least one owner.
"""

from __future__ import annotations

import sqlite3
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Request, Response
from pydantic import EmailStr, Field

from .. import accounts, registration, tenancy
from ..auth import Principal
from ..db import transaction
from ..deps import MainDb, OwnerKey, ReadKey
from ..errors import ProblemError, not_found
from ..schemas import Strict, normalise_email

router = APIRouter(prefix="/users", tags=["People"])
Role = Literal["owner", "user"]


class UserCreate(Strict):
    name: Annotated[str, Field(min_length=1, max_length=200)]
    email: EmailStr
    role: Role = "user"
    password: Annotated[str, Field(max_length=200)] = ""
    """A starting password to pass on, for someone who can't log in to this install yet.
    They can change it after logging in. Not needed with `invite`."""
    invite: bool = False
    """Email them instead: an invitation link to choose their own password (needs the
    install's email), or, if they can already log in here, a note that they've been added."""


class UserUpdate(Strict):
    role: Role


def _people_only(who: Principal) -> str:
    if who.kind != "user" or who.account_id is None:
        raise ProblemError(403, "people-only", "This needs a logged-in owner", None)
    return who.account_id


def _member(main: sqlite3.Connection, account_id: str, user_id: str) -> dict[str, Any]:
    found = next((m for m in tenancy.members(main, account_id) if m["id"] == user_id), None)
    if found is None:
        raise not_found("User", user_id)
    return found


@router.get("", summary="The people in this account")
def list_users(main: MainDb, who: ReadKey) -> dict[str, Any]:
    """For people logged in to the account (not API keys)."""
    return {"data": tenancy.members(main, _people_only(who))}


@router.post("", status_code=201, summary="Add someone to this account (owners)")
def add_user(body: UserCreate, request: Request, main: MainDb, who: OwnerKey) -> dict[str, Any]:
    account_id = _people_only(who)
    email = normalise_email(body.email)
    if body.invite:
        base = request.app.state.settings.base_url.rstrip("/")
        result = registration.invite_member(
            main, base, who.id, account_id=account_id, email=email, name=body.name.strip(), role=body.role
        )
        if result["invited"]:
            return {
                "email": email,
                "name": body.name.strip(),
                "role": body.role,
                "invited": True,
                "new_login": False,
            }
        return {**_member(main, account_id, result["user_id"]), "invited": False, "new_login": False}
    existing = main.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
    if existing and tenancy.role_of(main, existing["id"], account_id):
        raise ProblemError(409, "already-member", "Already in this account", f"{email} is already here.")
    if existing is None:
        if not body.password:
            raise ProblemError(
                422, "password-needed", "Give them a starting password", f"{email} can't log in here yet."
            )
        problem = accounts.password_problem(body.password, email)
        if problem:
            raise ProblemError(422, "weak-password", "Choose a stronger password", problem)
    with transaction(main):
        user_id = (
            existing["id"]
            if existing
            else accounts.create_user(main, email=email, name=body.name, password=body.password)
        )
        tenancy.add_member(main, account_id, user_id, body.role)
    return {**_member(main, account_id, user_id), "new_login": existing is None, "invited": False}


@router.patch("/{user_id}", summary="Change someone's role (owners)")
def update_user(user_id: str, body: UserUpdate, main: MainDb, who: OwnerKey) -> dict[str, Any]:
    account_id = _people_only(who)
    current = _member(main, account_id, user_id)
    if current["role"] == "owner" and body.role != "owner" and tenancy.owner_count(main, account_id) == 1:
        raise ProblemError(
            409, "last-owner", "An account needs an owner", "Make someone else an owner first."
        )
    with transaction(main):
        tenancy.add_member(main, account_id, user_id, body.role)
    return _member(main, account_id, user_id)


@router.delete("/{user_id}", status_code=204, summary="Remove someone from this account (owners)")
def remove_user(user_id: str, main: MainDb, who: OwnerKey) -> Response:
    """They can't open this account any more. If it was their only account, their login goes too."""
    account_id = _people_only(who)
    if user_id == who.id:
        raise ProblemError(
            409, "cant-remove-self", "Can't remove yourself", "Ask another owner to remove you."
        )
    current = _member(main, account_id, user_id)
    if current["role"] == "owner" and tenancy.owner_count(main, account_id) == 1:
        raise ProblemError(409, "last-owner", "An account needs an owner", None)
    with transaction(main):
        main.execute(
            "DELETE FROM account_members WHERE account_id = ? AND user_id = ?", (account_id, user_id)
        )
        main.execute(
            "UPDATE sessions SET account_id = NULL WHERE user_id = ? AND account_id = ?",
            (user_id, account_id),
        )
        main.execute(
            "DELETE FROM users WHERE id = ? AND is_admin = 0"
            " AND NOT EXISTS (SELECT 1 FROM account_members WHERE user_id = users.id)",
            (user_id,),
        )
    return Response(status_code=204)
