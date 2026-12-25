/// <reference lib="dom" />
/**
 * The app with its real screens and the real engine from `build/engine.py`:
 *
 *   uv run python apps/desktop/build/engine.py
 *   pnpm --dir apps/desktop exec electron-vite build
 *   pnpm --dir apps/desktop exec playwright test -c src/main/e2e real-engine
 */
import { execFileSync } from 'node:child_process';
import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readlinkSync,
  symlinkSync,
  writeFileSync,
} from 'node:fs';
import http from 'node:http';
import { tmpdir } from 'node:os';
import path from 'node:path';

import { appFolder, createFirst, expect, isRunning, readLines, test } from './app';

const target = { win32: 'win-x64', darwin: 'mac-arm64' }[process.platform as string] ?? 'linux-x64';
const bundle = path.join(appFolder, 'dist', 'engine', target);

test.skip(!existsSync(path.join(bundle, 'build.json')), 'needs build/engine.py to have run');

/** The variables that let the app find the bundle where an installer would put it. */
function bundled(): Record<string, string> {
  const resources = mkdtempSync(path.join(tmpdir(), 'nx resources '));
  symlinkSync(bundle, path.join(resources, 'engine'), 'junction');
  return {
    NX_ENGINE_COMMAND: '',
    NX_RESOURCES_DIR: resources,
    NX_RENDERER_DIR: path.join(appFolder, 'out', 'renderer'),
    // The secret store of the system is not touched.
    NX_TEST_SECRET_STORE: `file:${path.join(resources, 'secrets.json')}`,
  };
}

const enginePid = (dataFolder: string): number => {
  const ready = readLines(path.join(dataFolder, 'logs', 'desktop.log'))
    .map((line) => /ready \(process (\d+)\)/.exec(line)?.[1])
    .filter((pid) => pid !== undefined);
  return Number(ready.at(-1));
};

/** Every process of this computer that has the data folder in its command line. */
function processesOf(dataFolder: string): string[] {
  // Only the random end of the name, because `ps` replaces letters such as "ä".
  const mark = dataFolder.slice(-6);
  const list =
    process.platform === 'win32'
      ? execFileSync('powershell', [
          '-NoProfile',
          '-Command',
          'Get-CimInstance Win32_Process | ForEach-Object { "$($_.ProcessId) $($_.CommandLine)" }',
        ])
      : execFileSync('ps', ['-axww', '-o', 'pid=,command=']);
  return list
    .toString()
    .split('\n')
    .filter((line) => line.includes(mark));
}

/** The ports that a process listens on, as any other program of this computer can find them. */
function portsOf(pid: number): number[] {
  if (process.platform === 'linux') {
    const sockets = readdirSync(`/proc/${pid}/fd`).map((fd) => {
      try {
        return /^socket:\[(\d+)\]$/.exec(readlinkSync(`/proc/${pid}/fd/${fd}`))?.[1];
      } catch {
        return undefined; // Closed in the meantime.
      }
    });
    // https://www.kernel.org/doc/html/latest/networking/proc_net_tcp.html (0A is "listening")
    return readLines('/proc/net/tcp')
      .map((line) => line.trim().split(/\s+/))
      .filter((columns) => columns[3] === '0A' && sockets.includes(columns[9]))
      .map((columns) => Number.parseInt(columns[1]?.split(':')[1] ?? '', 16));
  }
  const [command, args, pattern]: [string, string[], RegExp] =
    process.platform === 'win32'
      ? [
          'netstat',
          ['-ano', '-p', 'TCP'],
          new RegExp(`127\\.0\\.0\\.1:(\\d+)\\s.*\\s${pid}\\s*$`, 'gm'),
        ]
      : ['lsof', ['-nP', '-a', '-p', String(pid), '-iTCP', '-sTCP:LISTEN'], /127\.0\.0\.1:(\d+)/g];
  const text = execFileSync(command, args).toString();
  return [...text.matchAll(pattern)].map((match) => Number(match[1]));
}

const statusOf = (port: number, headers: http.OutgoingHttpHeaders): Promise<number | undefined> =>
  new Promise((resolve, reject) => {
    http
      .get({ host: '127.0.0.1', port, path: '/api/v1/hello/greetings', headers }, (response) => {
        response.resume();
        resolve(response.statusCode);
      })
      .on('error', reject);
  });

test('runs with its own Python, whatever the user has installed', async ({ launch }) => {
  // A Python set up by the user, with modules that would take over from ours.
  const theirs = mkdtempSync(path.join(tmpdir(), 'nx their python '));
  mkdirSync(path.join(theirs, 'nx_engine'));
  for (const name of ['nx_engine/__main__.py', 'sitecustomize.py', 'usercustomize.py', 'json.py']) {
    writeFileSync(path.join(theirs, name), 'raise SystemExit("their Python was used")');
  }
  const { app, page, dataFolder } = await launch({
    env: {
      ...bundled(),
      PATH: theirs,
      PYTHONPATH: theirs,
      PYTHONHOME: theirs,
      PYTHONSTARTUP: path.join(theirs, 'sitecustomize.py'),
      VIRTUAL_ENV: theirs,
    },
  });
  await createFirst(page, 'Claims');
  await page.getByRole('link', { name: 'Hello' }).click();
  // The frame moves the focus to the title of a new screen. Typing has to wait for that.
  await expect(page.getByRole('heading', { name: 'Hello', exact: true })).toBeFocused();
  await expect(page.getByText('No greetings yet')).toBeVisible();
  await page.getByLabel('Name').fill('Zoë');
  await page.keyboard.press('Enter');
  const greetings = page.getByRole('list', { name: 'Greetings' });
  await expect(greetings).toContainText('Hello, Zoë.');

  const pid = enginePid(dataFolder);
  // Playwright's own port into the app is open in the engine too on Linux.
  const tests = portsOf(app.process().pid!);
  const ports = portsOf(pid).filter((port) => !tests.includes(port));
  expect(ports).toHaveLength(1);
  expect(await statusOf(ports[0]!, {})).toBe(401);
  expect(await statusOf(ports[0]!, { authorization: 'Bearer guess' })).toBe(401);

  process.kill(pid, 'SIGKILL');
  await expect.poll(() => enginePid(dataFolder), { timeout: 20_000 }).not.toBe(pid);
  await page.getByLabel('Name').fill('Ada');
  await expect(async () => {
    await page.getByRole('button', { name: 'Greet' }).click();
    await expect(greetings).toContainText('Hello, Ada.', { timeout: 1000 });
  }).toPass();
  await expect(greetings).toContainText('Hello, Zoë.');

  expect(processesOf(dataFolder)).not.toEqual([]);
  const last = enginePid(dataFolder);
  await app.close();
  expect(isRunning(last)).toBe(false);
  await expect.poll(() => processesOf(dataFolder)).toEqual([]);
});
