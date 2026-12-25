/**
 * The engine of this scenario, see `engine.py`, the models that answer it, see `provider.ts`, and
 * a project with two model lines that are ready for a distillation.
 */
import { spawn } from 'node:child_process';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';
import {
  createClient,
  type EngineClient,
  type Schemas,
} from '../../../packages/api-client/src/index';
import { test as base, unwrap } from '../support/app';
import { Provider } from './provider';

export { expect, unwrap } from '../support/app';

const HERE = fileURLToPath(new URL('.', import.meta.url));

/** The model of each provider that this scenario names, and what our made-up service calls it. */
export const LOCKED = [
  { name: 'Claude', id: 'claude-sonnet-5-6', service: 'house-model-1' },
  { name: 'GPT', id: 'gpt-6.2-sol', service: 'house-model-2' },
  { name: 'Gemini', id: 'gemini-4-neon', service: 'house-model-3' },
  { name: 'Grok', id: 'grok-4.6', service: 'house-model-4' },
] as const;
export const [CLAUDE, GPT] = LOCKED;
export const OPEN_TEACHER = 'granite-4.2-30b';
export const STUDENT = 'granite-4.2-3b';
export const PROMPTS = 40;

export interface Line {
  id: string;
  name: string;
  promptSetId: string;
}

export interface World {
  url: string;
  token: string;
  provider: Provider;
  providerAddress: string;
  projectId: string;
  /** The line that gets the approval, and one of the same project that does not. */
  approved: Line;
  other: Line;
  /** Moves the clock of the licence gate. */
  daysLater: (days: number) => Promise<void>;
}

export const test = base.extend<{ standIns: undefined }, { world: World }>({
  world: [
    // biome-ignore lint/correctness/noEmptyPattern: Playwright reads the names of the fixtures from this pattern.
    async ({}, use) => {
      const provider = new Provider();
      const providerAddress = await provider.start();
      // `uv run` puts the Python of the project first in the path.
      const own = spawn('python', [`${HERE}engine.py`], { stdio: ['pipe', 'pipe', 'inherit'] });
      const ended = new Promise((done) => own.once('exit', done));
      const lines = createInterface(own.stdout)[Symbol.asyncIterator]();
      const first = (await Promise.race([lines.next(), ended])) as { value?: string } | null;
      if (!first?.value) throw new Error('The engine did not start. The reason is above.');
      const { url, token } = JSON.parse(first.value) as { url: string; token: string };
      process.env.NX_ENGINE_URL = url; // Read by the fixtures in `../support/app.ts`.
      process.env.NX_ENGINE_TOKEN = token;
      const engine = createClient((request) => {
        request.headers.set('Authorization', `Bearer ${token}`);
        return fetch(request);
      }, url);
      await use({
        url,
        token,
        provider,
        providerAddress,
        ...(await prepare(engine, providerAddress)),
        daysLater: async (days) => {
          own.stdin.write(`${JSON.stringify({ days })}\n`);
          await lines.next();
        },
      });
      own.stdin.end();
      await ended;
      await provider.stop();
    },
    { scope: 'worker', auto: true },
  ],

  // In the desktop window, the main process has read the address above. The server of the browser
  // screens was already running, so their requests change their way here.
  screens: async ({ screens, world }, use) => {
    if (process.env.NX_E2E_WINDOW !== '1') {
      await screens.route('**/api/v1/**', (route) => {
        const { pathname, search } = new URL(route.request().url());
        return route.continue({
          url: `${world.url}${pathname}${search}`,
          headers: { ...route.request().headers(), authorization: `Bearer ${world.token}` },
        });
      });
      await screens.reload();
    }
    await use(screens);
  },

  standIns: [
    async ({ evidence }, use) => {
      evidence.standIn('model providers', 'their models are played by a server in the test');
      evidence.standIn('graphics card', 'no training starts in this scenario');
      await use(undefined);
    },
    { auto: true },
  ],
});

