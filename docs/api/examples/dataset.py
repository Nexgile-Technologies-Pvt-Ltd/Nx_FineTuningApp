"""Make a frozen dataset from a file: python dataset.py PROJECT_ID LINE_ID FILE

The file has one example in each line, like `sample-claims.jsonl`.
"""

import time
from pathlib import Path

from nx_api import call, run, wait_for_job


def main(project_id, line_id, file):
    path = Path(file)
    stored = call("POST", "/datasets/files", data=path.read_bytes(), name=path.name)
    version = call(
        "POST",
        "/datasets/versions",
        {"project_id": project_id, "line_id": line_id, "name": path.stem},
    )
    place = f"/datasets/versions/{version['id']}"
    # Say where the examples come from. The app checks the terms of a model that wrote them.
    settings = {"written_by": "people", "licence": "own"}
    added = call(
        "POST",
        f"{place}/imports",
        {"digest": stored["digest"], "name": path.name, "settings": settings},
    )
    wait_for_job(added["job_id"])
    parts = call("POST", f"{place}/split", {"shares": {"train": 65, "validation": 10, "test": 25}})
    print("Rows:", ", ".join(f"{count} {part}" for part, count in parts["rows"].items()))
    call("POST", f"{place}/overlaps/check")
    while not call("GET", place)["overlap"]["complete"]:
        time.sleep(1)
    call("POST", f"{place}/freeze")
    print("DATASET_ID", version["id"])


run(main)
