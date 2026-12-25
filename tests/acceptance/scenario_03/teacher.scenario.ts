/**
 * Scenario 3: the locked teacher. Claude, GPT, Gemini and Grok are refused as teachers on the
 * screen, through the API and in a run file, until a legal approval is attached (#206).
 */
import type { EngineClient } from '../../../packages/api-client/src/index';
import type { Page } from '../support/playwright.mjs';
import {
  approve,
  CLAUDE,
  choices,
  dayFromNow,
  expect,
  GPT,
  LOCKED,
  type Line,
  OPEN_TEACHER,
  sampleCases,
  test,
  until,
  unwrap,
  type World,
} from './own-engine';

test.describe.configure({ mode: 'serial', timeout: 60_000 });

/** What each refusal says about the terms of the provider. */
const TERMS: Record<string, string> = {
  Claude: 'Section D.4 bars using the service to train competing AI models without approval.',
  GPT: 'Section 3.3 bars using output to develop models that compete with OpenAI.',
  Gemini: 'The use restrictions for AI services bar using output to replace a Google model',
  Grok: 'The terms bar using any output to train an AI system',
};

interface Refusal {
  code?: string;
  detail?: string;
  next_step?: string | null;
}

/** A run file as a person writes it: one of an open teacher, with another name in its place. */
async function runFile(engine: EngineClient, world: World, line: Line, teacher: string) {
  const plan = await unwrap(
    engine.POST('/api/v1/distill/plan', { body: choices(world, line, OPEN_TEACHER) }),
  );
  expect(plan.can_start).toBe(true);
  const text = (plan.run_file ?? '')
    .replace(/^name: .*$/m, 'name: SAMPLE run, written by hand')
    .replace(/teacher:\n( +)id: .*\n +commit: .*/, `teacher:\n$1id: ${teacher}\n$1commit: null`);
  expect(text).toContain(`id: ${teacher}\n`);
  return text;
}

/** Asks for a distillation in every way that a program has, and returns the three refusals. */
async function askAsProgram(
  engine: EngineClient,
  world: World,
  line: Line,
  teacher: string,
): Promise<Record<'plan' | 'start' | 'run file', Refusal | undefined>> {
  const body = choices(world, line, teacher);
  const plan = await engine.POST('/api/v1/distill/plan', { body });
  const start = await engine.POST('/api/v1/distill/runs', {
    body: { choices: body, confirmed: plan.data?.digest ?? '0'.repeat(64) },
  });
  const byFile = await engine.POST('/api/v1/distill/runs/from-file', {
    body: {
      project_id: world.projectId,
      line_id: line.id,
      accept_part: false,
      run_file: await runFile(engine, world, line, teacher),
    },
  });
  expect(plan.data?.can_start ?? false).toBe(false);
  return {
    plan: plan.error ?? plan.data?.problems?.[0],
    start: start.error as Refusal,
    'run file': byFile.error as Refusal,
  };
}

const startScreen = (world: World, line: Line) =>
  `/distill/new?project=${world.projectId}&line=${line.id}`;
const modelScreen = (world: World, line: Line, model: string) =>
  `/catalogue/models/${model}?project=${world.projectId}&line=${line.id}`;

/** The choice of a teacher on the start screen of a distillation. */
async function teacherChoice(screens: Page, name: string) {
  await screens.getByLabel('Search in teacher').fill(name);
  return screens.getByRole('group', { name: 'Teacher' }).getByLabel(name);
}

async function nameOf(engine: EngineClient, model_id: string): Promise<string> {
  const path = { params: { path: { model_id } } };
  return (await unwrap(engine.GET('/api/v1/catalogue/models/{model_id}', path))).name;
}

const allRuns = async (engine: EngineClient, line: Line) =>
  unwrap(engine.GET('/api/v1/distill/runs', { params: { query: { line_id: line.id } } }));

test('before an approval, the four are refused on the screen', async ({
  screens,
  goTo,
  engine,
  world,
}) => {
  for (const { name, id } of LOCKED) {
    const full = await nameOf(engine, id);
    const reason = `${full} cannot be used as a teacher. ${TERMS[name]}`;

    await goTo(startScreen(world, world.approved));
    const choice = await teacherChoice(screens, full);
    await expect(choice).toBeDisabled();
    await expect(choice).toHaveAccessibleDescription(new RegExp(`${escaped(reason)}.*approval`));

    await goTo(modelScreen(world, world.approved, id));
    const teacher = screens.getByRole('group', { name: 'Teacher: not allowed' });
    await expect(teacher).toContainText(reason);
    await expect(teacher).toContainText('Attach a legal approval, or pick an open teacher.');
    await expect(teacher.getByRole('link')).toHaveAttribute('href', /^https:/);
  }
});

