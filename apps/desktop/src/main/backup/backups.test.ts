import {
  mkdir,
  mkdtemp,
  readdir,
  readFile,
  rename,
  rm,
  stat,
  utimes,
  writeFile,
} from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';

import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';

import type { ApiRequest, ApiResponse, BackupState } from '../../preload/contract';
import type { BackupPlace } from '../managed/organisation';
import { type BackupNotes, Backups, fileName } from './backups';

const PASSWORD = 'correct horse battery';
const SECRET = 'Contract with Mueller & Sons';
const DAY = 24 * 3600 * 1000;

let root = '';
beforeEach(async () => {
  root = await mkdtemp(path.join(tmpdir(), 'nx-backup-'));
});
afterEach(async () => {
  vi.useRealTimers();
  await rm(root, { recursive: true, force: true });
});

const read = (...parts: string[]): Promise<string> => readFile(path.join(root, ...parts), 'utf8');
async function write(content: string, ...parts: string[]): Promise<void> {
  const file = path.join(root, ...parts);
  await mkdir(path.dirname(file), { recursive: true });
  await writeFile(file, content);
}

interface Known {
  id: string;
  name: string;
  folder: string;
  created_at: string;
  is_open: boolean;
}

/** Answers like the engine, for the few requests that a backup makes. */
class Computer {
  readonly folder: string;
  readonly known: Known[] = [];
  notes: Record<string, BackupNotes> = {};
  readonly told: string[] = [];
  readonly restoredFrom: unknown[] = [];
  /** The key is on this computer already. */
  hasKey: boolean;
  recoveredWith = '';
  /** How often another job is in the way. */
  busy = 0;
  refuses: { status: number; code: string } | null = null;
  /** The user presses "Stop" while the database is copied. */
  stopsNow = false;
  safe = true;
  canBackUp = true;
  states: BackupState[] = [];
  readonly backups: Backups;

  constructor(
    name: string,
    options: { hasKey: boolean; version?: string; place?: BackupPlace | null },
  ) {
    this.folder = path.join(root, name);
    this.hasKey = options.hasKey;
    this.backups = new Backups({
      client: this,
      version: options.version ?? '1.2.3',
      dataFolder: this.folder,
      notes: {
        get: () => this.notes,
        set: (value) => {
          this.notes = value;
        },
      },
      safe: {
        works: () => this.safe,
        lock: (text) => Buffer.from(text).toString('base64'),
        unlock: (locked) => Buffer.from(locked, 'base64').toString(),
      },
      place: options.place,
      changed: (state) => this.states.push(state),
      notify: (title) => this.told.push(title),
      note: () => undefined,
    });
  }

  async addWorkspace(id: string, name: string, createdAt = '2026-01-01T08:00:00Z') {
    const folder = path.join(this.folder, 'workspaces', id);
    for (const one of this.known) one.is_open = false;
    this.known.push({ id, name, folder, created_at: createdAt, is_open: true });
    const at = [path.basename(this.folder), 'workspaces', id];
    await write(`live database ${SECRET}`, ...at, 'workspace.db');
    await write('log', ...at, 'workspace.db-wal');
    await write('{"key_id":"ab","recovery":null}', ...at, 'workspace-key.json');
    await write('{}', ...at, 'workspace.json');
    await write(`sealed ${SECRET}`, ...at, 'artifacts', 'ab', 'abcd');
    await write('', ...at, 'artifacts', 'cd', 'cdef');
    await write('steps', ...at, 'runs', 'r1', 'checkpoint-10', 'state.safetensors');
    await write('half', ...at, 'runs', 'r1', 'log.txt.part');
    await write('private', ...at, 'temp', 'private', 'a');
    await write('old', ...at, 'backups', 'old.db');
    await write('later module', ...at, 'something-new', 'data.bin');
  }

  async addModel(id: string, workspaces: string[], cameFrom = 'huggingface.co/a/b') {
    const at = [path.basename(this.folder), 'models', id, '0123456789ab'];
    const files = { 'model.safetensors': { size: 7, sha256: 'aa', changed_ns: 1 } };
    const record = { format: 1, name: id.toUpperCase(), came_from: cameFrom, workspaces, files };
    await write(JSON.stringify(record), ...at, 'model.json');
    await write('weights', ...at, 'files', 'model.safetensors');
  }

