"""Running behind StudioHub (STUDIO_HUB=on).

StudioHub signs people in, says which apps they may open and with what role, and sends
every request for MailStudio through its gateway (Caddy) at STUDIO_BASE_PATH, e.g. /mail.
The gateway adds X-Studio-* headers saying which account and person a request is for.

StudioHub's accounts are MailStudio's accounts, with the same ids, and its roles are
MailStudio's (owner, user). Here MailStudio:

- believes the headers, and X-Forwarded-For, only from the gateway (STUDIO_GATEWAY_IPS);
- keeps each account's data in the hub's account folder, `<hub data>/<username>/mail/`, and
  its main database (people, accounts, members, API keys) in `<hub data>/_apps/mail/`;
- knows people by the hub's id, adding anyone it hasn't met yet as they arrive, with the
  role the hub gives them in that account;
- leaves signing in, signing up, invitations and managing people to the hub;
- answers the hub's own calls at /_studio/..., which the gateway never lets a browser reach,
  checking the hub's signed token (EdDSA, keys from the hub's /.well-known/jwks.json).

Without STUDIO_HUB nothing here is used, and MailStudio runs exactly as before.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import sqlite3
import threading
import time
import urllib.request
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Annotated, Any
from urllib.parse import quote, unquote

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import APIRouter, Depends, Header, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from . import __version__, tenancy
from .auth import ALL_SCOPES, Principal
from .config import ACCOUNT_NAME, HUB_ACCOUNT_NAMES, Settings, valid_account_id
from .db import connect, migrate_account, now, transaction
from .errors import ProblemError, not_found, problem_response
from .ids import new_id

log = logging.getLogger("mailstudio")

SLUG = "mail"
NO_LOCAL_PASSWORD = "!"
"""The password hash of someone who can't log in to MailStudio itself: they come from the hub."""

ROLES = [{"id": "owner", "name": "Owner"}, {"id": "user", "name": "User"}]

MANIFEST: dict[str, Any] = {
    "slug": SLUG,
    "name": "MailStudio",
    "version": __version__,
    "contract": 1,
    "roles": ROLES,
    "default_role": "user",
    "port": 8080,
    # Unsubscribe and confirmation pages, signup forms, web versions, provider webhooks,
    # images in sent emails and social icons work without anyone signed in.
    "public_paths": ["/u/", "/c/", "/f/", "/v/", "/webhooks/", "/assets/", "/social/"],
    # Scripts may call the API with one of the account's own API keys.
    "api_paths": ["/api/v1/"],
}

ASGIApp = Callable[[MutableMapping[str, Any], Any, Any], Awaitable[None]]


def _role(value: str) -> str:
    return value if value in tenancy.ROLES else "user"


# ---------------------------------------------------------------------------
# Accounts: the hub's, with their folders


def known_name(settings: Settings, account_id: str) -> str:
    """The hub username (folder name) of an account MailStudio already has."""
    name = HUB_ACCOUNT_NAMES.get(account_id)
    if name is not None:
        return name
    main = connect(settings.database_path)
    try:
        row = main.execute("SELECT hub_username FROM accounts WHERE id = ?", (account_id,)).fetchone()
    finally:
        main.close()
    if row is None or not row["hub_username"]:
        raise not_found("Account", account_id)
    HUB_ACCOUNT_NAMES[account_id] = row["hub_username"]
    return str(row["hub_username"])


_ready: set[tuple[str, str]] = set()
"""(main database, account id) pairs set up in this process."""
_ready_lock = threading.Lock()


