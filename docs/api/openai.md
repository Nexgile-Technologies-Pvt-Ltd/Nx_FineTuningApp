# Tuning jobs of OpenAI

Does a script of yours tune models with the API of OpenAI? Then it can tune them here. Change the address, the key and, if you like, the name of the model. Everything else in the script stays.

We test this with the official client for Python, `openai` 3.76.1. Other clients that send the same calls should work too, but we have not tested them.

## Move a script

**1. A key.** Turn the API on in the app, under “API”, and make a key for a script. On a team server use the key of a service account.

**2. The address.** Open the page “Tuning jobs” there and choose the project and the model line. The page shows the address for this model line.

**3. What a script cannot say.** Say it on the same page:

- which model of the app stands for a name in the script, for example for `gpt-4.1-mini-2025-04-14`
- who wrote the answers in the files, people or a model, and which model
- what allows you to use the data
- which computer trains

**4. Two variables.** Set them where the script runs, with the address from the page and your key. Then start the script.

```
OPENAI_BASE_URL=http://127.0.0.1:17861/api/v1/api/openai/LINE_ID
OPENAI_API_KEY=your key of this app
```

Try it with the script [openai_tuning.py](examples/openai_tuning.py) and the made-up examples from this guide. It knows nothing of this app.

```
python openai_tuning.py sample-claims.jsonl gpt-4.1-mini-2025-04-14
```

You can also write the ID of a model of the app in the script. Then you need no name on the page.

## What happens to a job

1. **The files are checked when they arrive.** A line that is not in the format of OpenAI stops the upload, and the message names the line.
2. **The app makes a dataset of the files** and looks for rows that are also in your test cases.
3. **A person approves the dataset.** Until then the job says `queued`, and its events say what it waits for. After 14 days without an answer it fails. If the person says no, it fails with their reason.
4. **The fit check has to say yes**, or a person overrules it. Do it once for each model line, best before the first job.
5. **The training runs**, with the settings of the script. What the script leaves out, the app chooses. The events show the loss of each step.
6. **The new version is a candidate.** The job says `succeeded`, and `fine_tuned_model` is the ID of the version.

The rules of the app stay the same on this way: the licence of the model, the terms of a model that wrote answers, the budget, the check against the test cases, and the activity log.

In the desktop app, a job goes on by itself while the app is open. On a team server it goes on each time when the script asks for it, or when somebody presses “Look again” on the page “Tuning jobs”.

## Use the finished model

At OpenAI, a script can ask the new model at once. Here it cannot, because nobody has tested the model yet.

1. Test the version, and ask for its release. You can do both in the app or [with the API](README.md).
2. A person approves the release.
3. Your application gets its answers from the router. It has one address for each application, which stays the same when the model changes. The page “Router” shows it.

So take the lines out of your script that send `fine_tuned_model` to `chat.completions`. The address for tuning jobs refuses them and says why.

## What is supported

| Part | Here |
| --- | --- |
| `files.create`, `list`, `retrieve`, `content`, `delete`, `wait_for_processing` | Yes, with `purpose="fine-tune"` |
| `expires_after` of a file | Yes, from 1 hour to 30 days. **Without it, a file is deleted after 30 days.** The dataset that was made of it stays |
| `fine_tuning.jobs.create`, `list`, `retrieve`, `cancel`, `list_events`, `checkpoints.list` | Yes |
| `fine_tuning.jobs.pause`, `resume` | Yes, while the training runs |
| `model` | A name from the page “Tuning jobs”, or the ID of a model of the app |
| `training_file`, `validation_file` | Yes. JSON Lines with `messages`, or with `input`, `preferred_output` and `non_preferred_output` |
| `method` `supervised` and `dpo` | Yes |
| `n_epochs` | Yes, 1 to 50 |
| `batch_size` | Yes, 1 to 4,096. When so many rows do not fit in the memory at once, the app adds up smaller steps, which gives the same batch |
| `learning_rate_multiplier` | Yes, up to 100. It multiplies the rate that the app recommends for the model, which is not the rate of OpenAI |
| `beta` for `dpo` | Yes, up to 2 |
| `suffix` | The name of the dataset and of the run |
| `seed`, `metadata` | Yes. The same seed does not give the same model as at OpenAI |

## What is different, or not supported

What the app cannot follow, it refuses with status 400, the name of the setting in `param`, and the next step. It never leaves a setting out without a word.

| Part | Here |
| --- | --- |
| `method` `reinforcement` | Refused. The graders of OpenAI do not run here. Start this kind of training in the app |
| `integrations` | Refused. A person turns copies of runs on, under “Copies of runs” |
| A `model` that begins with `ft:` | Refused. A job begins with a base model |
| A setting that is not in these tables | Refused by its name |
| Chat, responses, embeddings, batches, uploads in parts, the list of models | Refused. Use the router for answers |
| Pictures in the files | Refused, with the number of the line |
| Fewer than 10 examples | OpenAI refuses them. The app trains with them |
| `result_files` | Always empty. The numbers are in the events and in the app |
| `fine_tuned_model_checkpoint` | The ID of the run and the step. No call takes it as a model |
| `organization_id` | The ID of the project |
| `trained_tokens` | The tokens that the app counted. They cost nothing here |

The words of an error are those of this app. Its place is the one of OpenAI, so the client raises the usual exceptions, such as `BadRequestError` with `param` and `code`.
