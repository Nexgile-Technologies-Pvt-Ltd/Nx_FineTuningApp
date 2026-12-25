/**
 * Puts the path of a chosen file or folder into a request to the engine.
 *
 * A screen writes `{ "$handle": "<id>" }` where the engine expects a path. The main process
 * puts the path there, so the window never learns it.
 */
import type { FileHandles } from './file-handles';

const KEY = '$handle';
const MAX_DEPTH = 100;

export class UnknownHandle extends Error {}

export function putPaths(value: unknown, files: FileHandles, depth = 0): unknown {
  if (typeof value !== 'object' || value === null || ArrayBuffer.isView(value)) return value;
  if (depth > MAX_DEPTH) throw new RangeError('The request is nested too deeply.');
  if (Array.isArray(value)) return value.map((item) => putPaths(item, files, depth + 1));
  const entries = Object.entries(value);
  const [first] = entries;
  if (entries.length === 1 && first?.[0] === KEY && typeof first[1] === 'string') {
    const found = files.resolve(first[1], 'folder') ?? files.resolve(first[1], 'file');
    if (found === null) throw new UnknownHandle();
    return found;
  }
  return Object.fromEntries(entries.map(([key, item]) => [key, putPaths(item, files, depth + 1)]));
}

/** The same for a request whose JSON is already text. */
export function putPathsInText(text: string, files: FileHandles): string {
  if (!text.includes(`"${KEY}"`)) return text;
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    return text; // The engine says what is wrong with it.
  }
  return JSON.stringify(putPaths(value, files));
}
