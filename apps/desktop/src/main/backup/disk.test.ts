/**
 * The disk of the backup is full, unplugged, or takes no large files.
 *
 * With `NX_TEST_DISK=<folder on a disk>`, the last test uses that disk instead of a pretended one.
 * docs/decisions/E03.7.md has the commands.
 */
import { mkdir, mkdtemp, readdir, readFile, rm, truncate, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';

import { afterEach, beforeEach, expect, test, vi } from 'vitest';

import type { Engine } from './engine';
import { makeBackup } from './make';
import { problemFrom } from './problems';
import { keyFromPassword } from './seal';

const disk = vi.hoisted(() => ({
  /** What the disk says instead of taking more than `takes` bytes. */
  fails: '',
  takes: 0,
  about: null as { type: number; bsize: number; bavail: number } | null,
}));

vi.mock('node:fs/promises', async (original) => {
  const real = await original<typeof import('node:fs/promises')>();
  return {
    ...real,
    statfs: async (folder: string) => disk.about ?? real.statfs(folder),
    open: async (file: string, flags: string) => {
      const handle = await real.open(file, flags);
      if (!disk.fails || !file.endsWith('.part')) return handle;
      const write = handle.write.bind(handle) as (data: Buffer, at: number) => Promise<unknown>;
      let taken = 0;
      return Object.assign(handle, {
        write: async (data: Buffer, at: number) => {
          taken += data.length - at;
          if (taken <= disk.takes) return write(data, at);
          throw Object.assign(new Error(disk.fails), { code: disk.fails });
        },
      });
    },
  };
});

const MB = 1024 * 1024;
const GB = 1024 * MB;
let root = '';
beforeEach(async () => {
  root = await mkdtemp(path.join(tmpdir(), 'nx-disk-'));
  await mkdir(path.join(root, 'usb'));
  await writeFile(path.join(root, 'usb', 'a.nxbackup'), 'the last good one');
  Object.assign(disk, { fails: '', takes: 0, about: null });
});
afterEach(() => rm(root, { recursive: true, force: true }));

/** `size` is that of a file without content, which takes no place on this disk. */
async function backUp(size: number, target = path.join(root, 'usb', 'a.nxbackup')) {
  const folder = path.join(root, 'workspace');
  const database = path.join(root, 'copy.db');
  await mkdir(folder, { recursive: true });
  await writeFile(database, 'copy');
  await writeFile(path.join(folder, 'large.bin'), '');
  await truncate(path.join(folder, 'large.bin'), size);
  const engine = {
    copyDatabase: async () => ({
      folder,
      database,
      name: 'Contracts',
      created_at: '2026-01-01T08:00:00Z',
      made_at: '2026-03-01T08:00:00Z',
      recovery_key: 'KEY',
      key_file: '{}',
      own_key_file: '{}',
    }),
  } as unknown as Engine;
  const password = await keyFromPassword('correct horse battery');
  const order = { target, password, models: [], withModels: false, app: '1.2.3' };
  return makeBackup(engine, order, new AbortController().signal, () => undefined).then(
    () => null,
    (error: unknown) => problemFrom(error),
  );
}

async function expectNothingChanged(): Promise<void> {
  expect(await readdir(path.join(root, 'usb'))).toEqual(['a.nxbackup']);
  expect(await readFile(path.join(root, 'usb', 'a.nxbackup'), 'utf8')).toBe('the last good one');
  await expect(readFile(path.join(root, 'copy.db'))).rejects.toThrow();
}

test.each([
  ['ENOSPC', 'backup.disk_full'],
  ['EIO', 'backup.disk_failed'],
  ['ENODEV', 'backup.disk_failed'],
  ['EROFS', 'backup.refused'],
  ['EFBIG', 'backup.too_large_for_disk'],
])('%s in the middle: the unfinished file goes, the last good backup stays', async (code, says) => {
  Object.assign(disk, { fails: code, takes: 3 * MB });
  expect((await backUp(10 * MB))?.code).toBe(says);
  await expectNothingChanged();
});

test('too little space is known before anything is written', async () => {
  disk.about = { type: 0, bsize: 4096, bavail: 1000 };
  const problem = await backUp(10 * MB);
  expect(problem?.code).toBe('backup.no_space');
  expect(problem?.detail).toContain('11 MB');
  expect(problem?.detail).toContain('5 MB');
  await expectNothingChanged();
});

test.runIf(process.platform === 'linux')('FAT32 is known before anything is written', async () => {
  disk.about = { type: 0x4d44, bsize: 4096, bavail: 10_000_000 };
  const problem = await backUp(5 * GB);
  expect(problem?.code).toBe('backup.too_large_for_disk');
  expect(problem?.detail).toContain('4 GB');
  await expectNothingChanged();
  expect(await backUp(1 * MB)).toBeNull();
});

test.runIf(process.env['NX_TEST_DISK'])('a real disk', { timeout: 600_000 }, async () => {
  const folder = process.env['NX_TEST_DISK'] ?? '';
  // So that the disk itself has to say no.
  if (process.env['NX_TEST_WRITE']) disk.about = { type: 0, bsize: 4096, bavail: 1e9 };
  const problem = await backUp(
    Number(process.env['NX_TEST_SIZE']),
    path.join(folder, 'a.nxbackup'),
  );
  console.log(problem?.code, problem?.detail);
  expect(problem?.code).toBe(process.env['NX_TEST_SAYS']);
  expect(await readdir(folder)).toEqual([]);
});
