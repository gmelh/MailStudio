"""Signing up, forgotten passwords and invitations (0.9.1), all by emailed link."""

from __future__ import annotations

import re
from collections.abc import Iterator
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from studioapps.campaign import mailer
from studioapps.campaign.app import create_app
from studioapps.campaign.config import Settings

V1 = "/api/v1"
PASSWORD = "correct horse battery staple"
EMAIL = {"host": "smtp.install.example", "from_email": "hello@install.example", "password": "secret"}


@pytest.fixture
def outbox(monkeypatch: pytest.MonkeyPatch) -> list[EmailMessage]:
    sent: list[EmailMessage] = []
    monkeypatch.setattr(mailer, "send_smtp", lambda _config, emails: sent.extend(emails))
    return sent


@pytest.fixture
def admin(tmp_path: Path) -> Iterator[TestClient]:
    settings = Settings(data_dir=tmp_path / "data", base_url="https://mail.example")
    with TestClient(create_app(settings), base_url="https://mail.example") as client:
        reply = client.post(
            f"{V1}/auth/setup",
            json={"name": "Gavin", "email": "gavin@example.com", "password": PASSWORD, "account": "Bakery"},
        )
        client.headers["X-CSRF-Token"] = reply.json()["csrf_token"]
        yield client


def stranger(admin: TestClient) -> TestClient:
    return TestClient(admin.app, base_url="https://mail.example")


def link(message: EmailMessage, path: str) -> str:
    body = message.get_body(("plain",))
    assert body is not None
    found = re.search(rf"https://mail\.example/{path}\?token=([\w\-]+)", body.get_content())
    assert found, body.get_content()
    return found.group(1)


def set_up_email(admin: TestClient) -> None:
    assert admin.put(f"{V1}/admin/email", json=EMAIL).json()["configured"]


def test_install_email_is_the_administrators(admin: TestClient, outbox: list[EmailMessage]) -> None:
    status = stranger(admin).get(f"{V1}/auth/status").json()
    assert status["signup"] == "closed" and status["email"] is False
    assert admin.put(f"{V1}/admin/signup", json={"mode": "open"}).status_code == 409  # needs email first
    set_up_email(admin)
    shown = admin.get(f"{V1}/admin/email").json()
    assert shown["password_set"] and "password" not in shown
    # Saving again without a password keeps it.
    assert admin.put(f"{V1}/admin/email", json={**EMAIL, "password": None}).json()["password_set"]
    assert admin.post(f"{V1}/admin/email/test").json()["sent_to"] == "gavin@example.com"
    assert str(outbox[-1]["From"]) == "StudioApps Campaign <hello@install.example>"


def test_signing_up(admin: TestClient, outbox: list[EmailMessage]) -> None:
    visitor = stranger(admin)
    new = {
        "name": "Pat",
        "email": "Pat@Example.com",
        "password": "pat's long password",
        "account": "Pat's Pies",
    }
    assert visitor.post(f"{V1}/auth/register", json=new).status_code == 403  # closed by default
    set_up_email(admin)
    admin.put(f"{V1}/admin/signup", json={"mode": "open"})
    assert visitor.post(f"{V1}/auth/register", json=new).status_code == 202
    credentials = {"email": "pat@example.com", "password": new["password"]}
    assert visitor.post(f"{V1}/auth/login", json=credentials).status_code == 401  # nothing made yet
    token = link(outbox[-1], "verify")
    me = visitor.post(f"{V1}/auth/verify", json={"token": token}).json()
    assert me["account"]["name"] == "Pat's Pies" and me["account"]["role"] == "owner"
    assert not me["user"]["is_admin"]
    assert visitor.post(f"{V1}/auth/verify", json={"token": token}).status_code == 410  # once only
    assert visitor.post(f"{V1}/auth/login", json=credentials).status_code == 200

    # Signing up again with the same address says nothing new, and emails the owner of it instead.
    count = len(outbox)
    assert stranger(admin).post(f"{V1}/auth/register", json=new).status_code == 202
    assert len(outbox) == count + 1 and "already has a login" in outbox[-1].get_body(("plain",)).get_content()


def test_weak_passwords_are_refused(admin: TestClient, outbox: list[EmailMessage]) -> None:
    set_up_email(admin)
    admin.put(f"{V1}/admin/signup", json={"mode": "open"})
    weak = {"name": "Pat", "email": "pat@example.com", "password": "short"}
    assert stranger(admin).post(f"{V1}/auth/register", json=weak).status_code == 422
    assert outbox == []