  async request({ path: target, json }: ApiRequest): Promise<ApiResponse> {
    const answer = (status: number, body: unknown): ApiResponse => ({
      status,
      ok: status < 300,
      headers: {},
      body: new TextEncoder().encode(body === null ? '' : JSON.stringify(body)),
    });
    const problem = (status: number, code: string, detail = 'Why.'): ApiResponse =>
      answer(status, { status, code, detail, next_step: 'What to do.' });
    const open = this.known.find(({ is_open }) => is_open);
    const { folder, recovery_key } = (json ?? {}) as Record<string, string>;
    switch (target) {
      case '/api/v1/core/workspaces':
        return answer(200, this.known);
      case '/api/v1/desktop/backup-ready':
        return answer(200, { ready: this.canBackUp });
      case '/api/v1/desktop/backup-copy': {
        if (this.refuses) return problem(this.refuses.status, this.refuses.code);
        if (!open) return problem(503, 'core.no_workspace');
        if (this.stopsNow) this.backups.cancel();
        const database = path.join(open.folder, 'backups', 'now-taken.db');
        await writeFile(database, `consistent copy ${SECRET}`);
        return answer(200, {
          ...open,
          database,
          made_at: new Date().toISOString(),
          recovery_key: 'ONE-TIME',
          key_file: '{"key_id":"ab","recovery":{"for":"this backup"}}',
          own_key_file: '{"key_id":"ab","recovery":null}',
        });
      }
      case '/api/v1/core/workspaces/open-folder': {
        if (this.busy > 0) {
          this.busy -= 1;
          return problem(409, 'core.workspace_busy', 'This would stop: Training');
        }
        const info = JSON.parse(await readFile(path.join(folder ?? '', 'workspace.json'), 'utf8'));
        for (const one of this.known) one.is_open = false;
        this.known.push({ ...info, folder, is_open: this.hasKey });
        if (this.refuses) return problem(this.refuses.status, this.refuses.code);
        return this.hasKey ? answer(200, info) : problem(423, 'security.workspace_locked');
      }
      case '/api/v1/security/workspace-key/recover': {
        this.recoveredWith = recovery_key ?? '';
        this.hasKey = true;
        const last = this.known.at(-1);
        if (last) last.is_open = true;
        return answer(200, {});
      }
      case '/api/v1/security/workspace-key':
        return answer(200, {
          is_open: this.hasKey && !this.refuses,
          lock: this.hasKey || this.refuses ? null : 'needs_recovery_key',
          key_is_saved: true,
        });
      case '/api/v1/security/secrets':
        return answer(200, {
          store: {},
          secrets: [
            { name: 'a', label: 'SharePoint', state: 'needs_entry', screen_path: '/data/1' },
            { name: 'b', label: 'Kept', state: 'saved', screen_path: null },
          ],
        });
      case '/api/v1/desktop/backup-restored':
        this.restoredFrom.push(json);
        return answer(204, null);
      case '/api/v1/core/workspaces/forget-folder':
        this.known.splice(0, this.known.length, ...this.known.filter((k) => k.folder !== folder));
        return answer(204, null);
      default: {
        const id = /workspaces\/([^/]+)\/open$/.exec(target)?.[1];
        for (const one of this.known) one.is_open = one.id === id;
        return answer(200, {});
      }
    }
  }
}

/** The names of all files in a folder, with their content. */
async function contentOf(folder: string): Promise<Record<string, string>> {
  const found: Record<string, string> = {};
  const names = await readdir(folder, { recursive: true, withFileTypes: true });
  for (const entry of names.filter((one) => one.isFile())) {
    const file = path.join(entry.parentPath, entry.name);
    found[path.relative(folder, file).replaceAll('\\', '/')] = await readFile(file, 'utf8');
  }
  return found;
}

async function firstComputer(): Promise<Computer> {
  const computer = new Computer('old', { hasKey: true });
  await computer.addWorkspace('w1', 'Contracts');
  await computer.addModel('qwen', ['w1']);
  await computer.addModel('own', ['w1', 'w2'], 'folder My model');
  await computer.addModel('others', ['w2']);
  return computer;
}

const usb = (): string => path.join(root, 'usb', 'a.nxbackup');

