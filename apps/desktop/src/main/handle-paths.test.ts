// @vitest-environment node
import { mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';

import { beforeEach, expect, test } from 'vitest';

import { FileHandles } from './file-handles';
import {
  folderName,
  NO_FILES,
  PathForServer,
  putPaths,
  putPathsInText,
  UnknownHandle,
} from './handle-paths';

let folder: string;
let files: FileHandles;

beforeEach(() => {
  // Windows allows no quotation mark in a name. There, each path has backslashes, which JSON has to escape too.
  const quoted = process.platform === 'win32' ? "nx 'quoted' ä " : 'nx "quoted" ä ';
  folder = mkdtempSync(path.join(tmpdir(), quoted));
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

test('no path of this computer goes to a team server', async () => {
  const chosen = { folder: { $handle: (await files.add(folder))!.id } };
  expect(() => putPaths(chosen, NO_FILES)).toThrow(PathForServer);
  expect(() => putPathsInText(JSON.stringify(chosen), NO_FILES)).toThrow(PathForServer);
  expect(putPaths({ name: 'Claims' }, NO_FILES)).toEqual({ name: 'Claims' });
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

test('names a new folder inside a chosen folder, and never one outside of it', async () => {
  const chosen = await files.add(folder);
  const inside = (child: string) => putPaths({ $handle: chosen!.id, child }, files);
  expect(inside('Claims 2026')).toBe(path.join(folder, 'Claims 2026'));
  for (const child of ['../../etc', '..', '/etc', 'C:\\Windows', '', '.']) {
    expect(path.dirname(inside(child) as string)).toBe(folder);
  }
  expect(() => putPaths({ $handle: 'made-up', child: 'x' }, files)).toThrow(UnknownHandle);
  const file = await files.add(path.join(folder, 'new.zip'), 'save');
  expect(() => putPaths({ $handle: file!.id, child: 'x' }, files)).toThrow(UnknownHandle);
});

test.each([
  ['Claims: Q3/Q4?', 'Claims Q3 Q4'],
  ['Übersicht 契約', 'Übersicht 契約'],
  ['...', 'Workspace'],
  ['nul', 'Workspace nul'],
  ['COM1.old', 'Workspace COM1.old'],
  ['console', 'console'],
  ['ends with a dot. ', 'ends with a dot'],
  ['a\nb', 'a b'],
])('makes a folder name that each system accepts from %j', (text, expected) => {
  expect(folderName(text)).toBe(expected);
});