def test_forgotten_passwords(admin: TestClient, outbox: list[EmailMessage]) -> None:
    visitor = stranger(admin)
    assert (
        visitor.post(f"{V1}/auth/forgot", json={"email": "gavin@example.com"}).status_code == 409
    )  # no email yet
    set_up_email(admin)
    assert visitor.post(f"{V1}/auth/forgot", json={"email": "nobody@example.com"}).status_code == 202
    assert outbox == []  # nothing sent, and nothing said
    assert visitor.post(f"{V1}/auth/forgot", json={"email": "gavin@example.com"}).status_code == 202
    token = link(outbox[-1], "reset")
    assert visitor.post(f"{V1}/auth/reset", json={"token": token, "password": "short"}).status_code == 422
    # The failed try used up the link? No: weak passwords don't spend it.
    assert (
        visitor.post(
            f"{V1}/auth/reset", json={"token": token, "password": "a brand new password"}
        ).status_code
        == 204
    )
    assert admin.get(f"{V1}/auth/me").status_code == 401  # every session ended
    good = {"email": "gavin@example.com", "password": "a brand new password"}
    assert visitor.post(f"{V1}/auth/login", json=good).status_code == 200


def test_inviting_people_into_an_account(admin: TestClient, outbox: list[EmailMessage]) -> None:
    body = {"name": "Sam", "email": "sam@example.com", "role": "user", "invite": True}
    assert admin.post(f"{V1}/users", json=body).status_code == 409  # no install email yet
    set_up_email(admin)
    invited = admin.post(f"{V1}/users", json=body)
    assert invited.status_code == 201 and invited.json()["invited"] is True
    assert "Bakery" in str(outbox[-1]["Subject"])
    token = link(outbox[-1], "invite")

    sam = stranger(admin)
    about = sam.get(f"{V1}/auth/invitation", params={"token": token}).json()
    assert about["kind"] == "member" and about["account"] == "Bakery" and about["role"] == "user"
    assert about["invited_by"] == "Gavin"
    me = sam.post(
        f"{V1}/auth/accept", json={"token": token, "name": "Sam Ng", "password": "sam's long password"}
    )
    assert me.status_code == 200, me.text
    assert me.json()["account"]["name"] == "Bakery" and me.json()["account"]["role"] == "user"

    # Someone who can already log in is just added, and told by email.
    cafe = admin.post(f"{V1}/admin/accounts", json={"name": "Cafe"}).json()["account"]["id"]
    added = admin.post(f"{V1}/users", json={**body, "role": "owner"}).json()
    assert added["invited"] is False and added["role"] == "owner"
    assert "added to Cafe" in str(outbox[-1]["Subject"])
    assert cafe in [a["id"] for a in sam.get(f"{V1}/accounts").json()["data"]]


def test_inviting_someone_to_start_an_account(admin: TestClient, outbox: list[EmailMessage]) -> None:
    set_up_email(admin)
    admin.put(f"{V1}/admin/signup", json={"mode": "invite"})
    visitor = stranger(admin)
    blocked = visitor.post(
        f"{V1}/auth/register", json={"name": "X", "email": "x@example.com", "password": PASSWORD}
    )
    assert blocked.status_code == 403
    assert (
        admin.post(f"{V1}/admin/invitations", json={"email": "lee@example.com", "name": "Lee"}).status_code
        == 202
    )
    token = link(outbox[-1], "invite")
    assert visitor.get(f"{V1}/auth/invitation", params={"token": token}).json()["kind"] == "account"
    me = visitor.post(
        f"{V1}/auth/accept",
        json={
            "token": token,
            "name": "Lee Chan",
            "password": "lee's long password",
            "account": "Lee's Florist",
        },
    ).json()
    assert me["account"]["name"] == "Lee's Florist" and me["account"]["role"] == "owner"
    # Only the administrator can do any of this.
    lee: dict[str, Any] = {"X-CSRF-Token": me["csrf_token"]}
    for method, path, payload in (
        ("GET", "/admin/email", None),
        ("PUT", "/admin/signup", {"mode": "open"}),
        ("POST", "/admin/invitations", {"email": "z@example.com"}),
    ):
        assert visitor.request(method, V1 + path, json=payload, headers=lee).status_code == 403


def test_links_expire_and_are_replaced(admin: TestClient, outbox: list[EmailMessage]) -> None:
    set_up_email(admin)
    visitor = stranger(admin)
    visitor.post(f"{V1}/auth/forgot", json={"email": "gavin@example.com"})
    first = link(outbox[-1], "reset")
    visitor.post(f"{V1}/auth/forgot", json={"email": "gavin@example.com"})
    second = link(outbox[-1], "reset")
    assert (
        visitor.post(
            f"{V1}/auth/reset", json={"token": first, "password": "a brand new password"}
        ).status_code
        == 410
    )
    assert (
        visitor.post(
            f"{V1}/auth/reset", json={"token": second, "password": "a brand new password"}
        ).status_code
        == 204
    )
    assert visitor.get(f"{V1}/auth/invitation", params={"token": "x" * 40}).status_code == 410


def test_sign_up_is_rate_limited(admin: TestClient, outbox: list[EmailMessage]) -> None:
    set_up_email(admin)
    visitor = stranger(admin)
    codes = [
        visitor.post(f"{V1}/auth/forgot", json={"email": f"n{i}@example.com"}).status_code for i in range(12)
    ]
    assert codes[:10] == [202] * 10 and codes[-1] == 429
