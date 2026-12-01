"""Behind StudioHub: its accounts and people are Campaign's, sign-in comes from the gateway,
each account's data is in the hub's account folder, and the hub's calls are signed."""

from __future__ import annotations

import base64
import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi.testclient import TestClient

from studioapps.campaign import hub, tenancy
from studioapps.campaign.accounts import hash_password
from studioapps.campaign.app import create_app
from studioapps.campaign.auth import ALL_SCOPES, create_key
from studioapps.campaign.config import Settings
from studioapps.campaign.db import connect, transaction

KEY = Ed25519PrivateKey.generate()
KID = "kid_test"
CSRF = "hub-csrf-token"
ACME = "acc_01JACMEBAKERY0000000000000"
OTHER = "acc_01JOTHERSHOP00000000000000"
IDS = {"acme-bakery": ACME, "other-shop": OTHER}
HUB_USERS: dict[str, Any] = {"users": []}


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def token(aud: str = "mail", exp_in: int = 120, key: Ed25519PrivateKey = KEY) -> str:
    """A token the way StudioHub signs its calls (studiohub/jws.py)."""
    issued = int(time.time())
    parts = [
        _b64(json.dumps(p, separators=(",", ":")).encode())
        for p in (
            {"alg": "EdDSA", "typ": "JWT", "kid": KID},
            {"aud": aud, "iat": issued, "exp": issued + exp_in},
        )
    ]
    signing_input = ".".join(parts)
    return f"{signing_input}.{_b64(key.sign(signing_input.encode()))}"


def person(
    account: str = "acme-bakery", user: str = "usr_ada", role: str = "owner", email: str = "Ada@Example.com"
) -> dict[str, str]:
    """The headers the gateway adds for a signed-in person."""
    return {
        "X-Studio-Account": account,
        "X-Studio-Account-Id": IDS[account],
        "X-Studio-User": user,
        "X-Studio-Email": email,
        "X-Studio-Name": "Ada%20Lovelace",
        "X-Studio-Role": role,
        "X-Studio-Csrf": CSRF,
    }


def public(account: str = "acme-bakery") -> dict[str, str]:
    """What the gateway sends for a public page: the account, nobody signed in."""
    return {"X-Studio-Account": account, "X-Studio-Account-Id": IDS[account]}


@pytest.fixture
def behind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text(
        '<!doctype html><html><head><link rel="stylesheet" href="/styles.css">'
        '<script type="module" src="/app.js"></script></head><body></body></html>'
    )
    jwks = {"keys": [{"kty": "OKP", "crv": "Ed25519", "kid": KID,
                      "x": _b64(KEY.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw))}]}  # fmt: skip

    def fake_hub(url: str, credential: str = "") -> dict[str, Any]:
        if url == "http://hub:8090/.well-known/jwks.json":
            return jwks
        assert credential == "shc_secret"
        assert url == "http://hub:8090/_hub/api/apps/mail/accounts/acme-bakery/users"
        return HUB_USERS

    monkeypatch.setattr(hub, "_get_json", fake_hub)
    root = tmp_path / "data"
    return Settings(
        data_dir=root / "_apps" / "mail",
        hub_root=root,
        web_dir=web,
        base_url="https://studio.acme.test/mail",
        run_worker=False,
        hub=True,
        base_path="/mail",
        hub_url="http://hub:8090",
        app_credential="shc_secret",
        gateway_ips=("testclient",),
    )


@pytest.fixture
def client(behind: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(behind)) as test_client:
        yield test_client


def main_row(settings: Settings, sql: str, *args: Any) -> Any:
    conn = connect(settings.database_path)
    try:
        return conn.execute(sql, args).fetchone()
    finally:
        conn.close()


def test_only_the_gateway_gets_in(behind: Settings) -> None:
    with TestClient(create_app(behind), client=("172.31.250.9", 4000)) as other:
        refused = other.get("/mail/api/v1/auth/status", headers=person())
        assert refused.status_code == 403 and "StudioHub" in refused.json()["title"]
        # The hub's own calls come from inside the network, with a signed token instead.
        assert other.get("/_studio/health").json()["status"] == "ok"


def test_the_hubs_account_is_campaigns(client: TestClient, behind: Settings) -> None:
    status = client.get("/mail/api/v1/auth/status", headers=person()).json()
    assert status["hub"] is True and status["setup_required"] is False and status["signup"] == "closed"
    me = status["user"]
    assert me["user"]["email"] == "ada@example.com" and me["user"]["name"] == "Ada Lovelace"
    assert me["csrf_token"] == CSRF  # sent back as X-CSRF-Token, which the gateway checks
    assert me["account"] == {"id": ACME, "name": "acme-bakery", "status": "active", "role": "owner"}

    # Its data is in the hub's account folder; the main database is the app's own.
    root = behind.hub_root
    assert root is not None
    assert (root / "acme-bakery" / "mail" / "campaign.db").is_file()
    assert (root / "_apps" / "mail" / "campaign.db").is_file()
    assert not (root / "_apps" / "mail" / "accounts").exists()

    # Each account has its own data.
    made = client.post("/mail/api/v1/lists", json={"name": "Customers"}, headers=person())
    assert made.status_code == 201, made.text
    assert [li["name"] for li in client.get("/mail/api/v1/lists", headers=person()).json()["data"]] == [
        "Customers"
    ]
    other = person(account="other-shop", user="usr_bo", email="bo@example.com")
    assert client.get("/mail/api/v1/lists", headers=other).json()["data"] == []
    assert (root / "other-shop" / "mail" / "campaign.db").is_file()
    # The sending worker finds both, by way of the accounts table.
    assert {p.folder.parent.name for p in tenancy.places(behind)} == {"acme-bakery", "other-shop"}


