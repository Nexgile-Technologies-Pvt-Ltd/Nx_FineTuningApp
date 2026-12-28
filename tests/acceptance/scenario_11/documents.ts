/** Prepares what scenario 11 looks at: documents, a dataset made from them, and two tested versions. */
import { execFileSync } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import type { EngineClient } from '../../../packages/api-client/src/index';
import {
  approve,
  type Line,
  sampleCases,
  testVersion,
  train,
  until,
  unwrap,
} from '../scenario_05/own-engine';
import type { OwnEngine } from '../support/own-engine';

/** All its cases are blind, so nobody may read one. */
export const BLIND = 'Not to be read';
/** Its cases came from an old list, without any source. */
export const IMPORTED = 'From an old list';

/** A made-up model of the stand-in for the catalogue. It may write training data. */
const TEACHER = 'sample-open-teacher';

export interface Prepared {
  line: Line;
  folder: Folder;
  /** The newest run, compared with the live version. */
  runId: string;
  /** The model whose tokens the chart of the lengths counts. */
  modelId: string;
}

export async function prepare(engine: EngineClient, own: OwnEngine): Promise<Prepared> {
  const { line, folder } = await lineWithDocuments(engine);
  const live = await train(engine, line);
  const sets = await addTests(engine, line);
  await testVersion(engine, live, sets.quality, false);
  await testVersion(engine, live, sets.safety, false);
  const gate = await unwrap(
    engine.POST('/api/v1/registry/versions/{version_id}/release', {
      params: { path: { version_id: live } },
    }),
  );
  await approve(engine, gate.id, 'Sample: the tests passed');
  await own.order(`live ${live}`);
  const newest = await train(engine, line);
  const runId = await testVersion(engine, newest, sets.quality, true);
  const { base } = await unwrap(
    engine.GET('/api/v1/registry/versions/{version_id}', {
      params: { path: { version_id: newest } },
    }),
  );
  return { line, folder, runId, modelId: base.model_id };
}

// --- From the files to the dataset ------------------------------------------------------------------

async function lineWithDocuments(engine: EngineClient): Promise<{ line: Line; folder: Folder }> {
  const name = 'SAMPLE Rules';
  const owner_name = 'Sample Owner';
  const { id: project_id } = await unwrap(
    engine.POST('/api/v1/projects', { body: { name, business_unit: 'Sample unit', owner_name } }),
  );
  const { id: line_id } = await unwrap(
    engine.POST('/api/v1/projects/{project_id}/lines', {
      params: { path: { project_id } },
      body: { name, task_description: 'Answers questions about the rules', owner_name },
    }),
  );
  const folder = await connectFolder(engine, project_id);
  await sortAndCut(engine, project_id, folder.departments);
  const datasetId = await makeDataset(engine, project_id, line_id, name);
  await overruleTheFitCheck(engine, line_id);
  return { line: { id: line_id, name, projectId: project_id, datasetId }, folder };
}

/** Whether tuning is worth it for this task is the matter of scenario 9. */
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
        ends_on: new Date(Date.now() + 7 * 24 * 3600 * 1000).toISOString().slice(0, 10),
      },
    }),
  );
}

const jobIsDone = (engine: EngineClient, job_id: string) =>
  until(async () => {
    const job = await unwrap(
      engine.GET('/api/v1/core/jobs/{job_id}', { params: { path: { job_id } } }),
    );
    if (job.state === 'failed') throw new Error(JSON.stringify(job));
    return job.state === 'succeeded';
  });

/** A folder of the user with the made-up rules, connected as a source. */
export interface Folder {
  path: string;
  sourceId: string;
  /** The department of each file. */
  departments: Record<string, string>;
}

