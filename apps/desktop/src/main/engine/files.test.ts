// @vitest-environment node
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { expect, it } from 'vitest';

import { findDamagedFile, findLeftoverFile } from './files';

const folder = mkdtempSync(path.join(tmpdir(), 'nx engine files '));
const library = path.join(folder, 'python', 'lib', 'a.pyd');
mkdirSync(path.dirname(library), { recursive: true });

it('names the file that a virus scanner took away, or that was changed', async () => {
  expect(await findDamagedFile(folder)).toBeNull();
  writeFileSync(library, 'four');
  writeFileSync(path.join(folder, 'files.json'), '{"python/lib/a.pyd": [4, "digest"]}');
  expect(await findDamagedFile(folder)).toBeNull();
  writeFileSync(library, 'longer');
  expect(await findDamagedFile(folder)).toMatchObject({
    code: 'engine_file_changed',
    detail: expect.stringContaining(library),
  });
  rmSync(library);
  const problem = await findDamagedFile(folder);
  expect(problem).toMatchObject({ code: 'engine_file_missing' });
  expect(problem?.steps?.join()).toContain(library);
});

it('finds a file that an update left behind', async () => {
  const engine = mkdtempSync(path.join(tmpdir(), 'nx engine update '));
  const modules = path.join(engine, 'python', 'nx_engine', 'modules');
  mkdirSync(modules, { recursive: true });
  writeFileSync(path.join(modules, 'new.py'), 'new');
  writeFileSync(path.join(modules, '.DS_Store'), 'made by the file manager');
  expect(await findLeftoverFile(engine)).toBeNull();
  writeFileSync(
    path.join(engine, 'files.json'),
    '{"python/nx_engine/modules/new.py": [3, "digest"]}',
  );
  expect(await findLeftoverFile(engine)).toBeNull();
  const old = path.join(modules, 'removed_in_this_version.py');
  writeFileSync(old, 'old');
  expect(await findLeftoverFile(engine)).toMatchObject({
    code: 'engine_files_mixed',
    detail: expect.stringContaining(old),
  });
});
