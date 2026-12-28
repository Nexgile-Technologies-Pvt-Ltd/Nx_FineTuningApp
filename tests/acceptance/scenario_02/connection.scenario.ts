/**
 * Scenario 2: what the app says before a step that needs a connection, and what happens when the connection goes away in
 * the middle of one (#205). The path without any network is in `unplugged.scenario.ts`.
 */
import type { EngineClient } from '../../../packages/api-client/src/index';
import { lineToTrain, planFor } from '../scenario_04/own-engine';
import type { Locator, Page } from '../support/playwright.mjs';
import { type Outside, test } from './connected';
import {
  addFiles,
  choose,
  connections,
  documents,
  expect,
  fact,
  makePassages,
  network,
  reviewAndFreeze,
  unwrap,
  writeRows,
} from './offline';

test.describe.configure({ mode: 'serial' });
test.use({ actionTimeout: 20_000 });

const MINUTE = 60_000;
const NAME = 'SAMPLE connections';
const OWNER = 'Sample Owner';
const TEACHER = 'Granite 4.2 30B';
const NOT_HERE = 'Granite 4.2 8B';

interface Step {
  path: string;
  /** What the user does to begin the step. */
  begin: (screens: Page) => Promise<unknown>;
  /** What the app shows, before it connects to anything. */
  asks: (screens: Page) => Locator[];
}

const press = (name: string) => (screens: Page) =>
  screens.getByRole('button', { name, exact: true }).first().click();
const ticks = (screens: Page, name: string) =>
  screens.getByRole('checkbox', { name, checked: false });
const question = (screens: Page) => screens.getByRole('alertdialog');

const steps: Record<string, Step> = {
  'read documents from an online source': {
    path: '/sources?project=',
    begin: async (screens) => {
      await press('Connect a source')(screens);
      await screens.getByRole('radio', { name: 'In SharePoint' }).check();
    },
    asks: (screens) => [
      screens.getByRole('checkbox', { name: /^Let the app connect to .*graph\.microsoft\.com/ }),
    ],
  },
  'download a model of the catalogue': {
    path: '/catalogue/models/granite-4.2-8b?project=',
    begin: press('Download'),
    asks: (screens) => [
      question(screens).getByText('huggingface.co, *.hf.co'),
      question(screens).getByRole('button', { name: 'Allow and download' }),
    ],
  },
  'import another model': {
    path: '/catalogue/import?project=',
    begin: async () => undefined,
    asks: (screens) => [
      screens.getByText('The app may not connect to Hugging Face yet'),
      screens.getByRole('button', { name: 'Allow and look' }),
    ],
  },
  'install an add-on pack': {
    path: '/compute?tab=packs&project=',
    begin: press('Install'),
    asks: (screens) => [
      question(screens).getByText('files.pythonhosted.org'),
      question(screens).getByRole('button', { name: 'Allow and install' }),
    ],
  },
  'ask a model at its provider': {
    path: '/catalogue/connections?project=',
    begin: press('Add connection'),
    asks: (screens) => [ticks(screens, 'Let the app send questions to api.anthropic.com')],
  },
  'use a GPU server': {
    path: '/compute?tab=servers&project=',
    begin: press('Add a GPU server'),
    asks: (screens) => [
      screens.getByText('that you reach over SSH'),
      screens.getByRole('button', { name: 'Save and check' }),
    ],
  },
  'send copies of runs to MLflow': {
    path: '/api/runs?project=',
    begin: async (screens) => {
      await press('Choose a tool')(screens);
      await screens.getByLabel('Address').fill('https://mlflow.example.com');
      await screens.getByLabel('Experiment').fill('SAMPLE');
      await press('Save')(screens);
    },
    asks: (screens) => [
      screens.getByRole('alertdialog', { name: 'Let the app connect to mlflow.example.com?' }),
    ],
  },
  'send messages by email': {
    path: '/projects/messages?project=',
    begin: async (screens) => {
      await press('Add a channel')(screens);
      await screens.getByLabel('Name', { exact: true }).fill('SAMPLE mail');
      await screens.getByLabel('Mail server').fill('smtp.example.com');
      await screens.getByLabel('Sender').fill('sample@example.com');
      await press('Add the channel')(screens);
    },
    asks: (screens) => [
      screens.getByRole('alertdialog', { name: 'Send messages to smtp.example.com:587?' }),
    ],
  },
  'send the activity log to a SIEM': {
    path: '/security/log-export?project=',
    begin: press('Add a SIEM'),
    asks: (screens) => [screens.getByRole('button', { name: 'Send a first entry and add it' })],
  },
  'send alerts to a chat': {
    path: '/security/log-export?project=',
    begin: press('Enter an address'),
    asks: (screens) => [screens.getByRole('button', { name: 'Send a first message and save' })],
  },
};

