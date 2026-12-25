/**
 * The training screens with an engine of their own: the fake worker writes the events, and every
 * other module is a stand-in. engine/nx_engine/modules/training/tests/lab_server.py starts it.
 */
import { type ChildProcess, spawn } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { expect, test } from '@playwright/test';
import { createServer as createWebServer, type ViteDevServer } from 'vite';

const ENGINE = resolve(import.meta.dirname, '../../../engine');
const LINE =
  'project=01900000-0000-7000-8000-000000000001&line=01900000-0000-7000-8000-000000000011';

let engine: ChildProcess;
let web: ViteDevServer;
let folder: string;
let url: string;

async function freePort(): Promise<number> {
  const probe = createServer();
  await new Promise<void>((ready) => probe.listen(0, '127.0.0.1', ready));
  const address = probe.address();
  await new Promise((closed) => probe.close(closed));
  if (address === null || typeof address === 'string') throw new Error('no port');
  return address.port;
}

test.beforeAll(async () => {
  folder = mkdtempSync(join(tmpdir(), 'nx training é '));
  // `uv run nx e2e` puts the Python of the engine first on the path.
  engine = spawn(
    'python',
    ['-m', 'nx_engine.modules.training.tests.lab_server', '--data-dir', folder],
    { cwd: ENGINE, stdio: ['pipe', 'pipe', 'inherit'] },
  );
  const token = 'only-for-this-test-0123456789abcdef';
  engine.stdin?.write(`${JSON.stringify({ protocol: 1, token })}\n`);
  if (!engine.stdout) throw new Error('the engine has no output');
  let port = 0;
  for await (const line of createInterface({ input: engine.stdout })) {
    const message = JSON.parse(line) as { event: string; port?: number; detail?: string };
    if (message.event !== 'ready') throw new Error(message.detail ?? line);
    port = message.port ?? 0;
    break;
  }
  const webPort = await freePort();
  web = await createWebServer({
    configFile: resolve(import.meta.dirname, '../vite.web.config.ts'),
    cacheDir: join(folder, 'vite'),
    logLevel: 'error',
    server: {
      port: webPort,
      proxy: {
        '/api': {
          target: `http://127.0.0.1:${port}`,
          headers: { Authorization: `Bearer ${token}` },
        },
      },
    },
  });
  await web.listen();
  url = `http://127.0.0.1:${webPort}/#`;
});

test.afterAll(async () => {
  await web?.close();
  if (engine) {
    engine.stdin?.end(); // asks for a clean stop
    await new Promise((ended) =>
      engine.exitCode === null ? engine.once('exit', ended) : ended(0),
    );
  }
  rmSync(folder, { recursive: true, force: true, maxRetries: 5 });
});

