# Training

This module starts training runs and follows them. The training itself happens in a worker, a separate process that never opens the database.

## Use it from another module

```python
from nx_engine.contracts.training import load_run_file, EventReader, RunFolder
from nx_engine.fakes.training import FakeTraining, sample_spec, sample_events
```

`sample_events(Scenario.HEALTHY)` gives all events of a made-up run at once. `FakeTraining` shows them one after the other, like a real run. All of them carry `"sample": true`, and a screen has to show that.

## Follow a live run without a GPU

```
cd engine
python -m nx_engine.fakes.training --run-dir /tmp/run-1 --scenario healthy --speed 60
```

The fake worker writes `/tmp/run-1/events.jsonl` as the real one does. Scenarios: `healthy`, `with_preferences`, `stopped_early`, `not_a_number`, `out_of_memory`, `crashed`. Write `{"command": "pause"}` or `{"command": "cancel"}` into `/tmp/run-1/control.json` to stop it. Start it again to go on after the last checkpoint.

## Plan and start

```
GET  /api/v1/training/options?project_id=…&line_id=…   what can be chosen, and the recommendation for it
GET  /api/v1/training/options?…&start_run_id=…          the same, to go on from the adapter of that run with preferences
POST /api/v1/training/recommendation                   method and settings for other data, models or changes, each with its reason
POST /api/v1/training/plan                             estimate, order, time, budget and run file. Starts nothing
POST /api/v1/training/launches                         {"choices": …, "confirmed": [digests from the plan]}
GET  /api/v1/training/launches/{id}                    the candidates side by side
GET  /api/v1/training/runs/{id}/events?after=<seq>     what the worker wrote since then
POST /api/v1/training/runs/{id}/pause, resume, cancel, repeat
GET  /api/v1/training/runs/{id}/settings               the settings that the run began with
GET  /api/v1/training/runs/{id}/checkpoints            what a fork can begin with, and which settings it can change
POST /api/v1/training/runs/{id}/fork                   {"stage": 0, "step": 40, "changes": {"stages[0].settings.epochs": 5}}
POST /api/v1/training/runs/from-file                   start one run from the text of a run file
```

A program can leave out every setting that it does not change. What it leaves out comes from the recommendation, so it gets the same run file as the screen for the same choices.

A value outside its safe range stops a start with the code `training.unusual_value` (409). The answer names each field. Send the same request again with `"confirmed_unusual": ["adapter.rank"]` to start in spite of it. This holds for `launches`, `runs/from-file` and `fork`. [E14.6](../../../../docs/decisions/E14.6.md) has the ranges, and the source of each value.

## Early stopping and the best checkpoint

The worker checks the validation loss ten times in each stage, or every `validation.every_steps` steps. After `patience` checks in a row that are not at least `min_change` lower, the stage ends with the code `stopped_early`. The checkpoint with the lowest loss is always the result, also when nothing stopped early.

`stage_end` names that checkpoint in `best_step` and `result_step`. The chart, the comparison, the record and `result_files` all use the same one. `record.stages` keeps the reason of each stage, also after a pause. Without validation rows, early stopping is off and the last checkpoint is the result. [E14.5](../../../../docs/decisions/E14.5.md) has the reasons.

## Search for good settings

`POST /searches/settings` lists what can be searched, with ranges to begin with. `POST /searches/plan` says what a search would do and cost, and `POST /searches` starts it. `GET /searches/{id}` has all trials, the best one, and whether its lead could be chance. The trials are runs with a `search_id`. They are not in `list_runs`, and only the search can pause, resume or cancel them.

`search.py` decides which settings come next and which trials are weak. It has no clock and no database. `searches.py` starts the trials and keeps the limits. See [E14.10](../../../../docs/decisions/E14.10.md).

## Answers and preferences

A run can have two parts: `sft`, and then `dpo` from the adapter of the first. Or the second part is a run of its own. Then `start_from` names the earlier run and the digest of its adapter:

```json
{"start_from": {"run_id": "…", "adapter_digest": "sha256:…"}, "stages": [{"method": "dpo", "dataset_version_id": "…"}]}
```