describe('there and back', () => {
  test.each([false, true])('with base models: %s', async (withModels) => {
    const old = await firstComputer();
    await mkdir(path.dirname(usb()));
    const made = await old.backups.make(usb(), { password: PASSWORD, withModels });
    expect(made.problem).toBeNull();
    expect(made.last).toMatchObject({ name: 'a.nxbackup', bytes: (await stat(usb())).size });
    expect(made.last?.leftOut.map(({ name, canLoadAgain }) => [name, canLoadAgain])).toEqual(
      withModels
        ? []
        : [
            ['OWN', false],
            ['QWEN', true],
          ],
    );
    // Only the backup is there, and nobody can read a word of it.
    expect(await readdir(path.dirname(usb()))).toEqual(['a.nxbackup']);
    const raw = (await readFile(usb())).toString('latin1');
    for (const word of ['Mueller', 'ONE-TIME', 'Contracts', 'artifacts', 'checkpoint', 'qwen']) {
      expect(raw).not.toContain(word);
    }
    expect(await readdir(path.join(old.folder, 'workspaces', 'w1', 'backups'))).toEqual(['old.db']);

    const other = new Computer('new', { hasKey: false });
    const checked = await other.backups.check(usb(), PASSWORD);
    expect(checked.problem).toBeNull();
    expect(checked.checked).toMatchObject({ app: '1.2.3', name: 'Contracts' });
    await expect(readdir(other.folder)).rejects.toThrow(); // Nothing was written.

    const { restored, problem } = await other.backups.restore({ folder: null });
    expect(problem).toBeNull();
    expect(restored?.secrets).toEqual([{ label: 'SharePoint', route: '/data/1' }]);
    expect(other.recoveredWith).toBe('ONE-TIME');
    expect(other.restoredFrom).toHaveLength(1);
    const id = restored?.workspaceId ?? '';
    expect(id).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
    const files = await contentOf(path.join(other.folder, 'workspaces', id));
    expect(JSON.parse(files['workspace.json'] ?? '')).toMatchObject({ id, name: 'Contracts' });
    expect(files).toMatchObject({
      'workspace.db': `consistent copy ${SECRET}`,
      // The recovery key of the user counts again, and not the one of the backup.
      'workspace-key.json': '{"key_id":"ab","recovery":null}',
      'artifacts/ab/abcd': `sealed ${SECRET}`,
      'artifacts/cd/cdef': '',
      'runs/r1/checkpoint-10/state.safetensors': 'steps',
      'something-new/data.bin': 'later module',
    });
    expect(Object.keys(files)).toHaveLength(7);

    const models = await contentOf(path.join(other.folder, 'models')).catch(() => ({}));
    expect(Object.keys(models).sort()).toEqual(
      withModels
        ? ['own', 'qwen'].flatMap((model) => [
            `${model}/0123456789ab/files/model.safetensors`,
            `${model}/0123456789ab/model.json`,
          ])
        : [],
    );
    for (const [name, text] of Object.entries(models)) {
      if (name.endsWith('model.json')) expect(JSON.parse(text).workspaces).toEqual([id]);
    }
  });

  test('beside the workspace that it came from', async () => {
    const computer = await firstComputer();
    const before = await contentOf(computer.folder);
    await computer.backups.make(path.join(root, 'b'), { password: PASSWORD, withModels: true });
    await computer.backups.check(path.join(root, 'b.nxbackup'), PASSWORD);
    computer.busy = 1;
    vi.useFakeTimers({ toFake: ['setTimeout'] });
    const restoring = computer.backups.restore({ folder: path.join(root, 'mine', 'Contracts') });
    await vi.waitFor(() => expect(computer.states.at(-1)?.work?.waitingFor).toContain('Training'));
    await vi.advanceTimersByTimeAsync(3000);
    const { restored } = await restoring;
    expect(computer.known.map(({ name }) => name)).toEqual(['Contracts', 'Contracts (restored)']);
    expect(computer.recoveredWith).toBe('');
    expect(restored).not.toBeNull();
    // The first one, and the models that are here already, are as they were.
    expect(await contentOf(computer.folder)).toEqual(before);
  });
});

