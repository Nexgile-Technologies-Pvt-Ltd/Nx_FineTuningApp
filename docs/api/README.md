# Local API

Everything that you can do on the screens, a script on the same computer can do through the API. It uses the same routes as the screens, so it meets the same rules, the same decisions by a person and the same activity log.

> **Not finished.** The key and the reference page inside the app are still being built ([#199](https://github.com/Nexgile-Technologies-Pvt-Ltd/Nx_FineTuningApp/issues/199)). The examples run in our checks against the engine.

## Examples

The scripts are in [examples/](examples/). They need Python 3.10 or newer and no packages. [nx_api.py](examples/nx_api.py) sends the calls, and every other script is one step. Copy the folder, and set the variable `NX_API_KEY` to your key.

In the commands below, put the IDs that a script has printed in place of the words in capitals. Our checks run these commands exactly as they are printed here.

**1. A project with one model line.** Everything else belongs to one of these two.

```
python project.py "SAMPLE Claims" "Say which kind of cost a claim is" "Sample Owner"
```

**2. Upload documents.** The script sends a whole folder. When it breaks off, start it again: it goes on with the file that did not arrive.

```
python upload.py PROJECT_ID sample-documents
```

**3. A dataset.** `sample-claims.jsonl` has 400 made-up examples, one in each line. The script splits them into rows for training and rows for tests, looks for rows that are in both, and freezes the dataset. Nothing can change a frozen dataset.

```
python dataset.py PROJECT_ID LINE_ID sample-claims.jsonl
```

**4. A training run.** Do the fit check first, on the screen "Fit check". It says whether training is worth it, and a run needs its yes, or a person who overrules it with a reason.

The first start stops, because a person has to approve the dataset. Decide, then start it again.

```
python run.py PROJECT_ID LINE_ID DATASET_ID    # stops: a person has to decide
python decide.py PROJECT_ID approve "I have read 20 of the rows"
python run.py PROJECT_ID LINE_ID DATASET_ID
```

**5. Test the new version** with the rows that it has never seen, and with the safety cases of the app. A version has to keep up with a model that you choose. The first script lists the models, and the second one tests.

```
python models.py LINE_ID
python evaluate.py LINE_ID DATASET_ID VERSION_ID MODEL_ID
```

**6. Release it.** The API asks, and a person decides. A version that has not passed its tests cannot be approved. After the yes, it may take real traffic.

```
python release.py VERSION_ID
python decide.py PROJECT_ID approve "It passed all tests"
```

**7. Export it** as one ZIP file with the weights, the dataset, the tests and a list of everything that is inside.

```
python export.py VERSION_ID claims-model.zip
```

## Your own scripts

- **Addresses** start with `/api/v1/`. IDs are texts, and times are in UTC.
- **Slow work** answers at once with a job. Ask `GET /api/v1/core/jobs/{job_id}` until its `state` is `succeeded`, `failed` or `cancelled`.
- **Long lists** come in pages. When an answer has a `next_cursor`, send it back as `cursor` to get the next page.
- **Errors** have the same form everywhere: `code` for your script, `detail` and `next_step` for a person. The code stays the same, the words can change.
- **A decision by a person** is missing when the code is `registry.gate_open`. [decide.py](examples/decide.py) shows how to find the question.

A few things belong to the window of the app and are not in the API: see [desktop-only.md](desktop-only.md).
