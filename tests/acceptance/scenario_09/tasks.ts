/** Makes the made-up tasks of `tasks.json` over the API: everything that is there before the check. */
import { readFileSync } from 'node:fs';
import {
  type EngineClient,
  EngineError,
  type Schemas,
} from '../../../packages/api-client/src/index';
import { unwrap } from '../support/app';

type Verdict = Schemas['FitVerdictView'];

interface Plan {
  models: Record<'today' | 'smaller', { id: string; input: string; output: string }>;
  tasks: Record<string, PlannedTask>;
}
interface PlannedTask {
  verdict: Verdict['verdict'];
  /** How many cases each option gets wrong. `engine.py` reads it too. */
  wrong: Partial<Record<'today' | 'improved' | 'smaller' | 'documents', number>>;
  cases?: number;
  examples?: number;
  tokens_a_month?: number;
}

export const { models, tasks } = JSON.parse(
  readFileSync(new URL('tasks.json', import.meta.url), 'utf8'),
) as Plan;

const OWNER = 'Sample Owner';
/** The questions that only a person can answer, as somebody answers them who knows a good task. */
export const GOOD_ANSWERS = {
  narrowness: 'one',
  form: 'fixed',
  facts: 'stable',
  rules: 'settled',
  citation: 'no',
  per_person: 'no',
} as const;

export interface Task {
  name: string;
  projectId: string;
  lineId: string;
  datasetId: string;
  testSetId: string;
}

const TOPICS = [
  { thing: 'parcel', topic: 'delivery' },
  { thing: 'invoice', topic: 'billing' },
  { thing: 'password', topic: 'account' },
] as const;
const topicOf = (index: number) => TOPICS[index % TOPICS.length] as (typeof TOPICS)[number];

/** The model of today and the smaller one, in the price book. */
export async function addPrices(engine: EngineClient): Promise<void> {
  for (const model of Object.values(models)) await setPrice(engine, model, '2026-01-01');
}

export async function setPrice(
  engine: EngineClient,
  model: { id: string; input: string; output: string },
  starts_on = today(),
): Promise<void> {
  const { items } = await unwrap(
    engine.GET('/api/v1/pricing/prices', { params: { query: { text: model.id } } }),
  );
  const same = items.find((it) => it.price.starts_on === starts_on);
  await unwrap(
    engine.POST('/api/v1/pricing/prices', {
      body: {
        item: model.id,
        path: 'direct:sample',
        currency: 'USD',
        starts_on,
        read_on: today(),
        source_note: 'Made up for scenario 9',
        rates: [{ input: model.input, output: model.output, over_input_tokens: '0' }],
        ...(same && { replace_id: same.price.id }),
        reason: same ? 'The made-up provider changed it again' : '',
      },
    }),
  );
}

export const today = () => new Date().toISOString().slice(0, 10);

/** A model line with examples, a test set and a model to compare with. Nobody has checked it yet. */
export async function makeTask(engine: EngineClient, name: string): Promise<Task> {
  const planned = tasks[name];
  if (!planned) throw new Error(`tasks.json has no task ${name}.`);
  const { id: project_id } = await unwrap(
    engine.POST('/api/v1/projects', {
      body: { name, business_unit: 'Sample unit', owner_name: OWNER },
    }),
  );
  const { id: line_id } = await unwrap(
    engine.POST('/api/v1/projects/{project_id}/lines', {
      params: { path: { project_id } },
      body: { name, task_description: 'Say which topic a letter has', owner_name: OWNER },
    }),
  );
  const datasetId = await addExamples(
    engine,
    { project_id, line_id, name },
    planned.examples ?? 150,
  );
  const testSet = await unwrap(
    engine.POST('/api/v1/evaluation/test-sets', {
      body: {
        line_id,
        name: `${name}, test`,
        cases: Array.from({ length: planned.cases ?? 120 }, (_, index) => {
          const { thing, topic } = topicOf(index);
          return {
            question: `SAMPLE letter ${1001 + index}: a question about a ${thing}. Which topic is it?`,
            reference: topic,
            slice: topic,
            critical: false,
            blind: false,
            history: [],
            passages: [],
            importance: 'normal' as const,
          };
        }),
        grader_rule: 'all',
        blind_run_limit: 20,
      },
    }),
  );
  await unwrap(
    engine.PUT('/api/v1/evaluation/lines/{line_id}/frontier', {
      params: { path: { line_id } },
      body: { model_id: models.today.id },
    }),
  );
  return { name, projectId: project_id, lineId: line_id, datasetId, testSetId: testSet.id };
}

