/**
 * Files and folders that the user chose, under random names.
 *
 * The window gets the name only, so a script in it can neither learn a path nor ask
 * for a file that the user did not pick.
 */
import { randomUUID } from 'node:crypto';
import { stat, statfs } from 'node:fs/promises';
import path from 'node:path';

import type { FileHandle } from '../preload/contract';

const MAX_HANDLES = 100_000;

export class FileHandles {
  private readonly paths = new Map<string, { path: string; kind: FileHandle['kind'] }>();

  async add(file: string, kind?: 'save'): Promise<FileHandle | null> {
    let handle: Omit<FileHandle, 'id'>;
    if (kind === 'save') {
      handle = { kind, name: path.basename(file), ...(await freeSpace(path.dirname(file))) };
    } else {
      try {
        const info = await stat(file);
        if (info.isDirectory()) handle = { kind: 'folder', name: path.basename(file) || file };
        else if (info.isFile())
          handle = { kind: 'file', name: path.basename(file), size: info.size };
        else return null;
      } catch {
        return null;
      }
    }
    if (this.paths.size >= MAX_HANDLES) throw new Error('Too many files are open in this window.');
    const id = randomUUID();
    this.paths.set(id, { path: file, kind: handle.kind });
    return { id, ...handle };
  }

  async addAll(files: readonly string[]): Promise<FileHandle[]> {
    const handles = await Promise.all(files.map((file) => this.add(file)));
    return handles.filter((handle) => handle !== null);
  }

  /** The path behind a handle, or null when it is unknown or of another kind. */
  resolve(id: string, kind: FileHandle['kind']): string | null {
    const entry = this.paths.get(id);
    return entry?.kind === kind ? entry.path : null;
  }

  release(ids: readonly string[]): void {
    for (const id of ids) this.paths.delete(id);
  }
}

/** Empty when the system does not say it, for example for some network folders. */
async function freeSpace(folder: string): Promise<{ freeBytes?: number }> {
  try {
    const { bavail, bsize } = await statfs(folder);
    return { freeBytes: bavail * bsize };
  } catch {
    return {};
  }
}
