"""Talks to Nx FineTuningApp on this computer. It needs Python 3.10 or newer and no packages.

Set two variables before you start a script:
  NX_API_KEY  the key
  NX_API_URL  the address, when it is not http://127.0.0.1:17861
"""

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

URL = os.environ.get("NX_API_URL", "http://127.0.0.1:17861")
KEY = os.environ.get("NX_API_KEY", "")
# The app is on this computer, so no call and no key goes through a proxy.
WEB = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Refused(Exception):
    """The app said no. `code` stays the same in every version, the words can change."""

    def __init__(self, status, problem):
        self.status, self.code = status, problem.get("code", "")
        super().__init__(f"{problem['detail']}\n{problem.get('next_step') or ''}".strip())


def call(method, path, body=None, /, *, data=None, **query):
    """Send one call and return the answer.

    `body` is sent as JSON. `data` is sent as it is: bytes, or a file that you opened to read.
    """
    address = f"{URL}/api/v1{path}"
    if query:
        address += "?" + urllib.parse.urlencode(query, doseq=True)
    headers = {"Authorization": f"Bearer {KEY}", "Content-Type": "application/octet-stream"}
    if data is None and body is not None:
        data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
    while True:
        if hasattr(data, "seek"):
            data.seek(0)
        request = urllib.request.Request(address, data=data, method=method, headers=headers)
        try:
            with WEB.open(request) as answer:
                content = answer.read()
                is_json = answer.headers.get_content_type() == "application/json"
                return json.loads(content) if content and is_json else content
        except urllib.error.HTTPError as error:
            if error.code == 429:  # too many calls: wait as long as the app says
                time.sleep(int(error.headers.get("Retry-After", 1)))
                continue
            try:
                problem = json.loads(error.read())
            except ValueError:
                problem = {"detail": f"The app answered with the status {error.code}."}
            raise Refused(error.code, problem) from None


def wait_for(path, part=None):
    """Ask every second until the work has ended, and return the last answer."""
    while True:
        answer = call("GET", path)
        now = answer[part] if part else answer
        if now["state"] in ("succeeded", "failed", "cancelled"):
            return now
        time.sleep(1)


def wait_for_job(job_id):
    """Slow work is a job. Wait for its end, and stop the script when it did not end well."""
    job = wait_for(f"/core/jobs/{job_id}")
    if job["state"] != "succeeded":
        raise SystemExit(f"{job['title']}: {job['reason'] or job['state']}")
    return job


def run(main):
    """Start a script. A refusal is printed in plain words, and the script ends with 1."""
    try:
        main(*sys.argv[1:])
    except Refused as error:
        raise SystemExit(str(error)) from None
    except (urllib.error.URLError, ConnectionError) as error:
        reason = getattr(error, "reason", error)
        raise SystemExit(f"The connection to the app at {URL} failed: {reason}") from None
