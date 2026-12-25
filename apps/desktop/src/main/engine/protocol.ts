/**
 * What the app and the engine say to each other over standard input and output.
 *
 * App to engine, one JSON object a line:
 *   {"protocol": 1, "token": "...", "first_workspace": "ask"}
 *                                     first line, before the engine opens a port. "ask": when there
 *                                     is no workspace yet, the user chooses its name and folder
 *   {"command": "shutdown"}           finish writes, then exit with code 0
 *   (end of input)                    the app is gone, so do the same clean stop
 *
 * Engine to app, one JSON object a line. Logs go to standard error.
 *   {"event": "progress", "step": "...", "done": 2, "total": 5}
 *   {"event": "ready", "protocol": 1, "port": 49731, "version": "0.1.0"}
 *   {"event": "failed", "code": "...", "detail": "...", "next_step": "..."}
 */
import type { Problem } from '../../preload/contract';

export const PROTOCOL = 1;

export type EngineMessage =
  | { event: 'progress'; step: string; done?: number; total?: number }
  | { event: 'ready'; protocol: number; port: number; version: string }
  | { event: 'failed'; problem: Problem };

/**
 * `ask` makes a job wait that a crash or a power cut stopped, so that the user decides whether
 * it goes on. With `go_on` it goes on by itself.
 */
export type InterruptedJobs = 'ask' | 'go_on';

export const helloLine = (token: string, interruptedJobs: InterruptedJobs = 'ask'): string =>
  `${JSON.stringify({
    protocol: PROTOCOL,
    token,
    first_workspace: 'ask',
    interrupted_jobs: interruptedJobs,
  })}\n`;
export const shutdownLine = `${JSON.stringify({ command: 'shutdown' })}\n`;

/** Null for a line that is not a message, such as a stray `print` of a library. */
export function parseEngineLine(line: string): EngineMessage | null {
  let value: Record<string, unknown>;
  try {
    const parsed: unknown = JSON.parse(line);
    if (typeof parsed !== 'object' || parsed === null) return null;
    value = parsed as Record<string, unknown>;
  } catch {
    return null;
  }
  const text = (name: string, fallback: string): string => {
    const field = value[name];
    return typeof field === 'string' && field !== '' ? field.slice(0, 2000) : fallback;
  };
  switch (value['event']) {
    case 'progress': {
      const message: EngineMessage = {
        event: 'progress',
        step: text('step', 'Starting the engine'),
      };
      if (typeof value['done'] === 'number') message.done = value['done'];
      if (typeof value['total'] === 'number') message.total = value['total'];
      return message;
    }
    case 'ready': {
      const port = value['port'];
      if (typeof port !== 'number' || !Number.isInteger(port) || port < 1 || port > 65535)
        return null;
      return {
        event: 'ready',
        protocol: Number(value['protocol']),
        port,
        version: text('version', ''),
      };
    }
    case 'failed':
      return {
        event: 'failed',
        problem: {
          status: 500,
          code: text('code', 'engine_failed'),
          detail: text('detail', 'The engine could not start.'),
          next_step: text(
            'next_step',
            'Try again. If it happens again, create a diagnostics file.',
          ),
        },
      };
    default:
      return null;
  }
}

/** Calls `onLine` for each full line, however the text arrives. Very long lines are dropped. */
export function lineReader(
  onLine: (line: string) => void,
  maxLength = 64 * 1024,
): (chunk: Buffer) => void {
  const decoder = new TextDecoder('utf-8');
  let rest = '';
  let skipping = false;
  return (chunk) => {
    const lines = (rest + decoder.decode(chunk, { stream: true })).split('\n');
    rest = lines.pop() ?? '';
    for (const line of lines) {
      if (!skipping) onLine(line.replace(/\r$/, ''));
      skipping = false;
    }
    if (rest.length > maxLength) {
      rest = '';
      skipping = true;
    }
  };
}
