"""Tune a model with the official client of OpenAI: python openai_tuning.py FILE MODEL

Nothing in here is about this app. The address and the key come from OPENAI_BASE_URL and OPENAI_API_KEY.
"""

import sys
import time

from openai import OpenAI

client = OpenAI()

with open(sys.argv[1], "rb") as rows:
    file = client.files.create(file=rows, purpose="fine-tune")
print("FILE_ID", file.id)

job = client.fine_tuning.jobs.create(
    training_file=file.id,
    model=sys.argv[2],
    suffix="claims",
    method={"type": "supervised", "supervised": {"hyperparameters": {"n_epochs": 2}}},
)
print("JOB_ID", job.id)

seen = set()
while job.status not in ("succeeded", "failed", "cancelled"):
    time.sleep(1)
    job = client.fine_tuning.jobs.retrieve(job.id)
    for event in reversed(client.fine_tuning.jobs.list_events(job.id, limit=20).data):
        if event.id not in seen:
            print(event.message)
            seen.add(event.id)

print("Status:", job.status)
print("MODEL", job.fine_tuned_model)
