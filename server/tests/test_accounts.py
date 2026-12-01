"""Accounts (0.9): each in its own folder, with owners and users, public links under
/a/<account id>/, a worker per account, and the upgrade from a single-account install."""

from __future__ import annotations

import re
import sqlite3
import tarfile
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from studioapps.campaign import cli, tenancy
from studioapps.campaign.accounts import hash_password
from studioapps.campaign.app import create_app
from studioapps.campaign.auth import create_key, parse_scopes
from studioapps.campaign.config import Settings
from studioapps.campaign.db import _migrations, _statements, connect, migrate_main, transaction
from studioapps.campaign.worker import Workers

from .test_sending import FakeProvider

V1 = "/api/v1"
PASSWORD = "correct horse battery staple"


@pytest.fixture
def app_settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "data", base_url="https://mail.example")


@pytest.fixture
def owner(app_settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(app_settings), base_url="https://mail.example") as client:
        reply = client.post(
            f"{V1}/auth/setup",
            json={"name": "Gavin", "email": "gavin@example.com", "password": PASSWORD, "account": "Bakery"},
        )
        assert reply.status_code == 200, reply.text
        client.headers["X-CSRF-Token"] = reply.json()["csrf_token"]
        yield client


def log_in(owner: TestClient, email: str, password: str = PASSWORD) -> TestClient:
    other = TestClient(owner.app, base_url="https://mail.example")
    reply = other.post(f"{V1}/auth/login", json={"email": email, "password": password})
    assert reply.status_code == 200, reply.text
    other.headers["X-CSRF-Token"] = reply.json()["csrf_token"]
    return other


def test_setup_makes_the_administrator_and_their_account(owner: TestClient, app_settings: Settings) -> None:
    me = owner.get(f"{V1}/auth/me").json()
    assert me["user"]["is_admin"] is True
    assert me["account"]["name"] == "Bakery" and me["account"]["role"] == "owner"
    account_id = me["account"]["id"]
    assert (app_settings.accounts_dir / account_id / "campaign.db").exists()
    assert owner.get(f"{V1}/account").json()["public_base"] == f"https://mail.example/a/{account_id}"


def test_owners_and_users(owner: TestClient) -> None:
    sam = {"name": "Sam", "email": "sam@example.com", "role": "user", "password": "sam's long password"}
    added = owner.post(f"{V1}/users", json=sam)
    assert added.status_code == 201 and added.json()["role"] == "user" and added.json()["new_login"]
    staff = log_in(owner, "sam@example.com", "sam's long password")
    assert staff.get(f"{V1}/auth/me").json()["account"]["role"] == "user"

    # Users do the everyday work...
    assert staff.post(f"{V1}/lists", json={"name": "News"}).status_code == 201
    assert staff.post(f"{V1}/campaigns", json={"name": "Nov"}).status_code == 201
    assert staff.get(f"{V1}/settings").status_code == 200
    # ...but the important settings and the people are for owners.
    business = {"business": {"name": "X", "address": "Y"}}
    for method, path, body in (
        ("PATCH", "/settings", business),
        ("POST", "/sending/check", None),
        ("POST", "/sending/domain", {"domain": "example.com"}),
        ("POST", "/users", {**sam, "email": "x@example.com"}),
        ("PATCH", "/account", {"name": "Mine now"}),
    ):
        reply = staff.request(method, V1 + path, json=body)
        assert reply.status_code == 403, (path, reply.text)
        assert reply.json()["type"].endswith("owners-only")

    # An account always keeps an owner.
    me = owner.get(f"{V1}/auth/me").json()["user"]["id"]
    assert owner.patch(f"{V1}/users/{me}", json={"role": "user"}).status_code == 409
    sam_id = added.json()["id"]
    assert owner.patch(f"{V1}/users/{sam_id}", json={"role": "owner"}).json()["role"] == "owner"
    assert staff.patch(f"{V1}/settings", json=business).status_code == 200
    assert owner.patch(f"{V1}/users/{me}", json={"role": "user"}).status_code == 200


def test_removing_someone(owner: TestClient, app_settings: Settings) -> None:
    sam = {"name": "Sam", "email": "sam@example.com", "role": "user", "password": "sam's long password"}
    sam_id = owner.post(f"{V1}/users", json=sam).json()["id"]
    staff = log_in(owner, "sam@example.com", "sam's long password")
    assert owner.delete(f"{V1}/users/{sam_id}").status_code == 204
    assert staff.get(f"{V1}/lists").status_code == 401  # their only account, so the login went too
    assert owner.get(f"{V1}/users").json()["data"][0]["email"] == "gavin@example.com"

    # Someone in two accounts keeps their login, with nothing open after being removed.
    cafe = owner.post(f"{V1}/admin/accounts", json={"name": "Cafe"}).json()["account"]["id"]
    sam_id = owner.post(f"{V1}/users", json=sam).json()["id"]
    bakery = owner.get(f"{V1}/accounts").json()["data"][0]["id"]
    owner.post(f"{V1}/accounts/{bakery}/open")
    owner.post(f"{V1}/users", json=sam)
    staff = log_in(owner, "sam@example.com", "sam's long password")
    assert staff.get(f"{V1}/auth/me").json()["account"]["id"] == bakery
    assert owner.delete(f"{V1}/users/{sam_id}").status_code == 204
    assert staff.get(f"{V1}/lists").status_code == 409  # no account open
    assert [a["id"] for a in staff.get(f"{V1}/accounts").json()["data"]] == [cafe]


