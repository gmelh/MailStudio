"""Serves the built web app (`web/dist`) from the same server as the API.

Any path that isn't an API, unsubscribe or webhook address and isn't a file in
the build gets `index.html`, so the app's own routes (/campaigns, /contacts/…)
work on reload and from bookmarks.
"""

from __future__ import annotations

import json

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from .config import Settings

router = APIRouter(include_in_schema=False)
_RESERVED = ("api/", "a/", "u/", "c/", "f/", "webhooks/", "assets/")

_NOT_BUILT = """<!doctype html><meta charset="utf-8"><title>MailStudio</title>
<p style="font:16px system-ui;margin:3em">The MailStudio API is running, but the web app hasn't been built.
Run <code>npm run build</code> in <code>web/</code>, or use the Docker image.</p>"""


@router.get("/{path:path}")
def web_app(path: str, request: Request) -> Response:
    if path.startswith(_RESERVED):
        raise StarletteHTTPException(404)  # answered as problem JSON like any other API 404
    settings: Settings = request.app.state.settings
    root = settings.web_dir
    index = root / "index.html"
    if not index.is_file():
        return HTMLResponse(_NOT_BUILT)

    candidate = (root / path).resolve()
    if path and candidate.is_file() and candidate.is_relative_to(root.resolve()):
        return FileResponse(candidate, headers={"Cache-Control": "no-cache"})
    if settings.hub:
        page = behind_hub(index.read_text(encoding="utf-8"), settings)
        return HTMLResponse(page, headers={"Cache-Control": "no-cache"})
    return FileResponse(index, headers={"Cache-Control": "no-cache"})


def behind_hub(page: str, settings: Settings) -> str:
    """The page as StudioHub serves it: under the base path, with the hub's bar on top."""
    base = settings.base_path
    page = page.replace('href="/styles.css"', f'href="{base}/styles.css"')
    page = page.replace('src="/app.js"', f'src="{base}/app.js"')
    studio = json.dumps({"base": base, "hub": True}).replace("</", "<\\/")
    extra = (
        f'  <script>window.__STUDIO__ = {studio};</script>\n  <script src="/_hub/bar.js" defer></script>\n'
    )
    return page.replace("</head>", extra + "</head>", 1)
