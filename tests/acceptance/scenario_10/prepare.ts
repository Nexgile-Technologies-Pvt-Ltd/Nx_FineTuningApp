/**
 * The engine of this scenario, the server that plays its models, and what a person has before a
 * distillation: a project, a service for the models, prices, and a test set for each line.
 */
import {
  createClient,
  type EngineClient,
  type Schemas,
} from '../../../packages/api-client/src/index';
import { unwrap } from '../support/app';
import { withEngine } from '../support/own-engine';
import {
  type LineName,
  Models,
  PLANS,
  STUDENT,
  sampleCases,
  samplePrompts,
  TEACHER,
} from './models';

/** Two open models of the catalogue. Their licences allow both jobs. */
export const TEACHER_ID = 'granite-4.2-30b';
export const STUDENT_ID = 'granite-4.2-3b';

/** Dollars for a million tokens, made up. Every made-up answer reads 200 tokens and writes 50. */
const PRICE = { input: '100', output: '400' };
export const DOLLARS_FOR_AN_ANSWER = (200 * 100 + 50 * 400) / 1e6;

const owner_name = 'Sample Owner';

export interface Line {
  id: string;
  name: LineName;
  projectId: string;
}

export interface World {
  models: Models;
  lines: Record<LineName, Line>;
}

export const test = withEngine(new URL('engine.py', import.meta.url), {
  models: 'the teacher and both students are played by a server in the test, see models.ts',
  training: 'a made-up program takes the place of the training on a graphics card',
}).extend<object, { world: World }>({
  world: [
    async ({ own }, use) => {
      const models = new Models();
      const address = await models.start();
      await own.order(`models ${address}`);
      const engine = createClient((request) => {
        request.headers.set('Authorization', `Bearer ${own.token}`);
        return fetch(request);
      }, own.url);
      await use({ models, lines: await prepare(engine, address) });
      await models.stop();
    },
    { scope: 'worker' },
  ],
});

async function prepare(engine: EngineClient, address: string): Promise<Record<LineName, Line>> {
  const { id: projectId } = await unwrap(
    engine.POST('/api/v1/projects', {
      body: { name: 'Claims (made up)', business_unit: 'Claims', owner_name },
    }),
  );
  await unwrap(
    engine.POST('/api/v1/llm/connections', {
      body: {
        kind: 'compatible',
        name: 'Sample service',
        base_url: address,
        path: 'direct:sample-service',
        max_parallel: 4,
        session_only: false,
        allow_address: true,
        internal: true,
        models: [
          { model_id: TEACHER_ID, service_name: TEACHER },
          { model_id: STUDENT_ID, service_name: STUDENT },
        ],
      },
    }),
  );
  await unwrap(
    engine.POST('/api/v1/pricing/prices', {
      body: {
        item: TEACHER_ID,
        path: 'direct:sample-service',
        currency: 'USD',
        starts_on: day(0),
        read_on: day(0),
        source_note: 'Made up',
        reason: 'Made up',
        rates: [{ ...PRICE, over_input_tokens: '0' }],
      },
    }),
  );
  const lines = {} as Record<LineName, Line>;
  for (const name of Object.keys(PLANS) as LineName[]) {
    lines[name] = await lineWithTests(engine, projectId, name);
  }
  return lines;
}

async function lineWithTests(
  engine: EngineClient,
  projectId: string,
  name: LineName,
): Promise<Line> {
  const { id } = await unwrap(
    engine.POST('/api/v1/projects/{project_id}/lines', {
      params: { path: { project_id: projectId } },
      body: { name, task_description: 'Say which kind of cost a claim is', owner_name },
    }),
  );
  await unwrap(
    engine.POST('/api/v1/evaluation/test-sets', {
      body: {
        line_id: id,
        name: `${name}, test`,
        cases: sampleCases(name),
        grader_rule: 'all',
        blind_run_limit: 20,
      },
    }),
  );
  await overruleTheFitCheck(engine, id);
  return { id, name, projectId };
}

/** This scenario is not about whether training is worth it. That is scenario 9. */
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
        approver: owner_name,
        kind: 'other',
        reason: 'Made-up data for a test',
        ends_on: day(60),
      },
    }),
  );
}

/** Starts a distillation as a program does. The engine fills in everything that is left out. */
export async function startByProgram(engine: EngineClient, line: Line): Promise<string> {
  const { id: prompt_set_id } = await unwrap(
    engine.POST('/api/v1/distill/prompt-sets/from-file', {
      body: {
        line_id: line.id,
        name: 'Made-up prompts',
        file_name: 'prompts.txt',
        content_base64: Buffer.from(samplePrompts(line.name).join('\n')).toString('base64'),
      },
    }),
  );
  const choices = {
    project_id: line.projectId,
    line_id: line.id,
    teacher_id: TEACHER_ID,
    student_id: STUDENT_ID,
    prompt_set_id,
    budget: { amount: '50', currency: 'USD' },
  } as Schemas['DistilChoices'];
  const plan = await unwrap(engine.POST('/api/v1/distill/plan', { body: choices }));
  const run = await unwrap(
    engine.POST('/api/v1/distill/runs', { body: { choices, confirmed: plan.digest } }),
  );
  return run.id;
}

export const look = (engine: EngineClient, run_id: string) =>
  unwrap(engine.GET('/api/v1/distill/runs/{run_id}', { params: { path: { run_id } } }));

/** Waits until a distillation has ended, or waits for a person. Answers yes to its questions. */
export async function untilItStops(engine: EngineClient, run_id: string) {
  const end = Date.now() + 90_000;
  for (;;) {
    const run = await look(engine, run_id);
    if (run.code === 'registry.gate_open') await approveAll(engine, run.project_id);
    else if (!['queued', 'running'].includes(run.state)) return run;
    if (Date.now() > end) throw new Error(`It still works on the step “${run.step}”.`);
    await new Promise((next) => setTimeout(next, 200));
  }
}

async function approveAll(engine: EngineClient, project_id: string): Promise<void> {
  const query = { project_id, state: ['open' as const] };
  const { items } = await unwrap(engine.GET('/api/v1/registry/gates', { params: { query } }));
  for (const { id: gate_id } of items) {
    const path = { params: { path: { gate_id } } };
    const { seen } = await unwrap(engine.GET('/api/v1/registry/gates/{gate_id}', path));
    await unwrap(
      engine.POST('/api/v1/registry/gates/{gate_id}/decision', {
        ...path,
        body: { seen, approve: true, reason: 'Sample: I have looked at the evidence' },
      }),
    );
  }
}

function day(later: number): string {
  return new Date(Date.now() + later * 24 * 3600 * 1000).toISOString().slice(0, 10);
}
