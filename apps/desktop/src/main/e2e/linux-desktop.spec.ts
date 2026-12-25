/// <reference lib="dom" />
/** The tray icon, the notifications and the battery, on a made-up Linux desktop (`linux_desktop.py`). */
import { type ChildProcess, execFileSync, spawn } from 'node:child_process';
import { existsSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';

import electron from 'electron';

import { job } from '../jobs/fake-jobs';
import { appFolder, expect, launchArguments, launchEnvironment, readLines, test } from './app';

const python = path.join(appFolder, '..', '..', '.venv', 'bin', 'python');
const works = (command: string, ...args: string[]) => {
  try {
    execFileSync(command, args, { stdio: 'ignore' });
    return true;
  } catch {
    return false;
  }
};
test.skip(process.platform !== 'linux', 'for Linux only');
test.skip(
  !works('dbus-run-session', '--', 'true') || !works(python, '-c', 'import jeepney'),
  'needs dbus-run-session, and the packages of the engine',
);

interface Note {
  tray?: string | null;
  menu?: string[];
  notification?: string;
  body?: string;
}

let desktop: ChildProcess;
let folder: string;
const notes = (): Note[] => {
  const file = path.join(folder, 'notes.txt');
  if (!existsSync(file)) return [];
  // The last line may still be on its way.
  return readLines(file)
    .filter((line) => line.endsWith('}'))
    .map((line) => JSON.parse(line) as Note);
};
const tray = () => notes().findLast((note) => note.tray !== undefined)?.tray;
const told = () => notes().flatMap(({ notification }) => notification ?? []);
const calls = () =>
  existsSync(path.join(folder, 'job-calls.txt'))
    ? readLines(path.join(folder, 'job-calls.txt'))
    : [];
const say = (command: string) => desktop.stdin?.write(`${command}\n`);

test.beforeEach(() => {
  folder = mkdtempSync(path.join(tmpdir(), 'nx desktop '));
  const one = job({ id: 'one', title: 'Sample: Train & test', done: '10', total: '1000' });
  writeFileSync(path.join(folder, 'jobs.json'), JSON.stringify([['one', one]]));
  desktop = spawn(
    'dbus-run-session',
    [
      '--',
      python,
      path.join(appFolder, 'src', 'main', 'e2e', 'linux_desktop.py'),
      path.join(folder, 'notes.txt'),
      electron as unknown as string,
      ...launchArguments(folder),
      '--background',
    ],
    { env: launchEnvironment(), stdio: ['pipe', 'ignore', 'ignore'] },
  );
});
test.afterEach(async () => {
  const end = new Promise((resolve) => desktop.once('exit', resolve));
  say('end');
  await end;
  rmSync(folder, { recursive: true, force: true, maxRetries: 10 });
});

test('the icon shows the progress, and the battery pauses the work', async () => {
  test.slow();
  await expect.poll(tray, { timeout: 15_000 }).toMatch(/Sample: Train & test: \d%$/);
  expect(notes().find(({ menu }) => menu)?.menu).toEqual([
    expect.stringMatching(/^Sample: Train & test: \d%$/),
    'Open Nx FineTuningApp',
    'Quit',
  ]);
  const first = tray();
  await expect.poll(tray).not.toBe(first);

  say('battery 12');
  // The app looks every 30 seconds.
  await expect.poll(calls, { timeout: 40_000 }).toEqual(['pause one']);
  await expect.poll(tray).toContain('1 job paused');
  say('plugged in');
  await expect.poll(calls, { timeout: 40_000 }).toEqual(['pause one', 'resume one']);
  await expect.poll(tray).toMatch(/\d%$/);

  if (!works('sh', '-c', 'ldconfig -p | grep -q libnotify.so.4')) return;
  expect(told()).toEqual([
    'Nx FineTuningApp keeps working',
    'Paused, because the battery is nearly empty',
    'The computer is plugged in again',
  ]);
});