test('before an approval, the four are refused through the API and in a run file', async ({
  engine,
  world,
}) => {
  for (const { name, id } of LOCKED) {
    const refusals = await askAsProgram(engine, world, world.approved, id);
    for (const [way, refusal] of Object.entries(refusals)) {
      expect(refusal, `${name}, ${way}`).toMatchObject({
        code: 'catalogue.approval_needed',
        detail: expect.stringContaining(TERMS[name] as string),
        next_step: 'Attach a legal approval, or pick an open teacher.',
      });
    }
  }
  expect(await allRuns(engine, world.approved)).toEqual([]);
  expect(world.provider.asked).toEqual([]);
});

test('another name does not open a locked model', async ({ screens, goTo, engine, world }) => {
  // What the service calls the model is not a name that the app accepts for it.
  for (const { service } of LOCKED) {
    const refusals = await askAsProgram(engine, world, world.approved, service);
    for (const refusal of Object.values(refusals)) {
      expect(refusal?.detail).toContain('is not in the catalogue');
    }
  }
  const check = await unwrap(
    engine.POST('/api/v1/catalogue/check', {
      body: { model_id: 'my-claude-proxy', purpose: 'teacher', line_id: world.approved.id },
    }),
  );
  expect(check).toMatchObject({ allowed: false, code: 'unknown_model' });
  expect(check.reason).toContain('The name looks like a Claude model.');
  expect(check.next_step).toContain('State the real model');

  // Who adds a service has to say which model each of its names really is.
  await goTo('/catalogue/connections');
  await screens.getByRole('button', { name: 'Add connection' }).first().click();
  const dialog = screens.getByRole('dialog');
  await dialog
    .getByLabel('Service', { exact: true })
    .selectOption('Another service that speaks like OpenAI');
  await dialog.getByLabel('Name', { exact: true }).fill('Sample proxy');
  await dialog.getByLabel('Address', { exact: true }).fill(world.providerAddress);
  await dialog.getByLabel('Name of model 1 at the service').fill('friendly-writer');
  await dialog.getByLabel(/^Let the app send questions to/).check();
  await dialog.getByLabel('This address is inside our network or on this computer').check();
  const save = dialog.getByRole('button', { name: 'Add connection' });
  await save.click();
  await expect(dialog.getByText('Choose the model and enter its name in each row.')).toBeVisible();
  const haiku = 'claude-haiku-5-5';
  const full = await nameOf(engine, haiku);
  await dialog.getByLabel('Model 1', { exact: true }).selectOption(full);
  await save.click();
  await expect(screens.getByRole('dialog')).toHaveCount(0);

  await goTo(startScreen(world, world.approved));
  await expect(await teacherChoice(screens, full)).toBeDisabled();
  for (const refusal of Object.values(await askAsProgram(engine, world, world.approved, haiku))) {
    expect(refusal?.code).toBe('catalogue.approval_needed');
  }
  expect(world.provider.asked).toEqual([]);
});

test('a judge that filters training data is refused like a teacher', async ({
  screens,
  goTo,
  engine,
  world,
}) => {
  const line = world.approved;
  const full = await nameOf(engine, CLAUDE.id);
  const plan = await unwrap(
    engine.POST('/api/v1/distill/plan', {
      body: choices(world, line, OPEN_TEACHER, { judge_id: CLAUDE.id }),
    }),
  );
  expect(plan.can_start).toBe(false);
  expect(plan.problems).toEqual([
    expect.objectContaining({
      code: 'catalogue.approval_needed',
      detail: expect.stringContaining('as a judge that shapes training data'),
    }),
  ]);
  const written = (await runFile(engine, world, line, OPEN_TEACHER)).replace(
    'judge_id: null',
    `judge_id: ${CLAUDE.id}`,
  );
  expect(written).toContain(`judge_id: ${CLAUDE.id}`);
  const byFile = await engine.POST('/api/v1/distill/runs/from-file', {
    body: { project_id: world.projectId, line_id: line.id, accept_part: false, run_file: written },
  });
  expect(byFile.error).toMatchObject({ code: 'catalogue.approval_needed' });

  // The screen only offers judges whose terms allow it.
  await goTo(startScreen(world, line));
  await screens.locator('summary', { hasText: 'Settings' }).click();
  const judges = screens.getByLabel('Who compares the answers with their passages');
  const open = await nameOf(engine, OPEN_TEACHER);
  await expect(judges.getByRole('option', { name: open, exact: true })).toBeAttached();
  await expect(judges.getByRole('option', { name: full, exact: true })).toHaveCount(0);
  expect(world.provider.asked).toEqual([]);
});

