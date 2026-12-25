// @vitest-environment node
import { mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';

import { beforeEach, expect, test } from 'vitest';

import { FileHandles } from './file-handles';
import { putPaths, putPathsInText, UnknownHandle } from './handle-paths';

let folder: string;
let files: FileHandles;

beforeEach(() => {
  folder = mkdtempSync(path.join(tmpdir(), 'nx "quoted" ä '));
  files = new FileHandles();
});

test('puts the path of a chosen folder and file where the screen wrote the handle', async () => {
  const file = path.join(folder, 'claims.csv');
  writeFileSync(file, 'a');
  const chosenFolder = await files.add(folder);
  const chosenFile = await files.add(file);
  const request = {
    name: 'Claims',
    settings: { folder: { $handle: chosenFolder!.id }, more: [{ $handle: chosenFile!.id }, 1] },
  };
  const expected = { name: 'Claims', settings: { folder, more: [file, 1] } };
  expect(putPaths(request, files)).toEqual(expected);
  expect(JSON.parse(putPathsInText(JSON.stringify(request), files))).toEqual(expected);
});

test('refuses a handle that is unknown, released, or a place to save to', async () => {
  const save = await files.add(path.join(folder, 'new.zip'), 'save');
  const released = await files.add(folder);
  files.release([released!.id]);
  for (const id of ['made-up', save!.id, released!.id]) {
    expect(() => putPaths({ folder: { $handle: id } }, files)).toThrow(UnknownHandle);
  }
});

test('leaves everything else as it is', () => {
  const values = [null, 'text', 3, { $handle: 5 }, { $handle: 'x', other: 1 }, new Uint8Array(2)];
  expect(putPaths(values, files)).toEqual(values);
  const text = '{"note":  "no handle here"}';
  expect(putPathsInText(text, files)).toBe(text);
  expect(putPathsInText('broken "$handle"', files)).toBe('broken "$handle"');
});

test('a value that contains itself is an error and not an endless loop', () => {
  const value: Record<string, unknown> = {};
  value['self'] = value;
  expect(() => putPaths(value, files)).toThrow(RangeError);
});
