"""Installs, backups and templates from before the rename to Campaign (0.10) keep working."""

from __future__ import annotations

import json
import tarfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from studioapps.campaign import cli, gallery
from studioapps.campaign.app import create_app
from studioapps.campaign.config import DB_NAME, LEGACY_DB_NAME, Settings, env

from .test_accounts import PASSWORD, V1, log_in


def _set_up(settings: Settings) -> None:
    with TestClient(create_app(settings), base_url="https://mail.example") as client:
        reply = client.post(
            f"{V1}/auth/setup",
            json={"name": "Gavin", "email": "gavin@example.com", "password": PASSWORD, "account": "Bakery"},
        )
        assert reply.status_code == 200, reply.text
        client.headers["X-CSRF-Token"] = reply.json()["csrf_token"]
        assert client.post(f"{V1}/lists", json={"name": "Old news"}).status_code in (200, 201)


def _as_before_the_rename(folder: Path) -> None:
    """Give every database under `folder` the name it had before the rename."""
    for db in list(folder.rglob(DB_NAME)):
        for suffix in ("", "-wal", "-shm"):
            path = db.with_name(DB_NAME + suffix)
            if path.exists():
                path.rename(db.with_name(LEGACY_DB_NAME + suffix))


def _lists(settings: Settings) -> list[str]:
    with TestClient(create_app(settings), base_url="https://mail.example") as client:
        person = log_in(client, "gavin@example.com")
        return [x["name"] for x in person.get(f"{V1}/lists").json()["data"]]


def test_the_new_variable_names_win_and_the_old_ones_still_work(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CAMPAIGN_BASE_URL", raising=False)
    monkeypatch.setenv("MAILSTUDIO_BASE_URL", "https://old.example")
    assert env("BASE_URL") == "https://old.example"
    assert Settings.from_env().base_url == "https://old.example"
    monkeypatch.setenv("CAMPAIGN_BASE_URL", "https://new.example")
    assert env("BASE_URL") == "https://new.example"
    monkeypatch.delenv("CAMPAIGN_BASE_URL")
    monkeypatch.delenv("MAILSTUDIO_BASE_URL")
    assert env("BASE_URL", "fallback") == "fallback"


def test_an_install_from_before_the_rename_keeps_its_databases(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data", base_url="https://mail.example")
    _set_up(settings)
    _as_before_the_rename(settings.data_dir)
    assert settings.database_path.name == LEGACY_DB_NAME
    assert _lists(settings) == ["Old news"]
    assert not list(settings.data_dir.rglob(DB_NAME)), "no new, empty campaign.db beside the old one"


def test_a_new_install_uses_campaign_db(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data", base_url="https://mail.example")
    _set_up(settings)
    assert settings.database_path.name == DB_NAME
    assert not list(settings.data_dir.rglob(LEGACY_DB_NAME))


def test_restoring_a_backup_from_before_the_rename(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    old = Settings(data_dir=tmp_path / "old", base_url="https://mail.example")
    _set_up(old)
    monkeypatch.setenv("CAMPAIGN_DATA_DIR", str(old.data_dir))
    new_style = tmp_path / "new.tar.gz"
    assert cli.main(["backup", str(new_style)]) == 0

    # Rewrite it the way a pre-rename install wrote it.
    unpacked = tmp_path / "unpacked"
    with tarfile.open(new_style) as archive:
        archive.extractall(unpacked, filter="data")
    _as_before_the_rename(unpacked)
    (unpacked / "MANIFEST.json").write_text(json.dumps({"format": "mailstudio-backup", "version": 2}))
    old_style = tmp_path / "mailstudio-2026-11-30.tar.gz"
    with tarfile.open(old_style, "w:gz") as archive:
        for item in sorted(unpacked.iterdir()):
            archive.add(item, arcname=item.name)

    fresh = Settings(data_dir=tmp_path / "fresh", base_url="https://mail.example")
    monkeypatch.setenv("CAMPAIGN_DATA_DIR", str(fresh.data_dir))
    assert cli.main(["restore", str(old_style)]) == 0
    assert _lists(fresh) == ["Old news"]

    # And a new backup restored over it replaces the old-named databases.
    assert cli.main(["restore", str(new_style)]) == 0
    assert not list(fresh.data_dir.rglob(LEGACY_DB_NAME))
    assert _lists(fresh) == ["Old news"]


def test_templates_from_before_the_rename_still_load() -> None:
    bundled = sorted((Path(__file__).resolve().parents[2] / "sections" / "gallery").glob("*.json"))
    raw = json.loads(bundled[0].read_text(encoding="utf-8"))
    raw["format"] = "mailstudio-template"
    assert gallery.parse(raw).format == "campaign-template"
    raw["format"] = "something-else"
    with pytest.raises(Exception, match="template"):
        gallery.parse(raw)