describe('what goes wrong', () => {
  const choice = { password: PASSWORD, withModels: false };

  // Each password is made slow to guess, so a computer that builds something else needs its time.
  test('a wrong password, a damaged file and another file change nothing', {
    timeout: 30_000,
  }, async () => {
    await (await firstComputer()).backups.make(path.join(root, 'b.nxbackup'), choice);
    const other = new Computer('new', { hasKey: false });
    const codeOf = async (file: string, password = PASSWORD): Promise<string | undefined> =>
      (await other.backups.check(file, password)).problem?.code;
    const good = path.join(root, 'b.nxbackup');
    expect(await codeOf(good, 'wrong horse battery')).toBe('backup.wrong_password');
    const content = await readFile(good);
    content[content.length - 40] = (content[content.length - 40] ?? 0) ^ 1;
    await writeFile(path.join(root, 'damaged.nxbackup'), content);
    expect(await codeOf(path.join(root, 'damaged.nxbackup'))).toBe('backup.damaged');
    await writeFile(path.join(root, 'other.pdf'), '%PDF-1.7 and much more');
    expect(await codeOf(path.join(root, 'other.pdf'))).toBe('backup.not_a_backup');
    expect(await codeOf(path.join(root, 'gone'))).toBe('backup.place_is_gone');
    // What was not checked cannot be restored.
    expect((await other.backups.restore({ folder: null })).problem?.code).toBe(
      'backup.nothing_chosen',
    );
    await expect(readdir(other.folder)).rejects.toThrow();
  });

  test('the backup of a newer app is refused with its version, before the password', async () => {
    await (await firstComputer()).backups.make(path.join(root, 'b.nxbackup'), choice);
    const older = new Computer('new', { hasKey: false, version: '1.2.2' });
    const { problem } = await older.backups.check(
      path.join(root, 'b.nxbackup'),
      'not the password',
    );
    expect(problem?.code).toBe('backup.newer_version');
    expect(problem?.detail).toContain('1.2.3');
  });

  test('the user stops it, and the last good backup stays', async () => {
    const computer = await firstComputer();
    const target = path.join(root, 'usb', 'b.nxbackup');
    await write('the last good one', 'usb', 'b.nxbackup');
    computer.stopsNow = true;
    const { problem, work, last } = await computer.backups.make(target, choice);
    expect({ problem, work, last }).toEqual({ problem: null, work: null, last: null });
    expect(await readdir(path.join(root, 'usb'))).toEqual(['b.nxbackup']);
    expect(await read('usb', 'b.nxbackup')).toBe('the last good one');
    expect(await readdir(path.join(computer.folder, 'workspaces', 'w1', 'backups'))).toEqual([
      'old.db',
    ]);
  });

  test('a disk that is not there', async () => {
    const { problem } = await (await firstComputer()).backups.make(
      path.join(root, 'unplugged', 'b.nxbackup'),
      choice,
    );
    expect(problem?.code).toBe('backup.place_is_gone');
  });

  test('a restore never goes over other files, and leaves nothing behind', async () => {
    await (await firstComputer()).backups.make(path.join(root, 'b.nxbackup'), choice);
    const other = new Computer('new', { hasKey: false });
    await other.addWorkspace('w9', 'Mine');
    const before = await contentOf(other.folder);
    await write('mine', 'full', 'a.txt');
    await other.backups.check(path.join(root, 'b.nxbackup'), PASSWORD);
    const refused = await other.backups.restore({ folder: path.join(root, 'full') });
    expect(refused.problem?.code).toBe('backup.folder_not_empty');
    expect(await readdir(path.join(root, 'full'))).toEqual(['a.txt']);

    // The engine cannot open it. The user can try again, and has their own workspace back.
    other.refuses = { status: 500, code: 'core.upgrade_failed' };
    const failed = await other.backups.restore({ folder: null });
    expect(failed.problem?.code).toBe('core.upgrade_failed');
    expect(failed.checked).not.toBeNull();
    expect(failed.workspace?.name).toBe('Mine');
    expect(await contentOf(other.folder)).toEqual(before);
  });

  test('says which file has a name that Windows does not take', async () => {
    const computer = await firstComputer();
    await write('a', 'old', 'workspaces', 'w1', 'runs', 'a:b');
    const { problem } = await computer.backups.make(path.join(root, 'b.nxbackup'), choice);
    expect(problem?.code).toBe('backup.unfit_name');
    expect(problem?.detail).toContain('a:b');
  });
});