async function addExamples(
  engine: EngineClient,
  where: { project_id: string; line_id: string; name: string },
  count: number,
): Promise<string> {
  const rows = Array.from({ length: count }, (_, index) => {
    const { thing, topic } = topicOf(index);
    const question = `SAMPLE example ${index + 1}: customer ${index + 1} asks about a ${thing}. Which topic is it?`;
    return JSON.stringify({
      messages: [
        { role: 'user', content: question },
        { role: 'assistant', content: topic },
      ],
    });
  });
  const { digest } = await unwrap(
    engine.POST('/api/v1/datasets/files', {
      params: { query: { name: 'examples.jsonl' } },
      body: rows.join('\n') as never,
      bodySerializer: (text) => text as unknown as string,
      headers: { 'content-type': 'application/octet-stream' },
    }),
  );
  const { id: version_id } = await unwrap(
    engine.POST('/api/v1/datasets/versions', { body: where }),
  );
  const path = { params: { path: { version_id } } };
  const { job_id } = await unwrap(
    engine.POST('/api/v1/datasets/versions/{version_id}/imports', {
      ...path,
      body: {
        digest,
        name: 'examples.jsonl',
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
  // After an import the app still works on a dataset for a moment, and then it refuses to close it.
  await until(async () => {
    try {
      await unwrap(engine.POST('/api/v1/datasets/versions/{version_id}/freeze', path));
      return true;
    } catch (error) {
      if (error instanceof EngineError && error.code === 'datasets.version_not_ready') return false;
      throw error;
    }
  });
  return version_id;
}

/** Tests the cheaper options and works out the cost, as the first scenario test does by hand. */
export async function testOptions(engine: EngineClient, task: Task): Promise<void> {
  const planned = tasks[task.name] as PlannedTask;
  const line_id = task.lineId;
  const write = (text: string, based_on: string | null) =>
    unwrap(engine.POST('/api/v1/fit/prompts', { body: { line_id, text, based_on, note: '' } }));
  const prompt = await write('Say which topic the letter has.', null);
  const better =
    planned.wrong.improved === undefined
      ? null
      : await write(
          'Say which topic the letter has. Answer with one of these words: delivery, billing, account.',
          prompt.id,
        );
  const body: Schemas['FitComparisonInput'] = {
    line_id,
    test_set_id: task.testSetId,
    model_id: models.today.id,
    prompt_id: prompt.id,
    improved_prompt_id: better?.id ?? null,
    small_models: [models.smaller.id],
    off: better ? {} : { improved_prompt: 'Nobody has a better idea' },
    question_tokens: 200,
  };
  const { most_cost } = await unwrap(engine.POST('/api/v1/fit/options/plan', { body }));
  const { id: comparison_id } = await unwrap(
    engine.POST('/api/v1/fit/options', { body: { ...body, seen_cost: most_cost } }),
  );
  await until(async () => {
    const found = await unwrap(
      engine.GET('/api/v1/fit/options/{comparison_id}', { params: { path: { comparison_id } } }),
    );
    return !found.running;
  });
  await addEstimate(engine, task);
}

export async function addEstimate(engine: EngineClient, task: Task): Promise<void> {
  const usd = (amount: number) => ({ amount_micros: String(amount * 1_000_000), currency: 'USD' });
  await unwrap(
    engine.POST('/api/v1/fit/estimates', {
      body: {
        line_id: task.lineId,
        inputs: {
          volume: String(tasks[task.name]?.tokens_a_month ?? 30_000_000_000),
          replaces: { model: models.today.id, path: 'direct:sample' },
          serving: { own_hourly: usd(2), at_least: 1, tokens_per_second: '20000' },
          training: { low: usd(100), high: usd(200), note: 'Made up for scenario 9' },
        } as Schemas['FitEstimateRequest']['inputs'],
      },
    }),
  );
}

export async function decide(
  engine: EngineClient,
  task: Task,
  changes: Partial<Schemas['FitTaskAnswers']> = {},
): Promise<Verdict> {
  return unwrap(
    engine.POST('/api/v1/fit/verdicts', {
      body: { line_id: task.lineId, answers: { ...GOOD_ANSWERS, ...changes } },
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
