/**
 * What is inside a backup: files one after the other, each with a line about it.
 *
 *   length (4 bytes), line (JSON)            { "path": "artifacts/ab/…" }
 *   length (4 bytes), a part of the content  as often as needed
 *   0 (4 bytes)                              the end of this file
 *
 * The first line is `about`, without content. The last one is `end`, with the number of files.
 */
import type { FileHandle } from 'node:fs/promises';

import { DamagedBackup, type Sealer } from './seal';

const PART = 1024 * 1024;
const MAX_LINE = 1024 * 1024;

type Line<About> = { about: About } | { path: string } | { end: { files: number } };

export class ArchiveWriter<About> {
  private files = 0;
  constructor(private readonly sealer: Sealer) {}

  async start(about: About): Promise<void> {
    await this.line({ about });
  }

  /** Copies what the file holds now. It may grow meanwhile, as the log of a run does. */
  async add(path: string, file: FileHandle, copied: (bytes: number) => void): Promise<void> {
    await this.line({ path });
    this.files += 1;
    const { size } = await file.stat();
    const part = Buffer.allocUnsafe(PART);
    for (let at = 0; at < size; ) {
      const { bytesRead } = await file.read(part, 0, Math.min(PART, size - at), at);
      if (bytesRead === 0) break;
      await this.sealer.write(number(bytesRead));
      await this.sealer.write(part.subarray(0, bytesRead));
      at += bytesRead;
      copied(bytesRead);
    }
    await this.sealer.write(number(0));
  }

  async finish(): Promise<void> {
    await this.line({ end: { files: this.files } });
    await this.sealer.finish();
  }

  private async line(line: Line<About>): Promise<void> {
    const text = Buffer.from(JSON.stringify(line));
    await this.sealer.write(number(text.length));
    await this.sealer.write(text);
  }
}

/** Reads all of it. `file` gets the name of each file, and its content part by part. */
export async function readArchive<About>(
  content: AsyncIterable<Buffer>,
  file: (path: string, parts: AsyncIterable<Buffer>) => Promise<void>,
): Promise<About> {
  const reader = new Reader(content);
  const first = await reader.line<About>();
  if (!('about' in first)) throw new DamagedBackup();
  for (let files = 0; ; files += 1) {
    const line = await reader.line<About>();
    if ('end' in line) {
      if (line.end.files !== files || !(await reader.atEnd())) throw new DamagedBackup();
      return first.about;
    }
    if (!('path' in line) || typeof line.path !== 'string') throw new DamagedBackup();
    const parts = reader.parts();
    await file(line.path, parts);
    for await (const _ of parts); // What `file` did not want.
  }
}

class Reader {
  private readonly source: AsyncIterator<Buffer>;
  private have: Buffer = Buffer.alloc(0);

  constructor(content: AsyncIterable<Buffer>) {
    this.source = content[Symbol.asyncIterator]();
  }

  async line<About>(): Promise<Line<About>> {
    const length = await this.number();
    if (length === 0 || length > MAX_LINE) throw new DamagedBackup();
    try {
      return JSON.parse((await this.take(length)).toString('utf8')) as Line<About>;
    } catch (error) {
      throw error instanceof SyntaxError ? new DamagedBackup() : error;
    }
  }

  async *parts(): AsyncGenerator<Buffer> {
    for (let length = await this.number(); length > 0; length = await this.number()) {
      if (length > PART) throw new DamagedBackup();
      yield await this.take(length);
    }
  }

  async atEnd(): Promise<boolean> {
    return this.have.length === 0 && !(await this.more());
  }

  private async number(): Promise<number> {
    return (await this.take(4)).readUInt32BE(0);
  }

  private async take(length: number): Promise<Buffer> {
    while (this.have.length < length) {
      if (!(await this.more())) throw new DamagedBackup();
    }
    const taken = this.have.subarray(0, length);
    this.have = this.have.subarray(length);
    return taken;
  }

  private async more(): Promise<boolean> {
    const next = await this.source.next();
    if (next.done) return false;
    this.have = this.have.length === 0 ? next.value : Buffer.concat([this.have, next.value]);
    return true;
  }
}

function number(value: number): Buffer {
  const bytes = Buffer.alloc(4);
  bytes.writeUInt32BE(value);
  return bytes;
}