test('each step that needs a connection says so before it starts', async ({
  screens,
  goTo,
  engine,
  own,
  evidence,
  outside,
}) => {
  test.setTimeout(5 * MINUTE);
  expect(outside.hub).toContain('198.51.100.7');
  const project = await unwrap(
    engine.POST('/api/v1/projects', {
      body: { name: NAME, business_unit: 'Sample unit', owner_name: OWNER },
    }),
  );
  await unwrap(
    engine.POST('/api/v1/projects/{project_id}/lines', {
      params: { path: { project_id: project.id } },
      body: {
        name: 'Questions about our rules',
        task_description: 'Answers questions of employees about the rules',
        owner_name: OWNER,
      },
    }),
  );
  // Now each try to get out is counted.
  await own.order('cut');
  const before = await network(own);
  expect(before.networks).toEqual([]);
  for (const [name, step] of Object.entries(steps)) {
    await test.step(name, async () => {
      await goTo(`${step.path}${project.id}`);
      await step.begin(screens);
      for (const words of step.asks(screens)) await expect(words).toBeVisible();
      await screens.keyboard.press('Escape');
    });
  }
  // Some screens try first, and ask when the app's own guard refuses it. Nothing has left the app then.
  const left = (await connections(engine)).filter((it) => it.state !== 'refused');
  expect(left).toEqual([]);
  expect((await network(own)).attempts).toBe(before.attempts);
  evidence.note(`${Object.keys(steps).length} steps ask before they connect`);
  await own.order('plug in');
});

test('a download stops when the network goes off, and goes on later', async ({
  screens,
  goTo,
  engine,
  own,
  outside,
  evidence,
}) => {
  test.setTimeout(10 * MINUTE);
  await goTo('/catalogue/import');
  await press('Add a server')(screens);
  const dialog = screens.getByRole('dialog');
  await dialog.getByLabel('Name', { exact: true }).fill('SAMPLE server');
  await dialog.getByLabel('Address').fill(outside.hub);
  await dialog.getByLabel('It is inside our own network').check();
  await dialog.getByRole('button', { name: 'Allow and add' }).click();
  await screens.getByLabel('Place', { exact: true }).selectOption('SAMPLE server');
  await screens.getByLabel('Model', { exact: true }).fill(outside.repository);
  await screens.getByRole('button', { name: 'Look at the model' }).click();
  await screens.getByRole('button', { name: 'Import the model' }).click();
  const load = async () => (await unwrap(engine.GET('/api/v1/catalogue/loads')))[0];
  await expect.poll(async () => (await load())?.done_bytes ?? 0).toBeGreaterThan(1_000_000);

  await own.order('cut');
  await expect(
    screens.getByText(/^The download of .* stopped: it cannot be reached\.$/),
  ).toBeVisible({
    timeout: 5 * MINUTE,
  });
  await expect(
    screens.getByText('Continue it later. It goes on where it stopped.', { exact: true }),
  ).toBeVisible();
  const kept = (await load())?.done_bytes ?? 0;

  await own.order('plug in');
  await screens.getByRole('button', { name: /^Continue “/ }).click();
  // The desktop window has no traffic that a test can see, so this asks the engine until the download has ended.
  const sizes: number[] = [];
  const size = async () => {
    const now = await load();
    if (now) sizes.push(now.done_bytes);
    return now;
  };
  await expect.poll(size, { timeout: MINUTE, intervals: [200] }).toBeUndefined();
  expect(sizes.length).toBeGreaterThan(1);
  expect(Math.min(...sizes)).toBeGreaterThanOrEqual(kept);
  await expect(screens.getByText(/ is in the catalogue now$/)).toBeVisible();
  evidence.note(`the download went on from ${Math.round(kept / 1e6)} of 24 MB`);
});

