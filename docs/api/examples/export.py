"""Save a version as one file: python export.py VERSION_ID FILE"""

from pathlib import Path

from nx_api import call, run


def main(version_id, file):
    made = call("POST", f"/registry/versions/{version_id}/export", {})
    Path(file).write_bytes(call("GET", f"/registry/exports/{made['id']}/file"))
    print("Saved", file, "with", len(made["files"]), "files inside.")
    for missing in made["left_out"]:
        print("Left out:", missing)


run(main)
