/**
 * Reads the record of a release and checks who signed it. The record comes from
 * `supply/release.py`, and docs/decisions/E20.5.md describes it.
 *
 * Nothing from an update is used before this check, and no installer is started before its
 * digest fits the record.
 */
import { createHash, createPublicKey, verify } from 'node:crypto';
import { createReadStream } from 'node:fs';
import { pipeline } from 'node:stream/promises';

export const RECORD = 'release.json';
export const SIGNATURE = `${RECORD}.sig`;
/** A record names some twenty files. */
export const MAX_RECORD = 1024 * 1024;
const SCHEMA = 'nx.release/v1';

/** ID of a key to its public part in base64. */
export type TrustedKeys = Readonly<Record<string, string>>;

export interface ReleaseFile {
  /** Relative to the record, with `/`. */
  name: string;
  size: number;
  sha256: string;
}

export interface Release {
  version: string;
  builtAt: Date;
  files: readonly ReleaseFile[];
}

/** The update does not come from us, or somebody changed it. */
export class NotTrusted extends Error {}

/** Checks the signature first, and only then reads the content. */
export function readRelease(
  content: Uint8Array,
  signature: Uint8Array,
  trusted: TrustedKeys,
): Release {
  if (!isSigned(content, signature, trusted)) throw new NotTrusted('signature');
  const release = parse(content);
  if (!release) throw new NotTrusted('form');
  return release;
}

function isSigned(content: Uint8Array, signature: Uint8Array, trusted: TrustedKeys): boolean {
  try {
    const { key, ed25519 } = JSON.parse(decode(signature)) as Record<string, unknown>;
    if (typeof key !== 'string' || typeof ed25519 !== 'string') return false;
    const known = Object.hasOwn(trusted, key) ? trusted[key] : undefined;
    if (known === undefined) return false;
    const x = Buffer.from(known, 'base64').toString('base64url');
    const publicKey = createPublicKey({
      key: { kty: 'OKP', crv: 'Ed25519', x },
      format: 'jwk',
    });
    return verify(null, content, publicKey, Buffer.from(ed25519, 'base64'));
  } catch {
    return false;
  }
}

function parse(content: Uint8Array): Release | null {
  try {
    const value = JSON.parse(decode(content)) as Record<string, unknown>;
    const { schema, version, built_at: builtAt, files } = value;
    if (schema !== SCHEMA || value['test_build'] !== false || !Array.isArray(files)) return null;
    if (typeof version !== 'string' || !isVersion(version)) return null;
    const time = new Date(String(builtAt));
    if (Number.isNaN(time.getTime()) || !files.every(isFile)) return null;
    return {
      version,
      builtAt: time,
      files: files.map(({ name, size, sha256 }) => ({ name, size, sha256 })),
    };
  } catch {
    return null;
  }
}

function isFile(value: unknown): value is ReleaseFile {
  const { name, size, sha256 } = (value ?? {}) as Record<string, unknown>;
  return (
    typeof name === 'string' &&
    // Only a path that stays below the folder of the record.
    /^[\w(][\w .()+-]*(\/[\w(][\w .()+-]*)*$/.test(name) &&
    Number.isSafeInteger(size) &&
    (size as number) > 0 &&
    typeof sha256 === 'string' &&
    /^[0-9a-f]{64}$/.test(sha256)
  );
}

const decode = (bytes: Uint8Array): string =>
  new TextDecoder('utf-8', { fatal: true }).decode(bytes);

/** Our versions are three numbers. A version number is never used twice. */
export const isVersion = (text: string): boolean => /^\d{1,6}\.\d{1,6}\.\d{1,6}$/.test(text);

/** Negative when `a` is older than `b`. */
export function compareVersions(a: string, b: string): number {
  const [left, right] = [a, b].map((text) => text.split('.').map(Number));
  for (let at = 0; at < 3; at += 1) {
    const difference = (left?.[at] ?? 0) - (right?.[at] ?? 0);
    if (difference !== 0) return difference;
  }
  return 0;
}

export async function hasDigest(file: string, wanted: ReleaseFile): Promise<boolean> {
  const digest = createHash('sha256');
  let size = 0;
  await pipeline(createReadStream(file), async (chunks) => {
    for await (const chunk of chunks as AsyncIterable<Buffer>) {
      size += chunk.length;
      digest.update(chunk);
    }
  });
  return size === wanted.size && digest.digest('hex') === wanted.sha256;
}
