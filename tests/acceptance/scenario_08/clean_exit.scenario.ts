/**
 * Scenario 8: the clean exit. A person takes a version out of the app with its data, its tests and
 * its settings, and the model answers on a server that has nothing of our app (#211).
 *
 * The training, the model server of the app, the export and the other server are the real ones. Only
 * the model is tiny and made up. README.md in this folder says what to install for the other server.
 */
import { copyFile, mkdtemp, readFile, stat, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import type { EngineClient } from '../../../packages/api-client/src/index';
import { type Line, makeLine, testVersion } from '../scenario_05/own-engine';
import { expect, unwrap } from '../support/app';
import { type OwnEngine, withEngine } from '../support/own-engine';
import type { Page, Response } from '../support/playwright.mjs';
import {
  answersInApp,
  askThere,
  bringModel,
  installPacks,
  MLX,
  newVersion,
  SAME_ANSWERS,
  sampleCases,
  shareOfSame,
  there,
  throughUsbStick,
  trainOn,
  VLLM,
  versionsOf,
  withoutGpu,
} from './steps';

const test = withEngine(new URL('engine.py', import.meta.url), {
  model: 'tiny, with made-up weights and made-up data. It says nothing about a real one',
  'the other computer': 'another folder, Python and home on this one, with nothing of the app',
});
test.describe.configure({ mode: 'serial', timeout: 12 * 60_000 });

const WINDOW = process.env.NX_E2E_WINDOW === '1';
const LICENCE = fileURLToPath(
  new URL(
    '../../../engine/nx_engine/modules/catalogue/tests/licence_texts/apache-2.0.txt',
    import.meta.url,
  ),
);
const OPEN_CASES = 60;
const BLIND_CASES = 12;

let place: string;
let line: Line;
let testSet: string;
/** Trained on a base model that may be passed on. */
let version: string;
/** What the app was answered by that version. */
let inApp: Map<string, string>;
/** The export of it, unpacked on the other computer. */
let unpacked: string;

/** Tests a version in the app, and returns what it answered. */
async function answersOf(engine: EngineClient, version_id: string): Promise<Map<string, string>> {
  const run = await testVersion(engine, version_id, testSet, false);
  const { score } = (
    await unwrap(
      engine.GET('/api/v1/evaluation/runs/{run_id}', { params: { path: { run_id: run } } }),
    )
  ).run;
  // A model that has not learned anything would make every comparison worthless.
  expect(score?.rate).toBeGreaterThan(0.9);
  return answersInApp(engine, run);
}

interface App {
  screens: Page;
  goTo: (path: string) => Promise<void>;
  own: OwnEngine;
}

/** Exports a version on its page as a person does, and returns the path of the ZIP file. */
async function exportOnPage(
  { screens, goTo, own }: App,
  version_id: string,
  { base }: { base: boolean },
): Promise<string> {
  await goTo(`/registry/versions/${version_id}`);
  await screens.getByRole('link', { name: 'Export', exact: true }).click();
  await expect(screens.getByRole('heading', { name: /^Export SAMPLE Claims/ })).toBeVisible();
  const box = screens.getByRole('checkbox', { name: /^The base model, / });
  const refused = screens.getByText(/^The base model, .+ cannot be in the export\./);
  if (base) await box.check();
  else await expect(refused).toBeVisible();
  await expect(base ? refused : box).toHaveCount(0);
  await expect(screens.getByRole('checkbox', { name: '1 dataset' })).toBeChecked();
  await expect(screens.getByRole('checkbox', { name: 'The open test cases' })).toBeChecked();

  const isExport = (it: Response) =>
    it.request().method() === 'POST' && it.url().endsWith('/export');
  // The desktop window asks the engine through its bridge, which a test cannot listen to. And a
  // dialog of the system asks there for the place, which no test can press. So there the page
  // makes its export, and the file is that of the same request once more.
  const prepared = WINDOW ? null : screens.waitForResponse(isExport);
  await screens.getByRole('button', { name: 'Prepare the export' }).click();
  await expect(screens.getByRole('heading', { name: 'The export is ready' })).toBeVisible();
  const same = {
    method: 'POST',
    headers: { authorization: `Bearer ${own.token}`, 'content-type': 'application/json' },
    body: JSON.stringify({ base }),
  };
  const again = `${own.url}/api/v1/registry/versions/${version_id}/export`;
  const { id } = (await (prepared ? await prepared : await fetch(again, same)).json()) as {
    id: string;
  };
  if (!WINDOW) {
    const download = screens.waitForEvent('download');
    await screens.getByRole('button', { name: 'Save the file' }).click();
    expect((await download).url()).toContain(`/api/v1/registry/exports/${id}/file`);
    await expect(screens.getByText('The export is written')).toBeVisible();
  }
  // The engine of this scenario has another address than the screens, and a browser cancels a
  // download that is sent on to somewhere else. So the file itself comes from the engine.
  const file = await fetch(`${own.url}/api/v1/registry/exports/${id}/file`, {
    headers: { authorization: `Bearer ${own.token}` },
  });
  expect(file.status).toBe(200);
  const target = path.join(await mkdtemp(path.join(place, 'export ')), 'export.zip');
  await writeFile(target, new Uint8Array(await file.arrayBuffer()));
  return target;
}

test('a version is trained and tested in the app', async ({ engine, own, evidence }) => {
  place = await mkdtemp(path.join(tmpdir(), 'nx scenario 8 é '));
  evidence.note(`Add-on packs: ${(await installPacks(engine)).join(', ')}`);

  const folder = path.join(place, 'base model');
  await own.order(JSON.stringify(['model', folder, '1']));
  await copyFile(LICENCE, path.join(folder, 'LICENSE'));
  const model = await bringModel(engine, { folder, name: 'SAMPLE Tiny model' });

  line = await makeLine(engine, 'SAMPLE Claims');
  const { id } = await unwrap(
    engine.POST('/api/v1/evaluation/test-sets', {
      body: {
        line_id: line.id,
        name: 'SAMPLE Claims, test',
        cases: sampleCases(OPEN_CASES, BLIND_CASES),
        grader_rule: 'all',
        blind_run_limit: 20,
      },
    }),
  );
  testSet = id;
  version = await trainOn(engine, line, model);
  inApp = await answersOf(engine, version);
  expect(inApp.size).toBe(OPEN_CASES);
});

test('the export holds everything, and every digest matches', async ({
  screens,
  goTo,
  own,
  evidence,
}) => {
  const zip = await exportOnPage({ screens, goTo, own }, version, { base: true });
  unpacked = path.join(place, 'other computer');
  const { files, bytes, names } = (await there(['unpack', zip, unpacked])) as {
    files: number;
    bytes: number;
    names: string[];
  };
  evidence.note(`${files} files, ${bytes} bytes: every SHA-256 is the one in export.json`);
  for (const part of ['adapter/', 'base/', 'datasets/', 'tests/', 'evaluations/', 'settings/']) {
    expect(names.some((name) => name.startsWith(part))).toBe(true);
  }
});

test('datasets and tests can be read with common tools', async ({ evidence }) => {
  // Python's own `json` reads the JSON lines, and pyarrow the Parquet files. The script compares
  // the rows of both.
  const { datasets, tests } = (await there(['read', unpacked])) as {
    datasets: Record<string, { rows: Record<string, number>; parquet: string[] }>;
    tests: Record<string, number>;
  };
  const [dataset] = Object.values(datasets);
  const rows = Object.values(dataset?.rows ?? {}).reduce((sum, count) => sum + count, 0);
  expect(rows).toBe(400); // docs/api/examples/sample-claims.jsonl
  expect(dataset?.parquet).toEqual(Object.keys(dataset?.rows ?? {}).sort());
  // The blind cases stay in the app, and the guide says so.
  expect(Object.values(tests)).toEqual([OPEN_CASES]);
  const guide = await readFile(path.join(unpacked, 'README.md'), 'utf8');
  expect(guide).toContain(`${BLIND_CASES} blind cases`);
  evidence.note(`${rows} rows as JSON lines and as Parquet, ${OPEN_CASES} test cases`);
});

test('the model answers the same on a separate server', async ({ evidence }) => {
  evidence.notRun('needs vLLM on Linux: name its environment in NX_VLLM', !VLLM);
  const { more, env } = await withoutGpu();
  const asked = await askThere(unpacked, VLLM, more, env);
  const same = shareOfSame(inApp, asked.answers);
  evidence.note(`Started with: ${[asked.command, ...more].join(' ')}`);
  evidence.note(`${(same * 100).toFixed(1)}% of ${inApp.size} answers are the same text`);
  expect(same).toBeGreaterThanOrEqual(SAME_ANSWERS);
  // Without the adapter it knows nothing, so the answers come from the training.
  expect(new Set(inApp.values())).not.toContain(asked.base_alone);
});

test('the export survives a USB stick with another file system', async ({ evidence }) => {
  const copied = path.join(place, 'from the stick');
  evidence.notRun(
    'needs mtools, to write to a FAT32 file system',
    !(await throughUsbStick(unpacked, copied)),
  );
  // Unpacked, so that the names of the files have to fit too. The ZIP file is only one of them.
  const { files } = (await there(['check', copied])) as { files: number };
  evidence.note(`${files} files through FAT32: every digest still matches`);
});

test('a base model that may not be passed on comes from its publisher', async ({
  screens,
  goTo,
  engine,
  own,
  evidence,
}) => {
  const folder = path.join(place, 'other base model');
  await own.order(JSON.stringify(['model', folder, '2']));
  const name = 'sample-publisher/tiny';
  const answer = path.join(place, 'hub.json');
  await own.order(JSON.stringify(['hub', folder, name, answer]));
  const hub = JSON.parse(await readFile(answer, 'utf8')) as { url: string; commit: string };
  evidence.standIn('Hugging Face', 'a small server on this computer');
  const address = await unwrap(
    engine.POST('/api/v1/catalogue/addresses', {
      body: { name: 'SAMPLE publisher', url: hub.url, is_internal: true },
    }),
  );
  const model = await bringModel(engine, {
    repository: name,
    address_id: address.id,
    licence_name: 'SAMPLE own terms',
    approved_by: 'Sample Owner',
  });
  const other = await trainOn(engine, line, model);
  const answers = await answersOf(engine, other);

  const zip = await exportOnPage({ screens, goTo, own }, other, { base: false });
  const target = path.join(place, 'without the base');
  const { names } = (await there(['unpack', zip, target])) as { names: string[] };
  expect(names.filter((name) => name.startsWith('base/'))).toEqual([]);
  const guide = await readFile(path.join(target, 'README.md'), 'utf8');
  expect(guide).toContain(`https://huggingface.co/${name}/tree/${hub.commit}`);

  evidence.notRun('needs vLLM on Linux: name its environment in NX_VLLM', !VLLM);
  // Meanwhile the publisher shows a newer version with other weights. Only the commit in the guide
  // still leads to the ones of the training.
  await own.order(JSON.stringify(['hub', path.join(place, 'base model'), name, answer]));
  expect(JSON.parse(await readFile(answer, 'utf8')).commit).not.toBe(hub.commit);
  const { more, env } = await withoutGpu();
  // `HF_ENDPOINT` is how the programs of Hugging Face are told to ask another server.
  const asked = await askThere(target, VLLM, more, { ...env, HF_ENDPOINT: hub.url });
  expect(asked.command).toContain(`${name} --revision ${hub.commit}`);
  const same = shareOfSame(answers, asked.answers);
  evidence.note(`Started with: ${[asked.command, ...more].join(' ')}`);
  evidence.note(`${(same * 100).toFixed(1)}% of ${answers.size} answers are the same text`);
  expect(same).toBeGreaterThanOrEqual(SAME_ANSWERS);
});

test('an adapter from a Mac works as its guide says', async ({
  screens,
  goTo,
  engine,
  own,
  evidence,
}) => {
  evidence.notRun('needs the environment of workers/mlx: name it in NX_MLX', !MLX);
  evidence.standIn('the Mac', 'workers/mlx trains on this computer, without the GPU of a Mac');
  const before = await versionsOf(engine, line);
  await own.order(JSON.stringify(['mac', version, path.join(place, 'base model')]));
  const made = await newVersion(engine, line, before);
  const answers = await answersOf(engine, made);

  const zip = await exportOnPage({ screens, goTo, own }, made, { base: true });
  const target = path.join(place, 'from a Mac');
  await there(['unpack', zip, target]);
  const guide = await readFile(path.join(target, 'README.md'), 'utf8');
  expect(guide).toContain('This adapter was trained with MLX.');
  expect(guide).not.toContain('vllm serve');
  await stat(path.join(target, 'adapter', 'adapters.safetensors'));

  const asked = await askThere(target, MLX);
  const same = shareOfSame(answers, asked.answers);
  evidence.note(`Started with: ${asked.command}`);
  evidence.note(`${(same * 100).toFixed(1)}% of ${answers.size} answers are the same text`);
  expect(same).toBeGreaterThanOrEqual(SAME_ANSWERS);
});