test('a teacher that cannot be reached holds its own run and no other step', async ({
  screens,
  goTo,
  engine,
  own,
  outside,
}) => {
  test.setTimeout(10 * MINUTE);
  const line = await theLine(engine);
  await addFiles({ screens, goTo }, line.project_id, documents);
  await makePassages({ screens, goTo }, line.project_id, null, MINUTE);
  await connectTheWriter(screens, goTo, outside);

  await goTo(`/datasets?project=${line.project_id}&line=${line.id}`);
  await screens.getByRole('button', { name: 'New dataset' }).first().click();
  await screens.getByLabel('Name', { exact: true }).fill('Questions about the rules');
  await screens.getByRole('button', { name: 'Create dataset' }).click();
  await writeRows(screens, TEACHER, 'Needs a connection', MINUTE);
  const run = screens.getByRole('list', { name: 'Runs' }).getByRole('listitem').first();
  // The first five answers are there already, and the writer is still busy with the last one.
  await expect(run.getByText('5 of 6 passages')).toBeVisible();

  await own.order('cut');
  await expect(
    run.getByText(/^The app tries again in .* Nothing that was done is lost\.$/),
  ).toBeVisible({
    timeout: MINUTE,
  });
  await run.getByRole('button', { name: 'Pause' }).click();
  await expect(run.getByRole('button', { name: 'Go on' })).toBeVisible();

  // What runs on this computer still ends.
  await goTo(`/curation?tab=duplicates&project=${line.project_id}`);
  await screens.getByRole('button', { name: 'Look for duplicates' }).click();
  await expect(screens.getByRole('button', { name: 'Look again' })).toBeEnabled();

  await own.order('plug in');
  await screens.goBack();
  await screens.getByRole('tab', { name: 'Make rows' }).click();
  await run.getByRole('button', { name: 'Go on' }).click();
  await expect(run.getByText('Done', { exact: true })).toBeVisible({ timeout: 2 * MINUTE });
  await expect(run.getByText('6 of 6 passages')).toBeVisible();
  await expect(fact(run, 'Failed')).toHaveText('0');
});

test('a part that is not installed is named, with the place to get it', async ({
  screens,
  goTo,
  engine,
  outside,
}) => {
  // The tests before have made the line, and loaded this model.
  const [, loaded = ''] = outside.repository.split('/');
  const line = await theLine(engine);
  await test.step('the document reader', async () => {
    await goTo(`/sources?project=${line.project_id}`);
    const buffer = Buffer.from('# SAMPLE minutes\n\nThe garage closes at eight.');
    const minutes = { name: 'SAMPLE minutes.md', mimeType: 'text/markdown', buffer };
    await choose(screens, screens, [minutes]);
    await expect(screens.getByText(/^“Read the documents of .*: done\.$/)).toBeAttached();
    await goTo(`/sources/review?project=${line.project_id}`);
    await screens.getByRole('row', { name: /SAMPLE minutes\.md/ }).dblclick();
    await expect(
      screens.getByText('The add-on that reads this type of file is not installed.').last(),
    ).toBeVisible();
    await expect(
      screens.getByText('Install the document reader under Compute, Add-on packs', {
        exact: false,
      }),
    ).toBeVisible();
  });

  const files = 'Its files have to be loaded first, and that needs a connection';
  const server = /^The model server has to be installed first\./;
  const versions = await unwrap(
    engine.GET('/api/v1/datasets/versions', { params: { query: { line_id: line.id } } }),
  );
  const version = `/datasets/versions/${versions.items[0]?.id}`;
  for (const [part, label] of [
    ['make', 'Teacher'],
    ['check', 'Judge'],
  ]) {
    await test.step(`the ${label}`, async () => {
      await goTo(`${version}?part=${part}`);
      const choose = screens.getByLabel(label ?? '', { exact: true });
      await choose.selectOption({ label: NOT_HERE });
      const missing = screens.getByText(`The files of ${NOT_HERE} are not on this computer.`);
      await expect(screens.getByText(files)).toBeVisible();
      await expect(missing).toContainText('The add-on pack “Model server” is not installed.');
      await expect(missing).toContainText('Open the model in the catalogue and download it.');
      await choose.selectOption({ label: loaded });
      await expect(screens.getByText(server)).toBeVisible();
      await expect(missing).toHaveCount(0);
    });
  }

  await test.step('the training software', async () => {
    const ready = await lineToTrain(engine, 'SAMPLE without the training pack');
    await planFor(screens, goTo, ready, 'SAMPLE training', [loaded]);
    await expect(screens.getByText('The add-on pack for training is not installed')).toBeVisible();
    await expect(
      screens.getByText(/^The add-on pack “Training on .*” is not installed\.$/),
    ).toBeVisible();
    await expect(screens.getByText(/Open Compute, choose Add-on packs/)).toBeVisible();
    await expect(screens.getByRole('button', { name: /^Start( 1 run)?$/ })).toBeDisabled();
  });
});

