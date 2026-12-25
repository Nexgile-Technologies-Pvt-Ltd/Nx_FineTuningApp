# Sample data for the charts and their tests

Everything here is made up. Nothing is a result. Each file says so in `made_up` or `about`, and each chart that shows it carries the words "Sample data. These numbers are made up.".

| File | What it is |
| --- | --- |
| `row-steps.json` | What `GET /projects/lines/{id}/row-steps` answers: from 120 documents to 2,310 approved rows |
| `row-lengths.json` | The count in the answer of `GET /projects/token-lengths`: 5,000 rows, of which a limit of 2,048 tokens cuts 150 |
| `run-gpu.json` | The events of a training run on one 24 GB GPU, made up by `sample_events(Scenario.HEALTHY)`: 60 steps, best checkpoint at step 42 |
| `run-paused.json` | The events that the real worker wrote while it trained a tiny model on made-up rows on a processor: 160 steps, paused once after step 56, best checkpoint at step 30 |
| `run-broken.json` | The same with a deliberate failure: no validation rows, and the loss was made "not a number" at step 24 |
| `release.json` | A test of a version with 207 cases in 7 categories, the result of the release gate, and 5 more tests of other models. The cases are invented. The scores, ranges and the gate result were worked out by the code of the `evaluation` module |
