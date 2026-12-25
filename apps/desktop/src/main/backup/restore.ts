/** Checks a backup, and restores it as a new workspace. */
import { randomBytes } from 'node:crypto';
import { mkdir, open, readdir, rename, rm, statfs, writeFile } from 'node:fs/promises';
import path from 'node:path';

import { compareVersions } from '../updates/release';
import { check, type Checked, unpack } from './contents';
import type { Engine } from './engine';
import { KEY_FILE, WORKSPACE_FILE } from './places';
import { BackupFailed, folderNotEmpty, newerApp, noSpace } from './problems';
import { NewerFormat, OpenBackup } from './seal';

const FORMAT_OF_A_WORKSPACE = 1;
const LOOK_AGAIN = 3000;

export interface CheckedBackup extends Checked {
  file: string;
  key: Buffer;
}

/** Refuses the backup of a newer app before anybody types a password. */
export async function refuseNewer(file: string, running: string): Promise<void> {
  const handle = await open(file, 'r');
  try {
    const { app } = await OpenBackup.look(handle);
    if (compareVersions(app, running) > 0) throw new BackupFailed(newerApp(app, running));
  } catch (error) {
    if (error instanceof NewerFormat) throw new BackupFailed(newerApp(error.app, running));
    throw error;
  } finally {
    await handle.close();
  }
}

/** Reads the whole file. Nothing is written. */
export async function checkBackup(
  file: string,
  password: string,
  signal: AbortSignal,
  progress: (done: number, total: number) => void,
): Promise<CheckedBackup> {
  const handle = await open(file, 'r');
  try {
    const backup = await OpenBackup.open(handle, password);
    const found = await check(backup, signal, (done) => progress(done, backup.size));
    return { ...found, file, key: backup.key };
  } finally {
    await handle.close();
  }
}

export interface Restored {
  workspaceId: string;
  secrets: { label: string; route: string | null }[];
  /** This computer cannot keep the key, and nobody has a recovery key. */
  needsRecoveryKey: boolean;
}

export interface Place {
  /** A folder that is new or empty. */
  folder: string;
  /** The folder of the base models of this computer. */
  models: string;
  id: string;
}

export interface Steps {
  progress(done: number, total: number): void;
  opening(): void;
  waitingFor(what: string): void;
}

export async function restoreBackup(
  engine: Engine,
  backup: CheckedBackup,
  { folder, models, id }: Place,
  signal: AbortSignal,
  steps: Steps,
): Promise<Restored> {
  const { about, bytes } = backup;
  const before = await engine.open();
  await takeFolder(folder, bytes);
  try {
    const handle = await open(backup.file, 'r');
    try {
      const opened = await OpenBackup.withKey(handle, backup.key);
      const target = { folder, models, workspaceId: id };
      await unpack(opened, target, signal, (done) => steps.progress(done, opened.size));
    } finally {
      await handle.close();
    }
    const names = (await engine.workspaces()).map(({ name }) => name);
    await replaceFile(
      path.join(folder, WORKSPACE_FILE),
      JSON.stringify({
        format: FORMAT_OF_A_WORKSPACE,
        id,
        name: freeName(about.workspace.name, names),
        created_at: about.workspace.createdAt,
        app_version: about.app,
      }),
    );
    steps.opening();
    await openWhenFree(engine, folder, about.key.recovery, signal, steps);
    const { key_is_saved } = await engine.key();
    const own = JSON.parse(about.key.own) as { recovery: unknown };
    await replaceFile(path.join(folder, KEY_FILE), about.key.own);
    await engine.noteRestored(about.madeAt, about.app);
    return {
      workspaceId: id,
      secrets: await engine.secretsToEnter(),
      needsRecoveryKey: !key_is_saved && !own.recovery,
    };
  } catch (error) {
    if (before) await engine.reopen(before.id).catch(() => undefined);
    await engine.forget(folder).catch(() => undefined);
    await rm(folder, { recursive: true, force: true, maxRetries: 10 }).catch(() => undefined);
    throw error;
  }
}

/** Another workspace may have a job that cannot pause. Then the restored one waits for its end. */
async function openWhenFree(
  engine: Engine,
  folder: string,
  key: string,
  signal: AbortSignal,
  steps: Steps,
): Promise<void> {
  for (;;) {
    signal.throwIfAborted();
    const waitFor = await engine.openFolder(folder, key);
    if (waitFor === null) return;
    steps.waitingFor(waitFor);
    await new Promise((resolve) => setTimeout(resolve, LOOK_AGAIN));
  }
}

async function takeFolder(folder: string, needed: number): Promise<void> {
  await mkdir(folder, { recursive: true });
  if ((await readdir(folder)).length > 0) throw new BackupFailed(folderNotEmpty());
  const disk = await statfs(folder);
  const free = disk.bavail * disk.bsize;
  if (free < needed * 1.05) throw new BackupFailed(noSpace(needed, free));
}

export function freeName(name: string, taken: readonly string[]): string {
  if (!taken.includes(name)) return name;
  for (let number = 1; ; number += 1) {
    const other = `${name} (restored${number > 1 ? ` ${number}` : ''})`;
    if (!taken.includes(other)) return other;
  }
}

async function replaceFile(file: string, text: string): Promise<void> {
  await writeFile(`${file}.new`, text, { flush: true });
  await rename(`${file}.new`, file);
}

/** Like the IDs that the engine makes: the time first (UUID version 7). */
export function newId(now = Date.now()): string {
  const bytes = randomBytes(16);
  bytes.writeUIntBE(now, 0, 6);
  bytes[6] = 0x70 | ((bytes[6] ?? 0) & 0x0f);
  bytes[8] = 0x80 | ((bytes[8] ?? 0) & 0x3f);
  const hex = bytes.toString('hex');
  return [0, 8, 12, 16, 20].map((at, n) => hex.slice(at, [8, 12, 16, 20, 32][n])).join('-');
}
