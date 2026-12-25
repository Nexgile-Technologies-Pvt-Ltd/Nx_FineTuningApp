"""Test a version: python evaluate.py LINE_ID DATASET_ID VERSION_ID MODEL_ID

It takes the test rows of the dataset, and hides half of them. Nobody sees these blind cases, so
they show how the version does with questions that nobody has looked at. MODEL_ID is the model
that the version has to keep up with.
"""

from nx_api import call, run, wait_for


def main(line_id, dataset_id, version_id, model_id):
    call("PUT", f"/evaluation/lines/{line_id}/frontier", {"model_id": model_id})
    quality = call(
        "POST",
        "/evaluation/test-sets/from-dataset",
        {
            "line_id": line_id,
            "name": "From a script",
            "dataset_version_id": dataset_id,
            "hide": {"share": 0.5},
        },
    )
    safety = call("POST", f"/evaluation/lines/{line_id}/safety-set")
    for test_set in (quality, safety):
        choices = {
            "test_set_id": test_set["id"],
            "subject": {"version_id": version_id},
            "include_blind": test_set["blind_cases"] > 0,
        }
        started = call("POST", "/evaluation/runs", choices)
        ended = wait_for(f"/evaluation/runs/{started['id']}", part="run")
        print("TEST_RUN_ID", ended["id"], test_set["name"])
        if ended["state"] != "succeeded":
            raise SystemExit(ended["failure_reason"])
    result = call("GET", f"/evaluation/versions/{version_id}/gate")["gate"]
    for rule in result["rules"]:
        print(f"  {rule['status']}: {rule['title']}. {rule['detail']}")
    print(result["status"], "-", result["summary"])


run(main)
