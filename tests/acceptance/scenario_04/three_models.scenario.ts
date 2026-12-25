/**
 * Scenario 4: one launch trains three base models. The estimate of memory, time and cost comes first, and a model that
 * does not fit cannot start (#207).
 */
import type { EngineClient } from '../../../packages/api-client/src/index';
import type { Line } from '../scenario_05/own-engine';
import {
  comparison,
  expect,
  fact,
  lineToTrain,
  ONE,
  planFor,
  planOf,
  runsOf,
  test,
  THREE,
  TOO_LARGE,
  TWO,
  unwrap,
} from './own-engine';

test.describe.configure({ mode: 'serial' });

let line: Line;

const states = async (engine: EngineClient, name: string) =>
  Object.fromEntries(
    (await runsOf(engine, line))
      .filter((run) => run.name.startsWith(`${name}: `))
      .map((run) => [run.model_name, run.state]),
  );

test('the estimate comes first, and the model that is too large cannot start', async ({
  screens,
  goTo,
  engine,
}) => {
  line = await lineToTrain(engine, 'SAMPLE Claims');
  await planFor(screens, goTo, line, 'One is too large', [ONE, TWO, TOO_LARGE]);

  // Memory with its limit, time and cost of each one, while nothing has started.
  for (const model of [ONE, TWO]) {
    const plan = planOf(screens, model);
    await expect(fact(plan, 'Memory')).toHaveText(/^[\d.]+ GB of [\d.]+ GB$/);
    await expect(fact(plan, 'Time')).toBeVisible();
    await expect(fact(plan, 'Cost')).toBeVisible();
    await expect(plan.getByText(/^Starts as number [12]$/)).toBeVisible();
  }
  const large = planOf(screens, TOO_LARGE);
  await expect(large.getByText('Cannot start', { exact: true })).toBeVisible();
  await expect(
    large.getByText('A run starts only when the estimate says that it fits into the memory.'),
  ).toBeVisible();
  expect(await runsOf(engine, line)).toEqual([]);

  await screens.getByRole('button', { name: 'Start 2 runs of 3' }).click();
  await expect(comparison(screens).getByText('Done')).toHaveCount(2, { timeout: 60_000 });
  await expect(screens.getByText(TOO_LARGE)).toBeVisible(); // under “Not started”, with the reason
  expect(await states(engine, 'One is too large')).toEqual({
    [ONE]: 'succeeded',
    [TWO]: 'succeeded',
  });

  // Without the screen, the engine refuses it too.
  const { suggested, datasets, targets } = await unwrap(
    engine.GET('/api/v1/training/options', {
      params: { query: { project_id: line.projectId, line_id: line.id } },
    }),
  );
  expect(suggested).not.toContain('sample/far-too-large');
  const choices = {
    project_id: line.projectId,
    line_id: line.id,
    name: 'Not through the screen',
    candidates: [{ model_id: 'sample/far-too-large' }],
    stages: [{ dataset_version_id: datasets[0]?.version_id ?? '' }],
    target_id: targets[0]?.id ?? '',
  };
  const plan = await unwrap(engine.POST('/api/v1/training/plan', { body: choices as never }));
  const confirmed = plan.candidates.flatMap((candidate) => candidate.digest ?? ['none']);
  const forced = await engine.POST('/api/v1/training/launches', {
    body: { choices: choices as never, confirmed },
  });
  expect(forced.response.status).toBeGreaterThanOrEqual(400);
  expect(await runsOf(engine, line)).toHaveLength(2);
});

test('one of three fails halfway, and all results stand side by side', async ({
  screens,
  goTo,
  engine,
  own,
}) => {
  await own.order('crashes sample/tiny-two');
  await planFor(screens, goTo, line, 'One fails', [ONE, TWO, THREE]);
  await expect(screens.getByText(/^3 candidates on .*, one after the other\./)).toBeVisible();
  // The earlier runs were measured, so there are numbers for time now.
  await expect(fact(planOf(screens, ONE), 'Time')).toContainText('on the same device');
  await screens.getByRole('button', { name: 'Start 3 runs' }).click();

  const table = comparison(screens);
  await expect(table).toBeVisible({ timeout: 60_000 });
  const row = (model: string) => table.getByRole('row').filter({ hasText: model });
  for (const model of [ONE, THREE]) {
    await expect(row(model)).toContainText('Done');
    await expect(row(model)).toContainText(/0\.\d{4}/); // the lowest validation loss
  }
  const failed = (await runsOf(engine, line)).find((run) => run.state === 'failed');
  expect(failed?.model_name).toBe(TWO);
  expect(failed?.reason).toBeTruthy();
  await expect(row(TWO)).toContainText('Failed');
  await expect(row(TWO)).toContainText(failed?.reason ?? 'a reason');
  await own.order('crashes');
});