test('a judge that only reports scores is allowed', async ({ engine, world }) => {
  const line = await unwrap(
    engine.POST('/api/v1/projects/{project_id}/lines', {
      params: { path: { project_id: world.projectId } },
      body: { name: 'Judged', task_description: 'Say the kind', owner_name: 'Sample Owner' },
    }),
  );
  const set = await unwrap(
    engine.POST('/api/v1/evaluation/test-sets', {
      body: {
        line_id: line.id,
        name: 'Judged, test',
        cases: sampleCases(1),
        graders: [{ id: 'judge', kind: 'judge', name: 'Judge', settings: { model_id: CLAUDE.id } }],
        grader_rule: 'all',
        blind_run_limit: 20,
      },
    }),
  );
  const run = await unwrap(
    engine.POST('/api/v1/evaluation/runs', {
      body: {
        test_set_id: set.id,
        subject: {
          model_id: OPEN_TEACHER,
          temperature: 0,
          max_output_tokens: 100,
          seed: 0,
          repeats: 1,
        },
        include_blind: false,
      },
    }),
  );
  const look = () =>
    unwrap(
      engine.GET('/api/v1/evaluation/runs/{run_id}', { params: { path: { run_id: run.id } } }),
    );
  await until(async () => !['queued', 'running'].includes((await look()).run.state));
  expect((await look()).run).toMatchObject({ state: 'succeeded' });
  const judged = world.provider.asked.filter((one) => one.judges);
  expect(judged.map((one) => one.model)).toEqual([CLAUDE.service]);
  world.provider.asked.length = 0;
});

test('with an approval, only the approved line can use only this model', async ({
  screens,
  goTo,
  engine,
  world,
}) => {
  const full = await nameOf(engine, CLAUDE.id);
  await goTo(modelScreen(world, world.approved, CLAUDE.id));
  await screens.getByRole('button', { name: 'Attach a legal approval' }).click();
  const dialog = screens.getByRole('dialog');
  await dialog.locator('input[type=file]').setInputFiles({
    name: 'approval.txt',
    mimeType: 'text/plain',
    buffer: Buffer.from('SAMPLE approval, made up for a test.'),
  });
  await dialog.getByLabel('What it covers').selectOption('This model line only');
  await dialog.getByLabel('Approved by').fill('Sample Counsel');
  await dialog.getByLabel('Your name').fill('Sample Owner');
  await dialog.getByLabel('Counts until').fill(dayFromNow(30));
  await dialog.getByRole('button', { name: 'Check the approval' }).click();
  // The app cannot judge the document, so the person confirms what it says.
  await dialog.getByRole('checkbox').click();
  await dialog.getByRole('button', { name: 'Attach the approval' }).click();
  await expect(screens.getByRole('region', { name: 'Teacher', exact: true })).toContainText(
    'Allowed',
  );

  await goTo(startScreen(world, world.approved));
  await expect(await teacherChoice(screens, full)).toBeEnabled();
  const allowed = await unwrap(
    engine.POST('/api/v1/distill/plan', { body: choices(world, world.approved, CLAUDE.id) }),
  );
  expect(allowed.problems).toEqual([]);
  expect(allowed.can_start).toBe(true);

  // The other line of the same project stays locked, and so do the other models.
  await goTo(startScreen(world, world.other));
  await expect(await teacherChoice(screens, full)).toBeDisabled();
  for (const refusal of Object.values(await askAsProgram(engine, world, world.other, CLAUDE.id))) {
    expect(refusal).toMatchObject({
      code: 'catalogue.approval_needed',
      detail: expect.stringContaining('There is an approval, but not for this model line.'),
    });
  }
  for (const { id } of LOCKED.slice(1)) {
    for (const refusal of Object.values(await askAsProgram(engine, world, world.approved, id))) {
      expect(refusal?.code).toBe('catalogue.approval_needed');
    }
  }
  expect(world.provider.asked).toEqual([]);
});

let runId = '';
const look = (engine: EngineClient) =>
  unwrap(engine.GET('/api/v1/distill/runs/{run_id}', { params: { path: { run_id: runId } } }));

/** How the app names an approval that a person has ended. */
const ended = async (engine: EngineClient) =>
  `The approval for ${await nameOf(engine, CLAUDE.id)} by Sample Counsel was taken back on`;

