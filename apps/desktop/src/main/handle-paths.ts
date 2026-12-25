/**
 * Puts the path of a chosen file or folder into a request to the engine.
 *
 * A screen writes `{ "$handle": "<id>" }` where the engine expects a path. The main process
 * puts the path there, so the window never learns it. With `"child": "<name>"` beside it, the
 * path is that of a folder with this name inside the chosen folder. It does not have to exist.
 */
import path from 'node:path';

import type { FileHandles } from './file-handles';

const KEY = '$handle';
const CHILD = 'child';
const MAX_DEPTH = 100;

export class UnknownHandle extends Error {}
/** The path of a file on this computer means nothing on a team server. */
export class PathForServer extends Error {}

/** Finds no file, and says so when a request has one. */
export const NO_FILES: Pick<FileHandles, 'resolve'> = {
  resolve: () => {
    throw new PathForServer();
  },
};

export function putPaths(value: unknown, files: Pick<FileHandles, 'resolve'>, depth = 0): unknown {
  if (typeof value !== 'object' || value === null || ArrayBuffer.isView(value)) return value;
  if (depth > MAX_DEPTH) throw new RangeError('The request is nested too deeply.');
  if (Array.isArray(value)) return value.map((item) => putPaths(item, files, depth + 1));
  const entries = Object.entries(value);
  const { [KEY]: id, [CHILD]: child } = value as Record<string, unknown>;
  if (typeof id === 'string' && entries.length === 1) {
    const found = files.resolve(id, 'folder') ?? files.resolve(id, 'file');
    if (found === null) throw new UnknownHandle();
    return found;
  }
  if (typeof id === 'string' && typeof child === 'string' && entries.length === 2) {
    const found = files.resolve(id, 'folder');
    if (found === null) throw new UnknownHandle();
    return path.join(found, folderName(child));
  }
  return Object.fromEntries(entries.map(([key, item]) => [key, putPaths(item, files, depth + 1)]));
}

/** The same for a request whose JSON is already text. */
export function putPathsInText(text: string, files: Pick<FileHandles, 'resolve'>): string {
  if (!text.includes(`"${KEY}"`)) return text;
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    return text; // The engine says what is wrong with it.
  }
  return JSON.stringify(putPaths(value, files));
}

/** Turns any text into the name of one folder that Windows, macOS and Linux accept. */
export function folderName(text: string): string {
  const name = [...text.normalize('NFC')]
    .map((char) => (char < ' ' || '<>:"/\\|?*\u007f'.includes(char) ? ' ' : char))
    .join('')
    .replace(/\s+/g, ' ')
    .slice(0, 60)
    // Windows drops dots and spaces at the end. A dot at the start hides a folder on the other systems.
    .replace(/^[. ]+|[. ]+$/g, '');
  // https://learn.microsoft.com/windows/win32/fileio/naming-a-file#naming-conventions
  const reserved = /^(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])(\.|$)/i.test(name);
  return name === '' || reserved ? `Workspace ${name}`.trim() : name;
}
