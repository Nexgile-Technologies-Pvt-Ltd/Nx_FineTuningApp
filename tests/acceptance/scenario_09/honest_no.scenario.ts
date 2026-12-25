/**
 * Scenario 9: the honest no (#212). A task that a cheaper stock model already passes gets "do not
 * fine-tune", with the rule, the number and the next step. No run starts without an override.
 */
import { readFile } from 'node:fs/promises';
import type { EngineClient, Schemas } from '../../../packages/api-client/src/index';
import { expect, unwrap } from '../support/app';
import { withEngine } from '../support/own-engine';
import type { Page } from '../support/playwright.mjs';
import {
  addPrices,
  decide,
  makeTask,
  models,
  setPrice,
  type Task,
  tasks,
  testOptions,
  today,
  until,
} from './tasks';

const test = withEngine(new URL('engine.py', import.meta.url), {
  models: 'made up, and tasks.json plans what they get wrong',
  prices: 'made up, in the real price book',
  'training and documents': 'they need a graphics card and the document reader',
  'evaluation.assess': 'switched on for this scenario only, until #6 agrees',
});

test.describe.configure({ mode: 'serial' });

const WINDOW = process.env.NX_E2E_WINDOW === '1';
const TODAYS_MODEL = 'Sample Open Teacher 30B';
const SMALLER_MODEL = 'Sample Open Student 4B';
const APPROVER = 'Sample Approver';

/** What the page of each answer has to say. The numbers follow from `tasks.json`. */
const PAGES: Record<string, { rule: string; number: string; next: string; button?: Button }> = {
  'SAMPLE Smaller model': {
    rule: 'No smaller stock model passes the test',
    number: `${SMALLER_MODEL} passes with 118 of 120 cases`,
    next: `Send this task to ${SMALLER_MODEL}.`,
    button: { name: 'Open the router', heading: 'Router' },
  },
  'SAMPLE Better prompt': {
    rule: 'No better prompt passes the test',
    number: '“Prompt 2” passes with 119 of 120 cases. The current prompt has 60 of 120 cases.',
    next: 'Use “Prompt 2” for this task, and keep the test set.',
    button: { name: 'Open the prompts', heading: 'Prompts', part: 'Cheaper options' },
  },
  'SAMPLE Own documents': {
    rule: 'The model does not pass with your documents',
    number: 'With your documents, the model passes with 119 of 120 cases.',
    next: 'Give the model your documents with each question.',
    button: { name: 'Open the sources', heading: 'Sources' },
  },
  'SAMPLE Small volume': {
    rule: 'It saves more than it costs',
    number: 'It pays back from 107 million tokens a month. This task has 2 million.',
    next: 'Go on with a model that you can buy.',
    button: {
      name: 'Open cost and payback',
      heading: 'Where the first numbers come from',
      part: 'Cost and payback',
    },
  },
  'SAMPLE Few cases': {
    rule: 'The test set is large enough',
    number: 'has 20 cases. That is too few to prove anything. The limit is at least 30 cases.',
    next: 'Add at least 10 more cases to the test set.',
    button: { name: 'Open the test sets', heading: 'Test sets' },
  },
  'SAMPLE Few examples': {
    rule: 'There are enough usable examples',
    number: `has 18 usable examples. But ${TODAYS_MODEL} passes the test`,
    next: 'Start a distillation run.',
  },
  'SAMPLE Good task': {
    rule: 'The task fits, and nothing cheaper passes',
    number: 'All 15 rules speak for tuning.',
    next: 'Start a training run.',
  },
};
interface Button {
  name: string;
  /** What the user finds after the click. */
  heading: string;
  /** The part of the fit check where that is. Without it, the button leads to another screen. */
  part?: string;
}

