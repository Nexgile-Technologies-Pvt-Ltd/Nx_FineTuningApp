"""From a file to a tested model: python file_to_tested_model.py ../sample-claims.jsonl"""

import sys

from nx_finetuning import Client, NxError


def main(file):
    nx = Client(say=print)
    owner = "Sample Owner"
    project = nx.projects.create("SAMPLE Claims with Python", owner=owner)
    task = "Say which kind of cost a claim is"
    line = nx.lines.create(project["id"], "Claims", task=task, owner=owner)
    # With fewer than about 100 rows for tests, nobody can prove that a model is good enough.
    shares = {"train": 65, "validation": 10, "test": 25}
    dataset = nx.datasets.from_file(
        line["id"], file, written_by="people", licence="own", shares=shares
    )

    print("LINE_ID", line["id"])
    input("Do the fit check of this model line in the app. Then press Enter. ")
    # Somebody has to approve the dataset under "Decisions". The script waits for that.
    version = nx.training.run(line["id"], dataset["id"])
    print("VERSION_ID", version["id"], version["name"])

    keep_up_with = nx.tests.choices(line["id"])["models"][0]["model_id"]
    result = nx.tests.run(version["id"], dataset["id"], compare_with=keep_up_with)["gate"]
    for rule in result["rules"]:
        print(f"  {rule['status']}: {rule['title']}. {rule['detail']}")
    print(result["status"], "-", result["summary"])


try:
    main(*sys.argv[1:])
except NxError as error:
    raise SystemExit(str(error)) from None
