/**
 * The file format of a backup: a short readable start, then encrypted pieces.
 *
 *   "NXBACKUP"   8 bytes
 *   format       1 byte
 *   length       4 bytes, of the start
 *   start        JSON: the version of the app, and what turns the password into the key
 *   pieces       AES-256-GCM, each with a tag of 16 bytes
 *
 * The first piece is empty, so a wrong password is known at once. All others hold 1 MiB, but
 * the last one. The nonce of a piece holds its number and whether it is the last, so nobody can
 * leave out, move or cut off a piece (the STREAM construction, https://eprint.iacr.org/2015/189).
 * The choices are in docs/decisions/E03.7.md.
 */
import {
  createCipheriv,
  createDecipheriv,
  createHash,
  hkdfSync,
  randomBytes,
  scrypt,
} from 'node:crypto';
import type { FileHandle } from 'node:fs/promises';

/** What the writer needs of a file. */
export type Output = Pick<FileHandle, 'write'>;

const MAGIC = Buffer.from('NXBACKUP');
const FORMAT = 1;
const PIECE = 1024 * 1024;
const TAG = 16;
const MAX_START = 4096;
const CIPHER = 'aes-256-gcm';

/** https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html#scrypt */
const COST = { N: 2 ** 17, r: 8, p: 1 };

interface Start {
  app: string;
  scrypt: { N: number; r: number; p: number; salt: string };
  /** A new one for each file, so that no two files share a key. */
  salt: string;
}

/** What the password became. A schedule keeps this, and never the password itself. */
export interface PasswordKey {
  key: Buffer;
  salt: Buffer;
}

export class NotABackup extends Error {}
export class WrongPassword extends Error {}
export class DamagedBackup extends Error {}
export class NewerFormat extends Error {
  constructor(readonly app: string) {
    super(`This backup was made by version ${app}.`);
  }
}

export async function keyFromPassword(
  password: string,
  salt: Buffer = randomBytes(32),
  cost = COST,
): Promise<PasswordKey> {
  // Two keyboards can write the same letter in two ways.
  const text = password.normalize('NFKC');
  const key = await new Promise<Buffer>((resolve, reject) => {
    const maxmem = 256 * cost.N * cost.r;
    scrypt(text, salt, 32, { ...cost, maxmem }, (error, made) =>
      error ? reject(error) : resolve(made),
    );
  });
  return { key, salt };
}

const keyOfFile = ({ key }: PasswordKey, salt: Buffer): Buffer =>
  Buffer.from(hkdfSync('sha256', key, salt, 'nx backup 1', 32));

function nonce(number: number, last: boolean): Buffer {
  const value = Buffer.alloc(12);
  value.writeUIntBE(number, 5, 6);
  value[11] = last ? 1 : 0;
  return value;
}

/** Writes to a file that is open. Nothing readable leaves this class but the start. */
export class Sealer {
  private readonly pending = Buffer.allocUnsafe(PIECE);
  private filled = 0;
  private number = 0;
  /** How large the file is so far. */
  written = 0;
  private constructor(
    private readonly file: Output,
    private readonly key: Buffer,
    private readonly about: Buffer,
  ) {}

  static async start(file: Output, app: string, password: PasswordKey): Promise<Sealer> {
    const salt = randomBytes(32);
    const { N, r, p } = COST;
    const text = JSON.stringify({
      app,
      scrypt: { N, r, p, salt: password.salt.toString('base64') },
      salt: salt.toString('base64'),
    } satisfies Start);
    const start = Buffer.concat([MAGIC, Buffer.from([FORMAT, 0, 0, 0, 0]), Buffer.from(text)]);
    start.writeUInt32BE(Buffer.byteLength(text), MAGIC.length + 1);
    const about = createHash('sha256').update(start).digest();
    const sealer = new Sealer(file, keyOfFile(password, salt), about);
    await sealer.put(start);
    await sealer.seal(false);
    return sealer;
  }

  async write(data: Uint8Array): Promise<void> {
    for (let at = 0; at < data.length; ) {
      // Only now is it known that the full piece is not the last one.
      if (this.filled === PIECE) await this.seal(false);
      const part = data.subarray(at, at + PIECE - this.filled);
      this.pending.set(part, this.filled);
      this.filled += part.length;
      at += part.length;
    }
  }

  async finish(): Promise<void> {
    await this.seal(true);
  }

  private async seal(last: boolean): Promise<void> {
    const cipher = createCipheriv(CIPHER, this.key, nonce(this.number, last));
    cipher.setAAD(this.about);
    const text = cipher.update(this.pending.subarray(0, this.filled));
    await this.put(Buffer.concat([text, cipher.final(), cipher.getAuthTag()]));
    this.number += 1;
    this.filled = 0;
  }

