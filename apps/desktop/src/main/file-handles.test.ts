// @vitest-environment node
import { mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { expect, it } from 'vitest';

import { FileHandles } from './file-handles';

const folder = mkdtempSync(path.join(tmpdir(), 'nx files '));
const file = path.join(folder, 'Übersicht.pdf');
writeFileSync(file, 'hello');

it('gives the window a name and never a path', async () => {
  const handles = new FileHandles();
  const [first, second] = await handles.addAll([file, folder, path.join(folder, 'missing.pdf')]);
  expect(first).toEqual({ id: expect.any(String), kind: 'file', name: 'Übersicht.pdf', size: 5 });
  expect(second).toMatchObject({ kind: 'folder', name: path.basename(folder) });
  expect(JSON.stringify([first, second])).not.toContain(JSON.stringify(tmpdir()).slice(1, -1));
  expect(handles.resolve(first!.id, 'file')).toBe(file);
});

it('does not turn a file to read into a file to write', async () => {
  const handles = new FileHandles();
  const chosen = await handles.add(file);
  expect(handles.resolve(chosen!.id, 'save')).toBeNull();
  const target = await handles.add(path.join(folder, 'new.csv'), 'save');
  expect(handles.resolve(target!.id, 'save')).toBe(path.join(folder, 'new.csv'));
  expect(handles.resolve(target!.id, 'file')).toBeNull();
});

it('forgets a file that was released, and knows no made-up name', async () => {
  const handles = new FileHandles();
  const chosen = await handles.add(file);
  handles.release([chosen!.id]);
  expect(handles.resolve(chosen!.id, 'file')).toBeNull();
  expect(handles.resolve('../../etc/passwd', 'file')).toBeNull();
});

it('says how much space there is at the place for a new file', async () => {
  const handles = new FileHandles();
  const target = await handles.add(path.join(folder, 'new.csv'), 'save');
  expect(target!.freeBytes).toBeGreaterThan(0);
  const nowhere = await handles.add(path.join(folder, 'no such folder', 'new.csv'), 'save');
  expect(nowhere).toEqual({ id: expect.any(String), kind: 'save', name: 'new.csv' });
});
