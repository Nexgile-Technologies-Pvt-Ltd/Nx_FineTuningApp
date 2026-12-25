"""Stops a build pipeline unless a version of a model passed its tests:

    python3 release_check.py VERSION_ID

It starts the tests that the rules of the model line ask for, waits for them, and prints each rule
with its result. A test that has a result, or that another build started, does not run twice. When
this program ends too early, the tests go on. Run it again with the same version for the result.

It needs the Python package of the app: open "API" and then "Guide" there. The variables NX_API_URL
and NX_API_KEY say where the app is, and who asks.

The exit code is 0 only when the version passed. It is 1 when the version did not pass, 2 when the
command is typed wrong, and 4 when nobody knows, for example because the app does not answer.
"""

import argparse
import sys
from urllib.parse import quote

from nx_finetuning import Client, NxError  # type: ignore[import-not-found]

PASSED, NOT_PASSED, NOT_KNOWN = 0, 1, 4


def check(version_id: str, asked_by: str, start_only: bool) -> int:
    path = f"/evaluation/versions/{quote(version_id, safe='')}/check"
    nx = Client(say=print)
    found = nx.call("POST", path, {"trigger": asked_by})
    if start_only:
        print(found["summary"])
        return PASSED
    if not found["finished"]:
        print(found["summary"], flush=True)
        found = nx.wait(path, until=lambda now: now["finished"])
    for rule in found["gate"]["rules"]:
        print(f"{rule['status']}: {rule['title']}. {rule['detail']}")
    print(f"{found['state']}: {found['summary']}")
    if found["next_step"]:
        print(found["next_step"])
    return PASSED if found["passed"] else NOT_PASSED


def main() -> int:
    words = argparse.ArgumentParser(description="Did this version of a model pass its tests?")
    words.add_argument("version", metavar="VERSION_ID", help="from the address of its page")
    words.add_argument("--asked-by", default="", help="the activity log shows it with the tests")
    words.add_argument(
        "--start-only",
        action="store_true",
        help="start the tests and do not wait. The exit code then says nothing about the version",
    )
    options = words.parse_args()
    try:
        return check(options.version, options.asked_by, options.start_only)
    except NxError as problem:
        print(problem, file=sys.stderr)
        return NOT_KNOWN


if __name__ == "__main__":
    sys.exit(main())