The adapter keeps its rank, alpha and layers, and fits only its own base model. `runs/{id}` says with `has_adapter` whether a part of a run has ended, so that another run can go on from it. This also holds for a run that failed in its second part. `record.start_from` names the earlier run, and `record.adapter.started_from` the adapter that the last part began with. [E14.3](../../../../docs/decisions/E14.3.md) has the reasons.

## Tests with real workers

`tests/test_real_worker.py` trains three tiny models from the launch to the comparison. It needs PyTorch, so it is skipped unless `NX_TRAINER_PYTHON` names the Python of the worker's environment. The top of the file has the commands.

## The run folder

| File | Written by | Holds |
| --- | --- | --- |
| `run.yaml` | engine | The choices, in the format `nx.run/v1` |
| `inputs.json` | engine | Which files with rows to read, with their digests, and the app version |
| `data/` | engine | The rows, as JSON lines |
| `control.json` | engine | `pause` or `cancel`. Removed before the worker starts again |
| `events.jsonl` | worker | One event a line |
| `record.json` | worker | What happened: seed, versions, datasets, GPU hours, estimated compute (TRN-9) |
| `checkpoints/` | worker | To resume from |
| `start/` | engine | The adapter to start from, when the run file names one |
| `adapter/stage-0/` | worker | The result of each stage, as safetensors. The record names the one to use |

`inputs.json` can hold `max_seconds`. The worker then ends by itself before that much working time is over, with a last check and a result. If it cannot, for example while it loads the model, it ends without a result at the limit. The code is `time_limit`. A search uses this for its budget.

The base model is not in the folder. The worker gets it with `--model-dir`.

## The run file

```yaml
schema: nx.run/v1
name: Claims triage, first try
base_model:
  id: publisher/model
  commit: 0000000000000000000000000000000000000000
start_from: null            # or an adapter of an earlier run
adapter: {type: lora, rank: 16, alpha: 32, dropout: 0.0, target_modules: all-linear}
precision: {weights_bits: 4, compute: auto}
stages:
- method: sft               # then, if you want: a second stage with method dpo
  dataset: {version_id: ..., digest: "sha256:..."}
  settings: {epochs: 3.0, learning_rate: 0.0002, batch_size: 2, ...}
validation: {every_steps: null, early_stopping: true, patience: 3, min_change: 0.0}
checkpoints: {every_steps: null, every_minutes: null, keep: 2}
seed: 42
target: {kind: local_nvidia, id: null}
```

The full description is in [schema/nx.run.v1.schema.json](schema/nx.run.v1.schema.json). Unknown fields, paths on one computer and secrets are refused, with the name of the field.

## The events

Each line has `seq`, `at`, `elapsed_s`, `sample` and `type`. The other fields depend on the type:

| Type | When | Main fields |
| --- | --- | --- |
| `start` | Each time a worker process begins | devices, weights in bits, number format really used, step it resumed from |
| `phase` | A new part begins | checking, loading the model, reading rows, training, saving |
| `rows` | Before the first step of a stage | rows, cut rows, dropped rows with reasons, tokens that count in the loss |
| `step` | Each step | loss, learning rate, gradient norm, preference margin, tokens per second, GPU use, time left |
| `validation` | Each check | validation loss, whether it is the best so far |
| `memory` | First step, then at each check | measured memory by part. The parts add up to the total |
| `checkpoint` | A checkpoint was saved | folder, size, reason, whether it is the best so far |
| `warning` | Something to know | code, message, next step |
| `stage_end` | A stage has its result | why it ended, its last step, the best step, the step whose checkpoint is the result |
| `end` | The process ends | succeeded, failed, cancelled or paused, with the reason and the best step |

Rules for a reader:

- Use `EventReader`. It waits for a half-written line, and skips a line that a crash left broken.
- No `end` event and no process means that the worker crashed.
- After a crash some steps come twice. The later one counts.
- A loss that is not a number is `null`, and `not_finite` names it.
- Use `elapsed_s` for durations. `at` comes from the clock of the computer that trains.

## Repeating a run

The same file gives the same settings. It does not promise the same digits: another GPU, driver or package version changes the numbers a little, even with the same seed. `compare_environments` lists what is different. See [E14.1](../../../../docs/decisions/E14.1.md).
