/**
 * Starts the app as a developer does (#23): `uv run nx dev` on a computer where only `uv run nx setup` ran before.
 * The window has to show the `hello` screen, and everything has to stop when the window closes.
 *
 *   uv run nx setup
 *   node tests/acceptance/scenario_12/from_source.mjs
 *
 * It uses the development data of this copy of the repository, in `.nx/data`.
 */
import { spawn, spawnSync } from 'node:child_process';
import { once } from 'node:events';
import { mkdirSync } from 'node:fs';
import { createRequire } from 'node:module';
import { createServer } from 'node:net';
import path from 'node:path';
import { setTimeout as pause } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../..');
const desktop = createRequire(path.join(ROOT, 'apps/desktop/package.json'));
const { chromium, expect } = desktop('@playwright/test');
const PICTURES = path.join(ROOT, '.nx', 'acceptance');
const START_WITHIN = 5 * 60_000; // The first start builds the client and the screens.
const NAME = `Ada ${Date.now()}`;

const port = await freePort();
const app = spawn('uv', ['run', 'nx', 'dev'], {
  cwd: ROOT,
  env: { ...process.env, REMOTE_DEBUGGING_PORT: String(port) }, // read by electron-vite
  stdio: 'inherit',
});
const ended = once(app, 'exit');

try {
  await useAndClose(await connected());
  const [code] = await Promise.race([ended, pause(60_000, ['nothing: it still runs'], { ref: false })]);
  console.log(`The window is closed, and \`nx dev\` ended with ${code}.`);
  process.exitCode = code === 0 ? 0 : 1;
} finally {
  if (app.exitCode === null) stopAll();
}

async function useAndClose(browser) {
  const [context] = browser.contexts();
  const page = context.pages()[0] ?? (await context.waitForEvent('page'));
  // Live reload: a developer sees a change of a screen without a new start.
  const live = page.waitForEvent('console', (message) => message.text() === '[vite] connected.');
  await page.reload();
  await live;
  await page.getByRole('link', { name: 'Hello', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Hello' })).toBeVisible();
  await page.getByLabel('Name').fill(NAME);
  await page.keyboard.press('Enter');
  await expect(page.getByRole('list', { name: 'Greetings' })).toContainText(`Hello, ${NAME}.`);
  mkdirSync(PICTURES, { recursive: true });
  await page.screenshot({ path: path.join(PICTURES, `from-source-${process.platform}.png`) });
  console.log('The window shows the hello screen.');
  const session = await browser.newBrowserCDPSession();
  await session.send('Browser.close').catch(() => {}); // The app is often gone before it can answer.
}

/** After a failure nothing may stay behind. On Windows a signal reaches only `uv`, and not what it started. */
function stopAll() {
  if (process.platform === 'win32') spawnSync('taskkill', ['/T', '/F', '/PID', String(app.pid)]);
  else app.kill('SIGINT');
}

async function freePort() {
  const server = createServer().listen(0, '127.0.0.1');
  await once(server, 'listening');
  const { port } = server.address();
  server.close();
  return port;
}

async function connected() {
  const until = Date.now() + START_WITHIN;
  for (;;) {
    if (app.exitCode !== null) throw new Error(`\`nx dev\` ended with ${app.exitCode}.`);
    try {
      return await chromium.connectOverCDP(`http://127.0.0.1:${port}`);
    } catch (error) {
      if (Date.now() > until) throw error;
      await pause(1000);
    }
  }
}
