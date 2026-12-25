"""The real engine with the sample jobs of `engine/tests`. For tests of the app only.

It starts one job that counts to 600 in about a minute, the first time that a workspace is open.
"""

import importlib
import sys
import threading
import time
from pathlib import Path

from nx_engine.__main__ import main
from nx_engine.core import host, jobs

SAMPLES = Path(__file__).resolve().parents[5] / "engine" / "tests"


def submit_once() -> None:
    while True:
        time.sleep(0.1)
        try:
            if host.current().workspace:
                jobs.submit(
                    "test.count", {"to": 600, "pause": 0.1}, title="Sample: Count", key="e2e"
                )
                return
        except Exception:  # no workspace is open yet
            time.sleep(0.2)


if __name__ == "__main__":
    # The process of each job looks in the same places.
    sys.path.insert(0, str(SAMPLES))
    importlib.import_module("job_samples")
    threading.Thread(target=submit_once, daemon=True).start()
    sys.exit(main())