def test_the_hub_says_what_role(client: TestClient) -> None:
    as_user = person(user="usr_cy", role="user", email="cy@example.com")
    assert client.get("/mail/api/v1/auth/status", headers=as_user).json()["user"]["account"]["role"] == "user"
    refused = client.patch("/mail/api/v1/settings", json={}, headers=as_user)
    assert refused.status_code == 403 and refused.json()["title"] == "Only the account's owners can do this"
    promoted = {**as_user, "X-Studio-Role": "owner"}
    assert (
        client.get("/mail/api/v1/auth/status", headers=promoted).json()["user"]["account"]["role"] == "owner"
    )
    nonsense = {**as_user, "X-Studio-Role": "admin"}
    assert (
        client.get("/mail/api/v1/auth/status", headers=nonsense).json()["user"]["account"]["role"] == "user"
    )


def test_no_account_or_no_person_means_no_way_in(client: TestClient) -> None:
    assert client.get("/mail/api/v1/lists").status_code == 404
    for bad in ({"X-Studio-Account": "../etc"}, {"X-Studio-Account-Id": "acc_nope!"}):
        assert client.get("/mail/api/v1/lists", headers={**person(), **bad}).status_code == 404
    assert client.get("/mail/api/v1/lists", headers=public()).status_code == 401


def test_the_hub_looks_after_signing_in_and_people(client: TestClient) -> None:
    for method, path in [
        ("POST", "/mail/api/v1/auth/login"),
        ("POST", "/mail/api/v1/auth/register"),
        ("POST", "/mail/api/v1/auth/logout"),
        ("POST", f"/mail/api/v1/accounts/{OTHER}/open"),
        ("DELETE", "/mail/api/v1/account"),
        ("GET", "/mail/api/v1/admin/accounts"),
        ("POST", "/mail/api/v1/users"),
    ]:
        answer = client.request(method, path, json={}, headers=person())
        assert answer.status_code == 409 and answer.json()["title"] == "Managed in StudioHub", (method, path)
    client.get("/mail/api/v1/auth/status", headers=person(user="usr_bo", role="user", email="bo@example.com"))
    people = client.get("/mail/api/v1/users", headers=person()).json()["data"]
    assert {p["email"] for p in people} == {"ada@example.com", "bo@example.com"}


def test_api_keys_work_on_their_own_account_only(client: TestClient, behind: Settings) -> None:
    client.get("/mail/api/v1/auth/status", headers=person())
    client.get(
        "/mail/api/v1/auth/status", headers=person(account="other-shop", user="usr_bo", email="b@x.co")
    )
    conn = connect(behind.database_path)
    with transaction(conn):
        key = create_key(conn, ACME, "script", ALL_SCOPES)
    conn.close()
    bearer = {"Authorization": f"Bearer {key.token}"}
    assert client.get("/mail/api/v1/lists", headers={**public(), **bearer}).status_code == 200
    assert client.get("/mail/api/v1/lists", headers={**public("other-shop"), **bearer}).status_code == 401


def test_public_pages_are_the_accounts(client: TestClient) -> None:
    client.get("/mail/api/v1/auth/status", headers=person())
    # Campaign answers (a bad link), rather than "no such account".
    assert client.get("/mail/u/not-a-token", headers=public()).status_code == 400
    assert client.get(f"/mail/a/{OTHER}/u/not-a-token", headers=public()).status_code == 404


def test_the_page_is_served_under_the_base_path(client: TestClient) -> None:
    page = client.get("/mail/campaigns", headers=person()).text
    assert 'href="/mail/styles.css"' in page and 'src="/mail/app.js"' in page
    assert 'window.__STUDIO__ = {"base": "/mail", "hub": true}' in page
    assert '<script src="/_hub/bar.js" defer></script>' in page


