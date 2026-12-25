"""An engine that starts three jobs and then waits to be killed. Used by `test_jobs.py`."""

import importlib
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from fastapi.testclient import TestClient
from nx_engine.core import jobs
from nx_engine.core.api import create_app
from nx_engine.core.settings import Settings

if __name__ == "__main__":
    importlib.import_module("job_samples")
    settings = Settings(data_dir=Path(sys.argv[1]), token="test-token", allow_fakes=True)
    with TestClient(create_app(settings)):
        ids = {
            "count": jobs.submit("test.count", {"to": 40, "pause": 0.05}),
            "wait": jobs.submit("test.wait"),
            "tree": jobs.submit("test.tree"),
        }
        while not all(jobs.get(ids[name]).done for name in ("count", "wait")):
            time.sleep(0.02)
        time.sleep(1)
        print(json.dumps(ids), flush=True)
        time.sleep(600)