def test_accounts_are_kept_apart(owner: TestClient, app_settings: Settings) -> None:
    first = owner.get(f"{V1}/auth/me").json()["account"]["id"]
    owner.post(f"{V1}/lists", json={"name": "Bakery news"})
    second = owner.post(f"{V1}/admin/accounts", json={"name": "Cafe"})
    assert second.status_code == 201
    cafe = second.json()["account"]["id"]
    assert owner.get(f"{V1}/lists").json()["data"] == []  # the new account is open, and empty
    owner.post(f"{V1}/lists", json={"name": "Cafe news"})
    assert [a["name"] for a in owner.get(f"{V1}/accounts").json()["data"]] == ["Bakery", "Cafe"]

    owner.post(f"{V1}/accounts/{first}/open")
    assert [x["name"] for x in owner.get(f"{V1}/lists").json()["data"]] == ["Bakery news"]

    # Someone in one account can't open another.
    sam = {"name": "Sam", "email": "sam@example.com", "role": "owner", "password": "sam's long password"}
    owner.post(f"{V1}/users", json=sam)
    staff = log_in(owner, "sam@example.com", "sam's long password")
    assert staff.post(f"{V1}/accounts/{cafe}/open").status_code == 403
    assert staff.get(f"{V1}/admin/accounts").status_code == 403

    listing = owner.get(f"{V1}/admin/accounts").json()["data"]
    assert [(a["name"], a["people"]) for a in listing] == [("Bakery", 2), ("Cafe", 1)]


def test_api_keys_belong_to_one_account(owner: TestClient, app_settings: Settings) -> None:
    cafe = owner.post(f"{V1}/admin/accounts", json={"name": "Cafe"}).json()["account"]["id"]
    owner.post(f"{V1}/lists", json={"name": "Cafe news"})
    main = connect(app_settings.database_path)
    with transaction(main):
        key = create_key(main, cafe, "site", parse_scopes("read write"))
    main.close()
    keyed = TestClient(owner.app, base_url="https://mail.example")
    headers = {"Authorization": f"Bearer {key.token}"}
    assert [x["name"] for x in keyed.get(f"{V1}/lists", headers=headers).json()["data"]] == ["Cafe news"]
    assert keyed.get(f"{V1}/me", headers=headers).json()["account_id"] == cafe


def test_deleting_an_account(owner: TestClient, app_settings: Settings) -> None:
    cafe = owner.post(f"{V1}/admin/accounts", json={"name": "Cafe"}).json()["account"]["id"]
    folder = app_settings.accounts_dir / cafe
    assert folder.is_dir()
    wrong = owner.request("DELETE", f"{V1}/account", json={"confirm": "Bakery"})
    assert wrong.status_code == 422
    gone = owner.request("DELETE", f"{V1}/account", json={"confirm": "cafe"})
    assert gone.status_code == 200, gone.text
    assert gone.json()["account"]["name"] == "Bakery"  # back to the other one
    assert not folder.exists()
    assert list(app_settings.backup_dir.glob(f"deleted-account-{cafe}-*.tar.gz"))


def test_suspended_accounts_cant_be_opened(owner: TestClient) -> None:
    bakery = owner.get(f"{V1}/auth/me").json()["account"]["id"]
    owner.post(f"{V1}/admin/accounts", json={"name": "Cafe"})
    assert owner.patch(f"{V1}/admin/accounts/{bakery}", json={"status": "suspended"}).status_code == 200
    assert owner.post(f"{V1}/accounts/{bakery}/open").status_code == 403


# ---------------------------------------------------------------------------
# Public pages per account


def _ready_to_send(client: TestClient) -> str:
    client.patch(
        f"{V1}/settings",
        json={
            "business": {"name": "Cafe", "address": "1 Hay St"},
            "sender": {"from_name": "Cafe", "from_email": "news@cafe.example"},
        },
    )
    list_id = client.post(f"{V1}/lists", json={"name": "News", "double_opt_in": False}).json()["id"]
    client.post(
        f"{V1}/contacts",
        json={"email": "reader@example.com", "lists": [list_id], "consent": {"source": "test"}},
    )
    campaign = client.post(f"{V1}/campaigns", json={"name": "Nov", "subject": "Hi", "lists": [list_id]})
    assert client.post(f"{V1}/campaigns/{campaign.json()['id']}/schedule").status_code in (200, 202)
    return list_id