  private async put(data: Buffer): Promise<void> {
    for (let at = 0; at < data.length; ) {
      const { bytesWritten } = await this.file.write(data, at);
      at += bytesWritten;
      this.written += bytesWritten;
    }
  }
}

/** Reads what `Sealer` wrote. Each piece is checked before anybody sees it. */
export class OpenBackup {
  private constructor(
    private readonly file: FileHandle,
    /** Opens this file alone. */
    readonly key: Buffer,
    private readonly about: Buffer,
    private readonly first: number,
    readonly size: number,
  ) {}

  /** Which version of the app made the file. It is not checked before the password is known. */
  static async look(file: FileHandle): Promise<{ app: string }> {
    return { app: (await readStart(file)).start.app };
  }

  static async open(file: FileHandle, password: string): Promise<OpenBackup> {
    const { start } = await readStart(file);
    const { salt, ...cost } = start.scrypt;
    const key = await keyFromPassword(password, Buffer.from(salt, 'base64'), cost);
    const keyOfThis = keyOfFile(key, Buffer.from(start.salt, 'base64'));
    return OpenBackup.withKey(file, keyOfThis);
  }

  static async withKey(file: FileHandle, key: Buffer): Promise<OpenBackup> {
    const { bytes } = await readStart(file);
    const about = createHash('sha256').update(bytes).digest();
    const { size } = await file.stat();
    const opened = new OpenBackup(file, key, about, bytes.length, size);
    if (size < bytes.length + 2 * TAG) throw new DamagedBackup();
    if (!(await opened.piece(0, bytes.length, TAG, false))) throw new WrongPassword();
    return opened;
  }

  /** `done` gets the bytes of the file that were read so far. */
  async *read(signal: AbortSignal, done?: (bytes: number) => void): AsyncGenerator<Buffer> {
    let at = this.first + TAG;
    for (let number = 1; ; number += 1) {
      signal.throwIfAborted();
      const length = Math.min(PIECE + TAG, this.size - at);
      const last = at + length === this.size;
      const text = length >= TAG ? await this.piece(number, at, length, last) : null;
      if (!text) throw new DamagedBackup();
      at += length;
      done?.(at);
      yield text;
      if (last) return;
    }
  }

  private async piece(
    number: number,
    at: number,
    length: number,
    last: boolean,
  ): Promise<Buffer | null> {
    const sealed = await readAll(this.file, at, length);
    if (!sealed) return null;
    const cipher = createDecipheriv(CIPHER, this.key, nonce(number, last), { authTagLength: TAG });
    cipher.setAAD(this.about);
    cipher.setAuthTag(sealed.subarray(length - TAG));
    const text = cipher.update(sealed.subarray(0, length - TAG));
    try {
      cipher.final();
      return text;
    } catch {
      return null;
    }
  }
}

async function readStart(file: FileHandle): Promise<{ start: Start; bytes: Buffer }> {
  const head = await readAll(file, 0, MAGIC.length + 5);
  if (!head || !head.subarray(0, MAGIC.length).equals(MAGIC)) throw new NotABackup();
  const format = head[MAGIC.length] ?? 0;
  const length = head.readUInt32BE(MAGIC.length + 1);
  const text = length <= MAX_START ? await readAll(file, head.length, length) : null;
  if (!text) throw new DamagedBackup();
  const start = checkedStart(text);
  if (format > FORMAT) throw new NewerFormat(start.app);
  return { start, bytes: Buffer.concat([head, text]) };
}

function checkedStart(text: Buffer): Start {
  try {
    const start = JSON.parse(text.toString('utf8')) as Start;
    const { N, r, p, salt } = start.scrypt;
    // Whoever made the file must not make this computer work for hours or fill its memory.
    const fair = N >= 2 ** 14 && N <= 2 ** 20 && r === 8 && p >= 1 && p <= 4;
    const whole = Buffer.from(salt, 'base64').length === 32;
    if (fair && whole && Buffer.from(start.salt, 'base64').length === 32) {
      if (/^[\w.+-]{1,40}$/.test(start.app)) return start;
    }
  } catch {
    // Not the start that this app writes.
  }
  throw new DamagedBackup();
}

async function readAll(file: FileHandle, from: number, length: number): Promise<Buffer | null> {
  const data = Buffer.allocUnsafe(length);
  for (let at = 0; at < length; ) {
    const { bytesRead } = await file.read(data, at, length - at, from + at);
    if (bytesRead === 0) return null;
    at += bytesRead;
  }
  return data;
}
