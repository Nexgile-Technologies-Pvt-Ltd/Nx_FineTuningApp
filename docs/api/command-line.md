# Command line

`nxft` comes with the [Python package](sdk.md). It does the same steps in a terminal, in a scheduled task or in a build server.

## The key

```
nxft login
nxft status
```

`nxft login` asks for the key and keeps it in the secret store of your computer. For this it needs one more package: `pip install "nx-finetuning[keyring]"`. A build server has no secret store. Set the variable `NX_API_KEY` there, from the secrets of that server.

**Do not type a key into a command.** The history of your shell keeps it, and every other program on the computer can read it. `nxft` does not use such a key, and says so.

`nxft status` says whether the app answers, and whether its version fits. For another address than `http://127.0.0.1:17861`, set `NX_API_URL` or add `--address https://nx.example`.

## From a file to a released model

Each command prints the IDs that the next one needs. Put them in place of the words in capitals. Our checks run these commands exactly as they are printed here.

**1. A project with one model line**

```
nxft projects create "SAMPLE Claims on the command line" --owner "Sample Owner"
nxft lines create PROJECT_ID "Claims" --task "Say which kind of cost a claim is" --owner "Sample Owner"
```

**2. Documents**, when you have some. This sends a whole folder.

```
nxft documents upload PROJECT_ID sample-documents
nxft documents list PROJECT_ID
```

**3. A dataset** from a file, split and frozen. Keep enough rows for tests. With fewer than about 100, nobody can prove that a model is good enough.

```
nxft datasets create LINE_ID sample-claims.jsonl --written-by people --licence own --shares 65,10,25
```

**4. A training run.** Do the fit check first, on the screen “Fit check”. The first start ends with the exit code 3, because a person has to approve the dataset. With `--wait-for-decision` it waits instead. `--plan` says what would run and how long, and starts nothing.

```
nxft train LINE_ID DATASET_ID    # exit code 3
nxft decisions list PROJECT_ID
nxft decisions approve GATE_ID --reason "I have read 20 of the rows"
nxft train LINE_ID DATASET_ID --plan
nxft train LINE_ID DATASET_ID
```

**5. Tests.** The exit code is 0 only when the version passed all of them, so a build can stop here.

```
nxft models LINE_ID
nxft test VERSION_ID DATASET_ID --compare-with MODEL_ID
```

The next versions need no dataset for this. `nxft check` runs every test that the rules of the model line ask for, and ends with 0 or 1 in the same way. A test that has a result, or that another build has started, does not run twice. When a build cannot wait so long, `--start-only` starts the tests, and the same command without it brings the result later.

```
nxft check VERSION_ID --asked-by "Build 4711" --start-only
nxft check VERSION_ID
```

**6. Release and export.** A person decides whether the version may answer real users.

```
nxft versions release VERSION_ID
nxft decisions approve GATE_ID --reason "It passed all tests"
nxft versions export VERSION_ID claims-model.zip
```

## Everything else

`nxft --help` lists the commands, and `nxft train --help` explains one of them. `nxft call` sends any call of the reference and prints the answer.

```
nxft call get /projects limit=10
nxft call post /projects --body '{"name": "SAMPLE Bills", "business_unit": "Sales", "owner_name": "Sample Owner"}'
```

## For other programs

- With `--json` the result is JSON, with the names that stand in the reference.
- Results go to the standard output. Progress, warnings and errors go to the error output.
- The exit code says how it ended.

| Exit code | Meaning |
| --- | --- |
| 0 | Done |
| 1 | The app refused, the work did not end well, or a version did not pass its tests |
| 2 | The command is not typed correctly |
| 3 | A person has to decide first |
| 4 | The app does not answer |
| 5 | There is no key, or the app does not take it |
| 6 | The server has another version, and does not know this call |