async function connectFolder(engine: EngineClient, project_id: string): Promise<Folder> {
  const folder = mkdtempSync(path.join(tmpdir(), 'nx-rules-'));
  const program = fileURLToPath(new URL('rules.py', import.meta.url));
  const departments: Record<string, string> = JSON.parse(
    execFileSync(process.env.NX_PYTHON ?? 'python', [program, folder], { encoding: 'utf8' }),
  );
  const { id } = await unwrap(
    engine.POST('/api/v1/sources/connections', {
      body: {
        project_id,
        name: 'SAMPLE Rules',
        kind: 'local_folder',
        rules: {},
        session_only: false,
        settings: { folder },
        // The other reader is an add-on of about 2 GB, which finds the same places.
        reading: {
          languages: ['en'],
          readers: { pdf: process.env.NX_DOCUMENT_READER ? 'documents' : 'built_in' },
        },
      },
    }),
  );
  // Before anything comes in, a person has to say yes to a new source.
  const refused = await sync(engine, id).catch((error) => error.code);
  if (refused !== 'registry.gate_open') throw new Error(`Nobody was asked: ${refused}`);
  const open = { project_id, state: ['open' as const] };
  const gates = await unwrap(engine.GET('/api/v1/registry/gates', { params: { query: open } }));
  for (const gate of gates.items) await approve(engine, gate.id, 'Sample: our own rules');
  await sync(engine, id);
  await until(async () =>
    (await documentsOf(engine, project_id)).every((it) => it.state === 'ready'),
  );
  return { path: folder, sourceId: id, departments };
}

async function sync(engine: EngineClient, source_id: string): Promise<void> {
  const { job_id } = await unwrap(
    engine.POST('/api/v1/sources/connections/{source_id}/syncs', {
      params: { path: { source_id } },
    }),
  );
  await jobIsDone(engine, job_id);
}

/** Somebody deletes the file in the folder, and the app looks at the folder again. */
export async function deleteAtTheSource(engine: EngineClient, folder: Folder, file: string) {
  rmSync(path.join(folder.path, file), { force: true });
  await sync(engine, folder.sourceId);
}

export async function documentsOf(engine: EngineClient, project_id: string) {
  const { items } = await unwrap(
    engine.GET('/api/v1/sources/documents', { params: { query: { project_id, limit: 100 } } }),
  );
  return items;
}

async function sortAndCut(
  engine: EngineClient,
  project_id: string,
  departments: Record<string, string>,
): Promise<void> {
  await unwrap(engine.POST('/api/v1/curation/privacy/checks', { body: { project_id } }));
  await until(async () => {
    const { run, checked } = await unwrap(
      engine.GET('/api/v1/curation/privacy/summary', { params: { query: { project_id } } }),
    );
    return run?.state === 'succeeded' && checked === Object.keys(departments).length;
  });
  const names = [...new Set(Object.values(departments))];
  await unwrap(
    engine.POST('/api/v1/curation/categories/import', {
      body: { project_id, text: names.join('\n') },
    }),
  );
  const categories = await unwrap(
    engine.GET('/api/v1/curation/categories', { params: { query: { project_id } } }),
  );
  const documents = await documentsOf(engine, project_id);
  for (const category of categories.categories) {
    const document_ids = documents
      .filter((it) => departments[it.name] === category.name)
      .map((it) => it.id);
    await unwrap(
      engine.POST('/api/v1/curation/assignments', {
        body: { project_id, document_ids, category_id: category.id },
      }),
    );
  }
  await unwrap(
    engine.POST('/api/v1/curation/chunks/runs', {
      body: { project_id, settings: { method: 'headings', size: 400, overlap: 0, smallest: null } },
    }),
  );
  await until(async () => {
    const { run, current } = await unwrap(
      engine.GET('/api/v1/curation/chunks', { params: { query: { project_id } } }),
    );
    if (run?.state === 'failed') throw new Error(JSON.stringify(run));
    return run?.state === 'succeeded' && current !== null;
  });
}

const runIsDone = (engine: EngineClient, run_id: string) =>
  until(async () => {
    const now = await unwrap(
      engine.GET('/api/v1/datasets/runs/{run_id}', { params: { path: { run_id } } }),
    );
    if (now.state === 'failed') throw new Error(JSON.stringify(now));
    return now.state === 'succeeded';
  });

