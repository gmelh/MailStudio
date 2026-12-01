from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from studioapps.campaign import tenancy
from studioapps.campaign.app import create_app
from studioapps.campaign.auth import create_key, parse_scopes
from studioapps.campaign.config import Place, Settings
from studioapps.campaign.db import connect, transaction


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "data")


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings)) as test_client:  # runs startup (migrations)
        yield test_client


def default_account(settings: Settings) -> Place:
    """The account the tests' API keys work on (made the first time it's needed).

    It's marked as carried over from a single-account install, so its public pages are at
    the plain addresses (/u/..., /f/...) the older tests use; test_accounts.py covers
    accounts at /a/<account id>/."""
    existing = tenancy.places(settings)
    if existing:
        return existing[0]
    main = connect(settings.database_path)
    try:
        account_id = tenancy.create(settings, main, "Test account", None)
        with transaction(main):
            main.execute("UPDATE accounts SET legacy = 1 WHERE id = ?", (account_id,))
    finally:
        main.close()
    tenancy._LEGACY.pop(settings.data_dir, None)
    return tenancy.place(settings, account_id)


def account_db(settings: Settings) -> Path:
    """The test account's database."""
    return default_account(settings).database_path


@pytest.fixture
def make_key(settings: Settings, client: TestClient) -> Callable[[str], dict[str, str]]:
    def make(scopes: str = "read write") -> dict[str, str]:
        where = default_account(settings)
        conn = connect(settings.database_path)
        with transaction(conn):
            key = create_key(conn, where.account_id, "test", parse_scopes(scopes))
        conn.close()
        return {"Authorization": f"Bearer {key.token}"}

    return make


@pytest.fixture
def auth(make_key: Callable[[str], dict[str, str]]) -> dict[str, str]:
    return make_key("read write")


CONSENT = {"source": "Signed up on the website"}
