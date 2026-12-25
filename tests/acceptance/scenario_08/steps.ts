/** What the tests of scenario 8 need: to train and test in the app, and to act on the other computer. */
import { execFile } from 'node:child_process';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import type { EngineClient, Schemas } from '../../../packages/api-client/src/index';
import { approve, type Line, until } from '../scenario_05/own-engine';
import { unwrap } from '../support/app';

const run = promisify(execFile);
const SCRIPT = fileURLToPath(new URL('other_computer.py', import.meta.url));
/** Any Python will do for the other computer. This one also has pyarrow, to read Parquet files. */
const PYTHON = process.env.NX_PYTHON ?? 'python';

/** The environments with the servers. They are not part of the app, so a person installs them. */
export const VLLM = process.env.NX_VLLM ?? '';
export const MLX = process.env.NX_MLX ?? '';

/**
 * How well the answers of the other server have to match (proposed). The app serves 8-bit weights on
 * a computer without a GPU, and vLLM calculates with 16 or 32 bits. docs/decisions/E15.6.md measured
 * what that does to the most likely words: it can turn a close choice, and nothing else.
 */
export const SAME_ANSWERS = 0.95;

// --- in the app --------------------------------------------------------------

export async function installPacks(engine: EngineClient): Promise<string[]> {
  const trainer = process.platform === 'darwin' ? 'trainer_mlx' : 'trainer';
  const versions: string[] = [];
  for (const kind of [trainer, 'model_server'] as const) {
    const path = { params: { path: { kind } } };
    const look = async () => {
      const { items } = await unwrap(engine.GET('/api/v1/compute/packs'));
      const pack = items.find((it) => it.kind === kind);
      if (pack?.reason) throw new Error(`${pack.name}: ${pack.reason}`);
      return pack;
    };
    if ((await look())?.state !== 'ready') {
      await unwrap(engine.POST('/api/v1/compute/packs/{kind}/install', path));
      // Two loads of the internet's size. `until` waits two minutes for each of its parts.
      for (let patience = 5; patience > 0; patience--) {
        const ready = await until(async () => (await look())?.state === 'ready').then(
          () => true,
          (problem) => {
            if (patience === 1 || !String(problem).includes('two minutes')) throw problem;
            return false;
          },
        );
        if (ready) break;
      }
    }
    versions.push(`${kind} ${(await look())?.newest_version}`);
  }
  return versions;
}

/** Brings a model into the catalogue as the import page does, and returns its ID. */
export async function bringModel(
  engine: EngineClient,
  source: Partial<Schemas['ImportIn']>,
): Promise<string> {
  const body = source as Schemas['ImportIn'];
  const found = await unwrap(
    engine.POST('/api/v1/catalogue/import/look', { body: { ...body, allow: true } }),
  );
  // The commit that the look has found. A folder has none.
  const revision = source.repository ? found.revision : null;
  await unwrap(engine.POST('/api/v1/catalogue/import', { body: { ...body, revision } }));
  await until(async () => {
    const { items } = await unwrap(
      engine.GET('/api/v1/catalogue/models', { params: { query: { text: found.name } } }),
    );
    return items.some((it) => it.id === found.model_id && it.files === 'here');
  });
  return found.model_id;
}

const KINDS = [
  { thing: 'train ride', kind: 'travel' },
  { thing: 'lunch with a customer', kind: 'meals' },
  { thing: 'laptop bag', kind: 'equipment' },
  { thing: 'hotel night', kind: 'travel' },
] as const;

/** Towns of the training. The tiny model learns letters, not words, and stumbles over a new one. */
const TOWNS = ['Aville', 'Beton', 'Cedarby', 'Dorfheim', 'Eastport', 'Fallow', 'Greenham'];

/** Made-up test cases, worded like the rows of the training. The last ones are blind. */
export function sampleCases(open: number, blind: number) {
  return Array.from({ length: open + blind }, (_, index) => {
    const { thing, kind } = KINDS[index % KINDS.length] as (typeof KINDS)[number];
    return {
      question: `SAMPLE claim ${1001 + index}: one ${thing} in ${TOWNS[index % TOWNS.length]} for ${20 + 3 * index} euros. Which kind is it?`,
      reference: kind,
      slice: kind,
      critical: index < 3,
      blind: index >= open,
      history: [],
      passages: [],
      importance: 'normal' as const,
    };
  });
}

/** Trains one more version of the line on this computer, for real, and returns its ID. */
export async function trainOn(engine: EngineClient, line: Line, model_id: string): Promise<string> {
  const query = { project_id: line.projectId, line_id: line.id };
  const options = () => unwrap(engine.GET('/api/v1/training/options', { params: { query } }));
  await options().catch(async (problem) => {
    // Before the first run, a person has to approve the dataset.
    if (problem.code !== 'registry.gate_open') throw problem;
    const open = { project_id: line.projectId, state: ['open' as const] };
    const gates = await unwrap(engine.GET('/api/v1/registry/gates', { params: { query: open } }));
    for (const gate of gates.items) {
      await approve(engine, gate.id, 'Sample: I have read 20 of the rows');
    }
  });
  const settings = {
    epochs: 2,
    learning_rate: 0.01, // A model of random weights has to learn everything, and quickly.
    batch_size: 8,
    gradient_accumulation: 1,
    max_length: 160,
    gradient_checkpointing: false,
  };
  const choices = {
    ...query,
    name: line.name,
    candidates: [{ model_id }],
    stages: [{ method: 'sft', dataset_version_id: line.datasetId, settings }],
  } as unknown as Schemas['LaunchChoices'];
  const plan = await unwrap(engine.POST('/api/v1/training/plan', { body: choices }));
  if (plan.blocked) throw new Error(plan.blocked.detail);
  const known = await versionsOf(engine, line);
  const launch = await unwrap(
    engine.POST('/api/v1/training/launches', {
      body: {
        choices,
        confirmed: plan.candidates.flatMap((it) => it.digest ?? []),
        confirmed_unusual: plan.candidates.flatMap((it) => it.unusual.map((one) => one.field)),
      },
    }),
  );
  const run_id = launch.runs[0]?.id ?? '';
  await until(async () => {
    const path = { params: { path: { run_id } } };
    const { state } = await unwrap(engine.GET('/api/v1/training/runs/{run_id}', path));
    if (state === 'failed') throw new Error('The training failed.');
    return state === 'succeeded';
  });
  return newVersion(engine, line, known);
}

