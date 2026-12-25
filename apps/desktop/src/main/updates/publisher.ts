/** Makes signed releases for tests. The keys are made up for each run. */
import { createHash, generateKeyPairSync, type KeyObject, sign } from 'node:crypto';
import { mkdirSync, writeFileSync } from 'node:fs';
import path from 'node:path';

import { RECORD, SIGNATURE, type TrustedKeys } from './release';

export interface Made {
  record: Buffer;
  signature: Buffer;
  /** Name to content. */
  files: Record<string, Buffer>;
}

export class Publisher {
  private readonly privateKey: KeyObject;
  readonly keys: TrustedKeys;

  constructor(readonly id = 'nx-test') {
    const { privateKey, publicKey } = generateKeyPairSync('ed25519');
    this.privateKey = privateKey;
    const { x } = publicKey.export({ format: 'jwk' });
    this.keys = { [id]: Buffer.from(x ?? '', 'base64url').toString('base64') };
  }

  make(
    version: string,
    files: Record<string, string | Buffer>,
    change: Record<string, unknown> = {},
  ): Made {
    const contents = Object.fromEntries(
      Object.entries(files).map(([name, content]) => [name, Buffer.from(content)]),
    );
    const record = Buffer.from(
      `${JSON.stringify(
        {
          schema: 'nx.release/v1',
          product: 'Nx FineTuningApp',
          version,
          test_build: false,
          built_at: '2026-12-01T08:00:00+00:00',
          files: Object.entries(contents).map(([name, content]) => ({
            name,
            size: content.length,
            sha256: createHash('sha256').update(content).digest('hex'),
          })),
          ...change,
        },
        null,
        2,
      )}\n`,
    );
    return { record, signature: this.sign(record), files: contents };
  }

  sign(record: Buffer): Buffer {
    const value = sign(null, record, this.privateKey).toString('base64');
    return Buffer.from(`${JSON.stringify({ key: this.id, ed25519: value })}\n`);
  }
}

/** Puts a release into a folder, as somebody gets it on a USB stick or publishes it. */
export function write(folder: string, { record, signature, files }: Made): void {
  mkdirSync(folder, { recursive: true });
  writeFileSync(path.join(folder, RECORD), record);
  writeFileSync(path.join(folder, SIGNATURE), signature);
  for (const [name, content] of Object.entries(files)) {
    mkdirSync(path.dirname(path.join(folder, name)), { recursive: true });
    writeFileSync(path.join(folder, name), content);
  }
}
