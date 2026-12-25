/**
 * Loads the files of a release through the engine. The main process has no way to the
 * network of its own, so every request passes the same check and the same log as the rest.
 */
import { IncomingMessage } from 'node:http';

import type { Problem } from '../../preload/contract';
import type { EngineClient } from '../engine/client';
import { brokenOff, engineAway, onlyFromFile, UpdateFailed } from './problems';
import type { Loading } from './updater';

const FILE = '/api/v1/desktop/updates/file';

export async function fetchThroughEngine(
  client: EngineClient,
  address: string,
  name: string,
  from: number,
  signal: AbortSignal,
): Promise<Loading> {
  const answer = await client.open(FILE, { address, name, start: from }, signal);
  if (!(answer instanceof IncomingMessage)) throw new UpdateFailed(problemIn(answer.body));
  return { resumed: from > 0 && answer.statusCode === 206, chunks: whole(answer) };
}

/** A connection that breaks off must not look like the end of the file. */
async function* whole(answer: IncomingMessage): AsyncGenerator<Uint8Array> {
  try {
    yield* answer as AsyncIterable<Buffer>;
  } catch {
    throw new UpdateFailed(brokenOff());
  }
}

function problemIn(body: Uint8Array): Problem {
  try {
    const value = JSON.parse(new TextDecoder().decode(body)) as Problem;
    if (value.code === 'core.not_found') return onlyFromFile();
    if (value.code !== 'engine_not_ready' && value.detail && value.next_step) return value;
  } catch {
    // The engine always sends a problem, unless it ends in this moment.
  }
  return engineAway();
}

/** Only HTTPS, and only a folder: no name, password or query that would end up in a log. */
export function checkUpdateAddress(text: string): string | null {
  if (text === '') return '';
  try {
    const url = new URL(text);
    if (url.protocol !== 'https:' || url.username || url.password || url.search || url.hash) {
      return null;
    }
    return url.href.replace(/\/+$/, '');
  } catch {
    return null;
  }
}
