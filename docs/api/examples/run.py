"""Train a model: python run.py PROJECT_ID LINE_ID DATASET_ID"""

from nx_api import call, run, wait_for


def main(project_id, line_id, dataset_id):
    options = call("GET", "/training/options", project_id=project_id, line_id=line_id)
    choices = {
        "project_id": project_id,
        "line_id": line_id,
        "name": "Started by a script",
        "candidates": [{"model_id": options["suggested"][0]}],
        "stages": [{"dataset_version_id": dataset_id}],
        "target_id": options["targets"][0]["id"],
    }
    # The plan says what would run, how long and at what cost. Nothing starts without it.
    plan = call("POST", "/training/plan", choices)
    if not plan["can_start"]:
        raise SystemExit("{detail}\n{next_step}".format(**plan["blocked"]))
    confirmed = [candidate["digest"] for candidate in plan["candidates"]]
    launch = call("POST", "/training/launches", {"choices": choices, "confirmed": confirmed})
    for started in launch["runs"]:
        ended = wait_for(f"/training/runs/{started['id']}")
        print("RUN_ID", ended["id"])
        print("It ended:", ended["reason"] or ended["state"])
    for version in call("GET", "/registry/versions", line_id=line_id)["items"]:
        print("VERSION_ID", version["id"], version["name"])


run(main)