def test_the_hubs_calls_need_its_signature(client: TestClient, behind: Settings) -> None:
    manifest = client.get("/_studio/manifest").json()
    assert manifest["slug"] == "mail" and manifest["default_role"] == "user"
    assert {r["id"] for r in manifest["roles"]} == {"owner", "user"} and "/u/" in manifest["public_paths"]
    url = "/_studio/accounts/acme-bakery/provision"
    body = {"account_id": ACME}
    assert client.post(url, json=body).status_code == 401
    for bad in (token(aud="ledger"), token(exp_in=-60), token(key=Ed25519PrivateKey.generate()), "nope"):
        assert client.post(url, json=body, headers={"Authorization": f"Bearer {bad}"}).status_code == 401
    made = client.post(url, json=body, headers={"Authorization": f"Bearer {token()}"})
    assert made.json()["provisioned"] is True
    assert main_row(behind, "SELECT hub_username FROM accounts WHERE id = ?", ACME)[0] == "acme-bakery"
    assert (
        behind.hub_root is not None and (behind.hub_root / "acme-bakery" / "mail" / "campaign.db").is_file()
    )


def test_the_hub_keeps_people_in_step(client: TestClient, behind: Settings) -> None:
    signed = {"Authorization": f"Bearer {token()}"}
    base = "/_studio/accounts/acme-bakery"
    client.post(f"{base}/provision", json={"account_id": ACME}, headers=signed)
    doc = {
        "id": "usr_cy",
        "userName": "cy@example.com",
        "name": {"formatted": "Cy"},
        "active": True,
        "role": "user",
    }
    assert client.put(f"{base}/users/usr_cy", json=doc, headers=signed).status_code == 200

    def role(hub_id: str) -> str | None:
        row = main_row(
            behind,
            "SELECT m.role FROM users u JOIN account_members m ON m.user_id = u.id"
            " WHERE u.hub_user_id = ? AND m.account_id = ?",
            hub_id,
            ACME,
        )
        return row[0] if row else None

    assert role("usr_cy") == "user"
    assert main_row(behind, "SELECT password_hash FROM users WHERE hub_user_id = 'usr_cy'")[0] == "!"
    assert client.delete(f"{base}/users/usr_cy", headers=signed).status_code == 204
    assert role("usr_cy") is None

    # Sync: the hub's list wins; anyone not on it loses access.
    HUB_USERS["users"] = [
        {
            "id": "usr_dee",
            "userName": "dee@example.com",
            "name": {"formatted": "Dee"},
            "active": True,
            "role": "owner",
        }
    ]
    client.put(f"{base}/users/usr_cy", json=doc, headers=signed)
    assert client.post(f"{base}/sync", headers=signed).json() == {"users": 1}
    assert role("usr_dee") == "owner" and role("usr_cy") is None

    # Cy is invited again, with a new hub id: she's still the same person here.
    assert (
        client.put(f"{base}/users/usr_cy2", json={**doc, "id": "usr_cy2"}, headers=signed).status_code == 200
    )
    assert role("usr_cy2") == "user"
    assert main_row(behind, "SELECT COUNT(*) FROM users WHERE email = 'cy@example.com'")[0] == 1
    assert client.put("/_studio/accounts/no-such/users/usr_x", json=doc, headers=signed).status_code == 404


def test_logins_move_to_the_hub(client: TestClient, behind: Settings) -> None:
    signed = {"Authorization": f"Bearer {token()}"}
    base = "/_studio/accounts/acme-bakery"
    client.post(f"{base}/provision", json={"account_id": ACME}, headers=signed)
    conn = connect(behind.database_path)
    with transaction(conn):
        conn.execute(
            "INSERT INTO users (id, email, name, password_hash, created_at) VALUES (?, ?, ?, ?, ?)",
            (
                "user_local",
                "ada@example.com",
                "Ada",
                hash_password("an old password"),
                "2026-01-01T00:00:00Z",
            ),
        )
        tenancy.add_member(conn, ACME, "user_local", "owner")
    conn.close()
    listed = client.get(f"{base}/local-users", headers=signed).json()["data"]
    assert listed == [{"id": "user_local", "email": "ada@example.com", "name": "Ada", "role": "owner"}]
    assert "password" not in json.dumps(listed)

    # Ada arrives through the gateway: she's linked to her old login, so her campaigns stay hers.
    assert (
        client.get("/mail/api/v1/auth/status", headers=person()).json()["user"]["user"]["id"] == "user_local"
    )
    # She's chosen a StudioHub password: the hub has her Campaign login removed.
    assert client.delete(f"{base}/local-users/user_local", headers=signed).status_code == 204
    assert client.get(f"{base}/local-users", headers=signed).json()["data"] == []
    assert client.delete(f"{base}/local-users/user_nobody", headers=signed).status_code == 404


def test_on_its_own_nothing_changes(tmp_path: Path) -> None:
    alone = Settings(data_dir=tmp_path / "data")
    assert alone.hub is False and alone.place(ACME).folder == tmp_path / "data" / "accounts" / ACME
    hosted = Settings(
        data_dir=tmp_path / "x",
        hub=True,
        hub_root=tmp_path,
        base_url="https://{account}.getstudioapps.com/mail",
    )
    hub.HUB_ACCOUNT_NAMES[ACME] = "acme-bakery"
    assert hosted.place(ACME).public_base == "https://acme-bakery.getstudioapps.com/mail"
