"""Backing up and restoring the whole install.

A backup is one .tar.gz archive, made while the app keeps running:

    MANIFEST.json                    {"format": "campaign-backup", "version": 2}
    campaign.db                      the main database (logins, accounts)
    accounts/<account id>/campaign.db
    accounts/<account id>/assets/    its images

Databases are copied with SQLite's online backup, so each is consistent.

Restoring also accepts backups made before the rename to Campaign (0.10): their manifest
says "mailstudio-backup" and their databases are named mailstudio.db.

Restoring also accepts the archives the `mailstudio` server command made before 0.9 (a
database snapshot and an assets folder): the single account they hold is moved into the
new layout on the next start, like any upgrade.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import tarfile
import tempfile
from pathlib import Path

from .config import DB_NAME, LEGACY_DB_NAME, Settings, database_file
from .db import connect

FORMAT = "campaign-backup"
LEGACY_FORMATS = ("mailstudio-backup",)
VERSION = 2


def _copy_database(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(source)
    destination = sqlite3.connect(target)  # plain journal mode: one self-contained file
    try:
        conn.backup(destination)
    finally:
        destination.close()
        conn.close()


def create_archive(settings: Settings, target: Path) -> Path:
    """Write a backup of everything to `target` (a .tar.gz, whatever its name)."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as work:
        stage = Path(work)
        (stage / "MANIFEST.json").write_text(json.dumps({"format": FORMAT, "version": VERSION}))
        if settings.database_path.exists():
            _copy_database(settings.database_path, stage / DB_NAME)
        if settings.accounts_dir.is_dir():
            for folder in sorted(p for p in settings.accounts_dir.iterdir() if p.is_dir()):
                out = stage / "accounts" / folder.name
                if database_file(folder).exists():
                    _copy_database(database_file(folder), out / DB_NAME)
                if (folder / "assets").is_dir():
                    shutil.copytree(folder / "assets", out / "assets")
        partial = target.with_name(target.name + ".partial")
        with tarfile.open(partial, "w:gz") as archive:
            for item in sorted(stage.iterdir()):
                archive.add(item, arcname=item.name)
        partial.replace(target)
    target.chmod(0o600)
    return target


def _extract(archive: Path, into: Path) -> None:
    with tarfile.open(archive, "r:*") as tar:
        tar.extractall(into, filter="data")


def _clear(settings: Settings) -> None:
    for db in (DB_NAME, LEGACY_DB_NAME):
        for suffix in ("", "-wal", "-shm"):
            (settings.data_dir / (db + suffix)).unlink(missing_ok=True)
    shutil.rmtree(settings.accounts_dir, ignore_errors=True)
    shutil.rmtree(settings.assets_dir, ignore_errors=True)


def restore_archive(settings: Settings, archive: Path) -> str:
    """Replace all data with a backup. Run it while the app is stopped. Returns what kind
    of backup it was."""
    from . import tenancy

    with tempfile.TemporaryDirectory() as work:
        stage = Path(work)
        _extract(archive, stage)
        snapshots = sorted((stage / "backups").glob("snapshot-*.db")) if (stage / "backups").is_dir() else []
        if snapshots and tarfile.is_tarfile(snapshots[-1]):
            # Made by a pre-0.9 `mailstudio` server command with a 0.9 app: the real backup is inside.
            return restore_archive(settings, snapshots[-1])
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        manifest = stage / "MANIFEST.json"
        if manifest.exists():
            info = json.loads(manifest.read_text())
            if info.get("format") not in (FORMAT, *LEGACY_FORMATS):
                raise ValueError("Not a Campaign backup")
            _clear(settings)
            main = database_file(stage)
            if main.exists():
                shutil.copyfile(main, settings.data_dir / main.name)
            if (stage / "accounts").is_dir():
                shutil.copytree(stage / "accounts", settings.accounts_dir)
            kind = "accounts"
        elif snapshots:
            _clear(settings)
            shutil.copyfile(snapshots[-1], settings.database_path)
            if (stage / "assets").is_dir():
                shutil.copytree(stage / "assets", settings.assets_dir)
            kind = "single account (moved into an account on the next start)"
        else:
            raise ValueError("Not a Campaign backup")
    tenancy._LEGACY.pop(settings.data_dir, None)
    return kind
