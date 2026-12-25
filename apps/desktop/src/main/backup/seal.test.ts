import { mkdtemp, open, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';

import { afterEach, beforeEach, expect, test, vi } from 'vitest';

import {
  DamagedBackup,
  keyFromPassword,
  NewerFormat,
  NotABackup,
  OpenBackup,
  Sealer,
  WrongPassword,
} from './seal';

const PIECE = 1024 * 1024;
const PASSWORD = 'correct horse battery';
let folder = '';
let file = '';

beforeEach(async () => {
  folder = await mkdtemp(path.join(tmpdir(), 'nx-seal-'));
  file = path.join(folder, 'a.nxbackup');
});
afterEach(() => rm(folder, { recursive: true, force: true }));

async function seal(content: Buffer, app = '1.2.3'): Promise<Buffer> {
  const handle = await open(file, 'w');
  const sealer = await Sealer.start(handle, app, await keyFromPassword(PASSWORD));
  // In parts that never fit the pieces.
  for (let at = 0; at < content.length; at += 300_007) {
    await sealer.write(content.subarray(at, at + 300_007));
  }
  await sealer.finish();
  await handle.close();
  const made = await readFile(file);
  expect(sealer.written).toBe(made.length);
  return made;
}

async function unseal(password = PASSWORD): Promise<Buffer> {
  const handle = await open(file, 'r');
  try {
    const opened = await OpenBackup.open(handle, password);
    const parts: Buffer[] = [];
    for await (const part of opened.read(new AbortController().signal)) parts.push(part);
    return Buffer.concat(parts);
  } finally {
    await handle.close();
  }
}

const some = (size: number): Buffer => Buffer.alloc(size, 'What the customer wrote. ');

test.each([0, 1, PIECE - 1, PIECE, PIECE + 1, 2 * PIECE + 5])(
  '%i bytes come back',
  async (size) => {
    const content = some(size);
    const made = await seal(content);
    expect((await unseal()).equals(content)).toBe(true);
    expect(made.includes('customer')).toBe(false);
  },
);

// The work that makes guessing slow takes its time on a busy computer.
vi.setConfig({ testTimeout: 60_000 });

test('only the right password opens it, however the keyboard writes it', async () => {
  await seal(some(10));
  await expect(unseal('correct horse batterz')).rejects.toBeInstanceOf(WrongPassword);

  const handle = await open(file, 'w');
  const sealer = await Sealer.start(handle, '1.0.0', await keyFromPassword('Schlüssel für später'));
  await sealer.finish();
  await handle.close();
  await expect(unseal('Schlüssel für später'.normalize('NFD'))).resolves.toHaveLength(0);
});

test('every change is found', { timeout: 60_000 }, async () => {
  const content = some(2 * PIECE + 100);
  const made = await seal(content);
  const start = made.length - (3 * (PIECE + 16) - (PIECE - 100)) - 16;
  const sealed = PIECE + 16;
  const first = made.subarray(start + 16, start + 16 + sealed);
  const second = made.subarray(start + 16 + sealed, start + 16 + 2 * sealed);
  const third = made.subarray(start + 16 + 2 * sealed);
  expect(third).toHaveLength(100 + 16);
  const head = made.subarray(0, start + 16);

  const flipped = Buffer.from(made);
  flipped[start + 5000] = (flipped[start + 5000] ?? 0) ^ 1;
  const changes = {
    'one bit': flipped,
    'the end is missing': made.subarray(0, made.length - 1),
    'the last piece is missing': Buffer.concat([head, first, second]),
    'a piece is missing in the middle': Buffer.concat([head, first, third]),
    'two pieces changed places': Buffer.concat([head, second, first, third]),
    'something was added': Buffer.concat([made, Buffer.from('more')]),
    'nothing after the start': head,
  };
  for (const [what, changed] of Object.entries(changes)) {
    await writeFile(file, changed);
    await expect(unseal(), what).rejects.toBeInstanceOf(DamagedBackup);
  }
  // Nobody can make the app say another version either.
  await writeFile(file, Buffer.from(made.toString('latin1').replace('1.2.3', '9.2.3'), 'latin1'));
  await expect(unseal()).rejects.toBeInstanceOf(WrongPassword);
});

test('the start names the version without a password, and is not trusted', async () => {
  const made = await seal(some(1), '1.2.3');
  const look = async (content: Buffer): Promise<string> => {
    await writeFile(file, content);
    const handle = await open(file, 'r');
    return OpenBackup.look(handle)
      .then(({ app }) => app)
      .finally(() => handle.close());
  };
  await expect(look(made)).resolves.toBe('1.2.3');
  await expect(look(Buffer.from('%PDF-1.7 and more'))).rejects.toBeInstanceOf(NotABackup);
  await expect(look(Buffer.alloc(3))).rejects.toBeInstanceOf(NotABackup);

  const newer = Buffer.from(made);
  newer[8] = 2;
  await expect(look(newer)).rejects.toMatchObject({ app: '1.2.3' });
  await expect(look(newer)).rejects.toBeInstanceOf(NewerFormat);

  // This would fill the memory of the computer.
  const costly = Buffer.from(
    made.toString('latin1').replace('"N":131072', '"N":9999999'),
    'latin1',
  );
  await expect(look(costly)).rejects.toBeInstanceOf(DamagedBackup);
});

test('two files with the same password have nothing in common', async () => {
  const password = await keyFromPassword(PASSWORD);
  const make = async (): Promise<Buffer> => {
    const handle = await open(file, 'w');
    const sealer = await Sealer.start(handle, '1.0.0', password);
    await sealer.write(some(5000));
    await sealer.finish();
    await handle.close();
    return readFile(file);
  };
  const [one, two] = [await make(), await make()];
  expect(one.subarray(-4000).equals(two.subarray(-4000))).toBe(false);
});
