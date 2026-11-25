"""Application factory."""

from __future__ import annotations

import logging
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import APIRouter, FastAPI

from . import __version__, errors, public, signup, web
from .accounts import LoginThrottle
from .api import (
    accounts,
    assets,
    auth,
    campaigns,
    contacts,
    lists,
    sending,
    setup,
    suppressions,
    system,
    templates,
    users,
)
from .api import settings as settings_api
from .config import Settings
from .db import migrate
from .providers import configured_provider
from .worker import Workers

log = logging.getLogger("mailstudio")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        applied = migrate(settings)
        if applied:
            log.info("Applied migrations: %s", ", ".join(applied))
        stop = threading.Event()
        thread = None
        if settings.run_worker:
            worker = Workers(settings, configured_provider)
            thread = threading.Thread(target=worker.run, args=(stop,), name="mailstudio-worker", daemon=True)
            thread.start()
        if settings.hub:
            from .hub import report_started

            threading.Thread(target=report_started, args=(settings,), daemon=True).start()
        yield
        stop.set()
        if thread is not None:
            thread.join(timeout=30)

    if settings.hub:
        return _behind_hub(settings, lifespan)
    return _app(settings, lifespan)


def _app(settings: Settings, lifespan: Any = None) -> FastAPI:
    """The API, public pages and web app."""
    app = FastAPI(
        title="MailStudio API",
        version=__version__,
        summary="Self-hosted email campaigns without the marketing machinery.",
        lifespan=lifespan,
        openapi_url="/api/v1/openapi.json",
        docs_url="/api/docs",
        redoc_url=None,
    )
    app.state.settings = settings
    app.state.login_throttle = LoginThrottle()
    errors.install(app)

    v1 = APIRouter(prefix="/api/v1")
    for module in (
        system,
        auth,
        accounts,
        users,
        settings_api,
        sending,
        contacts,
        lists,
        suppressions,
        campaigns,
        templates,
        assets,
        setup,
    ):
        v1.include_router(module.router)
    app.include_router(v1)
    # Public pages, for each account under /a/<account id>/, and at the plain addresses for
    # an account carried over from a single-account install (links already sent).
    for prefix in ("/a/{account_id}", ""):
        app.include_router(public.router, prefix=prefix)
        app.include_router(signup.router, prefix=prefix)
    app.include_router(web.router)  # last: it answers every other GET with the web app
    return app


def _behind_hub(settings: Settings, lifespan: Any) -> FastAPI:
    """Behind StudioHub: the hub's calls at /_studio/, and everything else at the base path,
    each request for the account the gateway names (see hub.py)."""
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    from .hub import GatewayOnly, HubKeys, install_scope, studio_router

    outer = FastAPI(
        title="MailStudio", version=__version__, lifespan=lifespan, openapi_url=None, docs_url=None
    )
    outer.state.settings = settings
    errors.install(outer)
    outer.include_router(studio_router(settings, HubKeys(settings.hub_url)))
    inner = _app(settings)
    install_scope(inner, settings)
    outer.mount(settings.base_path or "/", inner)
    # Added last, run first: only the gateway gets past, and only its X-Forwarded-For counts.
    outer.add_middleware(ProxyHeadersMiddleware, trusted_hosts=list(settings.gateway_ips))
    outer.add_middleware(GatewayOnly, gateway_ips=settings.gateway_ips)
    return outer