test('three candidates: plan, one confirmation, live values and the comparison', async ({
  page,
}) => {
  await page.goto(`${url}/training?${LINE}`);
  await page.getByRole('button', { name: 'New training' }).first().press('Enter');
  await expect(page.getByText('3 chosen')).toBeVisible();
  await page.getByLabel('Name', { exact: true }).fill('Sample launch');
  await page.getByRole('button', { name: 'Show the plan' }).press('Enter');
  await expect(page.getByText(/3 candidates on .*, one after the other/)).toBeVisible();
  await expect(page.getByText('8.4 GB of 20.5 GB').first()).toBeVisible();
  await page.getByRole('button', { name: 'Start 3 runs' }).press('Enter');

  // Live, one after the other.
  await expect(page.getByRole('heading', { name: 'Sample launch', exact: true })).toBeVisible();
  await expect(page.getByText(/number 1 in the queue/)).toBeVisible();
  await page.getByRole('link', { name: 'Open Sample Tiny Student' }).press('Enter');
  await expect(page.getByRole('heading', { name: /Sample launch: Sample Tiny/ })).toBeVisible();
  const tiny = page.url();
  await expect(page.getByText(/The validation loss was lowest at step 42/)).toBeVisible({
    timeout: 30_000,
  });
  await expect(page.getByText('Checked at step 42: loss 0.7235, the lowest so far.')).toBeVisible();
  await page.getByRole('tab', { name: 'Run file' }).press('Enter');
  await expect(page.getByText('schema: nx.run/v1')).toBeVisible();

  // A fork goes on from the best checkpoint of this run, with another learning rate.
  await page.getByRole('button', { name: 'Fork run' }).press('Enter');
  await expect(page.getByLabel('Go on from')).toContainText('Step 42, validation loss 0.7235');
  await page.getByLabel('Learning rate', { exact: true }).fill('1e-4');
  await page.getByRole('button', { name: 'Start the fork' }).press('Enter');
  await expect(page.getByText('Goes on from step 42 of an earlier run')).toBeVisible();
  await expect(page.getByText('from 2e-4 to 1e-4')).toBeVisible();
  await expect(page.getByText(/^Went on from step 42 on/)).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText(/^Checked at step 42: loss .*, the lowest so far\.$/)).toBeVisible();
  await page.getByRole('link', { name: 'an earlier run' }).press('Enter');

  // One failed, and the others went on.
  await page.getByRole('link', { name: 'All candidates' }).press('Enter');
  const table = page
    .getByRole('grid', { name: 'Candidates' })
    .or(page.getByRole('table', { name: 'Candidates' }));
  await expect(table).toBeVisible({ timeout: 15_000 });
  await expect(table.getByText('Done')).toHaveCount(2);
  await expect(table.getByText('Failed')).toHaveCount(1);
  await expect(
    table.getByText('Sample: The GPU ran out of memory in the first step.'),
  ).toBeVisible();

  // The adapter of a finished run learns from preferences next.
  await page.goto(tiny);
  await page.getByRole('button', { name: 'Learn from preferences' }).press('Enter');
  await expect(page.getByRole('link', { name: /Sample launch: Sample Tiny/ })).toBeVisible();
  await expect(page.getByLabel('Preference pairs')).toContainText('Sample: Claims preferences');
  await page.getByRole('button', { name: 'Show the plan' }).press('Enter');
  await page.getByRole('button', { name: 'Start 1 run' }).press('Enter');
  await page.getByRole('link', { name: 'Open Sample Tiny Student' }).press('Enter');
  await expect(page.getByText('Goes on from the adapter of an earlier run')).toBeVisible();
});

test('a search: ranges, limits, all trials, and a launch with the best settings', async ({
  page,
}) => {
  await page.goto(`${url}/training?${LINE}`);
  await page.getByRole('button', { name: 'Search for good settings' }).press('Enter');
  await page.getByLabel('Name', { exact: true }).fill('Sample search');
  await page.getByLabel('Base model').selectOption({ label: 'Sample Tiny Student' });
  await expect(page.getByLabel('Learning rate from')).toHaveValue('0.00004');
  await page.getByLabel('Rank', { exact: true }).press('Space');
  await page.getByLabel('Most money').fill('12');
  await page.getByLabel('Most trials').fill('3');
  await page.getByRole('button', { name: 'Show the plan' }).press('Enter');
  // The made-up price is 2 dollars for the hour that a run takes at most.
  await expect(page.getByText('6 h of working time, because then the money')).toBeVisible();
  await page.getByRole('button', { name: 'Start the search' }).press('Enter');
  await expect(page.getByText('All 3 trials are done.')).toBeVisible({ timeout: 30_000 });
  const table = page
    .getByRole('grid', { name: 'Trials' })
    .or(page.getByRole('table', { name: 'Trials' }));
  await expect(table.getByText('Done')).toHaveCount(3);
  await expect(table.getByText('Best')).toHaveCount(1);
  await page.getByRole('button', { name: 'Launch with these settings' }).press('Enter');
  await expect(page.getByRole('link', { name: /^Sample search, trial/ })).toBeVisible();
  await expect(page.getByText('1 chosen')).toBeVisible();
});

