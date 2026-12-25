"""The real engine with the sample jobs of `engine/tests`. For tests of the app only.

It starts one job that counts to 600 in about a minute, the first time that a workspace is open.
With `--failing-job`, it starts one more that fails with a text of a customer in its error.
"""

import importlib
import sys
import threading
import time
from pathlib import Path

from nx_engine.__main__ import main
from nx_engine.core import host, jobs

SAMPLES = Path(__file__).resolve().parents[5] / "engine" / "tests"


def submit_once(*, failing: bool) -> None:
    while True:
        time.sleep(0.1)
        try:
            if host.current().workspace:
                jobs.submit(
                    "test.count", {"to": 600, "pause": 0.1}, title="Sample: Count", key="e2e"
                )
                if failing:
                    jobs.submit("test.error", {"planned": False}, title="Sample: Fail", key="fail")
                return
        except Exception:  # no workspace is open yet
            time.sleep(0.2)


if __name__ == "__main__":
    # The process of each job looks in the same places.
    sys.path.insert(0, str(SAMPLES))
    importlib.import_module("job_samples")
    failing = "--failing-job" in sys.argv
    if failing:
        sys.argv.remove("--failing-job")
    threading.Thread(target=submit_once, kwargs={"failing": failing}, daemon=True).start()
    sys.exit(main())
