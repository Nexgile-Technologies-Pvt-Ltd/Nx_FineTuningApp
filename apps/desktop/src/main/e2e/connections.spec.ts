/// <reference lib="dom" />
/** What a user sees before the app connects, and after a connection broke (DSK-4), with the real screens and engine. */
import { spawn } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { createInterface } from 'node:readline';

import { answerQuestions, appFolder, createFirst, expect, python, test } from './app';
import { Cable } from './cable';

test.describe.configure({ timeout: 90_000 });

let place: string;
test.beforeEach(() => {
  place = mkdtempSync(path.join(tmpdir(), 'nx connections '));
});
test.afterEach(() => rmSync(place, { recursive: true, force: true, maxRetries: 10 }));

test('a download names its address before it connects, and goes on after the connection broke', async ({
  launch,
}) => {
  const program = path.join(appFolder, 'src/main/e2e/model_server.py');
  const models = spawn(python, ['-X', 'utf8', program]);
  models.stderr.resume(); // it complains about each connection that breaks
  try {
    const { value } = await createInterface(models.stdout)[Symbol.asyncIterator]().next();
    const { port, size } = JSON.parse(value as string) as { port: number; size: number };
    const cable = await Cable.to(port);
    const sameApp = {
      dataFolder: path.join(place, 'data'),
      env: {
        NX_ENGINE_COMMAND: JSON.stringify([python, '-X', 'utf8', '-m', 'nx_engine']),
        NX_RENDERER_DIR: path.join(appFolder, 'out', 'renderer'),
        NX_TEST_SECRET_STORE: `file:${path.join(place, 'secrets.json')}`,
      },
    };
    const first = await launch(sameApp);
    const { page } = first;
    await createFirst(page, 'Mine');
    await page.goto('nx-app://app/#/catalogue/import');

    // Nobody has allowed Hugging Face yet. The app names its addresses, and the button says what it does.
    const where = page.getByRole('region', { name: 'Where is the model?' });
    await expect(where.getByText('The app may not connect to Hugging Face yet')).toBeVisible();
    await expect(where).toContainText(
      'you allow these addresses for loading models: huggingface.co',
    );
    await expect(where.getByRole('button', { name: 'Allow and look' })).toBeVisible();

    await page.getByRole('button', { name: 'Add a server' }).click();
    const dialog = page.getByRole('dialog');
    await dialog.getByLabel('Name').fill('Sample models');
    await dialog.getByLabel('Address').fill(`http://127.0.0.1:${cable.port}`);
    await dialog.getByLabel('It is inside our own network').check();
    expect(cable.connections).toBe(0);
    await dialog.getByRole('button', { name: 'Allow and add' }).click();
    await expect(dialog).toBeHidden();
    await where.getByLabel('Place').selectOption({ label: 'Sample models' });
    await where.getByLabel('Model').fill('sample/tiny');
    await where.getByRole('button', { name: 'Look at the model' }).click();

    // The connection breaks after a third, and the app goes on by itself when it is back.
    const third = Math.floor(size / 3);
    const isCut = cable.cutAfter(third);
    await page.getByRole('button', { name: 'Import the model' }).click();
    await isCut;
    const underWay = page.getByRole('region', { name: 'Imports under way' });
    await expect(underWay).toContainText('Loading: tiny');
    const isCutAgain = cable.cutAfter(third);
    await cable.mend();
    await isCutAgain;

    // It stays away until the user has closed the app. The next start goes on where the download was.
    await answerQuestions(first.app, 1);
    await first.app.close();
    const before = cable.bytes;
    await cable.mend();
    const second = await launch(sameApp);
    await expect(second.page.getByRole('link', { name: 'This computer: Mine' })).toBeVisible();
    const lastJob = () =>
      second.page.evaluate(async () => {
        const { body } = await window.nx.api.request({ path: '/api/v1/core/jobs' });
        return JSON.parse(new TextDecoder().decode(body)).items[0].state as string;
      });
    await expect.poll(lastJob, { timeout: 40_000 }).toBe('succeeded');
    expect(cable.bytes - before).toBeLessThan(size / 2);
    await second.page.goto('nx-app://app/#/catalogue');
    await second.page.getByPlaceholder('Search models').fill('tiny');
    await expect(second.page.getByRole('row', { name: /^tiny/ })).toBeVisible();
  } finally {
    models.stdin.end();
  }
});