const made = new Map<string, Task>();
const taskOf = (name: string): Task => {
  const task = made.get(name);
  if (!task) throw new Error(`${name} was not made.`);
  return task;
};
const isNo = (name: string) => !['distil', 'fine_tune'].includes(tasks[name]?.verdict ?? '');
const fitCheck = ({ projectId, lineId }: Task) => `/fit?project=${projectId}&line=${lineId}`;
const newTraining = ({ projectId, lineId }: Task) =>
  `/training/new?project=${projectId}&line=${lineId}`;
const inDays = (days: number) =>
  new Date(Date.now() + days * 86_400_000).toISOString().slice(0, 10);

/** The box at the top of the fit check, with the answer in its title. */
const answerBox = (screens: Page) => screens.getByRole('group', { name: /^Do not fine-tune/ });

test('a cheaper stock model already passes the test', async ({ screens, goTo, engine }) => {
  await addPrices(engine);
  const task = await makeTask(engine, 'SAMPLE Smaller model');
  made.set(task.name, task);

  // Before anybody has checked, no run may start.
  await goTo(fitCheck(task));
  await expect(screens.getByRole('group', { name: /^No run may start/ })).toBeVisible();

  // The cheaper options get the same questions.
  await screens.getByRole('tab', { name: 'Cheaper options' }).click();
  await screens.getByLabel('Model that does this work today').selectOption(models.today.id);
  await screens.getByLabel(/^Smaller model/).selectOption(models.smaller.id);
  await screens.getByRole('checkbox', { name: 'Improved prompt' }).uncheck();
  await screens.getByLabel('Why it is not tested').fill('Nobody has a better idea');
  await screens.getByRole('button', { name: 'See what it costs' }).click();
  await screens.getByRole('dialog').getByRole('button', { name: 'Start the test' }).click();
  const small = screens
    .getByRole('grid', { name: 'Result of each option' })
    .getByRole('row', { name: new RegExp(`^${SMALLER_MODEL}`) });
  await expect(small).toContainText('Passes, suggested', { timeout: 30_000 });
  await expect(small).toContainText('118 of 120');

  // A person answers what only a person knows, and the written rules decide.
  await screens.getByRole('tab', { name: 'Answer' }).click();
  const choose = (question: string, answer: string) =>
    screens.getByRole('group', { name: question }).getByLabel(answer, { exact: true }).check();
  await choose('How many kinds of work is this?', 'One kind of work');
  await choose('What does an answer look like?', 'A label, a number, or the same fields each time');
  await choose('How often do the facts change', 'Hardly ever');
  await choose('Do people agree on what a right answer is?', 'Yes, the rules are settled');
  await choose('Does each answer have to name its source?', 'No');
  await choose('Does the right answer depend on who is asking?', 'No');
  await screens.getByRole('button', { name: 'Decide' }).click();

  const box = answerBox(screens);
  await expect(box).toContainText(
    'Do not fine-tune. A smaller stock model already does this task.',
  );
  await expect(box).toContainText('No smaller stock model passes the test');
  await expect(box).toContainText(`${SMALLER_MODEL} passes with 118 of 120 cases`);
  await expect(box).toContainText(`Send this task to ${SMALLER_MODEL}.`);
});

test('each of the seven answers shows the rule, the number and the next step', async ({
  screens,
  goTo,
  engine,
}) => {
  test.setTimeout(120_000);
  for (const name of Object.keys(tasks)) {
    if (made.has(name)) continue;
    const task = await makeTask(engine, name);
    await testOptions(engine, task);
    await decide(engine, task);
    made.set(name, task);
  }
  expect([...made.keys()].sort()).toEqual(Object.keys(PAGES).sort());

  for (const [name, { rule, number, next }] of Object.entries(PAGES)) {
    const task = taskOf(name);
    const [verdict] = await verdictsOf(engine, task);
    expect(verdict?.verdict, name).toBe(tasks[name]?.verdict);
    await goTo(fitCheck(task));
    if (isNo(name)) {
      const box = answerBox(screens);
      for (const words of [verdict?.headline ?? '', rule, number, next]) {
        await expect(box).toContainText(words);
      }
      await expect(box.getByRole('button', { name: 'Overrule this' })).toBeVisible();
    } else {
      await expect(screens.getByText(verdict?.headline ?? '').first()).toBeVisible();
      await expect(screens.getByText('A run may start.')).toBeVisible();
      await expect(screens.getByRole('button', { name: 'Overrule this' })).toHaveCount(0);
    }
    // The rule that decided is in the list of all rules too, with what it found.
    const rules = screens.getByRole('grid', { name: 'Every rule and what it found' });
    await expect(rules.getByRole('row', { name: rule })).toContainText(
      number.split(' The ')[0] ?? '',
    );
    await expect(screens.getByText(/^Decided today, /)).toBeVisible();
  }
});

