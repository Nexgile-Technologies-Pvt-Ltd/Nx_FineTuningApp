/**
 * Scenario 2: from an uploaded file to a tested model on a computer without a network (#205).
 * Every step goes through the screens. What a user installs from files before is done by the API.
 */
import path from 'node:path';
import type { EngineClient, Schemas } from '../../../packages/api-client/src/index';
import { comparison, planFor } from '../scenario_04/own-engine';
import {
  addFiles,
  askedByScreens,
  connections,
  decide,
  documents,
  expect,
  FILES,
  fact,
  makePassages,
  NO_FILES,
  network,
  PLUGGED_IN,
  reviewAndFreeze,
  rowsOf,
  sample,
  sayYes,
  test,
  unwrap,
  writeRows,
} from './offline';

test.describe.configure({ mode: 'serial' });
// Some tests take half an hour. A click that finds nothing should not take as long.
test.use({ actionTimeout: 20_000 });

const MINUTE = 60_000;
const NAME = 'SAMPLE rules';
const DATASET = 'Questions about the rules';
const OWNER = 'Sample Owner';
const QUESTIONS = sample('test questions.csv');
/** The names that the app gives to models from the folders of `prepare.py`. */
const TEACHER = 'teacher';
const STUDENT = 'student';

/** How often a program had tried to get out before the path began. */
let tried: number | null = null;

test('this computer has no network, and the app says what has to wait', async ({
  screens,
  own,
  evidence,
}) => {
  const before = await network(own);
  evidence.notRun(PLUGGED_IN, before.networks.length > 0);
  tried = (await network(own, 'knock')).attempts;
  if (tried === null) evidence.note('this system does not count what programs tried to send out');
  else expect(tried).toBeGreaterThan(before.attempts ?? 0);

  await screens.getByRole('button', { name: 'Offline', exact: true }).click();
  const panel = screens.getByRole('dialog', { name: 'Connection' });
  await expect(panel.getByText('This computer has no network.')).toBeVisible();
  const steps = panel.getByRole('grid', { name: 'Steps that need a connection' });
  for (const step of ['Ask a hosted model', 'Load an open model', 'Train on a GPU server']) {
    await expect(steps.getByText(step)).toBeVisible();
  }
});

test('the add-on packs and two models come from files', async ({ engine, evidence }) => {
  evidence.notRun(NO_FILES, !FILES);
  test.setTimeout(15 * MINUTE);
  const trainer = process.platform === 'darwin' ? 'trainer_mlx' : 'trainer';
  for (const [kind, file] of [
    ['model_server', 'model-server.nxpack'],
    [trainer, 'trainer.nxpack'],
  ] as const) {
    await unwrap(
      engine.POST('/api/v1/compute/packs/{kind}/install-from-file', {
        params: { path: { kind } },
        body: { path: path.join(FILES, file) },
      }),
    );
    await expect(async () => {
      const { items } = await unwrap(engine.GET('/api/v1/compute/packs', {}));
      const pack = items.find((it) => it.kind === kind);
      expect(pack?.reason ?? null).toBeNull();
      expect(pack?.state).toBe('ready');
    }).toPass({ timeout: 5 * MINUTE });
  }
  for (const name of [STUDENT, TEACHER]) {
    const body = { folder: path.join(FILES, name), approved_by: OWNER } as Schemas['ImportIn'];
    await unwrap(engine.POST('/api/v1/catalogue/import', { body }));
  }
  await expect(async () => {
    const { items } = await unwrap(engine.GET('/api/v1/catalogue/models', {}));
    const here = items.filter((it) => it.files === 'here').map((it) => it.id);
    expect(here).toEqual(expect.arrayContaining([STUDENT, TEACHER]));
  }).toPass({ timeout: 5 * MINUTE });

  const project = await unwrap(
    engine.POST('/api/v1/projects', {
      body: { name: NAME, business_unit: 'Sample unit', owner_name: OWNER },
    }),
  );
  const line = await unwrap(
    engine.POST('/api/v1/projects/{project_id}/lines', {
      params: { path: { project_id: project.id } },
      body: {
        name: 'Questions about our rules',
        task_description: 'Answers questions of employees about the rules',
        owner_name: OWNER,
      },
    }),
  );
  await overruleTheFitCheck(engine, line.id);
});

test('the user uploads files, and the app reads them', async ({ screens, goTo, engine }) => {
  const project = await theProject(engine);
  await addFiles({ screens, goTo }, project.id, documents);
});

test('the documents are checked, sorted and cut into passages', async ({
  screens,
  goTo,
  engine,
  evidence,
}) => {
  test.setTimeout(20 * MINUTE);
  const { id } = await theProject(engine);
  const byHand = await makePassages({ screens, goTo }, id, TEACHER, 15 * MINUTE);
  evidence.note(`the model sorted ${documents.length - byHand} documents, and a person ${byHand}`);
});

