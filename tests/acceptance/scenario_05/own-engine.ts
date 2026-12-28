/**
 * The engine of the scenarios 5 and 6, see `engine.py`: the real one, with made-up models that
 * need no graphics card. The screens are the same as in every other scenario and talk to it.
 */
import { spawn } from 'node:child_process';
import { readFile } from 'node:fs/promises';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';
import type { EngineClient, Schemas } from '../../../packages/api-client/src/index';
import { test as base, unwrap } from '../support/app';

export { expect, unwrap } from '../support/app';

const HERE = fileURLToPath(new URL('.', import.meta.url));
const SAMPLE = fileURLToPath(
  new URL('../../../docs/api/examples/sample-claims.jsonl', import.meta.url),
);

/** What `engine.py` says about itself. */
export interface OwnEngine {
  url: string;
  token: string;
  /** While a file with this name is there, the disk of the engine is full. */
  full_disk: string;
  /** The routes for people who may approve something. */
  approving: string[];
}

export const test = base.extend<{ standIns: undefined }, { own: OwnEngine }>({
  own: [
    // biome-ignore lint/correctness/noEmptyPattern: Playwright reads the names of the fixtures from this pattern.
    async ({}, use) => {
      // `uv run` puts the Python of the project first in the path.
      const engine = spawn('python', [`${HERE}engine.py`], {
        stdio: ['pipe', 'pipe', 'inherit'],
      });
      const ended = new Promise((done) => engine.once('exit', done));
      const first = await Promise.race([
        createInterface(engine.stdout)[Symbol.asyncIterator]().next(),
        ended,
      ]);
      const line = (first as { value?: string } | null)?.value;
      if (!line) throw new Error('The engine of this scenario did not start. The reason is above.');
      const own = JSON.parse(line) as OwnEngine;
      process.env.NX_ENGINE_URL = own.url; // Read by the fixtures in `../support/app.ts`.
      process.env.NX_ENGINE_TOKEN = own.token;
      await use(own);
      engine.stdin.end();
      await ended;
    },
    { scope: 'worker', auto: true },
  ],

  // In the desktop window, the main process has read the address above. The server of the browser
  // screens was already running, so their requests change their way here.
  screens: async ({ screens, own }, use) => {
    if (process.env.NX_E2E_WINDOW !== '1') {
      await screens.route('**/api/v1/**', (route) => {
        const { pathname, search } = new URL(route.request().url());
        return route.continue({
          url: `${own.url}${pathname}${search}`,
          headers: { ...route.request().headers(), authorization: `Bearer ${own.token}` },
        });
      });
      await screens.reload();
    }
    await use(screens);
  },

  standIns: [
    async ({ evidence }, use) => {
      evidence.standIn('models', 'their answers are planned in scenario_05/results.json');
      evidence.standIn('training and model server', 'they need a graphics card');
      await use(undefined);
    },
    { auto: true },
  ],
});

/** A model line with a frozen dataset that a person has approved, ready for training. */
export interface Line {
  id: string;
  name: string;
  projectId: string;
  datasetId: string;
}

export async function makeLine(engine: EngineClient, name: string): Promise<Line> {
  const owner_name = 'Sample Owner';
  const { id: project_id } = await unwrap(
    engine.POST('/api/v1/projects', { body: { name, business_unit: 'Sample unit', owner_name } }),
  );
  const { id: line_id } = await unwrap(
    engine.POST('/api/v1/projects/{project_id}/lines', {
      params: { path: { project_id } },
      body: { name, task_description: 'Say which kind of cost a claim is', owner_name },
    }),
  );
  const { digest } = await unwrap(
    engine.POST('/api/v1/datasets/files', {
      params: { query: { name: 'sample-claims.jsonl' } },
      body: (await readFile(SAMPLE, 'utf8')) as never,
      bodySerializer: (text) => text as unknown as string,
      headers: { 'content-type': 'application/octet-stream' },
    }),
  );
  const { id: version_id } = await unwrap(
    engine.POST('/api/v1/datasets/versions', { body: { project_id, line_id, name } }),
  );
  const path = { params: { path: { version_id } } };
  const { job_id } = await unwrap(
    engine.POST('/api/v1/datasets/versions/{version_id}/imports', {
      ...path,
      body: {
        digest,
        name: 'sample-claims.jsonl',
        settings: { written_by: 'people', licence: 'own', split: 'train' },
      },
    }),
  );
  await until(async () => {
    const job = await unwrap(
      engine.GET('/api/v1/core/jobs/{job_id}', { params: { path: { job_id } } }),
    );
    return job.state === 'succeeded';
  });
  await unwrap(
    engine.POST('/api/v1/datasets/versions/{version_id}/split', {
      ...path,
      body: { start_over: false, preview: false },
    }),
  );
  await unwrap(engine.POST('/api/v1/datasets/versions/{version_id}/overlaps/check', path));
  await until(async () => {
    const version = await unwrap(engine.GET('/api/v1/datasets/versions/{version_id}', path));
    return version.overlap?.complete === true;
  });
  await unwrap(engine.POST('/api/v1/datasets/versions/{version_id}/freeze', path));
  await overruleTheFitCheck(engine, line_id);
  return { id: line_id, name, projectId: project_id, datasetId: version_id };
}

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
  const nextWeek = new Date(Date.now() + 7 * 24 * 3600 * 1000).toISOString().slice(0, 10);
  await unwrap(
    engine.POST('/api/v1/fit/overrides', {
      body: {
        line_id,
        approver: 'Sample Owner',
        kind: 'other',
        reason: 'Made-up data for a test',
        ends_on: nextWeek,
      },
    }),
  );
}

