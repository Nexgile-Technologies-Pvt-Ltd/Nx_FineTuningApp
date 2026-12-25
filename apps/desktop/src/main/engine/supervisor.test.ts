// @vitest-environment node
import { existsSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import http from 'node:http';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { setTimeout as wait } from 'node:timers/promises';
import { afterEach, describe, expect, it } from 'vitest';

import { EngineClient } from './client';
import { fakeEngine, type FakeEngine } from './fake-link';
import { mixedVersionProblem } from './problems';
import { StartFailure, type SupervisorOptions } from './supervisor';

const open: FakeEngine[] = [];
const make = (...args: Parameters<typeof fakeEngine>): FakeEngine => {
  const fake = fakeEngine(...args);
  open.push(fake);
  return fake;
};
afterEach(() => {
  for (const { engine } of open.splice(0)) engine.killNow();
});

const isRunning = (pid: number): boolean => {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
};
async function gone(pid: number): Promise<void> {
  for (let tries = 0; tries < 100 && isRunning(pid); tries += 1) await wait(50);
  expect(isRunning(pid)).toBe(false);
}
const statusWithout = (
  port: number,
  headers: http.OutgoingHttpHeaders,
): Promise<number | undefined> =>
  new Promise((resolve, reject) => {
    http
      .get(
        { host: '127.0.0.1', port, path: '/api/v1/core/health', headers, agent: false },
        (response) => {
          response.resume();
          resolve(response.statusCode);
        },
      )
      .on('error', reject);
  });
const starts = (fake: FakeEngine): number =>
  readFileSync(path.join(fake.dataFolder, 'starts.txt'), 'utf8').trim().split('\n').length;

describe('starting', () => {
  it('reports progress, then is ready with a new token each time', async () => {
    const one = make();
    const two = make();
    one.engine.start();
    two.engine.start();
    await Promise.all([one.reached('ready'), two.reached('ready')]);
    expect(one.states.map((state) => state.status)).toEqual(['starting', 'starting', 'ready']);
    expect(one.states[1]?.progress).toEqual({ step: 'Made-up step 1', done: 1, total: 1 });
    expect(one.engine.address()?.token).toMatch(/^[\w-]{43}$/);
    expect(one.engine.address()?.token).not.toBe(two.engine.address()?.token);
  });

  it('refuses another program that has no token, a wrong one, or another host name', async () => {
    const fake = make();
    fake.engine.start();
    await fake.reached('ready');
    const { port, token } = fake.engine.address()!;
    expect(await statusWithout(port, {})).toBe(401);
    expect(await statusWithout(port, { authorization: 'Bearer wrong' })).toBe(401);
    expect(
      await statusWithout(port, { authorization: `Bearer ${token}`, host: 'evil.example' }),
    ).toBe(401);
    expect(await statusWithout(port, { authorization: `Bearer ${token}` })).toBe(200);
  });

  it('never puts the token where others can see it', async () => {
    const fake = make();
    fake.engine.start();
    await fake.reached('ready');
    const { token } = fake.engine.address()!;
    expect(JSON.stringify([fake.states, fake.notes])).not.toContain(token);
    if (process.platform === 'linux') {
      const pid = fake.engine.pid();
      expect(readFileSync(`/proc/${pid}/cmdline`, 'utf8')).toContain('fake-engine');
      expect(readFileSync(`/proc/${pid}/cmdline`, 'utf8')).not.toContain(token);
      expect(readFileSync(`/proc/${pid}/environ`, 'utf8')).not.toContain(token);
    }
  });

  it('gives up after 3 failed starts, with waits that grow, and tries again when asked', async () => {
    const fake = make('exits');
    fake.engine.start();
    const failed = await fake.reached('failed');
    expect(failed.problem).toMatchObject({
      code: 'engine_stopped',
      detail: expect.stringContaining('code 7'),
    });
    expect(starts(fake)).toBe(3);
    expect(fake.states.map((state) => state.attempt)).toEqual([0, 1, 2, 3]);
    await wait(150);
    expect(starts(fake)).toBe(3);
    const before = fake.states.length;
    fake.engine.retry();
    await fake.reached('failed', before);
    expect(starts(fake)).toBe(6);
  });

  it("shows the engine's own reason at once, because another start would end the same way", async () => {
    const fake = make('refuses');
    fake.engine.start();
    expect((await fake.reached('failed')).problem).toMatchObject({
      code: 'workspace_damaged',
      next_step: 'Restore a copy.',
    });
    expect(starts(fake)).toBe(1);
  });

  it('names the file when it is missing or may not run', async () => {
    const missing = path.join(process.cwd(), 'no such folder', 'python.exe');
    const fake = make(
      'normal',
      {},
      { command: () => ({ file: missing, args: [], cwd: process.cwd(), env: {} }) },
    );
    fake.engine.start();
    const { problem } = await fake.reached('failed');
    expect(problem).toMatchObject({
      code: 'engine_file_missing',
      detail: expect.stringContaining(missing),
    });
  });

  it.runIf(process.platform !== 'win32')('explains a file that may not run', async () => {
    const file = path.join(mkdtempSync(path.join(tmpdir(), 'nx-blocked-')), 'python3.12');
    writeFileSync(file, '', { mode: 0o644 });
    const fake = make(
      'normal',
      {},
      { command: () => ({ file, args: [], cwd: tmpdir(), env: {} }) },
    );
    fake.engine.start();
    const { problem } = await fake.reached('failed');
    expect(problem).toMatchObject({
      code: 'engine_blocked',
      detail: expect.stringContaining(file),
    });
    expect(problem?.steps?.join()).toContain('for the whole computer');
  });

  it('explains a library that the system refuses to load', async () => {
    const line = 'ImportError: DLL load failed while importing x: blocked by group policy.';
    const script = `console.error(${JSON.stringify(line)}); process.exit(1)`;
    const command = () => ({
      file: process.execPath,
      args: ['-e', script],
      cwd: tmpdir(),
      env: { SystemRoot: process.env['SystemRoot'] ?? '' },
    });
    const fake = make('normal', {}, { command });
    fake.engine.start();
    expect((await fake.reached('failed')).problem?.code).toBe('engine_blocked');
  });

  it('looks for a missing file before it gives up', async () => {
    const found = { status: 500, code: 'engine_file_missing', detail: 'x', next_step: 'y' };
    const fake = make('exits', {}, { diagnose: () => Promise.resolve(found) });
    fake.engine.start();
    expect((await fake.reached('failed')).problem).toEqual(found);
  });

  it('does not mix the files of two versions', async () => {
    const command = (): never => {
      throw new StartFailure(mixedVersionProblem('2.0.0', '1.0.0'));
    };
    const fake = make('normal', {}, { command });
    fake.engine.start();
    expect((await fake.reached('failed')).problem?.code).toBe('engine_version_mismatch');
  });

  it('checks the files once before the first start, and shows that it does', async () => {
    const found = { status: 500, code: 'engine_files_mixed', detail: 'x', next_step: 'y' };
    const answers = [found, null];
    let checks = 0;
    const prepare: SupervisorOptions['prepare'] = (progress) => {
      progress('Checking');
      checks += 1;
      return Promise.resolve(answers.shift() ?? null);
    };
    const fake = make('normal', {}, { prepare });
    fake.engine.start();
    expect((await fake.reached('failed')).problem).toEqual(found);
    expect(fake.states[1]?.progress).toEqual({ step: 'Checking' });
    expect(existsSync(path.join(fake.dataFolder, 'starts.txt'))).toBe(false);

    fake.engine.retry();
    fake.engine.start(); // A second call during the check changes nothing.
    await fake.reached('ready');
    process.kill(fake.engine.pid()!, 'SIGKILL');
    await fake.reached('ready', fake.states.length);
    expect(checks).toBe(2);
    expect(starts(fake)).toBe(2);
  });

  it('does not start the engine when the user quits during the check', async () => {
    let finish: (problem: null) => void = () => {};
    const prepare = (): Promise<null> => new Promise((resolve) => (finish = resolve));
    const fake = make('normal', {}, { prepare });
    fake.engine.start();
    await fake.engine.stop();
    finish(null);
    await wait(100);
    expect(existsSync(path.join(fake.dataFolder, 'starts.txt'))).toBe(false);
  });

  it('refuses an engine that speaks another protocol', async () => {
    const fake = make('other-protocol');
    fake.engine.start();
    expect((await fake.reached('failed')).problem?.code).toBe('engine_protocol_mismatch');
  });

  it('does not wait for ever for an engine that says nothing', async () => {
    const fake = make('silent', { startSilence: 200 });
    fake.engine.start();
    expect((await fake.reached('failed')).problem?.code).toBe('engine_silent');
  });
});

describe('while it runs', () => {
  it('starts the engine again when it is killed, and requests work again', async () => {
    const fake = make();
    const client = new EngineClient(fake.engine);
    fake.engine.start();
    await fake.reached('ready');
    const first = fake.engine.pid()!;
    const before = fake.states.length;
    process.kill(first, 'SIGKILL');
    await fake.reached('restarting', before);
    expect((await client.request({ path: '/api/v1/fake/echo' })).status).toBe(503);
    await fake.reached('ready', before);
    expect(fake.engine.pid()).not.toBe(first);
    expect((await client.request({ path: '/api/v1/fake/echo' })).status).toBe(200);
  });

  it('counts quick crashes after a good start as failed starts', async () => {
    const fake = make();
    fake.engine.onState((state) => {
      if (state.status === 'ready')
        setTimeout(() => process.kill(fake.engine.pid()!, 'SIGKILL'), 10);
    });
    fake.engine.start();
    await fake.reached('failed');
    expect(starts(fake)).toBe(3);
  });

  it('starts an engine again that hangs', async () => {
    const fake = make('hangs-later', { healthEvery: 100, healthTimeout: 100, healthMisses: 3 });
    fake.engine.start();
    await fake.reached('ready');
    await fake.reached('restarting');
    expect(fake.notes.join()).toContain('does not answer');
  });

  it.runIf(process.platform !== 'win32')(
    'leaves no worker behind when the engine crashes',
    async () => {
      const fake = make('has-worker');
      fake.engine.start();
      await fake.reached('ready');
      const worker = Number(readFileSync(path.join(fake.dataFolder, 'worker.txt'), 'utf8'));
      expect(isRunning(worker)).toBe(true);
      process.kill(fake.engine.pid()!, 'SIGKILL');
      await gone(worker);
    },
  );
});

describe('stopping', () => {
  it('waits until the engine finished its writes', async () => {
    const fake = make('slow-stop');
    fake.engine.start();
    await fake.reached('ready');
    const pid = fake.engine.pid()!;
    await fake.engine.stop();
    expect(readFileSync(path.join(fake.dataFolder, 'stopped-cleanly.txt'), 'utf8')).toBe(
      String(pid),
    );
    expect(fake.engine.state().status).toBe('stopped');
    await gone(pid);
  });

  it('uses force only when the engine does not stop in time', async () => {
    const fake = make('ignores-stop', { stopWithin: 300 });
    fake.engine.start();
    await fake.reached('ready');
    const pid = fake.engine.pid()!;
    await fake.engine.stop();
    await gone(pid);
    expect(fake.notes.join()).toContain('by force');
    expect(existsSync(path.join(fake.dataFolder, 'stopped-cleanly.txt'))).toBe(false);
  });

  it('does not start again after a stop during the wait for a new start', async () => {
    const fake = make('exits', { delays: [100] });
    fake.engine.start();
    await fake.reached('restarting');
    await fake.engine.stop();
    await wait(250);
    expect(starts(fake)).toBe(1);
    expect(fake.engine.state().status).toBe('stopped');
  });
});
