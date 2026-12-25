import { expect, test } from 'vitest';

import { nameOf, type Place, placeOf } from './places';
import { DamagedBackup } from './seal';

test('a name and its place belong together', () => {
  const places: Place[] = [
    { kind: 'database' },
    { kind: 'workspace', parts: ['artifacts', 'ab', 'abcdef'] },
    { kind: 'model', model: 'qwen3-4b', revision: '0123456789ab', parts: ['model.json'] },
    { kind: 'model', model: 'qwen3-4b', revision: '0123456789ab', parts: ['files', 'a.json'] },
  ];
  for (const place of places) expect(placeOf(nameOf(place))).toEqual(place);
});

test.each([
  'workspace/../../.bashrc',
  'workspace/a/..',
  'workspace//etc/passwd',
  'workspace/C:/Windows/a.dll',
  'workspace/a\\..\\..\\b',
  'workspace/a\u0000',
  'workspace/NUL',
  'workspace/com1.txt',
  'workspace/hidden. ',
  'workspace/workspace.json',
  'workspace/workspace-key.json',
  'workspace/workspace.db',
  'workspace/temp/a',
  'workspace',
  'models/../workspaces/a/files/b',
  'models/qwen/0123456789ab/other.txt',
  'models/qwen/0123456789ab/files',
  'models/qwen/0123456789ab',
  '/etc/passwd',
  '../a',
  'other/a',
  '',
])('“%s” is refused', (name) => {
  expect(() => placeOf(name)).toThrow(DamagedBackup);
});