def test_links_carry_the_account(owner: TestClient, app_settings: Settings) -> None:
    cafe = owner.post(f"{V1}/admin/accounts", json={"name": "Cafe"}).json()["account"]["id"]
    _ready_to_send(owner)
    provider = FakeProvider()
    workers = Workers(
        app_settings,
        lambda _: provider,
        clock=lambda: datetime.now(UTC) + timedelta(seconds=1),
        sleep=lambda _: None,
    )
    for _ in range(3):
        workers.tick()
    workers.close()
    assert provider.recipients == ["reader@example.com"]
    body = provider.messages[0].get_body(("plain",))
    assert body is not None
    found = re.search(r"https://mail\.example(/a/acc_\w+/u/[\w.\-]+)", body.get_content())
    assert found and f"/a/{cafe}/u/" in found.group(1)

    # The link works under its account, and nowhere else.
    reader = TestClient(owner.app, base_url="https://mail.example")
    path = found.group(1)
    assert reader.get(path).status_code == 200
    assert reader.get(path.replace(f"/a/{cafe}", "")).status_code == 404  # no single-account install here
    assert reader.post(path).status_code == 200
    contacts = owner.get(f"{V1}/contacts").json()["data"]
    assert contacts[0]["lists"][0]["status"] == "unsubscribed"


def test_signup_forms_and_images_are_per_account(owner: TestClient, app_settings: Settings) -> None:
    cafe = owner.post(f"{V1}/admin/accounts", json={"name": "Cafe"}).json()["account"]["id"]
    list_id = owner.post(f"{V1}/lists", json={"name": "News"}).json()["id"]
    owner.patch(f"{V1}/lists/{list_id}", json={"signup": {"enabled": True}})
    visitor = TestClient(owner.app, base_url="https://mail.example")
    assert visitor.get(f"/a/{cafe}/f/{list_id}").status_code == 200
    bakery = owner.get(f"{V1}/accounts").json()["data"][0]["id"]
    assert visitor.get(f"/a/{bakery}/f/{list_id}").status_code == 404  # another account's list

    from io import BytesIO

    from PIL import Image

    picture = BytesIO()
    Image.new("RGB", (40, 30), "red").save(picture, "PNG")
    upload = owner.post(f"{V1}/assets", files={"file": ("a.png", picture.getvalue(), "image/png")})
    url = upload.json()["url"]
    assert url.startswith(f"https://mail.example/a/{cafe}/assets/ast_")
    assert visitor.get(url.replace("https://mail.example", "")).status_code == 200
    assert (app_settings.accounts_dir / cafe / "assets").is_dir()


def test_webhook_addresses_are_per_account(owner: TestClient) -> None:
    cafe = owner.post(f"{V1}/admin/accounts", json={"name": "Cafe"}).json()["account"]["id"]
    owner.patch(
        f"{V1}/settings", json={"provider": {"active": "postmark"}, "postmark": {"server_token": "t"}}
    )
    hook = owner.get(f"{V1}/sending/account").json()["webhook_url"]
    assert hook.startswith(f"https://mail.example/a/{cafe}/webhooks/postmark/")


# ---------------------------------------------------------------------------
# Upgrading a single-account install


def _old_install(settings: Settings) -> dict[str, Any]:
    """A 0.8 data folder: one database with logins, a session and an API key, and an image."""
    settings.data_dir.mkdir(parents=True)
    conn = sqlite3.connect(settings.database_path)
    conn.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT, applied_at TEXT)")
    for version, name, script in _migrations():
        if version > 7:
            break
        for statement in _statements(script):
            conn.execute(statement)
        conn.execute("INSERT INTO schema_migrations VALUES (?, ?, '2026-01-01')", (version, name))
    conn.execute(
        "INSERT INTO users (id, email, name, password_hash, created_at)"
        " VALUES ('usr_01AAAAAAAAAAAAAAAAAAAAAAAA', 'old@example.com', 'Old', ?, '2026-01-01')",
        (hash_password(PASSWORD),),
    )
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES ('business', ?, '2026-01-01')",
        ('{"name": "Old Bakery", "address": "2 Hay St"}',),
    )
    conn.execute(
        "INSERT INTO lists (id, name, created_at, updated_at) VALUES"
        " ('lst_01AAAAAAAAAAAAAAAAAAAAAAAA', 'Old news', '2026-01-01', '2026-01-01')"
    )
    conn.commit()
    conn.close()
    from studioapps.campaign.auth import _hash

    conn = sqlite3.connect(settings.database_path)
    conn.execute(
        "INSERT INTO api_keys (id, name, prefix, key_hash, scopes, created_at)"
        " VALUES ('key_01AAAAAAAAAAAAAAAAAAAAAAAA', 'site', 'ms_oldkey', ?, 'read write', '2026-01-01')",
        (_hash("ms_oldkey-token"),),
    )
    conn.commit()
    conn.close()
    (settings.data_dir / "assets").mkdir()
    (settings.data_dir / "assets" / "ast_01AAAAAAAAAAAAAAAAAAAAAAAA.png").write_bytes(b"\x89PNG old")
    return {"key": "ms_oldkey-token"}


