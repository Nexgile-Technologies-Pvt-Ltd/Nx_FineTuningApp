/** Makes one backup file. */
import { open, rm, statfs } from 'node:fs/promises';
import path from 'node:path';

import { saveWhole } from '../save-file';
import { type About, filesOf, type LeftOut, pack } from './contents';
import type { Engine } from './engine';
import type { KeptModel } from './models';
import { BackupFailed, FAT32_LIMIT, noSpace, placeIsGone, tooLargeForDisk } from './problems';
import { type PasswordKey, Sealer } from './seal';

export const ENDING = '.nxbackup';
/** What the file has beside the content: tags, names and the start. */
const EXTRA = 1.001;
const FAT32 = 0x4d44;

export interface Order {
  target: string;
  password: PasswordKey;
  /** The base models of the workspace, and whether they go into the file. */
  models: readonly KeptModel[];
  withModels: boolean;
  /** The version of the app that runs. */
  app: string;
}

export interface Made {
  at: string;
  bytes: number;
  leftOut: LeftOut[];
}

export async function makeBackup(
  engine: Engine,
  order: Order,
  signal: AbortSignal,
  progress: (done: number, total: number) => void,
): Promise<Made> {
  const { target, models, withModels, app } = order;
  await checkDisk(target, 0);
  const copy = await engine.copyDatabase(signal);
  try {
    const { folder, name, created_at } = copy;
    const files = await filesOf({
      folder,
      database: copy.database,
      models: withModels ? models : [],
    });
    const total = files.reduce((sum, { bytes }) => sum + bytes, 0);
    const expected = Math.ceil(total * EXTRA) + files.length * 300 + 100_000;
    await checkDisk(target, expected);
    const leftOut = withModels
      ? []
      : models.map(({ name, bytes, canLoadAgain }) => ({ name, bytes, canLoadAgain }));
    const about: About = {
      app,
      madeAt: copy.made_at,
      workspace: { name, createdAt: created_at },
      key: { recovery: copy.recovery_key, file: copy.key_file, own: copy.own_key_file },
      leftOut,
    };
    let bytes = 0;
    try {
      await saveWhole(target, async (partial) => {
        const file = await open(partial, 'wx');
        try {
          const sealer = await Sealer.start(file, app, order.password);
          let done = 0;
          await pack(sealer, about, files, (more) => {
            signal.throwIfAborted();
            done += more;
            bytes = sealer.written;
            progress(done, total);
          });
          signal.throwIfAborted();
          await file.sync();
          bytes = sealer.written;
        } finally {
          // A disk that is gone cannot close a file either. The first mistake tells more.
          await file.close().catch(() => undefined);
        }
      });
    } catch (error) {
      throw stoppedAtLimit(error, bytes) ? new BackupFailed(tooLargeForDisk(expected)) : error;
    }
    return { at: copy.made_at, bytes, leftOut };
  } finally {
    // It was made for this backup, and would push an older daily copy out.
    await rm(copy.database, { force: true, maxRetries: 5 }).catch(() => undefined);
  }
}

/** The systems name this mistake differently, so the size decides. */
function stoppedAtLimit(error: unknown, written: number): boolean {
  if (!(error instanceof Error) || error.name === 'AbortError') return false;
  const { code } = error as NodeJS.ErrnoException;
  return code === 'EFBIG' || (written > FAT32_LIMIT - 2 ** 22 && written <= FAT32_LIMIT);
}

/** Finds out in seconds what would otherwise stop the backup after an hour. */
async function checkDisk(target: string, needed: number): Promise<void> {
  const disk = await statfs(path.dirname(target)).catch((error: NodeJS.ErrnoException) => {
    if (error.code === 'ENOENT') throw new BackupFailed(placeIsGone());
    return null; // Some network folders do not say.
  });
  if (!disk) return;
  // Only Linux names the format. The others find out while writing.
  if (process.platform === 'linux' && disk.type === FAT32 && needed > FAT32_LIMIT) {
    throw new BackupFailed(tooLargeForDisk(needed));
  }
  const free = disk.bavail * disk.bsize;
  if (free < needed) throw new BackupFailed(noSpace(needed, free));
}
