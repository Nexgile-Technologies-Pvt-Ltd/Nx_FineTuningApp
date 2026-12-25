/**
 * Messages (WS-7), from an empty page to a program that gets a signed message, with the real engine.
 * The program is a small server on this computer, so nothing leaves it.
 */
import { createHmac } from 'node:crypto';
import { createServer, type IncomingMessage } from 'node:http';
import { expect, test } from '@playwright/test';
import { type PathApp, startPathApp } from './path-app';
import { checkScreen } from './wcag';

interface Arrived {
  headers: IncomingMessage['headers'];
  body: string;
}

const arrived: Arrived[] = [];
let status = 204;
let app: PathApp;
const program = createServer((asked, answer) => {
  let body = '';
  asked.on('data', (part) => {
    body += part;
  });
  asked.on('end', () => {
    arrived.push({ headers: asked.headers, body });
    answer.writeHead(status).end();
  });
});

test.beforeAll(async () => {
  app = await startPathApp();
  await new Promise<void>((ready) => program.listen(0, '127.0.0.1', ready));
});

test.afterAll(async () => {
  program.close();
  await app?.stop();
});

test('a channel, a test message, a rule, and a service that breaks', async ({ page }) => {
  test.setTimeout(120_000);
  page.setDefaultTimeout(20_000);
  const address = program.address();
  if (address === null || typeof address === 'string') throw new Error('no port');
  const place = `127.0.0.1:${address.port}`;
  const screen = `${app.url}#/projects/messages`;
  const dialog = page.getByRole('dialog');
  const question = page.getByRole('alertdialog');
  const button = (name: string) => page.getByRole('button', { name, exact: true });
  let key = '';

  await test.step('the engine asks twice before it sends into the own network', async () => {
    await page.goto(app.url);
    await page.getByRole('link', { name: 'Messages', exact: true }).click();
    await expect(page.locator('main h1')).toHaveText('Messages');
    await button('Add a channel').click();
    await dialog.getByRole('radio', { name: 'Your own program' }).check();
    await dialog.getByLabel('Name').fill('Sample program');
    await dialog.getByLabel('Address of the webhook').fill(`http://${place}/in?key=hidden`);
    await dialog.getByRole('button', { name: 'Add the channel' }).click();
    await expect(question.getByRole('heading')).toHaveText(`Send messages to ${place}?`);
    await question.getByRole('button', { name: 'Allow and save' }).click();
    await question.getByRole('button', { name: 'Allow this computer' }).click();
    key = (await page.getByText(/^whsec_/).textContent()) ?? '';
    await button('I have saved it').click();
    await expect(page.getByRole('heading', { name: 'Sample program' })).toBeVisible();
    await expect(page.locator('main')).not.toContainText('hidden');
  });

  await test.step('a test message arrives, and the key fits', async () => {
    await page.getByRole('button', { name: /^Send a test message/ }).click();
    await expect(page.getByText('“Sample program” took the test message.')).toBeVisible();
    await expect(page.getByText('Works', { exact: true })).toBeVisible();
    const [one] = arrived;
    const { 'webhook-id': id, 'webhook-timestamp': at } = one?.headers ?? {};
    const secret = Buffer.from(key.replace('whsec_', ''), 'base64');
    const right = createHmac('sha256', secret).update(`${id}.${at}.${one?.body}`).digest('base64');
    expect(one?.headers['webhook-signature']).toBe(`v1,${right}`);
  });

  await test.step('a rule for one summary a day', async () => {
    await button('Add a rule').click();
    await dialog.getByLabel('Drift').uncheck();
    await dialog.getByRole('radio', { name: 'One summary a day' }).check();
    await dialog.getByLabel('Time zone').selectOption('Europe/Berlin');
    await dialog.getByRole('button', { name: 'Add the rule' }).click();
    await expect(dialog).toHaveCount(0);
    const rules = page.getByRole('region', { name: 'Rules' });
    await expect(rules).toContainText('Approvals, failures, budgets');
    await expect(rules).toContainText('One summary a day at 08:00 (Europe/Berlin)');
  });

  await test.step('a service that breaks is shown here and in the settings', async () => {
    status = 410;
    await page.getByRole('button', { name: /^Send a test message/ }).click();
    await expect(page.getByText('The test message was not sent')).toBeVisible();
    await expect(page.getByText('Not working now', { exact: true })).toBeVisible();
    await page.goto(`${app.url}#/settings`);
    await expect(page.getByText('“Sample program” does not work now.')).toBeVisible();
    await page.getByRole('link', { name: 'Open the messages' }).click();
    await expect(page.locator('main h1')).toHaveText('Messages');
  });

  await test.step('the page meets the rules for everybody', async () => {
    expect(await checkScreen(page, screen)).toEqual([]);
  });
});

test('the page behind a link says how to get in, and opens the app', async ({ page }) => {
  await page.goto(`${app.url}api/v1/projects/messages/open#/registry/gates/7?project=1`);
  await expect(page.getByText('Ask the admin of your team server for the app')).toBeVisible();
  await expect(page.getByRole('link', { name: /Open/ })).toHaveAttribute(
    'href',
    'nx-finetuningapp://open?path=%2Fregistry%2Fgates%2F7%3Fproject%3D1',
  );
  expect(await checkScreen(page, page.url())).toEqual([]);
});