def ensure_account(settings: Settings, account_id: str, username: str) -> None:
    """The hub's account, as a MailStudio account with the same id and its database ready."""
    done = (str(settings.database_path), account_id)
    if done in _ready:
        return
    valid_account_id(account_id)
    if not ACCOUNT_NAME.match(username):
        raise ProblemError(404, "no-account", "No such account")
    with _ready_lock:
        if done in _ready:
            return
        main = connect(settings.database_path)
        try:
            with transaction(main):
                row = main.execute("SELECT hub_username FROM accounts WHERE id = ?", (account_id,)).fetchone()
                if row is None:
                    main.execute(
                        "INSERT INTO accounts (id, name, created_at, hub_username) VALUES (?, ?, ?, ?)",
                        (account_id, username, now(), username),
                    )
                elif row["hub_username"] != username:
                    # Usernames don't change in the hub; if one ever did, the folder stays put.
                    log.warning(
                        "Account %s is %s in the hub, %s here", account_id, username, row["hub_username"]
                    )
                    username = row["hub_username"] or username
                    main.execute(
                        "UPDATE accounts SET hub_username = ? WHERE id = ? AND hub_username IS NULL",
                        (username, account_id),
                    )
        finally:
            main.close()
        HUB_ACCOUNT_NAMES[account_id] = username
        migrate_account(settings, settings.place(account_id).database_path, account_id)
        _ready.add(done)


def account_by_name(main: sqlite3.Connection, username: str) -> str:
    row = main.execute("SELECT id FROM accounts WHERE hub_username = ?", (username,)).fetchone()
    if row is None:
        raise not_found("Account", username)
    return str(row["id"])


# ---------------------------------------------------------------------------
# People


def upsert_user(main: sqlite3.Connection, hub_id: str, email: str, name: str) -> str:
    """Call inside a transaction. The person's row, created or brought up to date. Someone
    who already has a MailStudio login with the same email is linked to it."""
    email = email.strip().lower()
    row = main.execute("SELECT id FROM users WHERE hub_user_id = ?", (hub_id,)).fetchone()
    if row is None:
        row = main.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
    if row is not None:
        main.execute(
            "UPDATE users SET hub_user_id = ?, email = ?, name = ? WHERE id = ?",
            (hub_id, email, name, row["id"]),
        )
        found: str = row["id"]
        return found
    user_id = new_id("user")
    main.execute(
        "INSERT INTO users (id, email, name, password_hash, created_at, hub_user_id)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (user_id, email, name, NO_LOCAL_PASSWORD, now(), hub_id),
    )
    return user_id


def principal(request: Request, main: sqlite3.Connection) -> Principal | None:
    """The person the gateway says this is, in the account it names, or None (a public page,
    or a script with an API key). The gateway has already checked their session, their access
    and, for changes, their security token, so the headers are the whole answer."""
    hub_id = request.headers.get("x-studio-user", "")
    account_id: str | None = getattr(request.state, "hub_account_id", None)
    if not hub_id or account_id is None:
        return None
    email = request.headers.get("x-studio-email", "").strip().lower()
    name = unquote(request.headers.get("x-studio-name", ""))
    role = _role(request.headers.get("x-studio-role", "user"))
    row = main.execute(
        "SELECT u.id, u.email, u.name, m.role FROM users u"
        " LEFT JOIN account_members m ON m.user_id = u.id AND m.account_id = ?"
        " WHERE u.hub_user_id = ?",
        (account_id, hub_id),
    ).fetchone()
    if row is None or (row["email"], row["name"], row["role"]) != (email, name, role):
        with transaction(main):
            user_id = upsert_user(main, hub_id, email, name)
            tenancy.add_member(main, account_id, user_id, role)
    else:
        user_id = row["id"]
    return Principal(
        user_id,
        name or email,
        ALL_SCOPES,
        "user",
        request.headers.get("x-studio-csrf", ""),
        account_id=account_id,
        role=role,
        is_admin=False,
    )


# ---------------------------------------------------------------------------
# The gateway: only it may say who someone is