test('a model on this computer writes questions and answers, and checks them', async ({
  screens,
  goTo,
  engine,
}) => {
  test.setTimeout(40 * MINUTE);
  const { id } = await theProject(engine);
  const line = await theLine(engine);
  await goTo(`/datasets?project=${id}&line=${line.id}`);
  await screens.getByRole('button', { name: 'New dataset' }).first().click();
  await screens.getByLabel('Name', { exact: true }).fill(DATASET);
  await screens.getByRole('button', { name: 'Create dataset' }).click();
  await writeRows(screens, TEACHER, /^Works without a connection\./, 20 * MINUTE);
  const runs = screens.getByRole('list', { name: 'Runs' });
  await expect(runs.getByText('Done', { exact: true })).toBeVisible({ timeout: 20 * MINUTE });

  const { id: versionId } = await theVersion(engine);
  const rows = await rowsOf(engine, versionId);
  expect(rows.length).toBeGreaterThan(0);
  const check = async () => {
    await goTo(`/datasets/versions/${versionId}?part=check`);
    await screens.getByLabel('Judge').selectOption({ label: TEACHER });
    await screens.getByRole('button', { name: `Check ${rows.length} rows` }).click();
  };
  // To judge training data is a second decision, although it is the same model.
  await check();
  await sayYes(screens, /^Let .* judge training data/, 'Sample: we check some rows ourselves');
  await check();
  await expect(fact(screens, 'Not checked yet')).toHaveText('0', { timeout: 20 * MINUTE });
});

test('the user reviews the rows, splits them by document and freezes the version', async ({
  screens,
  goTo,
  engine,
}) => {
  const { id } = await theVersion(engine);
  await reviewAndFreeze({ screens, goTo }, engine, id);
});

test('a person approves the dataset, and a model learns from it on this computer', async ({
  screens,
  goTo,
  engine,
  evidence,
}) => {
  test.setTimeout(40 * MINUTE);
  const line = await theLine(engine);
  await goTo(`/training?project=${line.project_id}&line=${line.id}`);
  await screens.getByRole('button', { name: 'New training' }).first().click();
  await expect(screens.getByText(/This step needs a decision first/)).toBeVisible();
  await goTo(`/registry/gates?project=${line.project_id}`);
  await decide(screens, new RegExp(DATASET), 'Sample: I have read all of the rows');

  const ready = { ...line, projectId: line.project_id, datasetId: (await theVersion(engine)).id };
  await planFor(screens, goTo, ready, 'SAMPLE training', [STUDENT], 1);
  await screens.getByRole('button', { name: 'Start 1 run' }).click();
  await expect(comparison(screens).getByText('Done')).toBeVisible({ timeout: 30 * MINUTE });
  const versions = await versionsOf(engine, line.id);
  expect(versions).toHaveLength(1);
  evidence.note('SmolLM2 135M Instruct learned on the processor for one epoch');
});

test('the preview of tokens has the same numbers as the log of the training (#106)', async ({
  screens,
  goTo,
  engine,
  evidence,
}) => {
  const { id: line_id } = await theLine(engine);
  const [run] = await unwrap(
    engine.GET('/api/v1/training/runs', { params: { query: { line_id } } }),
  );
  const path = { run_id: run?.id ?? '' };
  const { events } = await unwrap(
    engine.GET('/api/v1/training/runs/{run_id}/events', { params: { path } }),
  );
  const { parts } = await unwrap(
    engine.GET('/api/v1/training/runs/{run_id}/settings', { params: { path } }),
  );
  const log = events.find((it) => it.type === 'rows');
  const max_length = parts[0]?.settings.max_length ?? 0;

  const { id: version_id } = await theVersion(engine);
  await goTo(`/datasets/versions/${version_id}?part=tokens`);
  await screens.getByLabel('Base model').selectOption({ label: STUDENT });
  await screens.getByLabel('Length limit').fill(String(max_length));
  await screens.getByRole('button', { name: 'Count all rows' }).click();
  await expect(screens.getByText(/^Counted /)).toBeVisible({ timeout: 2 * MINUTE });
  const { totals } = await unwrap(
    engine.GET('/api/v1/datasets/versions/{version_id}/tokens', {
      params: { path: { version_id }, query: { model_id: run?.model_id ?? '', max_length } },
    }),
  );
  const numbers = ['train_rows', 'validation_rows', 'cut_rows', 'dropped_rows'] as const;
  const tokens = ['longest_tokens', 'total_tokens', 'answer_tokens'] as const;
  expect(totals).toHaveLength(1);
  for (const name of [...numbers, ...tokens]) expect(totals[0]?.[name], name).toBe(log?.[name]);
  evidence.note(
    `the training and the preview both counted ${log?.total_tokens} tokens, and ${log?.answer_tokens} of them in answers`,
  );
});

