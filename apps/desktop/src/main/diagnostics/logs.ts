/** The newest part of the app's own log, line by line. */
import { open, stat } from 'node:fs/promises';
import { setImmediate as breathe } from 'node:timers/promises';

import { isCleanEngineLine } from '../engine/stderr';
import { KEEP_LOGS } from '../log';

/** More than this does not help support, and nobody can read it before sharing. */
export const MAX_LOG = 20 * 1024 * 1024;
const LINE = /^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z) (app|engine) (.*)$/;

export interface RecentLog {
  /** The oldest first. */
  lines: string[];
  /** All log files together, in bytes. */
  size: number;
  /** How much of that is too old to be here. */
  tooOld: number;
  /** Lines that nobody but another program can have written. They are not here. */
  unknown: number;
}

interface Filters {
  /** For the notes of the app. */
  hideAll(text: string): string;
  /** For the lines of the engine, whose form is checked. */
  hideWords(text: string): string;
}

export async function recentLog(file: string, hide: Filters, limit = MAX_LOG): Promise<RecentLog> {
  const files = Array.from({ length: KEEP_LOGS }, (_, age) =>
    age === 0 ? file : `${file}.${age}`,
  );
  const parts: string[] = [];
  let size = 0;
  let room = limit;
  // From the newest file back, until there is no room any more.
  for (const one of files) {
    const bytes = await stat(one).then(
      (found) => found.size,
      () => 0,
    );
    size += bytes;
    const wanted = Math.min(bytes, room);
    room -= wanted;
    if (wanted > 0) parts.unshift(await readEnd(one, bytes, wanted));
  }
  const result: RecentLog = { lines: [], size, tooOld: size - (limit - room), unknown: 0 };
  let seen = 0;
  for (const line of parts.join('').split('\n')) {
    seen += 1;
    // The window must stay alive while many lines are read.
    if (seen % 20_000 === 0) await breathe();
    if (line === '') continue;
    const [, at, source, text = ''] = LINE.exec(line) ?? [];
    if (!at) result.unknown += 1;
    else if (source === 'app') result.lines.push(`${at} app ${hide.hideAll(text)}`);
    else if (isCleanEngineLine(text)) result.lines.push(`${at} engine ${hide.hideWords(text)}`);
    else result.unknown += 1;
  }
  return result;
}

/** The last `wanted` bytes. A line that would be cut in the middle is not there. */
async function readEnd(file: string, size: number, wanted: number): Promise<string> {
  const handle = await open(file, 'r');
  try {
    const buffer = Buffer.alloc(wanted);
    const { bytesRead } = await handle.read(buffer, 0, wanted, size - wanted);
    const text = buffer.toString('utf8', 0, bytesRead);
    return wanted === size ? text : text.slice(text.indexOf('\n') + 1);
  } finally {
    await handle.close();
  }
}