class GatewayOnly:
    """Outermost layer. Requests under the base path must come from the gateway; only then is
    X-Forwarded-For used for the visitor's address (the next layer trusts the gateway alone).
    /_studio/ (the hub's own calls, on the internal network) has its signed token instead."""

    def __init__(self, app: ASGIApp, gateway_ips: tuple[str, ...]) -> None:
        self.app = app
        self.gateway_ips = gateway_ips

    async def __call__(self, scope: MutableMapping[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        path: str = scope.get("path", "")
        peer = (scope.get("client") or ("", 0))[0]
        if path == "/_studio" or path.startswith("/_studio/") or peer in self.gateway_ips:
            return await self.app(scope, receive, send)
        body = json.dumps(
            {
                "type": "https://mailstudio.email/problems/not-through-gateway",
                "title": "Open MailStudio from StudioHub",
                "status": 403,
            }
        ).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 403,
                "headers": [(b"content-type", b"application/problem+json")],
            }
        )
        await send({"type": "http.response.body", "body": body})
        return None


# What the hub does instead, behind it: MailStudio's own logins, sign-up, invitations,
# account switching and administration, and adding or removing people.
_HUB_DOES = [
    (
        frozenset({"POST"}),
        re.compile(r"^/api/v1/auth/(setup|login|logout|password|register|verify|forgot|reset|accept)$"),
    ),
    (frozenset({"GET"}), re.compile(r"^/api/v1/auth/invitation$")),
    (frozenset({"POST"}), re.compile(r"^/api/v1/accounts/[^/]+/open$")),
    (frozenset({"DELETE"}), re.compile(r"^/api/v1/account$")),
    (frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"}), re.compile(r"^/api/v1/admin(/.*)?$")),
    (frozenset({"POST", "PATCH", "DELETE"}), re.compile(r"^/api/v1/users(/.*)?$")),
]


def install_scope(app: Any, settings: Settings) -> None:
    """Every request under the base path is for the account the gateway names."""
    from starlette.concurrency import run_in_threadpool

    @app.middleware("http")  # type: ignore[untyped-decorator]
    async def account_scope(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        root = request.scope.get("root_path", "")
        path = request.url.path
        here = path[len(root) :] if root and path.startswith(root) else path
        for methods, pattern in _HUB_DOES:
            if request.method in methods and pattern.match(here):
                return problem_response(
                    409,
                    "managed-by-studiohub",
                    "Managed in StudioHub",
                    "Signing in, accounts and people are looked after in StudioHub.",
                    request,
                )
        username = request.headers.get("x-studio-account", "")
        account_id = request.headers.get("x-studio-account-id", "")
        try:
            valid_account_id(account_id)
        except ValueError:
            account_id = ""
        if not ACCOUNT_NAME.match(username) or not account_id:
            return problem_response(
                404, "no-account", "No account", "Open MailStudio from StudioHub.", request
            )
        await run_in_threadpool(ensure_account, settings, account_id, username)
        request.state.hub_account_id = account_id
        return await call_next(request)


# ---------------------------------------------------------------------------
# The hub's signed calls


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _get_json(url: str, credential: str = "") -> dict[str, Any]:
    headers = {"Accept": "application/json"}
    if credential:
        headers["Authorization"] = f"Bearer {credential}"
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=10) as response:  # the hub's internal address
        data: dict[str, Any] = json.loads(response.read())
        return data


class HubKeys:
    """The hub's public keys, fetched from its /.well-known/jwks.json and refreshed when a
    token names a key not seen yet (at most once a minute)."""

    def __init__(self, hub_url: str) -> None:
        self.hub_url = hub_url
        self.keys: dict[str, Ed25519PublicKey] = {}
        self._fetched_at = 0.0

    def key(self, kid: str) -> Ed25519PublicKey | None:
        if kid not in self.keys and time.monotonic() - self._fetched_at > 60:
            self._fetched_at = time.monotonic()
            try:
                document = _get_json(f"{self.hub_url}/.well-known/jwks.json")
                self.keys = {
                    k["kid"]: Ed25519PublicKey.from_public_bytes(_unb64(k["x"]))
                    for k in document.get("keys", [])
                    if k.get("kty") == "OKP" and k.get("crv") == "Ed25519"
                }
            except Exception:
                log.warning("Couldn't fetch StudioHub's keys from %s", self.hub_url, exc_info=True)
        return self.keys.get(kid)

    def verify(self, token: str) -> dict[str, Any]:
        try:
            head, body, signature = token.split(".")
            header = json.loads(_unb64(head))
            claims: dict[str, Any] = json.loads(_unb64(body))
        except ValueError as exc:
            raise ProblemError(401, "bad-token", "Not a StudioHub token") from exc
        key = self.key(str(header.get("kid", ""))) if header.get("alg") == "EdDSA" else None
        if key is None:
            raise ProblemError(401, "bad-token", "Unknown signing key")
        try:
            key.verify(_unb64(signature), f"{head}.{body}".encode())
        except InvalidSignature as exc:
            raise ProblemError(401, "bad-token", "Bad signature") from exc
        if not isinstance(claims.get("exp"), int) or claims["exp"] < time.time() - 5:
            raise ProblemError(401, "bad-token", "Expired token")
        if claims.get("aud") != SLUG:
            raise ProblemError(401, "bad-token", "Token for another app")
        return claims


def report_started(settings: Settings, attempts: int = 12, wait: float = 5.0) -> None:
    """Tell the hub which version is running (best effort). Freshly installed, the app starts
    before the hub has stored its credential, so it tries for a minute."""
    if not settings.hub_url or not settings.app_credential:
        return
    body = json.dumps({"type": "started", "payload": {"version": __version__}}).encode()
    for attempt in range(attempts):
        request = urllib.request.Request(
            f"{settings.hub_url}/_hub/api/apps/{SLUG}/events",
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {settings.app_credential}",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:  # the hub's internal address
                response.read()
            return
        except (OSError, ValueError):
            if attempt + 1 < attempts:
                time.sleep(wait)
    log.info("Couldn't tell StudioHub this version started; carrying on")


class UserDocument(BaseModel):
    """What the hub sends for a person (SCIM-style names)."""

    model_config = ConfigDict(extra="ignore")
    id: Annotated[str, Field(min_length=1, max_length=100)]
    userName: Annotated[str, Field(min_length=3, max_length=320)]
    name: dict[str, str] = Field(default_factory=dict)
    active: bool = True
    role: str = "user"


class Provision(BaseModel):
    model_config = ConfigDict(extra="ignore")
    account_id: Annotated[str, Field(min_length=5, max_length=40)]


def _remove_member(main: sqlite3.Connection, account_id: str, hub_id: str) -> None:
    main.execute(
        "DELETE FROM account_members WHERE account_id = ?"
        " AND user_id IN (SELECT id FROM users WHERE hub_user_id = ?)",
        (account_id, hub_id),
    )


def studio_router(settings: Settings, keys: HubKeys) -> APIRouter:
    """/_studio/...: called by the hub on the internal network, never through the gateway."""
    router = APIRouter(prefix="/_studio", include_in_schema=False)

    def hub_call(authorization: Annotated[str | None, Header()] = None) -> dict[str, Any]:
        token = (authorization or "").removeprefix("Bearer ").strip()
        if not token:
            raise ProblemError(401, "bad-token", "StudioHub's signed token is missing")
        return keys.verify(token)

    signed = [Depends(hub_call)]

    def main_db() -> sqlite3.Connection:
        return connect(settings.database_path)

    @router.get("/manifest")
    def manifest() -> dict[str, Any]:
        return MANIFEST

    @router.get("/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "version": __version__}

    @router.post("/accounts/{account}/provision", dependencies=signed)
    def provision(account: str, body: Provision) -> dict[str, Any]:
        try:
            valid_account_id(body.account_id)
        except ValueError as exc:
            raise ProblemError(422, "bad-account", "Not an account id") from exc
        ensure_account(settings, body.account_id, account)
        return {"account": account, "provisioned": True}

    @router.post("/accounts/{account}/deprovision", status_code=204, dependencies=signed)
    def deprovision(account: str) -> Response:
        # The hub stops sending anyone; the data stays until the account is deleted.
        return Response(status_code=204)

    @router.put("/accounts/{account}/users/{user_id}", dependencies=signed)
    def put_user(account: str, user_id: str, body: UserDocument) -> dict[str, Any]:
        main = main_db()
        try:
            account_id = account_by_name(main, account)
            with transaction(main):
                local_id = upsert_user(main, user_id, body.userName, body.name.get("formatted", ""))
                if body.active:
                    tenancy.add_member(main, account_id, local_id, _role(body.role))
                else:
                    _remove_member(main, account_id, user_id)
        finally:
            main.close()
        return {"id": local_id}

    @router.delete("/accounts/{account}/users/{user_id}", status_code=204, dependencies=signed)
    def delete_user(account: str, user_id: str) -> Response:
        """Their access is gone; their row stays, so what they made still says who made it."""
        main = main_db()
        try:
            account_id = account_by_name(main, account)
            with transaction(main):
                _remove_member(main, account_id, user_id)
        finally:
            main.close()
        return Response(status_code=204)

    @router.post("/accounts/{account}/sessions/revoke", status_code=204, dependencies=signed)
    def revoke(account: str) -> Response:
        # Nothing is cached per person here: the gateway checks every request with the hub.
        return Response(status_code=204)

    @router.post("/accounts/{account}/sync", dependencies=signed)
    def sync(account: str) -> dict[str, Any]:
        """Bring the account's people in line with the hub's list."""
        if not settings.hub_url or not settings.app_credential:
            raise ProblemError(409, "no-hub", "STUDIO_HUB_URL and STUDIO_APP_CREDENTIAL aren't set")
        listed = _get_json(
            f"{settings.hub_url}/_hub/api/apps/{SLUG}/accounts/{quote(account)}/users",
            settings.app_credential,
        )
        people = [UserDocument.model_validate(u) for u in listed.get("users", [])]
        main = main_db()
        try:
            account_id = account_by_name(main, account)
            with transaction(main):
                for person in people:
                    local_id = upsert_user(main, person.id, person.userName, person.name.get("formatted", ""))
                    tenancy.add_member(main, account_id, local_id, _role(person.role))
                keep = [p.id for p in people]
                marks = ",".join("?" * len(keep)) or "''"
                main.execute(
                    "DELETE FROM account_members WHERE account_id = ? AND user_id IN"
                    f" (SELECT id FROM users WHERE hub_user_id IS NOT NULL AND hub_user_id NOT IN ({marks}))",
                    [account_id, *keep],
                )
        finally:
            main.close()
        return {"users": len(people)}

    @router.get("/accounts/{account}/local-users", dependencies=signed)
    def local_users(account: str) -> dict[str, Any]:
        """The account's people who log in with a MailStudio password, for the hub to move
        over. Never their password hashes."""
        main = main_db()
        try:
            account_id = account_by_name(main, account)
            rows = main.execute(
                "SELECT u.id, u.email, u.name, m.role FROM users u"
                " JOIN account_members m ON m.user_id = u.id"
                " WHERE m.account_id = ? AND u.password_hash != ? ORDER BY u.created_at",
                (account_id, NO_LOCAL_PASSWORD),
            ).fetchall()
        finally:
            main.close()
        return {
            "data": [{"id": r["id"], "email": r["email"], "name": r["name"], "role": r["role"]} for r in rows]
        }

    @router.delete("/accounts/{account}/local-users/{local_id}", status_code=204, dependencies=signed)
    def delete_local(account: str, local_id: str) -> Response:
        """They've chosen a StudioHub password: their MailStudio login goes, their row stays."""
        main = main_db()
        try:
            account_id = account_by_name(main, account)
            with transaction(main):
                changed = main.execute(
                    "UPDATE users SET password_hash = ? WHERE id = ?"
                    " AND id IN (SELECT user_id FROM account_members WHERE account_id = ?)",
                    (NO_LOCAL_PASSWORD, local_id, account_id),
                ).rowcount
                if changed:
                    main.execute("DELETE FROM sessions WHERE user_id = ?", (local_id,))
        finally:
            main.close()
        return Response(status_code=204 if changed else 404)

    return router
