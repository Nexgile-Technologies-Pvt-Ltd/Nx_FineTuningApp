/** Writes a file that the user chose a name for. */
import { randomUUID } from 'node:crypto';
import { rename, rm } from 'node:fs/promises';

import type { Problem } from '../preload/contract';

/** The file appears under its name only when it is complete. An older one stays until then. */
export async function saveWhole(
  target: string,
  write: (partial: string) => Promise<void>,
): Promise<void> {
  const partial = `${target}.${randomUUID().slice(0, 8)}.part`;
  try {
    await write(partial);
    await rename(partial, target);
  } catch (error) {
    // On a disk that is gone, this fails as well, and the first mistake tells more.
    await rm(partial, { force: true }).catch(() => undefined);
    throw error;
  }
}

export function diskProblem(error: unknown): Problem {
  const code = (error as NodeJS.ErrnoException).code;
  if (code === 'ENOSPC') {
    return {
      status: 507,
      code: 'disk_full',
      detail: 'The disk has no space left for this file. Nothing was saved.',
      next_step: 'Free some space or choose another disk, then try again.',
    };
  }
  if (code === 'ENOENT') {
    return {
      status: 404,
      code: 'file_missing',
      detail: 'The file or its folder is no longer there.',
      next_step: 'Choose the file again.',
    };
  }
  return {
    status: 403,
    code: 'file_refused',
    detail: 'The computer does not let the app use this file or folder.',
    next_step: 'Choose another place, or change the rights of the folder.',
  };
}