test('the tuned model and its base answer the same question', async ({ screens, goTo, engine }) => {
  test.setTimeout(20 * MINUTE);
  const line = await theLine(engine);
  const [version] = await versionsOf(engine, line.id);
  await goTo(`/serving/chat?project=${line.project_id}`);
  await screens.getByLabel('Version', { exact: true }).selectOption(version?.id ?? '');
  await screens.getByRole('button', { name: 'Start the test chat' }).click();
  await screens
    .getByLabel('Question', { exact: true })
    .fill('SAMPLE: After how many years is a laptop replaced?');
  await screens.getByRole('button', { name: 'Ask both models' }).click();
  const answers = screens.getByRole('article', { name: /^Answer: / });
  await expect(answers).toHaveCount(2);
  for (const answer of await answers.all()) {
    await expect(answer.locator('p').first()).not.toBeEmpty({ timeout: 10 * MINUTE });
  }
  await expect(screens.getByRole('button', { name: 'Stop both answers' })).toBeHidden({
    timeout: 10 * MINUTE,
  });
});

test('the tuned model takes a test, and the user sees the result', async ({
  screens,
  goTo,
  engine,
  evidence,
}) => {
  test.setTimeout(20 * MINUTE);
  const line = await theLine(engine);
  await goTo(`/evaluation?project=${line.project_id}&line=${line.id}`);
  await screens.getByRole('button', { name: 'New test set' }).first().click();
  const dialog = screens.getByRole('dialog');
  await dialog.getByLabel('Name', { exact: true }).fill('SAMPLE questions');
  const chooser = screens.waitForEvent('filechooser');
  await dialog.getByRole('button', { name: 'Choose files' }).click();
  await (await chooser).setFiles(QUESTIONS);
  await dialog.getByRole('button', { name: 'Create test set' }).click();
  await screens.getByRole('button', { name: 'Start a run' }).click();
  await expect(dialog.getByLabel('Version', { exact: true })).toContainText('v1');
  await dialog.getByRole('button', { name: 'Start the run' }).click();
  const result = screens.getByText(/^\d+ of \d+ passed$/);
  await expect(result).toBeVisible({ timeout: 15 * MINUTE });
  evidence.note(
    `the test after one epoch on a handful of rows: ${await result.innerText()}. It says that the path works, and nothing about the model`,
  );
});

test('nobody tried to reach an address outside of this computer', async ({ engine, own }) => {
  expect(await connections(engine)).toEqual([]);
  // The kernel counts it too, also for every program that the app started.
  expect((await network(own)).attempts).toBe(tried);
  const outside = [...askedByScreens].filter((host) => !host.startsWith('127.0.0.1:'));
  expect(outside).toEqual([]);
});

async function overruleTheFitCheck(engine: EngineClient, line_id: string): Promise<void> {
  const unknown = 'unknown' as const;
  const answers = {
    narrowness: unknown,
    facts: unknown,
    form: unknown,
    citation: unknown,
    per_person: unknown,
    rules: unknown,
  };
  await unwrap(engine.POST('/api/v1/fit/verdicts', { body: { line_id, answers } }));
  const ends_on = new Date(Date.now() + 7 * 24 * 60 * MINUTE).toISOString().slice(0, 10);
  const reason = 'Made-up data for a test';
  await unwrap(
    engine.POST('/api/v1/fit/overrides', {
      body: { line_id, approver: OWNER, kind: 'other', reason, ends_on },
    }),
  );
}

async function versionsOf(engine: EngineClient, line_id: string) {
  const { items } = await unwrap(
    engine.GET('/api/v1/registry/versions', { params: { query: { line_id } } }),
  );
  return items;
}

async function theProject(engine: EngineClient) {
  test.skip(!FILES, NO_FILES);
  const { items } = await unwrap(engine.GET('/api/v1/projects', {}));
  const project = items.find((it) => it.name === NAME);
  if (!project) throw new Error('the project is not there');
  return project;
}

async function theLine(engine: EngineClient) {
  const { id } = await theProject(engine);
  const { items } = await unwrap(
    engine.GET('/api/v1/projects/{project_id}/lines', { params: { path: { project_id: id } } }),
  );
  const [line] = items;
  if (!line) throw new Error('the model line is not there');
  return line;
}

async function theVersion(engine: EngineClient) {
  const { id } = await theLine(engine);
  const { items } = await unwrap(
    engine.GET('/api/v1/datasets/versions', { params: { query: { line_id: id } } }),
  );
  const version = items.find((it) => it.dataset_name === DATASET);
  if (!version) throw new Error('the dataset is not there');
  return version;
}
