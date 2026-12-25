# Python package

`nx-finetuning` is a Python package for scripts and programs. It waits for slow work, goes through long lists, and knows the types of the answers. It needs Python 3.10 or newer and no other package.

## Install it

1. In the app, open “API” and then “Guide”, and press “Save the Python package”.
2. Install the file that you saved. This needs no internet.

```
pip install nx_finetuning-0.1.0-py3-none-any.whl
```

The first two numbers are those of the app. A package fits every server with the same two numbers. If a server has other ones and does not know a call, you get a `VersionMismatch` that says which package fits.

## The key

[Turn the API on and make a key](README.md). Then set two variables where your script runs.

- `NX_API_KEY` is the key. You can also keep it in the secret store of your computer with `nxft login`, see [the command line](command-line.md).
- `NX_API_URL` is the address, when it is not `http://127.0.0.1:17861`. A server on another computer needs an address with `https://`, because the key goes there.

Never write the key into a script or a command.

## From a file to a tested model

[file_to_tested_model.py](examples/sdk/file_to_tested_model.py) makes a project, a dataset, a trained model and its tests, in 36 lines. Save it with the examples, and start it in their folder `sdk`.

```
python file_to_tested_model.py ../sample-claims.jsonl
```

It stops twice for a person: for the fit check, and for the yes to the dataset under “Decisions”. A script can ask and wait. Only a person decides.

## What you can do

Every answer is a `dict`, with the names that stand in the reference.

```python
from nx_finetuning import Client

nx = Client(say=print)
project = nx.projects.create("SAMPLE Letters", owner="Sample Owner")
task = "Sort a letter"
line = nx.lines.create(project["id"], "Letters", task=task, owner="Sample Owner")
print(line["name"], line["task_description"])
```

- `nx.projects`, `nx.lines` and `nx.documents` hold what everything else belongs to.
- `nx.datasets.from_file` reads a file, splits it, looks for rows that are in both parts, and freezes it.
- `nx.training.run` trains one model. `choices`, `plan`, `start` and `wait` are its single steps, for when you want to change a setting.
- `nx.tests.run` tests a version and returns the result of each rule.
- `nx.versions.ask_for_release` asks a person, and `nx.versions.export` saves a version as a ZIP file.
- `nx.decisions` and `nx.jobs` show what waits for a person and what runs.

**Lists** come in pages. A loop asks for the next page when it gets there.

```python
for project in nx.projects.list():
    print(project["id"], project["name"])
```

**Everything else** in the reference works too. Leave out `/api/v1`. What stands after the `?` is given by its name.

```python
rows = nx.call("GET", f"/projects/{project['id']}/lines", archived=True)
for document in nx.pages("/sources/documents", project_id=project["id"]):
    print(document["path"])
```

## Waiting

Slow work is a job. `nx.jobs.wait`, `nx.training.wait` and `nx.tests.wait` ask until it has ended. When the connection breaks, or somebody updates the server, the work goes on without you, and the wait does too. It gives up after an hour without any answer. `Client(patience=600)` makes that ten minutes.

`say` hears what happens meanwhile. Give it `print`, or the function of your log.

## When something is wrong

Every error is an `NxError`. Its `detail` says what is wrong, and `next_step` what to do.

| Error | When |
| --- | --- |
| `Refused` | The app said no. `code` stays the same in every version, the words can change |
| `DecisionNeeded` | A person has to decide first |
| `DidNotSucceed` | Work has ended, and not well. `work` has its last state |
| `NotReached` | The app does not answer |
| `KeyMissing` | There is no key |
| `VersionMismatch` | The server has another version, and does not know this call |

```python
from nx_finetuning import Refused

try:
    nx.projects.get("00000000-0000-0000-0000-000000000000")
except Refused as error:
    print(error.code, error.detail, error.next_step)
```

When the app gets too many calls, the package waits as long as the app says. You do not see that.
