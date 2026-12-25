/**
 * The log of the desktop app itself, and the engine's standard error.
 *
 * It never holds document text, prompts or secrets: our own notes are fixed sentences,
 * and the engine has the same rule for its log (docs/architecture.md).
 */
import { appendFileSync, mkdirSync, renameSync, statSync } from 'node:fs';
import path from 'node:path';

const MAX_SIZE = 5 * 1024 * 1024;
/** The file itself, and the ones before it with `.1` and `.2` behind the name. */
export const KEEP_LOGS = 3;

export class LogFile {
  private size: number;

  constructor(readonly file: string) {
    mkdirSync(path.dirname(file), { recursive: true });
    this.size = sizeOf(file);
  }

  write(source: 'app' | 'engine', text: string): void {
    const line = `${new Date().toISOString()} ${source} ${text}\n`;
    try {
      if (this.size + line.length > MAX_SIZE) this.rotate();
      appendFileSync(this.file, line);
      this.size += Buffer.byteLength(line);
    } catch {
      // A full disk must not stop the app because of its log.
    }
  }

  private rotate(): void {
    for (let number = KEEP_LOGS - 1; number >= 1; number -= 1) {
      const older = number === 1 ? this.file : `${this.file}.${number - 1}`;
      try {
        renameSync(older, `${this.file}.${number}`);
      } catch {
        // There is no such file yet.
      }
    }
    this.size = 0;
  }
}

function sizeOf(file: string): number {
  try {
    return statSync(file).size;
  } catch {
    return 0;
  }
}