test('the button of the next step leads to the right screen', async ({ screens, goTo }) => {
  for (const [name, { button }] of Object.entries(PAGES)) {
    if (!button) continue;
    await goTo(fitCheck(taskOf(name)));
    await answerBox(screens).getByRole('button', { name: button.name }).click();
    const heading = screens.getByRole('heading', { name: button.heading, exact: true }).first();
    if (button.part) {
      const part = screens.getByRole('tab', { name: button.part, selected: true });
      await expect(part).toBeInViewport();
      await expect(heading).toBeVisible();
    } else await expect(heading).toBeInViewport();
  }
});

test('the answer goes out as a file for people without the app', async ({
  screens,
  goTo,
  engine,
}) => {
  const task = taskOf('SAMPLE Smaller model');
  await goTo(fitCheck(task));
  let page: string;
  if (WINDOW) {
    // The desktop window asks for the place in a dialog of the system, which no test can press.
    const [verdict] = await verdictsOf(engine, task);
    page = await pageOf(engine, verdict?.id ?? '');
  } else {
    const download = screens.waitForEvent('download');
    await screens.getByRole('button', { name: 'Save as a web page' }).click();
    const file = await download;
    expect(file.suggestedFilename()).toBe(`Fit check ${task.name} ${today()}.html`);
    page = await readFile(await file.path(), 'utf8');
  }
  const words = plain(page);
  expect(words).toContain('Do not fine-tune. A smaller stock model already does this task.');
  // Nothing in the file is loaded from anywhere, and nothing in it runs.
  expect(page).not.toMatch(/<script|https?:\/\/(?!www\.w3\.org)/i);

  for (const [name, { rule, number, next }] of Object.entries(PAGES)) {
    const [verdict] = await verdictsOf(engine, taskOf(name));
    const text = plain(await pageOf(engine, verdict?.id ?? ''));
    for (const part of [verdict?.headline ?? '', rule, next]) expect(text, name).toContain(part);
    expect(text, name).toContain(number.split(' The limit ')[0]);
  }
});

test('no training starts without a recorded override', async ({ screens, goTo, engine }) => {
  const task = taskOf('SAMPLE Small volume');
  await approveDatasets(engine, task);

  // The launch says no, with the same rule, number and next step.
  await showPlan(screens, goTo, task);
  const refusal = screens.getByRole('group', { name: 'This model line may not train now' });
  await expect(refusal).toContainText('Do not fine-tune. It would not pay back.');
  await expect(refusal).toContainText('It pays back from 107 million tokens a month.');
  await expect(refusal).toContainText('Go on with a model that you can buy.');
  await expect(startButton(screens)).toBeDisabled();

  // Nobody gets around it through the API either.
  const before = await runsOf(engine, task);
  expect(await launch(engine, task)).toMatchObject({ code: 'fit.verdict_is_no', status: 403 });
  expect(await runsOf(engine, task)).toEqual(before);

  // A named person overrules it, with a reason and a last day.
  await goTo(fitCheck(task));
  await answerBox(screens).getByRole('button', { name: 'Overrule this' }).click();
  const dialog = screens.getByRole('dialog');
  await dialog.getByLabel('Who answers for this').fill(APPROVER);
  await dialog.getByLabel('Main reason').selectOption('privacy');
  await dialog.getByLabel('Last day').fill(inDays(10));
  const overrule = dialog.getByRole('button', { name: 'Overrule the “no”' });
  await overrule.click();
  await expect(dialog.getByText('Write why it is worth it.')).toBeVisible();
  await dialog.getByLabel('Why it is worth it').fill('The letters must not leave the company.');
  await overrule.click();
  await expect(
    screens.getByText('A run may start, because somebody overruled the “no”'),
  ).toBeVisible();
  await expect(screens.getByRole('grid', { name: 'Overrides' })).toContainText(APPROVER);
});

