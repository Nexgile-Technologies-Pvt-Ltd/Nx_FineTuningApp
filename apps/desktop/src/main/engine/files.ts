/** Finds out whether the files of the engine are as they were installed. */
import { readdir, readFile, stat } from 'node:fs/promises';
import path from 'node:path';

import { damagedFileProblem, leftoverFileProblem, type StartProblem } from './problems';

const AT_ONCE = 64;

/** The system's file manager writes these into any folder that somebody looks at. */
const BY_FILE_MANAGERS = new Set(['.DS_Store', 'Thumbs.db', 'desktop.ini']);

/** Path inside the engine folder, always with `/`, to size and digest. */
type FileList = Map<string, [size: number, digest: string]>;

async function readFileList(engineFolder: string): Promise<FileList | null> {
  try {
    const text = await readFile(path.join(engineFolder, 'files.json'), 'utf8');
    return new Map(Object.entries(JSON.parse(text) as Record<string, [number, string]>));
  } catch {
    return null;
  }
}

/**
 * Compares the engine folder with the list that `build/engine.py` wrote. Null when every
 * file is there, or when there is no list, as in development.
 *
 * It looks at the size only. That finds a file that was removed or cut, and takes less
 * than a second. The signature of the installer covers the content.
 */
export async function findDamagedFile(engineFolder: string): Promise<StartProblem | null> {
  const list = [...((await readFileList(engineFolder)) ?? [])];
  for (let at = 0; at < list.length; at += AT_ONCE) {
    const results = await Promise.all(
      list.slice(at, at + AT_ONCE).map(async ([name, [size]]) => {
        const file = path.join(engineFolder, ...name.split('/'));
        try {
          return (await stat(file)).size === size ? null : damagedFileProblem(file, 'changed');
        } catch {
          return damagedFileProblem(file, 'missing');
        }
      }),
    );
    const found = results.find((result) => result !== null);
    if (found) return found;
  }
  return null;
}

/**
 * Finds a file that this version did not bring, so one that an update left behind. The
 * engine finds its modules by looking into folders, so an old file could still take part.
 */
export async function findLeftoverFile(engineFolder: string): Promise<StartProblem | null> {
  const list = await readFileList(engineFolder);
  if (!list) return null;
  const python = path.join(engineFolder, 'python');
  for (const entry of await readdir(python, { recursive: true, withFileTypes: true })) {
    if (entry.isDirectory() || BY_FILE_MANAGERS.has(entry.name)) continue;
    const file = path.join(entry.parentPath, entry.name);
    const name = path.relative(engineFolder, file).split(path.sep).join('/');
    if (!list.has(name)) return leftoverFileProblem(file);
  }
  return null;
}
