/**
 * Runs some code in the window of an installed app, again and again until it gives something
 * else than `false`, and prints that as JSON:
 *
 *   node apps/desktop/build/in_page.mjs 9222 'return await nx.updates.state()'
 *
 * The code can use `nx`, the bridge, and `chosen(path)`, a file as if the user had chosen it.
 */
import { setTimeout as wait } from 'node:timers/promises';

import { chromium } from '@playwright/test';

const [port, code] = process.argv.slice(2);
const deadline = Date.now() + 90_000;

/** @param {import('@playwright/test').Browser} browser */
async function run(browser) {
  const page = browser
    .contexts()
    .flatMap((context) => context.pages())
    .find((one) => one.url().startsWith('nx-app://app/'));
  if (!page) return false;
  const files = [...(code?.matchAll(/chosen\("((?:[^"\\]|\\.)*)"\)/g) ?? [])];
  for (const [index, [, file]] of files.entries()) {
    // Playwright would copy the file. The app needs its place, so Chromium gets the path itself.
    const session = await page.context().newCDPSession(page);
    const { result } = await session.send('Runtime.evaluate', {
      expression: `(window.nxChosen ??= [])[${index}] = Object.assign(document.createElement('input'), { type: 'file' })`,
    });
    await session.send('DOM.setFileInputFiles', {
      files: [JSON.parse(`"${file}"`)],
      objectId: result.objectId,
    });
    await session.detach();
  }
  return page.evaluate(`(async (nx) => {
    let next = 0;
    const chosen = () => window.nxChosen[next++].files[0];
    ${code}
  })(window.nx)`);
}

/** An answer of a page that has just gone away never comes, so each try has its own time. */
async function attempt() {
  const browser = await chromium.connectOverCDP(`http://127.0.0.1:${port}`, { timeout: 10_000 });
  const late = wait(20_000).then(() => Promise.reject(new Error('The window does not answer.')));
  try {
    return await Promise.race([run(browser), late]);
  } finally {
    void browser.close();
  }
}

for (;;) {
  try {
    const found = await attempt();
    if (found !== false) {
      process.stdout.write(`${JSON.stringify(found ?? null)}\n`, () => process.exit(0));
      break;
    }
  } catch (error) {
    // The window may load again at any moment while the app starts.
    if (Date.now() > deadline) throw error;
  }
  if (Date.now() > deadline) throw new Error('The app did not get this far in 90 seconds.');
  await wait(250);
}