async function prepare(engine: EngineClient, providerAddress: string) {
  const owner_name = 'Sample Owner';
  const project = await unwrap(
    engine.POST('/api/v1/projects', {
      body: { name: 'Claims (made up)', business_unit: 'Claims', owner_name },
    }),
  );
  const connection = {
    kind: 'compatible' as const,
    base_url: providerAddress,
    path: 'direct:anthropic',
    max_parallel: 1,
    session_only: false,
    allow_address: true,
    internal: true,
  };
  await unwrap(
    engine.POST('/api/v1/llm/connections', {
      body: {
        ...connection,
        name: 'Sample service',
        models: [
          ...LOCKED.map(({ id, service }) => ({ model_id: id, service_name: service })),
          { model_id: OPEN_TEACHER, service_name: 'large' },
          { model_id: STUDENT, service_name: 'small' },
        ],
      },
    }),
  );
  // The app only starts what it can keep within the budget.
  const today = dayFromNow(0);
  for (const item of [OPEN_TEACHER, GPT.id]) {
    await unwrap(
      engine.POST('/api/v1/pricing/prices', {
        body: {
          item,
          path: connection.path,
          currency: 'USD',
          starts_on: today,
          read_on: today,
          source_note: 'Made up',
          reason: 'Made up',
          rates: [{ input: '1', output: '1', over_input_tokens: '0' }],
        },
      }),
    );
  }
  const line = async (name: string): Promise<Line> => {
    const { id: line_id } = await unwrap(
      engine.POST('/api/v1/projects/{project_id}/lines', {
        params: { path: { project_id: project.id } },
        body: { name, task_description: 'Say which kind of cost a claim is', owner_name },
      }),
    );
    await unwrap(
      engine.POST('/api/v1/evaluation/test-sets', {
        body: {
          line_id,
          name: `${name}, test`,
          cases: sampleCases(40),
          grader_rule: 'all',
          blind_run_limit: 20,
        },
      }),
    );
    const prompts = Array.from(
      { length: PROMPTS },
      (_, index) => `SAMPLE prompt ${index + 1}: how long does a claim take?`,
    );
    const { id: promptSetId } = await unwrap(
      engine.POST('/api/v1/distill/prompt-sets/from-file', {
        body: {
          line_id,
          name: 'Made-up prompts',
          file_name: 'prompts.txt',
          content_base64: Buffer.from(prompts.join('\n')).toString('base64'),
        },
      }),
    );
    await overruleTheFitCheck(engine, line_id);
    return { id: line_id, name, promptSetId };
  };
  return { projectId: project.id, approved: await line('Motor'), other: await line('Travel') };
}

const THINGS = [
  { thing: 'train ride', kind: 'travel' },
  { thing: 'lunch with a customer', kind: 'meals' },
  { thing: 'laptop bag', kind: 'equipment' },
];

export function sampleCases(count: number) {
  return Array.from({ length: count }, (_, index) => {
    const { thing, kind } = THINGS[index % THINGS.length] as (typeof THINGS)[number];
    return {
      question: `SAMPLE claim ${index}: one ${thing} for ${20 + index} euros. Which kind is it?`,
      reference: kind,
      slice: kind,
      critical: false,
      blind: false,
      history: [],
      passages: [],
      importance: 'normal' as const,
    };
  });
}

/** This scenario is about the licence and not about whether training is worth it. */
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
  await unwrap(
    engine.POST('/api/v1/fit/overrides', {
      body: {
        line_id,
        approver: 'Sample Owner',
        kind: 'other',
        reason: 'Made-up data for a test',
        ends_on: dayFromNow(60),
      },
    }),
  );
}

export function dayFromNow(days: number): string {
  return new Date(Date.now() + days * 24 * 3600 * 1000).toISOString().slice(0, 10);
}

/** Answers a question of the gate the way a person does who has read it. */
export async function approve(engine: EngineClient, gate_id: string, reason: string) {
  const path = { params: { path: { gate_id } } };
  const { seen } = await unwrap(engine.GET('/api/v1/registry/gates/{gate_id}', path));
  await unwrap(
    engine.POST('/api/v1/registry/gates/{gate_id}/decision', {
      ...path,
      body: { seen, approve: true, reason },
    }),
  );
}

/** What a program sends for a distillation. The engine fills in everything that is left out. */
export function choices(world: World, line: Line, teacher_id: string, more = {}) {
  return {
    project_id: world.projectId,
    line_id: line.id,
    teacher_id,
    student_id: STUDENT,
    prompt_set_id: line.promptSetId,
    budget: { amount: '50', currency: 'USD' },
    ...more,
  } as Schemas['DistilChoices'];
}

export async function until(done: () => Promise<boolean>): Promise<void> {
  const end = Date.now() + 60_000;
  while (!(await done())) {
    if (Date.now() > end) throw new Error('It took longer than a minute.');
    await new Promise((next) => setTimeout(next, 200));
  }
}