test('a wrong clock breaks nothing', async ({ screens, goTo, engine, own, outside, evidence }) => {
  evidence.notRun('needs a C compiler to give the app a wrong clock', !outside.clock);
  test.setTimeout(5 * MINUTE);
  const line = await theLine(engine);
  const versionOf = async (number: number) => {
    const query = { params: { query: { line_id: line.id } } };
    const { items } = await unwrap(engine.GET('/api/v1/datasets/versions', query));
    const found = items.find((it) => it.number === number);
    if (!found) throw new Error(`Version ${number} is not there.`);
    return found;
  };
  // The battery of the clock is empty, and no time server answers. The screens are on the same computer.
  await own.order('wrong clock');
  await screens.clock.setSystemTime(new Date('2019-01-01T00:01:00Z'));
  const first = await versionOf(1);
  await goTo(`/datasets/versions/${first.id}?part=check`);
  await screens.getByRole('button', { name: 'Check 6 rows' }).click();
  await expect(fact(screens, 'Not checked yet')).toHaveText('0');
  await reviewAndFreeze({ screens, goTo }, engine, first.id);
  expect((await versionOf(1)).frozen_at).toMatch(/^2019-01-01T/);

  // It becomes right in the middle of the work.
  await own.order('right clock');
  await screens.clock.setSystemTime(new Date());
  await screens.getByRole('button', { name: 'Start a new draft' }).click();
  await expect(screens.getByRole('button', { name: 'Freeze version' })).toBeVisible();
  const second = await versionOf(2);
  expect(second.created_at > '2026').toBe(true);

  // And it goes back again, while the teacher writes.
  await goTo(`/datasets/versions/${second.id}?part=make`);
  await screens.getByLabel('Teacher').selectOption({ label: TEACHER });
  await screens.getByLabel('Questions for each passage, at most').fill('2');
  await screens.getByLabel('Leave out passages that already have a row in this draft').uncheck();
  await screens.getByRole('button', { name: 'Try five passages' }).click();
  await screens.getByRole('button', { name: /^Write rows for \d+ passages$/ }).click();
  const run = screens.getByRole('list', { name: 'Runs' }).getByRole('listitem').first();
  await expect(run.getByText('5 of 6 passages')).toBeVisible();
  await own.order('wrong clock');
  await screens.clock.setSystemTime(new Date('2019-01-01T00:02:00Z'));
  await expect(run.getByText('Done', { exact: true })).toBeVisible({ timeout: MINUTE });
  await expect(fact(run, 'Failed')).toHaveText('0');

  await goTo('/security');
  await screens.getByRole('button', { name: 'Check the log' }).click();
  await expect(screens.getByText(/^All [\d,]+ entries are intact\.$/)).toBeVisible();
  await own.order('right clock');
});

async function theLine(engine: EngineClient) {
  const projects = await unwrap(engine.GET('/api/v1/projects'));
  const project = projects.items.find((it) => it.name === NAME);
  const path = { params: { path: { project_id: project?.id ?? '' } } };
  const lines = await unwrap(engine.GET('/api/v1/projects/{project_id}/lines', path));
  const [line] = lines.items;
  if (!line) throw new Error('The first test makes the line.');
  return line;
}

async function connectTheWriter(
  screens: Page,
  goTo: (path: string) => Promise<void>,
  outside: Outside,
): Promise<void> {
  await goTo('/catalogue/connections');
  await screens.getByRole('button', { name: 'Add connection' }).first().click();
  const dialog = screens.getByRole('dialog');
  await dialog
    .getByLabel('Service', { exact: true })
    .selectOption('Another service that speaks like OpenAI');
  await dialog.getByLabel('Name', { exact: true }).fill('SAMPLE writer');
  await dialog.getByLabel('Address', { exact: true }).fill(outside.writer);
  await dialog.getByLabel('Model 1', { exact: true }).selectOption(TEACHER);
  await dialog.getByLabel('Name of model 1 at the service').fill('sample-writer');
  await dialog.getByLabel(/^Let the app send questions to/).check();
  await dialog.getByLabel('This address is inside our network or on this computer').check();
  await dialog.getByRole('button', { name: 'Add connection' }).click();
  await expect(dialog).toHaveCount(0);
}
