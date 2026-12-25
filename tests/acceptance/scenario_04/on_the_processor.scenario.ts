/**
 * Scenario 4 with the real training program: three tiny models with random weights train on the processor. It proves the
 * path from the estimate to the comparison, and says nothing about the quality of a model (#207).
 */
import { comparison, expect, lineToTrain, planFor, planOf, runsOf, unwrap } from './own-engine';
import { withEngine } from '../support/own-engine';

const MODELS = ['Sample Mini A', 'Sample Mini B', 'Sample Mini C'];

const size = (bytes: string | number | null) =>
  bytes === null ? 'nothing' : `${Math.round(Number(bytes) / 1e6)} MB`;

const test = withEngine(new URL('processor_engine.py', import.meta.url), {
  models: 'three with random weights, small enough for the processor',
  'add-on pack': 'the Python of `workers/trainer` takes its place',
});

test('three tiny models really train, and stand side by side', async ({
  screens,
  goTo,
  engine,
  evidence,
}) => {
  evidence.notRun(
    'needs the training program: set NX_TRAINER_PYTHON, see scenario_04/README.md',
    !process.env.NX_TRAINER_PYTHON,
  );
  const line = await lineToTrain(engine, 'SAMPLE Claims');
  await planFor(screens, goTo, line, 'On the processor', MODELS, 1);
  for (const model of MODELS) await expect(planOf(screens, model)).toContainText(/Memory.* of /);
  await screens.getByRole('button', { name: 'Start 3 runs' }).click();

  await expect(comparison(screens).getByText('Done')).toHaveCount(3, { timeout: 4 * 60_000 });
  const runs = await runsOf(engine, line);
  expect(runs.map((run) => run.state)).toEqual(Array(3).fill('succeeded'));
  for (const run of runs) expect(run.has_result).toBe(true);

  // The estimate beside the measurement, for the reader of the result.
  const { items } = await unwrap(engine.GET('/api/v1/compute/estimates'));
  expect(items).toHaveLength(3);
  for (const run of items) {
    const memory = `${size(run.estimated_bytes)} estimated, ${size(run.measured_bytes)} measured`;
    // The app names no time before the first run on a computer.
    const time =
      run.low_seconds == null
        ? 'not estimated yet'
        : `${Math.round(run.low_seconds)} to ${Math.round(run.high_seconds ?? 0)} s estimated`;
    const took = `${Math.round(run.measured_seconds ?? 0)} s measured`;
    evidence.note(`${run.model_id}: memory ${memory}; time ${time}, ${took}`);
  }
});

test('three real models on a real graphics card', async ({ evidence }) => {
  evidence.notRun('needs an NVIDIA or Apple GPU and three real models: by hand, see README.md');
});
