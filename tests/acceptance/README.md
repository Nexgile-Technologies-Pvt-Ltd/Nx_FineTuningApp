# Acceptance scenarios

One folder for each of the twelve scenarios in [docs/requirements.md](../../docs/requirements.md#acceptance-scenarios-for-r1), and the set-up that they share. Owned by dev172 ([#22](https://github.com/Nexgile-Technologies-Pvt-Ltd/Nx_FineTuningApp/issues/22)); each folder belongs to the developer in its issue.

## Run

```
uv run python tests/acceptance/run.py              # every scenario, in a browser
uv run python tests/acceptance/run.py 9            # one scenario
uv run python tests/acceptance/run.py 9 --window   # in the desktop window, as a user sees it
uv run python tests/acceptance/run.py 9 --enable training   # with a module that is still hidden
```

Scenario 1 reads Word files, web pages, PDFs and scans only with the document reader, an add-on of about 1 GB. Name the folder of its environment in `NX_DOCUMENT_READER`. Without it, the scenario goes on with the text files, and its result says so.

The workflow `daily` runs all of them in the desktop window on Linux, Windows and macOS, each night or by hand.

Each scenario starts the real engine with an empty workspace, and the real screens as they are built for the app. The result goes to `.nx/acceptance/scenario_09.md` and `.json`: what passed, on which system and hardware, what was a stand-in, and what was not run. Paste the `.md` into the issue when you close it.

## Write

Name the file `tests/acceptance/scenario_09/<something>.scenario.ts`:

```ts
import { expect, test, unwrap } from '../support/app';

test('a cheaper model already passes', async ({ screens, goTo, engine, evidence }) => {
  // Prepare through the API, typed like in the screens.
  const line = await unwrap(engine.POST('/api/v1/projects/…', { body: { … } }));
  // Do what the scenario is about through the screens.
  await goTo('/fit');
  await expect(screens.getByRole('heading', { name: 'Do not fine-tune' })).toBeVisible();
  // Say what was not real.
  evidence.standIn('price list', 'the prices are made up');
});
```

- The tests of one folder run one after the other in the same workspace, in the order of the file names. Each folder starts with an empty one.
- `support/own-engine.ts` starts an engine of your own, for stand-ins that have to work inside it. Scenario 9 is an example.
- Things that you need from outside, such as a SharePoint site or a model provider, are a small server in your folder. Start it in the test, and call `evidence.standIn(...)`.
- `evidence.notRun('needs an NVIDIA or Apple GPU', !hasGpu)` stops a test. It is then "not run", and never "passed".
- A module that is not ready is played by its stand-in with made-up data. The set-up notices this itself, and the result is "passed with stand-ins". That does not count as a pass of the scenario.
- Look for things by their role and their words, as a user does. If you cannot, the screen is missing a label: tell its owner.
- Put made-up files in `fixtures/` or in your folder, and label them as made up.
- An engine of your own that reads orders from its input gives `stdin=subprocess.DEVNULL` to each program it starts, or takes its orders as `own_input` in scenario 9 does. On Windows, a Python program [does not start](https://bugs.python.org/issue34780) while another one waits for the same input.

`setup/setup.scenario.ts` tests this set-up, and is a small example that works.

## Not there yet

- A run against the installed app of a release (`--app`). It needs the installers of E03.5 ([#39](https://github.com/Nexgile-Technologies-Pvt-Ltd/Nx_FineTuningApp/issues/39)).
