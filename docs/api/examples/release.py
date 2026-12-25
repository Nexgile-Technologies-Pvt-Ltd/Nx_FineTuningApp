"""Ask for the release of a version: python release.py VERSION_ID

A person has to decide. Look at the evidence and decide with `decide.py`, or on the screen.
"""

from nx_api import call, run


def main(version_id):
    gate = call("POST", f"/registry/versions/{version_id}/release")
    print("GATE_ID", gate["id"])
    print(gate["title"], "-", gate["state"])
    for problem in gate["problems"]:
        print("Problem:", problem["reason"])


run(main)