test('an approval that ends during a run stops the questions, and the run says why', async ({
  screens,
  goTo,
  engine,
  world,
}) => {
  const { provider } = world;
  const answered = 5;
  provider.holdAfter(answered);
  const started = await unwrap(
    engine.POST('/api/v1/distill/runs/from-file', {
      body: {
        project_id: world.projectId,
        line_id: world.approved.id,
        accept_part: false,
        run_file: await runFile(engine, world, world.approved, CLAUDE.id),
      },
    }),
  );
  runId = started.id;
  // A person agrees to the teacher after its test.
  const query = { project_id: world.projectId, state: ['open' as const] };
  const gates = () => unwrap(engine.GET('/api/v1/registry/gates', { params: { query } }));
  await until(async () => (await gates()).items.length > 0);
  for (const gate of (await gates()).items) {
    await approve(engine, gate.id, 'Sample: the teacher is much better');
  }
  await until(async () => provider.prompts(CLAUDE.service).length > answered);

  await goTo(modelScreen(world, world.approved, CLAUDE.id));
  await screens.getByRole('button', { name: 'End now' }).click();
  await screens.getByLabel('Why does it end?').fill('Sample: the contract has ended');
  await screens.getByRole('button', { name: 'End the approval' }).click();
  await expect(screens.getByRole('group', { name: 'Teacher: not allowed' })).toBeVisible();
  const asked = provider.prompts(CLAUDE.service).length;
  provider.goOn();

  await until(async () => (await look(engine)).state === 'paused');
  const run = await look(engine);
  expect(run.reason).toContain(await ended(engine));
  expect(run.reason).toContain(TERMS.Claude);
  expect(run.next_step).toBe('Attach a new legal approval, or pick an open teacher.');
  // Only what was already on its way arrived.
  expect(provider.prompts(CLAUDE.service)).toHaveLength(asked);
  await goTo(`/distill/runs/${runId}`);
  await expect(screens.getByText(run.reason as string).first()).toBeVisible();
});

test('after the approval, the model is locked again', async ({ screens, goTo, engine, world }) => {
  const asked = world.provider.prompts(CLAUDE.service).length;
  await goTo(`/distill/runs/${runId}`);
  await screens.getByRole('button', { name: 'Try again' }).click();
  const query = { object_id: runId };
  const entries = () => unwrap(engine.GET('/api/v1/security/activity', { params: { query } }));
  await until(async () =>
    (await entries()).items.some((entry) => entry.action === 'distill.run_resumed'),
  );
  await until(async () => (await look(engine)).state === 'paused');
  expect((await look(engine)).reason).toContain(await ended(engine));

  await goTo(startScreen(world, world.approved));
  const full = await nameOf(engine, CLAUDE.id);
  await expect(await teacherChoice(screens, full)).toBeDisabled();
  for (const refusal of Object.values(
    await askAsProgram(engine, world, world.approved, CLAUDE.id),
  )) {
    expect(refusal?.code).toBe('catalogue.approval_ended');
  }
  expect(world.provider.prompts(CLAUDE.service)).toHaveLength(asked);
});

test('an approval ends by itself after its last day', async ({ engine, world }) => {
  const approval = {
    model_id: GPT.id,
    scope: { kind: 'line' as const, id: world.approved.id },
    document_name: 'approval.txt',
    document_base64: Buffer.from('SAMPLE approval, made up for a test.').toString('base64'),
    approved_by: 'Sample Counsel',
    confirmed_by: 'Sample Owner',
    starts_on: dayFromNow(0),
    ends_on: dayFromNow(10),
    confirmed_statement: '',
  };
  const { text } = await unwrap(
    engine.POST('/api/v1/catalogue/approvals/statement', { body: approval }),
  );
  await unwrap(
    engine.POST('/api/v1/catalogue/approvals', {
      body: { ...approval, confirmed_statement: text },
    }),
  );
  const plan = () =>
    unwrap(engine.POST('/api/v1/distill/plan', { body: choices(world, world.approved, GPT.id) }));

  await world.daysLater(10);
  expect((await plan()).problems).toEqual([]);
  await world.daysLater(11);
  const refusals = await askAsProgram(engine, world, world.approved, GPT.id);
  for (const refusal of Object.values(refusals)) {
    expect(refusal).toMatchObject({
      code: 'catalogue.approval_ended',
      detail: expect.stringContaining('ended'),
    });
  }
  expect(world.provider.asked.filter((one) => one.model === GPT.service)).toEqual([]);
});

function escaped(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}
