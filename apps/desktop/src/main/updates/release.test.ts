import { mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { describe, expect, it } from 'vitest';

import { Publisher } from './publisher';
import { compareVersions, hasDigest, isVersion, NotTrusted, readRelease } from './release';

const publisher = new Publisher();
const made = publisher.make('1.2.3', { 'win/app 1.2.3.exe': 'program' });

describe('the record of a release', () => {
  it('is read when we signed it', () => {
    const release = readRelease(made.record, made.signature, publisher.keys);
    expect(release).toMatchObject({
      version: '1.2.3',
      builtAt: new Date('2026-12-01T08:00:00Z'),
      files: [{ name: 'win/app 1.2.3.exe', size: 7 }],
    });
  });

  it('is refused when one byte changed', () => {
    const changed = Buffer.from(made.record);
    changed[changed.length - 3] = 0x20;
    expect(() => readRelease(changed, made.signature, publisher.keys)).toThrow(NotTrusted);
  });

  it.each([
    ['somebody else signed it', new Publisher().sign(made.record)],
    ['an unknown key signed it', new Publisher('nx-other').sign(made.record)],
    ['the signature is empty', Buffer.from('')],
    ['the signature is not JSON', Buffer.from('signed, honestly')],
    ['the signature names a part of every object', Buffer.from('{"key":"toString","ed25519":""}')],
  ])('is refused when %s', (_, signature) => {
    expect(() => readRelease(made.record, signature, publisher.keys)).toThrow(NotTrusted);
  });

  it('is refused without any trusted key', () => {
    expect(() => readRelease(made.record, made.signature, {})).toThrow(NotTrusted);
  });

  it.each([
    ['of a test build', { test_build: true }],
    ['of another form', { schema: 'nx.release/v2' }],
    ['with a version that cannot be compared', { version: 'latest' }],
    ['without a date', { built_at: 'soon' }],
    ['with a file outside of its folder', { files: [{ name: '../a', size: 1, sha256: 'a' }] }],
    ['with a file without a digest', { files: [{ name: 'a.exe', size: 1 }] }],
    ['without files', { files: null }],
  ])('is refused, although signed, %s', (_, change) => {
    const { record, signature } = publisher.make('1.2.3', { 'a.exe': 'a' }, change);
    expect(() => readRelease(record, signature, publisher.keys)).toThrow(NotTrusted);
  });
});

it('compares versions as numbers', () => {
  expect(compareVersions('0.10.0', '0.9.9')).toBeGreaterThan(0);
  expect(compareVersions('1.0.0', '1.0.1')).toBeLessThan(0);
  expect(compareVersions('2.0.0', '2.0.0')).toBe(0);
  expect(['1.2.3', '1.2', '1.2.3-rc.1', '../1.2.3', ''].map(isVersion)).toEqual([
    true,
    false,
    false,
    false,
    false,
  ]);
});

it('compares a file with its digest', async () => {
  const file = path.join(mkdtempSync(path.join(tmpdir(), 'nx-')), 'a');
  const [wanted] = readRelease(made.record, made.signature, publisher.keys).files;
  if (!wanted) throw new Error('no file');
  writeFileSync(file, 'program');
  expect(await hasDigest(file, wanted)).toBe(true);
  writeFileSync(file, 'progrom');
  expect(await hasDigest(file, wanted)).toBe(false);
});