export async function until(done: () => Promise<boolean>): Promise<void> {
  const end = Date.now() + 120_000;
  while (!(await done())) {
    if (Date.now() > end) throw new Error('It took longer than two minutes.');
    await new Promise((next) => setTimeout(next, 200));
  }
}

/** Asks a person's question of the app and answers yes, as a user does on the page “Decision”. */
export async function approve(engine: EngineClient, gate_id: string, reason: string) {
  const path = { params: { path: { gate_id } } };
  const { seen } = await unwrap(engine.GET('/api/v1/registry/gates/{gate_id}', path));
  return unwrap(
    engine.POST('/api/v1/registry/gates/{gate_id}/decision', {
      ...path,
      body: { seen, approve: true, reason },
    }),
  );
}

/** Trains one more version of the line and returns its ID. */
export async function train(engine: EngineClient, line: Line): Promise<string> {
  const query = { project_id: line.projectId, line_id: line.id };
  const ask = () =>
    unwrap(engine.GET('/api/v1/training/options', { params: { query: { ...query } } }));
  const options = await ask().catch(async (error) => {
    // Before the first run, a person has to approve the dataset.
    if (error.code !== 'registry.gate_open') throw error;
    const open = { project_id: line.projectId, state: ['open' as const] };
    const gates = await unwrap(engine.GET('/api/v1/registry/gates', { params: { query: open } }));
    for (const gate of gates.items) {
      await approve(engine, gate.id, 'Sample: I have read 20 of the rows');
    }
    return ask();
  });
  const [model_id] = options.suggested;
  const [target] = options.targets;
  if (!model_id || !target) throw new Error('There is nothing to train with.');
  // The engine fills in everything that is left out.
  const choices = {
    ...query,
    name: line.name,
    candidates: [{ model_id }],
    stages: [{ dataset_version_id: line.datasetId }],
    target_id: target.id,
  } as Schemas['LaunchChoices'];
  const plan = await unwrap(engine.POST('/api/v1/training/plan', { body: choices }));
  if (plan.blocked) throw new Error(plan.blocked.detail);
  const confirmed = plan.candidates.flatMap((candidate) => candidate.digest ?? []);
  const launch = await unwrap(
    engine.POST('/api/v1/training/launches', { body: { choices, confirmed } }),
  );
  const run_id = launch.runs[0]?.id ?? '';
  await until(async () => {
    const run = await unwrap(
      engine.GET('/api/v1/training/runs/{run_id}', { params: { path: { run_id } } }),
    );
    return run.state === 'succeeded';
  });
  // The registry hears of the end of the run a moment later, and makes the version then.
  let version_id = '';
  await until(async () => {
    const { items } = await unwrap(
      engine.GET('/api/v1/registry/versions', { params: { query: { line_id: line.id, run_id } } }),
    );
    version_id = items[0]?.id ?? '';
    return version_id !== '';
  });
  return version_id;
}

const KINDS = [
  { thing: 'train ride', kind: 'travel' },
  { thing: 'lunch with a customer', kind: 'meals' },
  { thing: 'laptop bag', kind: 'equipment' },
];

/** Made-up test cases with the numbers from 1001. The first five are critical, the last are blind. */
export function sampleCases(open: number, blind: number, from = 1001) {
  return Array.from({ length: open + blind }, (_, index) => {
    const { thing, kind } = KINDS[index % KINDS.length] as (typeof KINDS)[number];
    return {
      question: `SAMPLE claim ${from + index}: one ${thing} for ${20 + index} euros. Which kind is it?`,
      reference: kind,
      slice: kind,
      critical: from === 1001 && index < 5,
      blind: index >= open,
      history: [],
      passages: [],
      importance: 'normal' as const,
    };
  });
}

export interface Sets {
  quality: string;
  safety: string;
}

/** The test set and the safety set of a line, and a model that new versions have to keep up with. */
export async function addTests(
  engine: EngineClient,
  line: Line,
  count: { open: number; blind: number },
): Promise<Sets> {
  const path = { params: { path: { line_id: line.id } } };
  const { models } = await unwrap(engine.GET('/api/v1/evaluation/lines/{line_id}', path));
  await unwrap(
    engine.PUT('/api/v1/evaluation/lines/{line_id}/frontier', {
      ...path,
      body: { model_id: models[0]?.model_id ?? '' },
    }),
  );
  const quality = await unwrap(
    engine.POST('/api/v1/evaluation/test-sets', {
      body: {
        line_id: line.id,
        name: `${line.name}, test`,
        cases: sampleCases(count.open, count.blind),
        grader_rule: 'all',
        blind_run_limit: 20,
      },
    }),
  );
  const safety = await unwrap(engine.POST('/api/v1/evaluation/lines/{line_id}/safety-set', path));
  return { quality: quality.id, safety: safety.id };
}

/** Tests a version with a test set and returns the ID of the finished run. */
export async function testVersion(
  engine: EngineClient,
  version_id: string,
  test_set_id: string,
  include_blind: boolean,
): Promise<string> {
  const { id } = await unwrap(
    engine.POST('/api/v1/evaluation/runs', {
      body: { test_set_id, subject: { version_id } as Schemas['SubjectBody'], include_blind },
    }),
  );
  await until(async () => {
    const { run } = await unwrap(
      engine.GET('/api/v1/evaluation/runs/{run_id}', { params: { path: { run_id: id } } }),
    );
    if (run.state === 'failed') throw new Error(run.failure_reason ?? 'The test failed.');
    return run.state === 'succeeded';
  });
  return id;
}