def test_upgrading_a_single_account_install(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data", base_url="https://mail.example")
    old = _old_install(settings)
    with TestClient(create_app(settings), base_url="https://mail.example") as client:
        (folder,) = list(settings.accounts_dir.iterdir())
        assert (folder / "campaign.db").exists() and (folder / "assets").is_dir()
        assert list(settings.backup_dir.glob("before-upgrade-to-0.9-*.db"))

        # The old API key still works, on the old data.
        keyed = {"Authorization": f"Bearer {old['key']}"}
        assert [x["name"] for x in client.get(f"{V1}/lists", headers=keyed).json()["data"]] == ["Old news"]
        # The old login owns the account and runs the install.
        person = log_in(client, "old@example.com")
        me = person.get(f"{V1}/auth/me").json()
        assert (
            me["user"]["is_admin"]
            and me["account"]["name"] == "Old Bakery"
            and me["account"]["role"] == "owner"
        )
        # Links already sent keep their plain addresses.
        assert person.get(f"{V1}/account").json()["public_base"] == "https://mail.example"
        assert client.get("/assets/ast_01AAAAAAAAAAAAAAAAAAAAAAAA.png").status_code == 200
        # A new account gets its own addresses.
        added = person.post(f"{V1}/admin/accounts", json={"name": "Cafe"}).json()["account"]["id"]
        assert person.get(f"{V1}/account").json()["public_base"] == f"https://mail.example/a/{added}"


def test_upgrading_an_install_nobody_had_set_up(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    settings.data_dir.mkdir(parents=True)
    conn = sqlite3.connect(settings.database_path)
    conn.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT, applied_at TEXT)")
    for version, name, script in _migrations():
        if version > 7:
            break
        for statement in _statements(script):
            conn.execute(statement)
        conn.execute("INSERT INTO schema_migrations VALUES (?, ?, '2026-01-01')", (version, name))
    conn.commit()
    conn.close()
    with TestClient(create_app(settings)) as client:
        assert client.get(f"{V1}/auth/status").json()["setup_required"]
        reply = client.post(
            f"{V1}/auth/setup", json={"name": "New", "email": "new@example.com", "password": PASSWORD}
        )
        assert reply.json()["account"]["role"] == "owner"
        assert len(tenancy.places(settings)) == 1  # took on the upgraded account, made no other


# ---------------------------------------------------------------------------
# Backups


def test_backup_and_restore_everything(
    owner: TestClient, app_settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MAILSTUDIO_DATA_DIR", str(app_settings.data_dir))
    monkeypatch.setenv("MAILSTUDIO_BASE_URL", app_settings.base_url)
    owner.post(f"{V1}/lists", json={"name": "Keep me"})
    archive = tmp_path / "backup.tar.gz"
    assert cli.main(["backup", str(archive)]) == 0
    owner.post(f"{V1}/lists", json={"name": "Lose me"})
    assert cli.main(["restore", str(archive)]) == 0
    assert [x["name"] for x in owner.get(f"{V1}/lists").json()["data"]] == ["Keep me"]


def test_restoring_a_backup_from_before_accounts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    old = Settings(data_dir=tmp_path / "old")
    _old_install(old)
    archive = tmp_path / "mailstudio-2026-11-01.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:  # the layout the pre-0.9 `mailstudio backup` made
        tar.add(old.database_path, arcname="backups/snapshot-2026-11-01.db")
        tar.add(old.data_dir / "assets", arcname="assets")
    fresh = Settings(data_dir=tmp_path / "data")
    monkeypatch.setenv("MAILSTUDIO_DATA_DIR", str(fresh.data_dir))
    assert cli.main(["restore", str(archive)]) == 0
    with TestClient(create_app(fresh)) as client:
        person = log_in(client, "old@example.com")
        assert [x["name"] for x in person.get(f"{V1}/lists").json()["data"]] == ["Old news"]


def test_migrate_main_alone_is_idempotent(app_settings: Settings) -> None:
    assert migrate_main(app_settings) != []
    assert migrate_main(app_settings) == []
