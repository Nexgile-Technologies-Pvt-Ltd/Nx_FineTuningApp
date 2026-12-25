// @vitest-environment node
import { chmodSync, mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { describe, expect, it } from 'vitest';

import { type PolicyPlace, readPolicy } from './reader';

const folder = mkdtempSync(path.join(tmpdir(), 'nx-policy-'));
const place = (change: Partial<PolicyPlace>): PolicyPlace => ({
  platform: 'linux',
  python: path.join(folder, 'no-python'),
  env: {},
  file: null,
  ...change,
});
const file = (content: string): PolicyPlace => {
  const name = path.join(folder, 'policy.json');
  writeFileSync(name, content);
  return place({ file: name });
};

describe('The file of Linux', () => {
  it('is read, also with a mark in front', async () => {
    const answer = { kind: 'values', values: { UpdateMode: 'ask' } };
    expect(await readPolicy(file('{"UpdateMode": "ask"}'))).toEqual(answer);
    expect(await readPolicy(file('\uFEFF{"UpdateMode": "ask"}'))).toEqual(answer);
  });

  it('says nothing when it is not there', async () => {
    const answer = await readPolicy(place({ file: path.join(folder, 'missing.json') }));
    expect(answer).toEqual({ kind: 'values', values: {} });
  });

  it.each(['', '{"UpdateMode": "ask"', '["UpdateMode"]', 'null'])(
    'is unreadable, and not missing, with %j',
    async (content) => {
      expect(await readPolicy(file(content))).toMatchObject({ kind: 'unreadable' });
    },
  );

  it('is unreadable when it is a folder', async () => {
    expect(await readPolicy(place({ file: folder }))).toEqual({
      kind: 'unreadable',
      reason: 'EISDIR',
    });
  });
});

// The program itself has its tests in `engine/nx_engine/modules/desktop/tests/test_policy.py`.
describe.skipIf(process.platform === 'win32')('The bundled Python of Windows and macOS', () => {
  const python = (script: string): PolicyPlace => {
    const name = path.join(folder, 'python');
    writeFileSync(name, `#!/bin/sh\n${script}\n`);
    chmodSync(name, 0o755);
    return place({ platform: 'win32', python: name, env: { PATH: process.env['PATH'] ?? '' } });
  };

  it('tells what it has read', async () => {
    expect(await readPolicy(python(`echo '{"values": {"UpdateDelayDays": 3}}'`))).toEqual({
      kind: 'values',
      values: { UpdateDelayDays: 3 },
    });
    expect(await readPolicy(python(`echo '{"unreadable": "InvalidFileException"}'`))).toEqual({
      kind: 'unreadable',
      reason: 'InvalidFileException',
    });
  });

  it('runs alone, so that nothing of the user changes it', async () => {
    const answer = await readPolicy(python(`printf '{"values": {"args": "%s"}}' "$*"`));
    expect(answer).toMatchObject({
      values: { args: '-I -B -X utf8 -m nx_engine.modules.desktop.policy' },
    });
  });

  it('has failed when it is not there, stops, or says something else', async () => {
    expect(await readPolicy(place({ platform: 'darwin' }))).toEqual({
      kind: 'failed',
      reason: 'ENOENT',
    });
    expect(await readPolicy(python('exit 3'))).toEqual({ kind: 'failed', reason: '3' });
    expect(await readPolicy(python('echo hello'))).toMatchObject({ kind: 'failed' });
  });
});