describe('the reminder', () => {
  test('does not come, and nothing else either, in a version that cannot make backups', async () => {
    const computer = new Computer('old', { hasKey: true });
    await computer.addWorkspace('w1', 'Contracts', '2020-01-01T00:00:00Z');
    computer.canBackUp = false;
    expect(await computer.backups.state()).toMatchObject({ available: false, workspace: null });
    computer.canBackUp = true;
    expect(await computer.backups.state()).toMatchObject({
      available: true,
      workspace: { name: 'Contracts' },
      remind: true,
    });
  });

  test('comes after 7 days, also when there was never a backup, and can wait', async () => {
    const computer = new Computer('old', { hasKey: true });
    const daysAgo = (days: number): string => new Date(Date.now() - days * DAY).toISOString();
    await computer.addWorkspace('w1', 'Contracts', daysAgo(6));
    expect((await computer.backups.state()).remind).toBe(false);
    for (const one of computer.known) one.created_at = daysAgo(8);
    expect((await computer.backups.state()).remind).toBe(true);
    expect((await computer.backups.remindLater()).remind).toBe(false);
    computer.notes = { w1: { ...computer.notes['w1']!, quietUntil: daysAgo(0.1) } };
    expect((await computer.backups.state()).remind).toBe(true);
    const target = path.join(root, 'b.nxbackup');
    const made = await computer.backups.make(target, { password: PASSWORD, withModels: false });
    expect(made.remind).toBe(false);
  });
});

describe('the schedule', () => {
  const choice = { password: PASSWORD, withModels: false, every: 'day' as const };
  const names = async (): Promise<string[]> => (await readdir(path.join(root, 'usb'))).sort();

  /** Lets hours go by. The names of the files have the minute in them. */
  async function pass(computer: Computer, hours: number): Promise<void> {
    vi.setSystemTime(Date.now() + hours * 3600 * 1000);
    await (computer.backups as unknown as { lookAtSchedule(): Promise<void> }).lookAtSchedule();
  }

  test('makes one at once, one each day, and keeps three of its own', async () => {
    vi.useFakeTimers({ toFake: ['Date'], now: new Date('2026-03-01T10:00:00') });
    const computer = await firstComputer();
    await write('not from the schedule', 'usb', 'Contracts.nxbackup');
    await write('half', 'usb', 'Contracts 2026.nxbackup.0a1b2c3d.part');
    await utimes(path.join(root, 'usb', 'Contracts 2026.nxbackup.0a1b2c3d.part'), 1, 1);
    const started = await computer.backups.schedule(path.join(root, 'usb'), choice);
    expect(started.schedule).toMatchObject({ every: 'day', folder: 'usb', problem: null });
    await vi.waitFor(async () => expect(computer.notes['w1']?.schedule?.files).toHaveLength(1));
    expect(await names()).toEqual(['Contracts 2026-03-01 1000.nxbackup', 'Contracts.nxbackup']);
    expect(JSON.stringify(computer.notes)).not.toContain(PASSWORD);
    await pass(computer, 5);
    expect(await names()).toHaveLength(2);
    for (let day = 0; day < 4; day += 1) await pass(computer, 24);
    expect(await names()).toEqual([
      'Contracts 2026-03-03 1500.nxbackup',
      'Contracts 2026-03-04 1500.nxbackup',
      'Contracts 2026-03-05 1500.nxbackup',
      'Contracts.nxbackup',
    ]);
    // The password that the user typed once opens it.
    const other = new Computer('new', { hasKey: false });
    const file = path.join(root, 'usb', 'Contracts 2026-03-05 1500.nxbackup');
    expect((await other.backups.check(file, PASSWORD)).checked?.name).toBe('Contracts');
  });

  test('tells once that the disk is missing, and goes on when it is back', async () => {
    const computer = await firstComputer();
    await mkdir(path.join(root, 'usb'));
    await computer.backups.schedule(path.join(root, 'usb'), choice);
    await vi.waitFor(() => expect(computer.notes['w1']?.schedule?.files).toHaveLength(1));
    await rename(path.join(root, 'usb'), path.join(root, 'away'));
    vi.useFakeTimers({ toFake: ['Date'], now: Date.now() });
    await pass(computer, 25);
    await pass(computer, 1);
    expect(computer.told).toEqual(['The backup was not made']);
    const state = await computer.backups.state();
    expect(state.schedule?.problem?.code).toBe('backup.place_is_gone');
    expect(state.problem).toBeNull();
    await rename(path.join(root, 'away'), path.join(root, 'usb'));
    await pass(computer, 1);
    expect((await computer.backups.state()).schedule?.problem).toBeNull();
    expect(await names()).toHaveLength(2);
    expect((await computer.backups.schedule(null, null)).schedule).toBeNull();
    expect(await names()).toHaveLength(2);
  });

  test('is refused where the password could not be kept safely', async () => {
    const computer = await firstComputer();
    computer.safe = false;
    const state = await computer.backups.schedule(root, choice);
    expect(state).toMatchObject({ canSchedule: false, schedule: null });
    expect(state.problem?.code).toBe('backup.no_safe_place');
  });
});

