"""Send a folder of documents: python upload.py PROJECT_ID FOLDER

When it stops half way, start it again in the same place. The files that arrived are kept, and
it goes on with the file that did not.
"""

import json
from pathlib import Path

from nx_api import call, run, wait_for_job

NOTES = Path("upload-notes.json")


def main(project_id, folder):
    files = [path for path in sorted(Path(folder).rglob("*")) if path.is_file()]
    if NOTES.exists():
        notes = json.loads(NOTES.read_text("utf-8"))
        print("Going on after", len(notes["sent"]), "files.")
    else:
        notes = {"batch": call("POST", "/sources/uploads", {"project_id": project_id}), "sent": []}
    batch = "/sources/uploads/{source_id}/{batch_id}".format(**notes["batch"])
    for file in files:
        name = file.relative_to(folder).as_posix()
        if name in notes["sent"]:
            continue
        NOTES.write_text(json.dumps(notes), "utf-8")
        with file.open("rb") as content:  # sent piece by piece, so it can be larger than memory
            call("PUT", f"{batch}/file", data=content, path=name)
        notes["sent"].append(name)
    wait_for_job(call("POST", f"{batch}/finish")["job_id"])
    NOTES.unlink(missing_ok=True)
    print("SOURCE_ID", notes["batch"]["source_id"])
    print("The app has", len(files), "files and reads them now.")


run(main)
