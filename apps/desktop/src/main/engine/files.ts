/** Finds out whether the files of the engine are still as they were installed. */
import { readFile, stat } from 'node:fs/promises';
import path from 'node:path';

import { damagedFileProblem, type StartProblem } from './problems';

const AT_ONCE = 64;

/**
 * Compares the engine folder with the list that `build/engine.py` wrote. Null when every
 * file is there, or when there is no list, as in development.
 *
 * It looks at the size only. That finds a file that was removed or cut, and takes less
 * than a second. The signature of the installer covers the content.
 */
export async function findDamagedFile(engineFolder: string): Promise<StartProblem | null> {
  let list: [string, [number, string]][];
  try {
    const text = await readFile(path.join(engineFolder, 'files.json'), 'utf8');
    list = Object.entries(JSON.parse(text) as Record<string, [number, string]>);
  } catch {
    return null;
  }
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
