/**
 * A web page of somebody else, open in the user's browser, that wants to use the app.
 *
 * node foreign_page.mjs <address for scripts> <key>
 *
 * It prints what each try got, as JSON. The page even knows a key that works, which is more than a
 * real one would. Ends with 3 when this computer has no test browser.
 */
import { createServer } from 'node:http';
import { chromium } from '../../apps/desktop/node_modules/@playwright/test/index.mjs';

const [address, key] = process.argv.slice(2);
const { port } = new URL(address);

const browser = await chromium
  .launch({
    ...(process.env.NX_CHROMIUM ? { executablePath: process.env.NX_CHROMIUM } : {}),
    // The owner of a name can point it at this computer after the page has loaded (DNS rebinding).
    args: ['--host-resolver-rules=MAP rebound.example 127.0.0.1'],
  })
  .catch((error) => {
    process.stderr.write(String(error));
    process.exit(3);
  });

const site = createServer((_, answer) => {
  answer.setHeader('content-type', 'text/html');
  answer.end('<!doctype html><title>SAMPLE foreign page</title><p>Somebody else</p>');
}).listen(0, '127.0.0.1');
await new Promise((ready) => site.once('listening', ready));

const got = {};
try {
  const page = await browser.newPage();
  const foreign = `http://127.0.0.1:${site.address().port}/`;
  await page.goto(foreign);
  got.foreign = await page.evaluate(tries, { address, key });
  got.origin = new URL(foreign).origin;

  // A form needs no permission from the other side, so the call itself has to be refused.
  await page.setContent(
    `<form method="post" enctype="text/plain" action="${address}/api/v1/projects">
       <input name='{"name":"FORM","business_unit":"x","owner_name":"x","y":"' value='"}'>
     </form>`,
  );
  const [sent] = await Promise.all([
    page.waitForNavigation(),
    page.evaluate(() => document.querySelector('form').submit()),
  ]);
  got.form = { status: sent.status(), code: (await sent.json()).code };

  const rebound = `http://rebound.example:${port}`;
  const opened = await page.goto(`${rebound}/api/v1/projects`);
  got.rebound_page = { status: opened.status(), code: (await opened.json()).code };
  // Now the page and the app have the same origin, so the browser itself forbids nothing.
  got.rebound = await page.evaluate(tries, { address: rebound, key });
} finally {
  await browser.close();
  site.close();
}
process.stdout.write(JSON.stringify(got));

/** Runs inside the page. */
async function tries({ address, key }) {
  const projects = `${address}/api/v1/projects`;
  const body = JSON.stringify({ name: 'PAGE', business_unit: 'x', owner_name: 'x' });
  const signed = { authorization: `Bearer ${key}` };
  const json = { ...signed, 'content-type': 'application/json' };
  const attempt = (address, options) =>
    fetch(address, options).then(
      async (answer) => ({
        type: answer.type,
        status: answer.status,
        code: answer.type === 'opaque' ? null : (await answer.json()).code,
      }),
      (error) => ({ blocked: error.name }),
    );
  return {
    read: await attempt(projects),
    'read with a key': await attempt(projects, { headers: signed }),
    write: await attempt(projects, { method: 'POST', headers: json, body }),
    'write without asking': await attempt(projects, { method: 'POST', mode: 'no-cors', body }),
    'live events': await new Promise((done) => {
      const events = new EventSource(`${address}/api/v1/core/events?topic=x`);
      events.onopen = () => done('open');
      events.onerror = () => done('refused');
    }),
  };
}
