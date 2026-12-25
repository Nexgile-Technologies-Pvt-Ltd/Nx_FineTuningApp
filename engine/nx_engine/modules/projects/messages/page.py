"""The page behind the links in messages, for a computer without the app.

It knows nothing about the link: the path stands behind `#`, and a browser does not send that part. So the page
cannot say whether the thing exists, and whoever gets hold of a message learns nothing more here.
"""

from __future__ import annotations

import base64
import hashlib

from fastapi.responses import HTMLResponse

from nx_engine.modules.projects.messages.content import SCHEME

_STYLE = (
    "body{font:16px/1.5 system-ui,sans-serif;max-width:36rem;margin:12vh auto;padding:0 1.5rem;"
    "color:#1a1a1a;background:#fff}h1{font-size:1.5rem}h2{font-size:1.1rem;margin-top:2rem}"
    "a{color:#0b57a4}a:focus-visible{outline:3px solid currentColor;outline-offset:3px}"
    "@media(prefers-color-scheme:dark){body{color:#eee;background:#161616}a{color:#9ecbff}}"
)
# The link always leads to the app: only what stands behind `path=` comes from the address.
_SCRIPT = (
    "const p=location.hash.slice(1);"
    "if(p.startsWith('/')&&!p.startsWith('//')){"
    "const a=document.getElementById('open');"
    f"a.href='{SCHEME}://open?path='+encodeURIComponent(decodeURI(p));"
    "document.getElementById('app').hidden=false}"
)


def _digest(text: str) -> str:
    return base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()


_HEADERS = {
    "content-security-policy": f"default-src 'none'; style-src 'sha256-{_digest(_STYLE)}'; "
    f"script-src 'sha256-{_digest(_SCRIPT)}'; base-uri 'none'; form-action 'none'; "
    "frame-ancestors 'none'",
    "cache-control": "no-store",
    "referrer-policy": "no-referrer",
    "x-content-type-options": "nosniff",
}
_BODY = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Open this in Nx FineTuningApp</title>
<meta name="viewport" content="width=device-width"><style>{_STYLE}</style></head>
<body><main><h1>Open this in Nx FineTuningApp</h1>
<p>The link in your message leads to a page inside the app. A browser cannot show it.</p>
<div id="app" hidden><h2>The app is on this computer</h2>
<p><a id="open" href="#">Open the app</a></p></div>
<h2>The app is not on this computer</h2>
<ol><li>Ask the admin of your team server for the app. They also have the address of the server.</li>
<li>Start it, and sign in with your company account.</li>
<li>If the app then says that you may not see the page, ask the admin for a role in the project.</li></ol>
</main><script>{_SCRIPT}</script></body></html>
"""


def page() -> HTMLResponse:
    return HTMLResponse(_BODY, headers=_HEADERS)
