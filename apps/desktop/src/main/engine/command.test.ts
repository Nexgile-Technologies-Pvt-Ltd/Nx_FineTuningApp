// @vitest-environment node
import { mkdirSync, mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { describe, expect, it } from 'vitest';

import { engineCommand, engineEnvironment, readEngineBuild } from './command';
import { spawnProblem } from './problems';

const base = {
  packaged: true,
  resources: '/opt/app',
  dataFolder: '/data',
  platform: 'linux' as const,
};

describe('the command that starts the engine', () => {
  it('uses the Python inside the app, cut off from any other Python', () => {
    const command = engineCommand({ ...base, env: {} });
    expect(command.file).toBe(path.join('/opt/app', 'engine', 'python', 'bin', 'python3.12'));
    expect(command.args).toEqual([
      '-I',
      '-B',
      '-u',
      '-X',
      'utf8',
      '-m',
      'nx_engine',
      '--mode',
      'desktop',
      '--data-dir',
      '/data',
    ]);
    expect(engineCommand({ ...base, platform: 'win32', env: {} }).file).toContain('python.exe');
  });

  it('takes another program only in development', () => {
    const env = { NX_ENGINE_COMMAND: '["/usr/bin/python3","-m","other"]' };
    expect(engineCommand({ ...base, env }).file).not.toBe('/usr/bin/python3');
    const command = engineCommand({ ...base, packaged: false, env });
    expect(command.file).toBe('/usr/bin/python3');
    expect(command.args).toEqual(['-m', 'other', '--mode', 'desktop', '--data-dir', '/data']);
  });
});

describe('the environment of the engine', () => {
  it("has nothing of the user's own Python in it", () => {
    const env = engineEnvironment(
      {
        PATH: '/usr/bin',
        PYTHONPATH: '/home/me/lib',
        PYTHONHOME: '/home/me',
        PYTHONSTARTUP: '/home/me/x.py',
        VIRTUAL_ENV: '/home/me/venv',
        CONDA_PREFIX: '/home/me/conda',
        LD_PRELOAD: '/home/me/x.so',
        DYLD_INSERT_LIBRARIES: '/home/me/x.dylib',
        NODE_OPTIONS: '--require x',
        LANG: 'de_DE.UTF-8',
      },
      true,
    );
    expect(env).toEqual({
      PATH: '/usr/bin',
      LANG: 'de_DE.UTF-8',
      NO_PROXY: 'localhost,127.0.0.1,::1',
      ...(process.platform === 'win32' ? {} : { no_proxy: 'localhost,127.0.0.1,::1' }),
    });
  });

  it('keeps the proxy of the company, but not for local traffic', () => {
    const env = engineEnvironment(
      {
        HTTPS_PROXY: 'http://proxy:8080',
        no_proxy: 'intranet, localhost',
      },
      true,
    );
    expect(env['HTTPS_PROXY']).toBe('http://proxy:8080');
    expect(env['NO_PROXY']).toBe('intranet,localhost,127.0.0.1,::1');
  });
});

it('takes the switches for developers only in a development build', () => {
  const env = { NX_ENABLE_MODULES: 'x', NX_ALLOW_FAKES: '1', NX_TEST_SECRET_STORE: 'memory' };
  expect(engineEnvironment(env, false)).toMatchObject(env);
  expect(Object.keys(engineEnvironment(env, true)).filter((name) => /nx_/i.test(name))).toEqual([]);
});

describe('the engine folder', () => {
  it('says which version of the app it belongs to', () => {
    const resources = mkdtempSync(path.join(tmpdir(), 'nx-resources-'));
    expect(readEngineBuild(resources)).toBeNull();
    mkdirSync(path.join(resources, 'engine'));
    writeFileSync(
      path.join(resources, 'engine', 'build.json'),
      '{"app_version":"1.0.0","python":"3.12.1","lock":"abc"}',
    );
    expect(readEngineBuild(resources)).toEqual({
      app_version: '1.0.0',
      python: '3.12.1',
      lock: 'abc',
    });
    writeFileSync(path.join(resources, 'engine', 'build.json'), '{"app_version":1}');
    expect(readEngineBuild(resources)).toBeNull();
  });
});

it('what the app has to say goes to the engine, also when the user has set the same name', () => {
  const { env } = engineCommand({
    packaged: true,
    resources: '/app',
    dataFolder: '/data',
    env: { NX_MANAGED_SETTINGS: 'from the user', NX_OTHER: '1' },
    platform: 'linux',
    variables: { NX_MANAGED_SETTINGS: 'from the app' },
  });
  expect(env).toMatchObject({ NX_MANAGED_SETTINGS: 'from the app' });
  expect(env).not.toHaveProperty('NX_OTHER');
});

describe('a blocked engine', () => {
  const error = (code: string): NodeJS.ErrnoException => Object.assign(new Error(code), { code });
  const file = 'C:\\Users\\Zoe\\app\\python.exe';

  it.each([
    ['ENOENT', 'engine_file_missing'],
    ['EACCES', 'engine_blocked'],
    ['EPERM', 'engine_blocked'],
    ['UNKNOWN', 'engine_blocked'],
    ['ENOMEM', 'engine_not_started'],
  ])('is explained for %s', (code, expected) => {
    const problem = spawnProblem(error(code), file, 'win32');
    expect(problem.code).toBe(expected);
    expect(problem.detail).toContain(file);
    expect(problem.next_step).not.toBe('');
  });

  it('names the file to allow, and the managed install', () => {
    const steps = spawnProblem(error('EACCES'), file, 'win32').steps ?? [];
    expect(steps.join(' ')).toContain(file);
    expect(steps.join(' ')).toContain('install the app for the whole computer');
  });
});