/** A person decides before a model writes or judges training data. Then the step is asked for again. */
async function decided<Result>(
  engine: EngineClient,
  project_id: string,
  step: () => Promise<Result>,
): Promise<Result> {
  return step().catch(async (error) => {
    if (error.code !== 'registry.gate_open') throw error;
    const query = { project_id, state: ['open' as const], kind: ['teacher' as const] };
    const gates = await unwrap(engine.GET('/api/v1/registry/gates', { params: { query } }));
    for (const gate of gates.items) await approve(engine, gate.id, 'Sample: the terms allow it');
    return step();
  });
}

async function makeDataset(
  engine: EngineClient,
  project_id: string,
  line_id: string,
  name: string,
): Promise<string> {
  const { id: version_id } = await unwrap(
    engine.POST('/api/v1/datasets/versions', { body: { project_id, line_id, name } }),
  );
  const at = { params: { path: { version_id } } };
  const run = await decided(engine, project_id, () =>
    unwrap(
      engine.POST('/api/v1/datasets/versions/{version_id}/pairs', {
        ...at,
        body: {
          model_id: TEACHER,
          per_passage: 10,
          kinds: ['fact'],
          category_ids: [],
          document_ids: [],
          skip_used: true,
        },
      }),
    ),
  );
  await runIsDone(engine, run.id);
  const check = await decided(engine, project_id, () =>
    unwrap(
      engine.POST('/api/v1/datasets/versions/{version_id}/support', {
        ...at,
        body: { again: false },
      }),
    ),
  );
  await runIsDone(engine, check.id);
  await unwrap(
    engine.POST('/api/v1/datasets/versions/{version_id}/split', {
      ...at,
      body: {
        start_over: false,
        preview: false,
        shares: { train: 50, validation: 10, test: 40 },
      },
    }),
  );
  await unwrap(engine.POST('/api/v1/datasets/versions/{version_id}/overlaps/check', at));
  await until(async () => {
    const version = await unwrap(engine.GET('/api/v1/datasets/versions/{version_id}', at));
    return version.overlap?.complete === true;
  });
  // “... procedure 03a” and “... procedure 03b” look alike, so the app asks a person about them.
  await unwrap(
    engine.POST('/api/v1/datasets/versions/{version_id}/copies/dismiss', {
      ...at,
      body: { names: null, comment: 'Sample: these are questions about two procedures' },
    }),
  );
  await unwrap(engine.POST('/api/v1/datasets/versions/{version_id}/freeze', at));
  return version_id;
}

// --- The tests --------------------------------------------------------------------------------------

/** The test part of the dataset, three blind cases, and two cases of an old list. */
async function addTests(engine: EngineClient, line: Line) {
  const path = { params: { path: { line_id: line.id } } };
  const made = await unwrap(
    engine.POST('/api/v1/evaluation/test-sets/from-dataset', {
      body: {
        line_id: line.id,
        name: `${line.name}, test`,
        dataset_version_id: line.datasetId,
        grader_rule: 'all',
        blind_run_limit: 20,
        leave_out_problems: false,
      },
    }),
  );
  const blind = sampleCases(0, 3).map((it) => ({ ...it, slice: BLIND }));
  const imported = sampleCases(2, 0, 2001).map((it) => ({ ...it, slice: IMPORTED }));
  await unwrap(
    engine.POST('/api/v1/evaluation/test-sets/{test_set_id}/versions', {
      params: { path: { test_set_id: made.id } },
      body: {
        base_version: 1,
        reason: 'Sample: blind and imported cases',
        add: [...blind, ...imported],
        update: [],
        remove: [],
        allow: [],
        drop_blind: false,
        clear_system_prompt: false,
        put_in_use: true,
      },
    }),
  );
  // So few cases prove little. How a release is decided is the matter of scenario 6.
  const { current } = await unwrap(
    engine.GET('/api/v1/evaluation/lines/{line_id}/release-rules', path),
  );
  await unwrap(
    engine.PUT('/api/v1/evaluation/lines/{line_id}/release-rules', {
      ...path,
      body: {
        base_version: current.number,
        reason: 'Sample: only a few cases',
        policy: { ...current.policy, floor: 0.1, margin: null, blind: false },
      },
    }),
  );
  const safety = await unwrap(engine.POST('/api/v1/evaluation/lines/{line_id}/safety-set', path));
  return { quality: made.id, safety: safety.id };
}
