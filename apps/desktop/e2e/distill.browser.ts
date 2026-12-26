/**
 * The screens of a distillation with an engine of their own: `distill` and `training` are real, and
 * every other module is a stand-in. engine/nx_engine/modules/distill/tests/lab_server.py starts it.
 */
import { type ChildProcess, spawn } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { expect, type Page, test } from '@playwright/test';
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
  folder = mkdtempSync(join(tmpdir(), 'nx distill é '));
  // `uv run nx e2e` puts the Python of the engine first on the path.
  engine = spawn(
    'python',
    ['-m', 'nx_engine.modules.distill.tests.lab_server', '--data-dir', folder],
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

const questions = (count: number) =>
  Array.from({ length: count }, (_, number) => `Sample question ${number} about a claim?`);

async function addPrompts(page: Page, lines: readonly string[]) {
  await page.getByRole('button', { name: 'Add prompts' }).press('Enter');
  const dialog = page.getByRole('dialog', { name: 'Add prompts' });
  await dialog.locator('input[type="file"]').setInputFiles({
    name: 'Sample questions.txt',
    mimeType: 'text/plain',
    buffer: Buffer.from(lines.join('\n')),
  });
  await dialog.getByRole('button', { name: 'Add prompts' }).press('Enter');
}

test('a teacher, a student, prompts and a budget: plan, one confirmation and the run', async ({
  page,
}) => {
  await page.goto(`${url}/distill?${LINE}`);
  await page.getByRole('button', { name: 'Start a distillation' }).press('Enter');

  // Both ways to a small model are on the same screen.
  const ways = page.getByRole('navigation', { name: 'What the model learns from' });
  await expect(ways.getByRole('link', { name: 'Tune on my answers' })).toBeVisible();
  await expect(ways.getByRole('link', { name: 'Learn from a teacher' })).toHaveAttribute(
    'aria-current',
    'page',
  );

  // A model with unknown terms cannot be the teacher, and the reason is there.
  const teachers = page.getByRole('group', { name: 'Teacher' });
  await expect(teachers.getByLabel('Sample Unknown Terms 7B')).toBeDisabled();
  await expect(
    teachers.getByText('The terms of Sample Unknown Terms 7B are unknown.'),
  ).toBeVisible();

  // Prompts from a file. One repeats.
  await addPrompts(page, [...questions(400), ...questions(1)]);
  await expect(page.getByText('400 prompts. 1 left out: 1 repeated.')).toBeVisible();

  // The budget covers a part of them, and the plan offers the ways out.
  await teachers.getByLabel('Sample Locked Teacher').press('Space');
  await page.getByLabel('Budget', { exact: true }).fill('7');
  await page.getByLabel('Budget', { exact: true }).press('Enter');
  await expect(page.getByRole('heading', { name: 'Plan', exact: true })).toBeFocused();
  await expect(page.getByText(/covers 97 of 400 prompts and the training/)).toBeVisible();
  await page.getByRole('button', { name: 'Use a sample of 97' }).press('Enter');
  await expect(page.getByText(/^97 prompts are few/)).toBeVisible();
  await expect(page.getByText('$1.39 to $17.21')).toBeVisible();
  await page.getByRole('button', { name: 'Show the run file' }).press('Enter');
  await expect(page.getByText('schema: nx.run/v1')).toBeVisible();
  await page.keyboard.press('Escape');

  await page.getByRole('button', { name: 'Start the distillation' }).press('Enter');
  await expect(
    page.getByRole('heading', { name: 'Distillation: Sample Open Student 4B' }),
  ).toBeVisible();

  // Both models were tested first. The teacher is clearly better, so the run goes on by itself.
  await expect(
    page.getByText('The teacher is clearly better than the untuned student.'),
  ).toBeVisible();
  await expect(page.getByRole('grid', { name: 'Test of both models' })).toBeVisible();

  await page.getByRole('button', { name: 'Cancel', exact: true }).press('Enter');
  await page.getByRole('button', { name: 'Cancel the distillation' }).press('Enter');
  await expect(page.getByText('Somebody cancelled it.')).toBeVisible();
  await page.getByRole('link', { name: 'Distillation', exact: true }).last().press('Enter');
  await expect(page.getByRole('grid', { name: 'Distillations' })).toBeVisible();
});

test('a test that says no: a person overrules it, with a name, a reason and a last day', async ({
  page,
}) => {
  await page.goto(`${url}/distill/new?${LINE}`);
  await addPrompts(page, questions(200));
  await expect(page.getByText('200 prompts. Nothing was left out.')).toBeVisible();
  await page.getByLabel('Budget', { exact: true }).fill('25');
  await page.locator('summary', { hasText: 'Settings' }).press('Enter');
  await page.getByLabel('Smallest gap').fill('60');
  await page.getByRole('button', { name: 'Show the plan' }).press('Enter');
  await page.getByRole('button', { name: 'Start the distillation' }).press('Enter');

  await expect(page.getByText('The teacher is not better enough to learn from.')).toBeVisible();
  await expect(page.getByText(/passed 375 of 400 test cases .* passed 266 of 400/)).toBeVisible();
  await page.getByRole('button', { name: 'Overrule this' }).press('Enter');
  const dialog = page.getByRole('dialog', { name: 'Overrule the test' });
  await dialog.getByLabel('Who answers for this').fill('Sample Person');
  await dialog.getByLabel('Main reason').selectOption('privacy');
  await dialog.getByLabel('Why it is worth it').fill('Sample: the data has to stay here.');
  await dialog.getByRole('button', { name: 'Overrule the test' }).press('Enter');
  await expect(page.getByText(/Sample Person overruled this test, until/)).toBeVisible();
  await expect(page.locator('li', { hasText: 'Test both models' })).toContainText('Done');
  await expect(page.getByRole('heading', { name: 'Answers of the teacher' })).toBeVisible();
});

test('from the first question to the training, with rows of experts and a pause', async ({
  page,
}) => {
  await page.goto(`${url}/distill/new?${LINE}`);
  await addPrompts(page, questions(400));
  await expect(page.getByText('400 prompts. Nothing was left out.')).toBeVisible();
  await page
    .getByLabel('Rows of experts')
    .selectOption({ label: 'Sample: Answers of experts, version 1, 40 rows' });
  await page.getByLabel('Weight of an expert row').fill('3');
  await page.getByLabel('Budget', { exact: true }).fill('25');
  await page.getByRole('button', { name: 'Show the plan' }).press('Enter');
  await expect(page.getByText(/40 rows of experts .* each of them counts 3 times/)).toBeVisible();
  await page.getByRole('button', { name: 'Start the distillation' }).press('Enter');

  // The answers that have arrived stay, and the rest follows.
  await page.getByRole('button', { name: 'Pause' }).press('Enter');
  await expect(page.getByText('Somebody paused it.')).toBeVisible({ timeout: 15_000 });
  await page.getByRole('button', { name: 'Go on', exact: true }).press('Enter');

  // The sample teacher refuses every ninth question, and its answers become too long.
  const counts = page.getByRole('grid', { name: 'What became of the answers' });
  const count = (name: string) => counts.getByRole('row', { name }).getByRole('gridcell').nth(1);
  await expect(count('Refused')).toHaveText('44', { timeout: 30_000 });
  await expect(count('Kept')).toHaveText('284', { timeout: 30_000 });
  await expect(count('Too long')).toHaveText('72');
  await expect(count('Together')).toHaveText('400');
  await expect(page.getByText(/The answers become longer: from/)).toBeVisible();
  await expect(
    page.getByText('284 rows of the teacher, and 40 rows of experts that stand there 120 times'),
  ).toBeVisible({ timeout: 30_000 });
  await expect(page.locator('li', { hasText: 'Check the answers' })).toContainText('Done');

  await page.getByRole('button', { name: 'Show: Refused' }).press('Enter');
  const panel = page.getByRole('dialog', { name: 'Left out: refused' });
  await expect(panel.getByText("I'm sorry, but I can't help with that.").first()).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(panel).toBeHidden();

  await page.getByRole('button', { name: 'Show these prompts' }).press('Enter');
  const file = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Save as a file' }).press('Enter');
  expect((await file).suggestedFilename()).toBe('prompts-without-answer.jsonl');
});

test('to the end: four models on the same test, and what the teacher cost', async ({ page }) => {
  test.setTimeout(100_000);
  await page.goto(`${url}/distill/new?${LINE}`);
  await addPrompts(page, questions(250));
  await expect(page.getByText('250 prompts. Nothing was left out.')).toBeVisible();
  await page
    .getByLabel('Compare with an ordinary fine-tune')
    .selectOption({ label: 'Yes, on Sample: Answers of experts, version 1, 40 rows' });
  await page.getByLabel('Budget', { exact: true }).fill('25');
  await page.getByRole('button', { name: 'Show the plan' }).press('Enter');
  await expect(page.getByText(/without a teacher too, on 40 answers/)).toBeVisible();
  await page.getByRole('button', { name: 'Start the distillation' }).press('Enter');

  // Two trainings by the sample worker and four tests, one after the other.
  const step = page.locator('li', { hasText: 'The student is tested and compared' });
  await expect(step).toContainText('Done', { timeout: 80_000 });
  await expect(
    page.getByText('The student closed 55% of the gap to Sample Open Teacher 30B', {
      exact: true,
    }),
  ).toBeVisible();
  const four = page.getByRole('grid', { name: 'The four models on the same test' });
  await expect(four.getByRole('row', { name: /^Ordinary fine-tune/ })).toContainText(
    '287 of 400 (71.8%)',
  );
  await expect(four.getByRole('row', { name: /^Teacher/ })).toContainText('Clearly worse');
  const categories = page.getByRole('grid', { name: 'The four models by category' });
  await expect(categories.getByRole('row').nth(1)).toContainText('Travel');
  await expect(categories.getByRole('row').nth(1)).toContainText('Worse than before');
  await expect(page.getByRole('grid', { name: 'Cost of the teacher' })).toContainText(
    'Writing the training data',
  );
});

test('two teachers, each for its own category: plan, test, answers and report', async ({
  page,
}) => {
  test.setTimeout(100_000);
  await page.goto(`${url}/distill/new?${LINE}`);
  await expect(page.getByRole('button', { name: 'Add prompts' })).toBeVisible();
  await page.getByRole('button', { name: 'Add prompts' }).press('Enter');
  const dialog = page.getByRole('dialog', { name: 'Add prompts' });
  const lines = questions(200).map((it, number) =>
    number < 120
      ? `Travel,${it}`
      : number < 125
        ? // Nearly the same as five questions about travel, so the teachers can contradict each other.
          `Motor,Sample question ${number - 120} about one claim?`
        : `Motor,${it}`,
  );
  await dialog.locator('input[type="file"]').setInputFiles({
    name: 'Sample questions.csv',
    mimeType: 'text/csv',
    buffer: Buffer.from(['category,prompt', ...lines].join('\n')),
  });
  await dialog.getByRole('button', { name: 'Add prompts' }).press('Enter');
  await expect(page.getByText('200 prompts. Nothing was left out.')).toBeVisible();

  await page.getByText('Other teachers for single categories').press('Enter');
  await page.getByLabel('Teacher for Motor').selectOption({ label: 'Sample Locked Teacher' });
  await page.getByLabel('Budget', { exact: true }).fill('25');
  await page.getByRole('button', { name: 'Show the plan' }).press('Enter');
  const plan = page.getByRole('grid', { name: 'Teachers' });
  await expect(plan.getByRole('row', { name: /^Sample Open Teacher 30B/ })).toContainText(
    'Everything else',
  );
  await expect(plan.getByRole('row', { name: /^Sample Locked Teacher/ })).toContainText('“Motor”');
  await page.getByRole('button', { name: 'Start the distillation' }).press('Enter');

  const step = page.locator('li', { hasText: 'The student is tested and compared' });
  await expect(step).toContainText('Done', { timeout: 80_000 });

  // Both answered the whole test set, and each counts only in its own category: 190 and 194 cases.
  await expect(
    page.getByText('Together, the teachers are clearly better than the untuned student.'),
  ).toBeVisible();
  await expect(page.getByText(/Together they passed 384 of 400/)).toBeVisible();
  const motor = page.getByRole('region', { name: 'Sample Locked Teacher' });
  const travel = page.getByRole('region', { name: 'Sample Open Teacher 30B' });
  await expect(motor.getByRole('row', { name: /^Motor/ })).toContainText('194 of 200 (97%)');
  await expect(motor.getByRole('row', { name: /^Motor/ })).toContainText('71 of 80');
  await expect(travel.getByRole('row', { name: /^Travel/ })).toContainText('190 of 200 (95%)');
  await expect(travel.getByRole('row', { name: /^Travel/ })).toContainText('107 of 120');

  // Both teachers got nearly the same five questions, and their days are not the same.
  await expect(
    page.getByText('3 pairs of answers from two teachers may contradict each other'),
  ).toBeVisible();
  await page.getByRole('button', { name: 'Show these answers' }).press('Enter');
  const pairs = page.getByRole('dialog', { name: 'Answers that may contradict each other' });
  await expect(pairs.getByText('Sample question 3 about a claim?')).toBeVisible();
  await expect(pairs.getByText('Sample question 3 about one claim?')).toBeVisible();
});