/** Waits for a version of the line that is not one of these, and returns its ID. */
export async function newVersion(
  engine: EngineClient,
  line: Line,
  known: readonly string[],
): Promise<string> {
  let version: string | undefined;
  await until(async () => {
    version = (await versionsOf(engine, line)).find((id) => !known.includes(id));
    return version !== undefined;
  });
  return version ?? '';
}

/** The IDs of the versions of a line. */
export async function versionsOf(engine: EngineClient, line: Line): Promise<string[]> {
  const query = { line_id: line.id };
  const { items } = await unwrap(engine.GET('/api/v1/registry/versions', { params: { query } }));
  return items.map((it) => it.id);
}

/** What the app itself was answered in a test run, by the ID of the case. */
export async function answersInApp(
  engine: EngineClient,
  run_id: string,
): Promise<Map<string, string>> {
  const answers = new Map<string, string>();
  let cursor: string | undefined;
  do {
    const page = await unwrap(
      engine.GET('/api/v1/evaluation/runs/{run_id}/cases', {
        params: { path: { run_id }, query: { limit: 100, cursor } },
      }),
    );
    for (const { case_id } of page.items) {
      const path = { params: { path: { run_id, case_id } } };
      const one = await unwrap(
        engine.GET('/api/v1/evaluation/runs/{run_id}/cases/{case_id}', path),
      );
      answers.set(case_id, one.sides[0]?.answers[0]?.text ?? '');
    }
    cursor = page.next_cursor ?? undefined;
  } while (cursor);
  return answers;
}

// --- on the other computer ---------------------------------------------------

export interface Asked {
  /** The command of the guide, as it was started. */
  command: string;
  /** What the base model says without the adapter. Null where the server does not offer it. */
  base_alone: string | null;
  answers: Map<string, string>;
}

/** Runs `other_computer.py` and returns what it says. It fails with the reason of the script. */
export async function there(words: string[], env: Record<string, string> = {}): Promise<unknown> {
  const { stdout } = await run(PYTHON, ['-I', SCRIPT, ...words], {
    env: { PATH: process.env.PATH, ...env },
    maxBuffer: 64 * 1024 * 1024,
  }).catch((problem) => {
    throw new Error(problem.stderr || problem.message);
  });
  return JSON.parse(stdout.trim().split('\n').at(-1) ?? '');
}

/** Starts the server that the guide in this folder names, and asks it every open test question. */
export async function askThere(
  folder: string,
  environment: string,
  more: string[] = [],
  env: Record<string, string> = {},
): Promise<Asked> {
  const place = await mkdtemp(path.join(tmpdir(), 'nx-answers-'));
  const file = path.join(place, 'answers.json');
  const said = (await there(['ask', folder, environment, file, ...more], env)) as Asked;
  const answers = JSON.parse(await readFile(file, 'utf8')) as { id: string; answer: string }[];
  await rm(place, { recursive: true });
  return { ...said, answers: new Map(answers.map((it) => [it.id, it.answer])) };
}

/** What vLLM needs besides the command of the guide on a computer without an NVIDIA GPU. */
export async function withoutGpu(): Promise<{ more: string[]; env: Record<string, string> }> {
  const hasGpu = await run('nvidia-smi', ['-L']).then(
    ({ stdout }) => stdout.includes('GPU'),
    () => false,
  );
  // Its processor version compiles its helpers at the first start. For bfloat16 that did not end
  // within minutes, and for float32 it takes seconds (docs/decisions/E22.8.md).
  return hasGpu
    ? { more: [], env: {} }
    : { more: ['--dtype', 'float32'], env: { VLLM_CPU_KVCACHE_SPACE: '1' } };
}

export function shareOfSame(app: Map<string, string>, other: Map<string, string>): number {
  const same = [...app].filter(([id, text]) => other.get(id) === text);
  return same.length / app.size;
}

/**
 * Copies files onto a stick with the file system FAT32 and back, into a new folder. It is a real
 * one, inside a file. Returns false where the tools for it (mtools) are not installed.
 */
export async function throughUsbStick(source: string, target: string): Promise<boolean> {
  const place = await mkdtemp(path.join(tmpdir(), 'nx-usb-'));
  const stick = path.join(place, 'stick.img');
  try {
    // 33 MB is close to the least for FAT32.
    await run('mformat', ['-i', stick, '-C', '-F', '-T', '131072', '::']);
  } catch {
    return false;
  }
  await run('mcopy', ['-i', stick, '-s', '-Q', source, '::copied']);
  await run('mcopy', ['-i', stick, '-s', '-n', '::copied', target]);
  await rm(place, { recursive: true });
  return true;
}
