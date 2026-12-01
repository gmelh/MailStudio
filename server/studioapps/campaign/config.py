"""Runtime configuration.

Every setting has a working default so `docker run` needs no environment
variables. Override with CAMPAIGN_* variables where needed. The MAILSTUDIO_* names
from before the rename to Campaign still work, so existing installs need no changes.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import overload

# In a source checkout the shared section templates sit at the repository root;
# the Docker image copies them to /app/sections.
_REPO_SECTIONS = Path(__file__).resolve().parents[3] / "sections"
_REPO_WEB = Path(__file__).resolve().parents[3] / "web" / "dist"

ENV_PREFIX = "CAMPAIGN_"
LEGACY_ENV_PREFIX = "MAILSTUDIO_"
"""Before the rename to Campaign (0.10) every variable started MAILSTUDIO_. Those names
are still read when the new name isn't set."""

DB_NAME = "campaign.db"
LEGACY_DB_NAME = "mailstudio.db"
"""Data folders made before the rename hold mailstudio.db; it keeps its name there."""


@overload
def env(name: str, default: str) -> str: ...
@overload
def env(name: str, default: None = None) -> str | None: ...
def env(name: str, default: str | None = None) -> str | None:
    """CAMPAIGN_<name>, else MAILSTUDIO_<name>, else the default."""
    value = os.environ.get(ENV_PREFIX + name)
    if value is None:
        value = os.environ.get(LEGACY_ENV_PREFIX + name)
    return default if value is None else value


def database_file(folder: Path) -> Path:
    """The database in a data folder: campaign.db, or mailstudio.db in a folder made
    before the rename."""
    legacy = folder / LEGACY_DB_NAME
    current = folder / DB_NAME
    return legacy if legacy.exists() and not current.exists() else current


@dataclass(frozen=True, slots=True)
class Place:
    """Where one account's data lives, and the public address its links use.

    Each account has a folder of its own: data/accounts/<account id>/, holding its
    database and uploaded images. Links in its emails (unsubscribe, web version, sign-up
    forms, images, webhooks) start with its public base: the install's address plus
    /a/<account id>, except for an account carried over from a single-account install,
    whose links keep the install's plain address so links already sent keep working.
    """

    account_id: str
    folder: Path
    public_base: str

    @property
    def database_path(self) -> Path:
        return database_file(self.folder)

    @property
    def assets_dir(self) -> Path:
        return self.folder / "assets"


HUB_ACCOUNT_NAMES: dict[str, str] = {}
"""Behind StudioHub: each account's username (its folder name), by account id. Filled from the
main database as accounts are first used (hub.ensure_account, tenancy.place)."""

ACCOUNT_NAME = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
"""StudioHub account usernames: lowercase letters, digits and hyphens, DNS-safe."""


def valid_account_id(value: str) -> str:
    if not (value.startswith("acc_") and value[4:].isalnum() and len(value) <= 40):
        raise ValueError(f"Not an account id: {value!r}")
    return value


@dataclass(frozen=True, slots=True)
class Settings:
    data_dir: Path
    """Holds the database, backups and uploaded assets. Mounted as a volume in Docker."""

    base_url: str = "http://localhost:8080"
    """Public address of this install, used in unsubscribe links. Set by the installer."""

    sections_dir: Path = field(default=_REPO_SECTIONS)

    web_dir: Path = field(default=_REPO_WEB)
    """The built web app (`web/dist`); the Docker image copies it to /app/web."""

    gallery_url: str = "https://mailstudio.email/gallery/index.json"
    """The online template gallery's index; empty turns the gallery off."""

    run_worker: bool = False
    """Run the sending worker inside the web process (on by default for `campaign serve`)."""

    # ------------------------------------------------------------------ behind StudioHub

    hub: bool = False
    """Run behind StudioHub (STUDIO_HUB=on): StudioHub signs people in and says what role they
    have; its accounts are Campaign's accounts. See hub.py."""

    hub_root: Path | None = None
    """Behind StudioHub: the data folder it shares with every app. Each account's Campaign
    data goes in `<hub_root>/<account>/mail/`; data_dir is then `<hub_root>/_apps/mail/`, for
    the main database (people, accounts, API keys) and backups."""

    base_path: str = ""
    """Where the hub serves the app, e.g. /mail (STUDIO_BASE_PATH)."""

    hub_url: str = ""
    """The hub's internal address (STUDIO_HUB_URL), for its keys and the user list."""

    app_credential: str = ""
    """This install's credential for the hub's API (STUDIO_APP_CREDENTIAL)."""

    gateway_ips: tuple[str, ...] = ()
    """The gateway's addresses (STUDIO_GATEWAY_IPS): the only ones whose X-Studio-* headers,
    and X-Forwarded-For, are believed."""

    @property
    def secure_cookies(self) -> bool:
        return self.base_url.startswith("https://")

    @property
    def database_path(self) -> Path:
        """The main database: logins, sessions, accounts and their people, API keys."""
        return database_file(self.data_dir)

    @property
    def accounts_dir(self) -> Path:
        return self.data_dir / "accounts"

    @property
    def assets_dir(self) -> Path:
        """Where images were kept before accounts (0.8); moved into the account on upgrade."""
        return self.data_dir / "assets"

    def place(self, account_id: str, *, legacy: bool = False) -> Place:
        base = self.base_url.rstrip("/")
        if self.hub and self.hub_root is not None:
            # The hub's account folder, by its username. The gateway says which account a
            # request is for, so public links need no /a/<account id>.
            name = HUB_ACCOUNT_NAMES[valid_account_id(account_id)]
            return Place(
                account_id=account_id,
                folder=self.hub_root / name / "mail",
                public_base=base.replace("{account}", name),
            )
        return Place(
            account_id=account_id,
            folder=self.accounts_dir / valid_account_id(account_id),
            public_base=base if legacy else f"{base}/a/{account_id}",
        )

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"

    @classmethod
    def from_env(cls) -> Settings:
        data = Path(env("DATA_DIR", "./data")).resolve()
        hub = os.environ.get("STUDIO_HUB", "off").strip().lower() in ("on", "1", "true", "yes")
        return cls(
            data_dir=data / "_apps" / "mail" if hub else data,
            hub=hub,
            hub_root=data if hub else None,
            base_path=os.environ.get("STUDIO_BASE_PATH", "").strip().rstrip("/"),
            hub_url=os.environ.get("STUDIO_HUB_URL", "").strip().rstrip("/"),
            app_credential=os.environ.get("STUDIO_APP_CREDENTIAL", "").strip(),
            gateway_ips=tuple(
                ip.strip() for ip in os.environ.get("STUDIO_GATEWAY_IPS", "").split(",") if ip.strip()
            ),
            base_url=env("BASE_URL", "http://localhost:8080").rstrip("/"),
            sections_dir=Path(env("SECTIONS_DIR", str(_REPO_SECTIONS))).resolve(),
            web_dir=Path(env("WEB_DIR", str(_REPO_WEB))).resolve(),
            gallery_url=env("GALLERY_URL", "https://mailstudio.email/gallery/index.json").strip(),
            run_worker=env("WORKER", "1") == "1",
        )