test('the methods: each says when to use it, and a plan for all weights or pairs alone', async ({
  page,
}) => {
  await page.goto(`${url}/training/new?${LINE}`);
  const answers = page.getByRole('radio', { name: 'Learn from answers (SFT)' });
  await expect(answers).toBeChecked();
  await expect(page.getByRole('radio', { name: 'Continue the pretraining' })).toBeDisabled();
  await expect(page.getByText(/Does not fit: .* has no plain text/)).toBeVisible();

  // All weights: only 16 bits, and the plan has an estimate for it.
  await page.getByRole('radio', { name: 'All weights (full tuning)' }).check();
  await expect(page.getByRole('radio', { name: '4 bits (Full tuning)' })).toBeDisabled();
  await page.getByLabel('Name', { exact: true }).fill('Sample full tuning');
  await page.getByRole('button', { name: 'Show the plan' }).press('Enter');
  await expect(page.getByRole('heading', { name: 'Plan', exact: true })).toBeVisible();
  await expect(page.getByText('Optimiser').first()).toBeAttached();

  // Pairs alone: DPO needs a first part, and ORPO does not.
  await page.getByRole('radio', { name: 'An adapter (LoRA)' }).check();
  await page.getByLabel('Dataset version').selectOption('none');
  await page.getByLabel('Preference pairs').selectOption({ index: 1 }); // after “Leave it out”
  const orpo = page.getByRole('radio', {
    name: 'Learn answers and preferences together (ORPO), experimental',
  });
  await expect(orpo).toBeChecked();
  await expect(page.getByText(/without a first part/)).toBeVisible();
  await page.getByRole('button', { name: 'Show the new plan' }).press('Enter');
  await expect(page.getByText(/Sample Tiny Student/).first()).toBeVisible();
});

test('simulated tools: a file of tools, refused with a key in it, and shown without one', async ({
  page,
}) => {
  await page.goto(`${url}/training?${LINE}`);
  await page.getByRole('button', { name: 'Simulated tools' }).press('Enter');
  await expect(page.getByText('This model line has no simulated tools yet')).toBeVisible();
  await page.getByLabel('Name', { exact: true }).fill('Sample: claims tools');
  await page.getByLabel(/^Dataset version with recorded/).selectOption('');
  // Made-up tools. The key is made up too, in the shape of one.
  const tools = (description: string) =>
    JSON.stringify({
      schema: 'nx.tools/v1',
      tools: [
        {
          name: 'find_policy',
          description,
          parameters: {
            type: 'object',
            properties: { policy_id: { type: 'string' } },
            required: ['policy_id'],
          },
          answers: [
            { when: { policy_id: 'P-1' }, result: { holder: 'Sample Holder 1' } },
            { when: { policy_id: 'P-9' }, result: { holder: 'Sample Holder 9' }, test_only: true },
          ],
        },
      ],
    });
  const file = page.getByLabel(/^Your own tools/);
  await file.fill(tools(`Finds a policy. Use the key sk-${'a1b2c3d4'.repeat(4)}.`));
  await page.getByRole('button', { name: 'Make the simulated tools' }).press('Enter');
  await expect(page.getByText(/looks like a password or a key/)).toBeVisible();
  await file.fill(tools('Finds a made-up policy by its number.'));
  await page.getByRole('button', { name: 'Make the simulated tools' }).press('Enter');
  await expect(page.getByText('The tools were simulated')).toBeVisible();
  const table = page.getByRole('grid', { name: 'Tools of “Sample: claims tools”' });
  await expect(table.getByText('policy_id (needed)')).toBeVisible();
  await expect(table.getByText('An error')).toBeVisible();
  await expect(page.getByRole('grid', { name: /Earlier simulated tools/ })).toContainText(
    'Sample: claims tools',
  );
});