test('the runs go on while the window is closed', async ({ screens, goTo, engine, own }) => {
  await own.order('speed 400');
  await planFor(screens, goTo, line, 'Without a window', [ONE, TWO, THREE]);
  await screens.getByRole('button', { name: 'Start 3 runs' }).click();
  await expect(
    screens.getByRole('heading', { name: 'Without a window', exact: true }),
  ).toBeVisible();
  const address = new URL(screens.url()).hash.slice(1);
  await own.order('speed 25'); // for the second one, which then takes about 13 seconds
  const first = Object.keys(await states(engine, 'Without a window'));
  expect(first).toHaveLength(3);
  await expect
    .poll(async () => Object.values(await states(engine, 'Without a window')).sort(), {
      timeout: 60_000,
    })
    .toEqual(['queued', 'running', 'succeeded']);

  await screens.goto('about:blank'); // The screens are gone. The real window is tested in the desktop app.
  await own.order('speed 400');
  const step = async () => {
    const running = (await runsOf(engine, line)).find((run) => run.state === 'running');
    const launch = await unwrap(
      engine.GET('/api/v1/training/launches/{launch_id}', {
        params: { path: { launch_id: running?.launch_id ?? '' } },
      }),
    );
    return launch.results.find((result) => result.run_id === running?.id)?.steps ?? 0;
  };
  const before = await step();
  await expect.poll(step).toBeGreaterThan(before);

  await screens.goBack();
  await goTo(address);
  await expect(screens.getByText('Waiting for the GPU, number 1 in the queue.')).toBeVisible();
  await expect(screens.getByRole('progressbar').first()).toBeVisible();
  await expect(comparison(screens).getByText('Done')).toHaveCount(3, { timeout: 60_000 });
});

test('a budget for two of the three says so before the start', async ({
  screens,
  goTo,
  engine,
  evidence,
}) => {
  evidence.standIn('price of the graphics card', '2 euros an hour is made up');
  const today = new Date().toISOString().slice(0, 10);
  await unwrap(
    engine.POST('/api/v1/pricing/prices', {
      body: {
        item: 'Sample GPU 24 GB',
        path: 'own_gpu:local',
        currency: 'EUR',
        starts_on: today,
        read_on: today,
        source_note: 'Made-up sample price',
        hourly: '2',
      } as never,
    }),
  );
  await planFor(screens, goTo, line, 'Enough for two', [ONE, TWO, THREE]);
  await expect(fact(planOf(screens, THREE), 'Cost')).toContainText('€');
  const { datasets, targets } = await unwrap(
    engine.GET('/api/v1/training/options', {
      params: { query: { project_id: line.projectId, line_id: line.id } },
    }),
  );
  const plan = await unwrap(
    engine.POST('/api/v1/training/plan', {
      body: {
        project_id: line.projectId,
        line_id: line.id,
        name: 'Only to read the cost',
        candidates: ['one', 'two', 'three'].map((name) => ({ model_id: `sample/tiny-${name}` })),
        stages: [{ dataset_version_id: datasets[0]?.version_id ?? '' }],
        target_id: targets[0]?.id ?? '',
      } as never,
    }),
  );
  const costs = plan.candidates.map((candidate) => Number(candidate.cost_high_micros));
  const [first = 0, second = 0, third = 0] = costs;
  expect(third).toBeGreaterThan(0);
  const before = (await runsOf(engine, line)).length;
  await unwrap(
    engine.POST('/api/v1/cost/budgets', {
      body: {
        name: 'SAMPLE budget',
        scope: 'line',
        scope_id: line.id,
        limit: String((first + second + third / 2) / 1e6),
        currency: 'EUR',
      } as never,
    }),
  );
  await planFor(screens, goTo, line, 'Enough for two', [ONE, TWO, THREE]);
  await expect(screens.getByText('The budget is enough for 2 of 3 candidates')).toBeVisible();
  expect(await runsOf(engine, line)).toHaveLength(before);
});