describe('a place that the organisation has set', () => {
  const choice = { password: PASSWORD, withModels: false };
  const manage = async (place: BackupPlace | null): Promise<Computer> => {
    const computer = new Computer('managed', { hasKey: true, place });
    await computer.addWorkspace('w1', 'Contracts');
    return computer;
  };
  const server = (): BackupPlace => ({
    base: path.join(root, 'server'),
    folder: path.join(root, 'server', 'nx', 'ana'),
  });

  test('gets every backup, whatever a screen asks for', async () => {
    await mkdir(path.join(root, 'server'));
    const computer = await manage(server());
    for (const target of [null, path.join(root, 'elsewhere.nxbackup')]) {
      expect((await computer.backups.make(target, choice)).problem).toBeNull();
    }
    const files = await readdir(path.join(root, 'server', 'nx', 'ana'));
    expect(files[0]).toMatch(/^Contracts \d{4}-\d\d-\d\d \d{4}\.nxbackup$/);
    expect(await readdir(root)).not.toContain('elsewhere.nxbackup');
  });

  test('is not made on this disk when the server is away', async () => {
    const computer = await manage(server());
    const { problem } = await computer.backups.make(null, choice);
    expect(problem?.code).toBe('backup.place_is_away');
    expect(problem?.detail).toContain(path.join(root, 'server'));
    expect(await readdir(root)).toEqual(['managed']);
  });

  test('takes the regular backups, and gives back the folder of the user when it is gone', async () => {
    await mkdir(path.join(root, 'server'));
    await mkdir(path.join(root, 'usb'));
    const free = await firstComputer();
    await free.backups.schedule(path.join(root, 'usb'), { ...choice, every: 'day' });
    await vi.waitFor(() => expect(free.notes['w1']?.schedule?.files).toHaveLength(1));

    const computer = await manage(server());
    computer.notes = free.notes;
    vi.useFakeTimers({ toFake: ['Date'], now: Date.now() + DAY });
    const { backups } = computer as unknown as { backups: { lookAtSchedule(): Promise<void> } };
    await backups.lookAtSchedule();
    expect(await readdir(server().folder)).toHaveLength(1);
    expect(await readdir(path.join(root, 'usb'))).toHaveLength(1);
    const shown = await computer.backups.state();
    expect(shown.schedule).toMatchObject({ folder: 'ana', problem: null });

    await computer.backups.schedule(null, { ...choice, every: 'week' });
    await vi.waitFor(() => expect(computer.notes['w1']?.schedule?.files).toHaveLength(3));
    expect(computer.notes['w1']?.schedule).toMatchObject({
      every: 'week',
      folder: path.join(root, 'usb'),
    });
  });

  test('stops every backup when it does not work', async () => {
    const computer = await manage(null);
    expect((await computer.backups.make(null, choice)).problem?.code).toBe('backup.no_place');
    const target = path.join(root, 'elsewhere.nxbackup');
    expect((await computer.backups.make(target, choice)).problem?.code).toBe('backup.no_place');
    const state = await computer.backups.schedule(root, { ...choice, every: 'day' });
    expect(state).toMatchObject({ schedule: null, problem: { code: 'backup.no_place' } });
    expect(await readdir(root)).toEqual(['managed']);
  });
});

test('the name of a file fits every system', () => {
  const at = new Date(2026, 2, 1, 14, 5);
  expect(fileName('Contracts: A/B', at)).toBe('Contracts A B 2026-03-01 1405.nxbackup');
});
