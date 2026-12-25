"""The few pages that the browser shows at the end of a sign-in. They load nothing."""

from __future__ import annotations

import base64
import hashlib
from html import escape

from fastapi.responses import HTMLResponse

from nx_engine.contracts.security import SecurityError

_STYLE = (
    "body{font:16px/1.5 system-ui,sans-serif;max-width:34rem;margin:15vh auto;padding:0 1.5rem;"
    "color:#1a1a1a;background:#fff}h1{font-size:1.5rem}code{display:block;padding:1rem;"
    "border:1px solid #767676;border-radius:.4rem;font-size:1.1rem;word-break:break-all;"
    "user-select:all}@media(prefers-color-scheme:dark){body{color:#eee;background:#161616}}"
)
_STYLE_DIGEST = base64.b64encode(hashlib.sha256(_STYLE.encode()).digest()).decode()
_HEADERS = {
    "content-security-policy": f"default-src 'none'; style-src 'sha256-{_STYLE_DIGEST}'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "cache-control": "no-store",
    "referrer-policy": "no-referrer",
    "x-content-type-options": "nosniff",
}


def refused(error: SecurityError) -> HTMLResponse:
    return _page(
        "You are not signed in",
        f"<p>{escape(error.detail)}</p><p>{escape(error.next_step)}</p>",
        status=getattr(error, "status", 400),
    )


def with_code(name: str, code: str) -> HTMLResponse:
    """For a browser that cannot return to the app."""
    return _page(
        "Copy this code into the app",
        f"<p>You signed in as {escape(name)}. The code works once, for two minutes.</p>"
        f"<code>{escape(code)}</code>"
        "<p>Only paste it into the app that you started yourself.</p>",
    )


def _page(title: str, body: str, *, status: int = 200) -> HTMLResponse:
    text = (
        f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{escape(title)}</title>'
        f'<meta name="viewport" content="width=device-width"><style>{_STYLE}</style></head>'
        f"<body><main><h1>{escape(title)}</h1>{body}</main></body></html>"
    )
    return HTMLResponse(text, status_code=status, headers=_HEADERS)