test('the override ends: what is at work finishes, and no new run starts', async ({
  screens,
  goTo,
  engine,
  own,
}) => {
  const task = taskOf('SAMPLE Small volume');
  await own.order('hold');
  await showPlan(screens, goTo, task);
  await expect(screens.getByText(`${APPROVER} has overruled the “no” until`).first()).toBeVisible();
  await startButton(screens).click();
  await expect(screens).toHaveURL(/\/training\/launches\//);
  // The app suggests more than one candidate, and each of them gets a run.
  const atWork = await runsOf(engine, task);
  expect(new Set(atWork)).toEqual(new Set(['running']));

  await own.order('days 11');
  await goTo(fitCheck(task));
  const box = answerBox(screens);
  await expect(box).toContainText(`The override of ${APPROVER} ended on`);
  await expect(box).toContainText('It pays back from 107 million tokens a month.');
  await showPlan(screens, goTo, task);
  await expect(startButton(screens)).toBeDisabled();
  expect(await launch(engine, task)).toMatchObject({ code: 'fit.override_ended', status: 403 });

  // What was at work ends as usual, and leaves its versions.
  expect(await runsOf(engine, task)).toEqual(atWork);
  await own.order('go on');
  await until(async () => (await runsOf(engine, task)).every((it) => it === 'succeeded'));
  const versions = async () => {
    const query = { line_id: task.lineId };
    const { items } = await unwrap(engine.GET('/api/v1/registry/versions', { params: { query } }));
    return items.length;
  };
  await expect.poll(versions).toBe(atWork.length);
  await own.order('days 0');
});

test('a price changes after the answer, and the page says so', async ({
  screens,
  goTo,
  engine,
  own,
}) => {
  const task = taskOf('SAMPLE Good task');
  await own.order('days -3');
  await decide(engine, task);
  await own.order('days 0');

  // A small change does not turn the answer. The page shows its age and what is different.
  await setPrice(engine, { ...models.today, input: '10.5', output: '31.5' });
  await goTo(fitCheck(task));
  await expect(screens.getByText(/^Decided 3 days ago, /)).toBeVisible();
  const answer = screens.getByRole('tabpanel', { name: 'Answer' });
  await expect(answer).toContainText('This answer is out of date');
  await expect(answer).toContainText(`The price of ${models.today.id} changed.`);

  // A large one does. The app decides again by itself, and the old answer stays on the record.
  await setPrice(engine, { ...models.today, input: '0.02', output: '0.02' });
  await until(async () => (await verdictsOf(engine, task))[0]?.verdict === 'no_payback');
  await goTo('/fit');
  await goTo(fitCheck(task));
  await expect(answerBox(screens)).toContainText('Do not fine-tune. It would not pay back.');
  await expect(
    screens.getByRole('grid', { name: 'Earlier answers' }).getByRole('row', { name: /Fine-tune/ }),
  ).not.toHaveCount(0);
  await setPrice(engine, models.today);
});

test('two rules point in different directions, and the written order decides', async ({
  screens,
  goTo,
  engine,
}) => {
  // A smaller model passes, and each answer has to name its source. Retrieval comes first.
  const task = taskOf('SAMPLE Smaller model');
  const verdict = await decide(engine, task, { citation: 'yes' });
  expect(verdict.verdict).toBe('use_retrieval');
  await goTo(fitCheck(task));
  await expect(answerBox(screens)).toContainText('No answer has to name its source');
  const rules = screens.getByRole('grid', { name: 'Every rule and what it found' });
  await expect(rules.getByRole('row', { name: 'No answer has to name its source' })).toContainText(
    'Use retrieval',
  );
  await expect(
    rules.getByRole('row', { name: 'No smaller stock model passes the test' }),
  ).toContainText('Use a smaller stock model');
  await expect(
    screens.getByText(
      'rules speak against tuning. The first one that counts is “No answer has to name its source”.',
    ),
  ).toBeVisible();
});

async function verdictsOf(engine: EngineClient, { lineId }: Task) {
  return unwrap(engine.GET('/api/v1/fit/verdicts', { params: { query: { line_id: lineId } } }));
}

async function pageOf(engine: EngineClient, verdict_id: string): Promise<string> {
  return String(
    await unwrap(
      engine.GET('/api/v1/fit/verdicts/{verdict_id}/page', {
        params: { path: { verdict_id } },
        parseAs: 'text',
      }),
    ),
  );
}

/** The words of a web page, as a reader sees them. */
const plain = (page: string) =>
  page
    .replace(/<style[\s\S]*?<\/style>|<[^>]+>/g, ' ')
    .replaceAll('&quot;', '"')
    .replaceAll('&amp;', '&')
    .replace(/\s+/g, ' ');

const startButton = (screens: Page) =>
  screens.getByRole('button', { name: /^Start( \d+ runs?)?$/ });

/** Fills in the launch form with what it offers, and looks at the plan. */
async function showPlan(screens: Page, goTo: (path: string) => Promise<void>, task: Task) {
  await goTo('/training');
  await goTo(newTraining(task));
  await screens.getByRole('button', { name: 'Show the plan' }).click();
  await expect(startButton(screens)).toBeVisible();
}

/** The states of all runs of a model line. */
async function runsOf(engine: EngineClient, task: Task): Promise<string[]> {
  const runs = await unwrap(
    engine.GET('/api/v1/training/runs', {
      params: { query: { project_id: task.projectId, line_id: task.lineId } },
    }),
  );
  return runs.map((it) => it.state);
}

/** Before the first run, a person has to approve the dataset. That is not what this is about. */
async function approveDatasets(engine: EngineClient, task: Task): Promise<void> {
  const query = { project_id: task.projectId, line_id: task.lineId };
  await engine.GET('/api/v1/training/options', { params: { query } });
  const { items } = await unwrap(
    engine.GET('/api/v1/registry/gates', {
      params: { query: { project_id: task.projectId, state: ['open'] } },
    }),
  );
  expect(items).toHaveLength(1);
  for (const { id: gate_id } of items) {
    const path = { params: { path: { gate_id } } };
    const { seen } = await unwrap(engine.GET('/api/v1/registry/gates/{gate_id}', path));
    await unwrap(
      engine.POST('/api/v1/registry/gates/{gate_id}/decision', {
        ...path,
        body: { seen, approve: true, reason: 'Sample: I have read 20 of the rows' },
      }),
    );
  }
}

/** Tries to start a run past the screens. Returns the refusal. */
async function launch(engine: EngineClient, task: Task) {
  const query = { project_id: task.projectId, line_id: task.lineId };
  const options = await unwrap(engine.GET('/api/v1/training/options', { params: { query } }));
  const choices = {
    ...query,
    name: task.name,
    candidates: [{ model_id: options.suggested[0] }],
    stages: [{ dataset_version_id: task.datasetId }],
    target_id: options.targets[0]?.id,
  } as Schemas['LaunchChoices'];
  const plan = await unwrap(engine.POST('/api/v1/training/plan', { body: choices }));
  const confirmed = plan.candidates.flatMap((candidate) => candidate.digest ?? []);
  const { error } = await engine.POST('/api/v1/training/launches', {
    body: { choices, confirmed },
  });
  return error;
}
