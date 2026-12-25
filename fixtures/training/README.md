# Sample data for the training screens and their tests

Everything here is made up: the models, the dataset and the numbers. Nothing is a result.

| File | What it is | Who reads it |
| --- | --- | --- |
| `launch-options.json` | What `GET /training/options` answers for the stand-ins | The test of the launch screen. The engine's test checks that the API still answers this |
| `launch-choices.json` | What the launch screen sends after somebody changed the name, two candidates, the weights, the epochs and the learning rate | The test of the launch screen compares its request with it. The engine's test sends it to the API |
| `launch-run-file.yaml` | The run file that the engine makes from those choices | The engine's test compares it with the file from the screen's choices and with the file from a program that sends only what it changed (TRN-8) |

After a change on purpose, write the first and the last file again:

```
NX_UPDATE_FIXTURES=1 uv run pytest engine/nx_engine/modules/training/tests/test_same_file.py
```
