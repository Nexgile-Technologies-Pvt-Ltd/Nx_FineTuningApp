// @vitest-environment node
/**
 * Marker words stand in for documents, prompts, file names and keys. They are everywhere in
 * the answers of the engine and in the log, and must be nowhere in the file.
 */
import { appendFileSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { inflateRawSync, crc32 } from 'node:zlib';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';

import type { ApiRequest, ApiResponse } from '../../preload/contract';
import { engineLineCleaner } from '../engine/stderr';
import { LogFile } from '../log';
import { Diagnostics, PAGE, type DiagnosticsParts } from './diagnostics';
import { hideAll } from './hide';
import { recentLog } from './logs';

const M = 'MARKER';
const at = '2026-12-25T10:00:00.000Z';

/** The answers of an engine that knows many private things. */
const ANSWERS: Record<string, unknown> = {
  '/api/v1/core/status': {
    version: '0.1.0',
    modules: [
      { name: 'datasets', title: M, source: 'real' },
      { name: `${M} with a space`, title: M, source: 'fake' },
    ],
    sample_data_from: [M],
    workspace: { folder: `/home/zoe/${M}`, name: `Kunde ${M}`, id: M, is_open: true },
    workspace_problem: null,
    a_new_field: M,
  },
  '/api/v1/core/workspaces': [
    { folder: `/home/zoe/${M}`, name: `Kunde ${M}`, id: M, is_open: true },
    { folder: `C:\\Users\\zoe\\${M}`, name: 'Akte Schmidt', id: M, is_open: false },
  ],
  '/api/v1/desktop/team-servers': {
    items: [
      {
        id: M,
        name: 'Kanzlei Schmidt',
        address: `https://${M}.example.com`,
        version: '0.2.0',
        sign_in: 'people',
        is_signed_in: true,
        person: M,
        person_id: M,
        ends_at: at,
      },
    ],
  },
  '/api/v1/core/storage': {
    database_bytes: '4096',
    log_bytes: '0',
    longest_read_seconds: 0.5,
    free_bytes: M,
    warnings: [M],
  },
  '/api/v1/compute/packs': {
    items: [
      {
        kind: 'trainer',
        name: M,
        state: 'ready',
        installed_versions: ['1.2.0', M],
        hosts: [M],
        reason: M,
      },
    ],
  },
  '/api/v1/core/jobs': {
    items: [
      {
        id: M,
        kind: 'training.run',
        title: `Train on ${M}.pdf`,
        state: 'failed',
        code: 'training.out_of_memory',
        reason: `The text "${M}" is too long`,
        note: M,
        next_step: M,
        screen_path: `/training/${M}`,
        project_id: M,
        done: '10',
        total: '20',
        seconds: 12,
        created_at: at,
        started_at: at,
        finished_at: M,
      },
      { kind: 'sources.sync', state: 'failed', code: `no such file: ${M}`, seconds: 1 },
    ],
  },
  '/api/v1/security/network-settings': {
    offline: true,
    proxy: `http://zoe:${M}@proxy.example.com:3128`,
    certificate_file: `/home/zoe/${M}.pem`,
  },
  '/api/v1/compute/probe/support-copy': {
    file_name: `${M}.json`,
    content: JSON.stringify({
      machine: { gpus: [{ name: 'NVIDIA RTX 4090' }], system: '/home/zoe/x', cpu: 'Ryzen' },
      notes: ['The computer of zoe is ready', 'Akte Schmidt'],
    }),
  },
};

let folder: string;
let log: LogFile;
let place: string | null;
let asked: ApiRequest[];
let answers: (path: string) => { status: number; body: unknown };

beforeEach(() => {
  folder = mkdtempSync(path.join(tmpdir(), 'nx-diagnostics-'));
  log = new LogFile(path.join(folder, 'logs', 'desktop.log'));
  place = path.join(folder, 'Für den Support.zip');
  asked = [];
  answers = (request) => ({ status: 200, body: ANSWERS[request] });
});
afterEach(() => rmSync(folder, { recursive: true, force: true }));

const diagnostics = (parts: Partial<DiagnosticsParts> = {}) =>
  new Diagnostics({
    client: {
      request: (request): Promise<ApiResponse> => {
        asked.push(request);
        const { status, body } = answers(request.path);
        const bytes = new TextEncoder().encode(JSON.stringify(body));
        return Promise.resolve({ status, ok: status < 300, headers: {}, body: bytes });
      },
    },
    logFile: log.file,
    privateWords: () => ({ user: 'zoe', home: '/home/zoe.FIRMA', computer: 'LAPTOP-ZOE' }),
    app: () => ({ version: '0.1.0', engine_status: 'ready' }),
    computer: () => Promise.resolve({ processor: 'AMD Ryzen 9', platform: 'linux' }),
    settings: () => ({ theme: 'dark' }),
    problems: () => Promise.resolve({ engine: null, update: 'update_not_found', backup: null }),
    choosePlace: () => Promise.resolve(place),
    note: (text) => log.write('app', text),
    ...parts,
  });

/** Reads our own ZIP file. The end-to-end test opens one with another program. */
function unzip(file: string): Record<string, string> {
  const bytes = readFileSync(file);
  const files: Record<string, string> = {};
  let offset = 0;
  while (bytes.readUInt32LE(offset) === 0x04034b50) {
    const size = bytes.readUInt32LE(offset + 18);
    const nameEnd = offset + 30 + bytes.readUInt16LE(offset + 26);
    const content = inflateRawSync(bytes.subarray(nameEnd, nameEnd + size));
    expect(crc32(content)).toBe(bytes.readUInt32LE(offset + 14));
    files[bytes.toString('latin1', offset + 30, nameEnd)] = content.toString('utf8');
    offset = nameEnd + size;
  }
  return files;
}

const allLines = (one: Diagnostics, name: string, count: number): string[] => {
  const lines: string[] = [];
  for (let from = 0; from < count; from += PAGE) lines.push(...one.lines(name, from));
  return lines;
};

const NAMES = ['app', 'computer', 'hardware', 'settings', 'engine', 'jobs', 'errors', 'log'];

describe('the diagnostics file', () => {
  it('has the facts and none of the marker words', async () => {
    log.write('app', 'Started version 0.1.0 on linux x64.');
    log.write('app', `Could not open /home/zoe/${M}/a b ${M}.pdf`);
    log.write(
      'app',
      `Asked https://example.com/${M}?q=${M} for ${M}@example.com with sk-abcdefgh${M}`,
    );
    const clean = engineLineCleaner();
    for (const line of [
      'Traceback (most recent call last):',
      `  File "/home/zoe/${M}/nx_engine/core/app.py", line 3, in run`,
      `    text = "${M}"`,
      `pydantic_core.ValidationError: 1 error for ${M}`,
      `  input_value='${M}'`,
      `${M}Error: second line`,
    ]) {
      const kept = clean(line);
      if (kept !== null) log.write('engine', kept);
    }

    const one = diagnostics();
    const draft = await one.collect();
    expect(draft.sections.map(({ name }) => name)).toEqual(NAMES);
    expect(await one.save(NAMES)).toEqual({ saved: true, problem: null });

    const files = unzip(place!);
    const text = Object.values(files).join('');
    expect(text).not.toMatch(new RegExp(M, 'i'));
    expect(text).not.toMatch(/zoe|schmidt|firma|proxy\.example/i);

    expect(JSON.parse(files['app.json']!)).toMatchObject({ version: '0.1.0' });
    expect(JSON.parse(files['computer.json']!)).toMatchObject({ processor: 'AMD Ryzen 9' });
    expect(JSON.parse(files['hardware.json']!)).toEqual({
      machine: { gpus: [{ name: 'NVIDIA RTX 4090' }], system: '<path>', cpu: 'Ryzen' },
      notes: ['The computer of <user> is ready', '<name>'],
    });
    expect(JSON.parse(files['settings.json']!)).toEqual({
      theme: 'dark',
      network: { offline: true, proxy: 'own address', own_certificate: true },
    });
    expect(JSON.parse(files['engine.json']!)).toEqual({
      about: { version: '0.1.0', modules: { datasets: 'real', '<hidden>': 'fake' } },
      workspaces: 2,
      workspace_open: true,
      workspace_problem: null,
      team_servers: [{ version: '0.2.0', sign_in: 'people', is_signed_in: true }],
      storage: { database_bytes: 4096, log_bytes: 0, longest_read_seconds: 0.5, free_bytes: null },
      packs: [{ kind: 'trainer', state: 'ready', installed: ['1.2.0', null] }],
    });
    expect(JSON.parse(files['jobs.json']!)).toEqual([
      {
        kind: 'training.run',
        state: 'failed',
        code: 'training.out_of_memory',
        done: 10,
        total: 20,
        seconds: 12,
        created_at: at,
        started_at: at,
        finished_at: null,
      },
      expect.objectContaining({ kind: 'sources.sync', code: '<hidden>' }),
    ]);
    // Only the type and the code of an error are kept, never what the library said.
    expect(JSON.parse(files['errors.json']!)).toEqual({
      engine: null,
      workspace: null,
      update: 'update_not_found',
      backup: null,
      jobs: { 'training.out_of_memory': 1, '<hidden>': 1 },
      in_the_log: { 'pydantic_core.ValidationError': 1 },
    });
    const kept = files['log.txt']!.trimEnd()
      .split('\n')
      .map((line) => line.slice(25));
    expect(kept).toEqual([
      'app Started version 0.1.0 on linux x64.',
      'app Could not open <path>',
      'app Asked <address> for <email> with <key>',
      'engine Traceback',
      'engine   nx_engine/core/app.py:3 in run',
      'engine   pydantic_core.ValidationError',
    ]);
  });

  it('is what the preview showed, without what the user took out', async () => {
    for (let number = 0; number < 1234; number += 1) log.write('app', `Line ${number}.`);
    const one = diagnostics();
    const { sections } = await one.collect();
    const shown = Object.fromEntries(
      sections.map(({ name, file, lines }) => [file, allLines(one, name, lines)]),
    );
    expect(shown['log.txt']).toHaveLength(1234);
    // This comes after the preview, so it is not in the file.
    log.write('app', 'Something new.');

    await one.save(NAMES.filter((name) => name !== 'jobs' && name !== 'computer'));
    const files = unzip(place!);
    expect(Object.keys(files)).toEqual([
      'app.json',
      'hardware.json',
      'settings.json',
      'engine.json',
      'errors.json',
      'log.txt',
    ]);
    for (const [file, text] of Object.entries(files))
      expect(text).toBe(`${shown[file]!.join('\n')}\n`);
  });

  it('can be made when the engine does not start', async () => {
    answers = () => ({
      status: 503,
      body: { status: 503, code: 'engine_not_ready', detail: M, next_step: M },
    });
    log.write('app', 'The engine was not started again: engine_stopped.');
    const one = diagnostics({
      problems: () => Promise.resolve({ engine: 'engine_stopped', update: null, backup: null }),
    });
    await one.collect();
    expect((await one.save(NAMES)).saved).toBe(true);
    const files = unzip(place!);
    const missing = { not_available: 'engine_not_ready' };
    expect(JSON.parse(files['hardware.json']!)).toEqual(missing);
    expect(JSON.parse(files['jobs.json']!)).toEqual(missing);
    expect(JSON.parse(files['engine.json']!)).toMatchObject({ about: missing, workspaces: null });
    expect(JSON.parse(files['errors.json']!)).toMatchObject({ engine: 'engine_stopped' });
    expect(files['log.txt']).toContain('The engine was not started again: engine_stopped.');
  });

  it('can be made when the engine answers something else than this version expects', async () => {
    answers = (request) => ({ status: request.endsWith('jobs') ? 500 : 200, body: [M] });
    const one = diagnostics();
    await one.collect();
    await one.save(NAMES);
    expect(Object.values(unzip(place!)).join('')).not.toContain(M);
  });

  it('is not saved when the user cancels, or the disk refuses', async () => {
    const one = diagnostics();
    await one.collect();
    place = null;
    expect(await one.save(NAMES)).toEqual({ saved: false, problem: null });
    place = path.join(folder, 'gone', 'a.zip');
    expect(await one.save(NAMES)).toMatchObject({
      saved: false,
      problem: { code: 'file_missing' },
    });
  });

  it('asks the engine only questions, and never waits for ever', async () => {
    await diagnostics().collect();
    expect(asked.every(({ method }) => (method ?? 'GET') === 'GET')).toBe(true);
  });
});

describe('the newest part of the log', () => {
  const same = { hideAll: (text: string) => text, hideWords: (text: string) => text };

  it('is what fits, over several files, and the cut is stated', async () => {
    // The size where the log starts a new file is 5 MiB.
    const sentence = 'x'.repeat(1000);
    for (let number = 0; number < 14_000; number += 1) log.write('app', `${number} ${sentence}`);
    const limit = 8 * 1024 * 1024;
    const found = await recentLog(log.file, same, limit);
    const numbers = found.lines.map((line) => Number(line.split(' ')[2]));
    expect(numbers.at(-1)).toBe(13_999);
    // No line is missing in the middle, and none is cut.
    expect(numbers).toEqual(numbers.map((_, index) => 14_000 - numbers.length + index));
    expect(found.lines.every((line) => line.endsWith(sentence))).toBe(true);
    const kept = found.lines.reduce((sum, line) => sum + line.length + 1, 0);
    expect(kept).toBeLessThanOrEqual(limit);
    expect(kept).toBeGreaterThan(limit - 3000);
    expect(found.size - found.tooOld).toBe(limit);
    expect(found.unknown).toBe(0);
  });

  it('says in the file how much is missing', async () => {
    writeFileSync(log.file, `${at} app An old line.\n`.repeat(700_000));
    const one = diagnostics();
    await one.collect();
    expect(one.lines('log', 0).slice(0, 2)).toEqual([
      '(The log has 28.0 MiB. The oldest 8.0 MiB are not in this file.)',
      `${at} app An old line.`,
    ]);
  });

  it('has no line that the app did not write', async () => {
    log.write('app', 'Started.');
    appendFileSync(log.file, `${M}\n${at} engine ${M} and more\n${at} other ${M}\n`);
    const one = diagnostics();
    await one.collect();
    const [note, line, ...more] = one.lines('log', 0);
    expect(note).toBe('(3 lines do not have the form of our log, and are not in this file.)');
    expect(line).toMatch(/ app Started\.$/);
    expect(more).toEqual([]);
  });

  it('is empty when there is no log', async () => {
    const found = await recentLog(path.join(folder, 'none.log'), same);
    expect(found).toEqual({ lines: [], size: 0, tooOld: 0, unknown: 0 });
  });
});

describe('the filter', () => {
  const hide = hideAll({
    user: 'Zoë Müller',
    home: 'C:\\Users\\zmueller.FIRMA',
    computer: 'NB-0815',
    names: ['Kanzlei', 'Kanzlei Nord', ''],
  });

  it.each([
    ['C:\\Users\\zmueller.FIRMA\\Nx\\a.log', '<path>'],
    ['in C:/Users/x y/z.txt', 'in <path>'],
    ['"\\\\server\\share\\x" is gone', '"<path>" is gone'],
    ['(/home/x/y)', '(<path>'],
    ['~/Nx and more', '<path>'],
    ['file:///home/x', '<path>'],
    ['nx-app://app/settings', '<address>'],
    ['10.1.2.3:8080', '<address>:8080'],
    ['fe80::1', '<address>'],
    ['00:1a:2b:3c:4d:5e', '<address>'],
    ['Authorization: Bearer abc', 'Authorization: <key>'],
    ['hf_abcdefghijklmnop', '<key>'],
    ['id 0193f1c2-7b1e-7c3a-9d6e-0123456789ab', 'id <key>'],
    ['for ZOË MÜLLER on nb-0815', 'for <user> on <computer>'],
    ['Kanzlei Nord, Kanzlei, Kanzleien', '<name>, <name>, Kanzleien'],
    ['zmueller.firma', '<user>'],
  ])('hides %s', (text, expected) => {
    expect(hide(text)).toBe(expected);
  });

  it.each([
    'The engine stopped (code 1, signal -).',
    'Started version 1.2.3 on win32 x64.',
    'Linux 6.8.0-45-generic #45-Ubuntu SMP Fri Aug 30 12:02:04 UTC 2026',
    '10.0.26100',
    'NVIDIA GeForce RTX 4090 / driver 31.0.15.4601',
    '15 GB / 24 GB',
    'load/save',
    at,
  ])('leaves %s', (text) => {
    expect(hide(text)).toBe(text);
  });
});
