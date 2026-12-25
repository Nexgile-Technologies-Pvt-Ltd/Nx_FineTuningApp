/**
 * Looks at an installed app from the outside, through Chromium's own port:
 *
 *   nx-finetuningapp --remote-debugging-port=9222
 *   node apps/desktop/build/check_installed.mjs 9222 [picture.png]
 *
 * Playwright's own way to start Electron needs switches that a finished app has turned off.
 */
import assert from 'node:assert/strict';

import { chromium } from '@playwright/test';

const [port, picture] = process.argv.slice(2);
const deadline = Date.now() + 60_000;

/**
 * @template T
 * @param {() => Promise<T | undefined>} look
 * @returns {Promise<T>}
 */
async function until(look) {
  for (;;) {
    const found = await look().catch((/** @type {Error} */ error) => {
      if (Date.now() > deadline) throw error;
      return undefined;
    });
    if (found !== undefined) return found;
    if (Date.now() > deadline) throw new Error('The app did not get ready within a minute.');
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
}

const browser = await until(() => chromium.connectOverCDP(`http://127.0.0.1:${port}`));
const page = await until(async () =>
  browser
    .contexts()
    .flatMap((context) => context.pages())
    .find((one) => one.url().startsWith('nx-app://app/')),
);
const seen = await until(async () => {
  const answer = await page.evaluate(async () => {
    const { nx } = /** @type {any} */ (window);
    const state = await nx.engine.state();
    if (state.status === 'failed') return { state };
    if (state.status !== 'ready') return null;
    const health = await nx.api.request({ path: '/api/v1/core/health' });
    return {
      state,
      info: await nx.app.info(),
      health: JSON.parse(new TextDecoder().decode(health.body)),
      node: 'require' in window || 'process' in window,
    };
  });
  return answer ?? undefined;
});
assert.equal(seen.state.status, 'ready', JSON.stringify(seen.state));
assert.equal(seen.health.status, 'ok');
assert.equal(seen.health.version, seen.info.version);
assert.equal(seen.info.packaged, true);
assert.equal(seen.node, false);
if (picture) await page.screenshot({ path: picture });
process.stdout.write(`${JSON.stringify(seen.info)}\n`);
await browser.close();
