import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { UpdateSettings } from '../../preload/contract';
import { installInto } from './installation';
import { brokenOff, UpdateFailed } from './problems';
import { type Made, Publisher, write } from './publisher';
import { type Loading, Updater, type UpdaterParts } from './updater';

const ADDRESS = 'https://updates.example.com/app';
const FILE = 'linux/app.test-installer';
const publisher = new Publisher();

let place: string;
let installed: string;
let folder: string;

beforeEach(() => {
  place = mkdtempSync(path.join(tmpdir(), 'nx-updates-'));
  installed = path.join(place, 'installed');
  folder = path.join(place, 'updates');
  mkdirSync(installed);
});
afterEach(() => rmSync(place, { recursive: true, force: true }));

/** The update address. It plays one release at a time, as a real folder does. */
class Server {
  asked: string[] = [];
  release: Made | null = null;
  /** Break off after so many bytes, once. */
  breakAt: number | null = null;
  goesOn = true;
  away = false;

  fetch = async (address: string, name: string, from: number): Promise<Loading> => {
    this.asked.push(`${address}/${name}@${from}`);
    const { release } = this;
    if (this.away || !release) throw new UpdateFailed({ ...brokenOff(), code: 'away' });
    const all: Record<string, Buffer> = {
      'release.json': release.record,
      'release.json.sig': release.signature,
      ...release.files,
    };
    const start = this.goesOn ? from : 0;
    const rest = all[name]?.subarray(start) ?? Buffer.from('');
    const end = name === FILE ? this.breakAt : null;
    if (end !== null) this.breakAt = null;
    return {
      resumed: start > 0,
      chunks: (async function* () {
        yield rest.subarray(0, end ?? 3);
        if (end !== null) throw new UpdateFailed(brokenOff());
        yield rest.subarray(3);
      })(),
    };
  };
}

function setUp(version: string, more: Partial<UpdaterParts> & { mode?: string } = {}) {
  const server = new Server();
  const { mode = 'ask', ...parts } = more;
  let settings = { mode, address: ADDRESS, delayDays: 0, stayOn: '' } as UpdateSettings;
  const spies = {
    mayQuit: vi.fn(async (_version?: string) => true),
    quit: vi.fn(),
    startAgain: vi.fn(),
    notify: vi.fn(),
    changed: vi.fn(),
  };
  const updater = new Updater({
    version,
    folder,
    keys: publisher.keys,
    blocked: null,
    installation: installInto(installed),
    settings: {
      get: () => settings,
      set: (next) => {
        settings = next;
      },
    },
    fetch: server.fetch,
    note: () => {},
    now: () => new Date('2026-12-25T08:00:00Z'),
    ...spies,
    ...parts,
  });
  return { updater, server, ...spies };
}

const made = (version: string, content = `the program ${version}`, change = {}): Made =>
  publisher.make(version, { [FILE]: content }, change);

/** What the hourly timer does, without waiting for it. */
const tick = (updater: Updater): Promise<void> =>
  (updater as unknown as { lookIfDue(): Promise<void> }).lookIfDue();

const content = (name = 'app.test-installer'): string | null =>
  existsSync(path.join(installed, name)) ? readFileSync(path.join(installed, name), 'utf8') : null;

describe('looking for a new version', () => {
  it('finds a newer one and does nothing more before the user says so', async () => {
    const { updater, server, notify } = setUp('1.0.0');
    server.release = made('1.1.0');
    await updater.begin();
    await tick(updater);
    expect(updater.state()).toMatchObject({
      step: 'idle',
      found: { version: '1.1.0', file: { name: 'app.test-installer', size: 17 }, held: null },
      problem: null,
    });
    expect(notify).toHaveBeenCalledTimes(1);
    await tick(updater);
    expect(notify).toHaveBeenCalledTimes(1);
    expect(server.asked).toEqual([`${ADDRESS}/release.json@0`, `${ADDRESS}/release.json.sig@0`]);
    await updater.exit();
    expect(content()).toBeNull();
  });

  it.each(['1.0.0', '0.9.0'])('leaves version %s alone when 1.0.0 runs', async (version) => {
    const { updater, server } = setUp('1.0.0');
    server.release = made(version);
    await updater.begin();
    expect(await updater.look()).toMatchObject({ found: null, problem: null });
  });

  it('asks nobody while updates are off, also when the user presses a button', async () => {
    const { updater, server } = setUp('1.0.0', { mode: 'off' });
    server.release = made('1.1.0');
    await updater.begin();
    await tick(updater);
    await updater.look();
    await updater.load();
    expect(server.asked).toEqual([]);
  });

  it('asks nobody without an address', async () => {
    const { updater, server } = setUp('1.0.0');
    updater.change({ address: '' });
    await updater.begin();
    await tick(updater);
    expect(server.asked).toEqual([]);
  });

  it('notes a server that is away, and tells nobody', async () => {
    const { updater, server, notify } = setUp('1.0.0');
    server.away = true;
    await updater.begin();
    await tick(updater);
    expect(updater.state()).toMatchObject({ step: 'idle', problem: { code: 'away' } });
    expect(notify).not.toHaveBeenCalled();
    // An hour later it tries again, and not only the next day.
    server.away = false;
    server.release = made('1.1.0');
    await tick(updater);
    expect(updater.state()).toMatchObject({ found: { version: '1.1.0' }, problem: null });
  });

  it('refuses a release that somebody else signed', async () => {
    const { updater, server } = setUp('1.0.0', { mode: 'automatic' });
    server.release = new Publisher().make('1.1.0', { [FILE]: 'evil' });
    await updater.begin();
    await tick(updater);
    expect(updater.state()).toMatchObject({
      found: null,
      problem: { code: 'update.not_trusted' },
    });
    await updater.exit();
    expect(content()).toBeNull();
    expect(existsSync(path.join(folder, '1.1.0'))).toBe(false);
  });

  it('says when a release has nothing for this computer', async () => {
    const { updater, server } = setUp('1.0.0');
    server.release = publisher.make('1.1.0', { 'app.exe': 'for others' });
    await updater.begin();
    expect(await updater.look()).toMatchObject({
      found: { version: '1.1.0', file: null },
      problem: { code: 'update.no_installer' },
    });
  });

  it('tells about a new version when an administrator has to install it', async () => {
    const { updater, server } = setUp('1.0.0', { mode: 'automatic', blocked: 'administrator' });
    server.release = made('1.1.0');
    await updater.begin();
    await tick(updater);
    await updater.exit();
    expect(updater.state()).toMatchObject({ found: { version: '1.1.0' }, step: 'idle' });
    expect(server.asked).toHaveLength(2);
    expect(content()).toBeNull();
  });
});

describe('waiting', () => {
  it.each([
    ['delay', { delayDays: 30 }],
    ['stay_on', { stayOn: '1.0.5' }],
  ])('holds a version back because of %s', async (held, settings) => {
    const { updater, server, notify } = setUp('1.0.0', { mode: 'automatic' });
    updater.change(settings);
    server.release = made('1.1.0');
    await updater.begin();
    await tick(updater);
    expect(updater.state()).toMatchObject({ step: 'idle', found: { version: '1.1.0', held } });
    expect(notify).not.toHaveBeenCalled();
    updater.change({ delayDays: 24, stayOn: '1.1.0' });
    await tick(updater);
    expect(updater.state()).toMatchObject({ step: 'ready', found: { held: null } });
  });
});

describe('loading', () => {
  it('goes on where the connection broke off', async () => {
    const { updater, server } = setUp('1.0.0');
    server.release = made('1.1.0');
    server.breakAt = 6;
    await updater.begin();
    await updater.look();
    expect(await updater.load()).toMatchObject({ problem: { code: 'update.broken_off' } });
    expect(await updater.load()).toMatchObject({ step: 'ready', problem: null });
    expect(server.asked.slice(2)).toEqual([`${ADDRESS}/${FILE}@0`, `${ADDRESS}/${FILE}@6`]);
  });

  it('starts again when the server cannot go on in the middle', async () => {
    const { updater, server } = setUp('1.0.0');
    server.release = made('1.1.0');
    server.breakAt = 6;
    server.goesOn = false;
    await updater.begin();
    await updater.look();
    await updater.load();
    expect(await updater.load()).toMatchObject({ step: 'ready' });
  });

  it.each([
    ['a changed byte', 'the program 1.1.1'],
    ['more bytes', 'the program 1.1.0 and more'],
  ])('refuses and deletes a file with %s', async (_, content_) => {
    const { updater, server } = setUp('1.0.0', { mode: 'automatic' });
    server.release = made('1.1.0');
    server.release.files[FILE] = Buffer.from(content_);
    await updater.begin();
    await tick(updater);
    expect(updater.state()).toMatchObject({
      step: 'idle',
      problem: { code: 'update.file_changed' },
    });
    await updater.exit();
    expect(content()).toBeNull();
    expect(updater.state().version).toBe('1.0.0');
  });

  it('stops when the user turns updates off', async () => {
    const { updater, server } = setUp('1.0.0');
    server.release = made('1.1.0');
    await updater.begin();
    await updater.look();
    const loading = updater.load();
    updater.change({ mode: 'off' });
    expect(await loading).toMatchObject({ step: 'idle', problem: null });
  });
});

describe('installing', () => {
  it('happens by itself when the app quits, and does not open the app again', async () => {
    const { updater, server, quit } = setUp('1.0.0', { mode: 'automatic' });
    server.release = made('1.1.0');
    await updater.begin();
    await tick(updater);
    expect(quit).not.toHaveBeenCalled();
    await updater.exit();
    expect(content()).toBe('the program 1.1.0');
    // The way back.
    expect(readdirSync(path.join(folder, '1.0.0'))).toEqual(['1.0.0.test-installer']);
  });

  it('waits for the jobs when the user says so, and comes when the app quits', async () => {
    const { updater, server, mayQuit, quit } = setUp('1.0.0');
    server.release = made('1.1.0');
    await updater.begin();
    await updater.look();
    await updater.load();
    mayQuit.mockResolvedValueOnce(false);
    expect(await updater.install()).toMatchObject({ step: 'ready', agreed: true });
    expect(mayQuit).toHaveBeenCalledWith('1.1.0');
    expect(quit).not.toHaveBeenCalled();
    await updater.exit();
    expect(content()).toBe('the program 1.1.0');
  });

  it('looks at the file once more, right before it starts it', async () => {
    const { updater, server, startAgain } = setUp('1.0.0');
    server.release = made('1.1.0');
    await updater.begin();
    await updater.look();
    await updater.load();
    await updater.install();
    writeFileSync(path.join(folder, '1.1.0', 'app.test-installer'), 'the program 1.1.1');
    await updater.exit();
    expect(content()).toBeNull();
    expect(startAgain).toHaveBeenCalled();
  });

  it('takes a newer version when the one that waits was faulty', async () => {
    const { updater, server } = setUp('1.0.0', { mode: 'automatic' });
    server.release = made('1.1.0');
    await updater.begin();
    await tick(updater);
    server.release = made('1.1.1');
    await updater.look();
    await tick(updater);
    await updater.exit();
    expect(content()).toBe('the program 1.1.1');
  });

  it('forgets a version that was taken back', async () => {
    const { updater, server } = setUp('1.0.0', { mode: 'automatic' });
    server.release = made('1.1.0');
    await updater.begin();
    await tick(updater);
    server.release = made('1.0.0');
    expect(await updater.look()).toMatchObject({ found: null, step: 'idle' });
    await updater.exit();
    expect(content()).toBeNull();
    expect(existsSync(path.join(folder, '1.1.0'))).toBe(false);
  });

  it('goes on after the app was closed in between', async () => {
    const first = setUp('1.0.0');
    first.server.release = made('1.1.0');
    await first.updater.begin();
    await first.updater.look();
    await first.updater.load();
    const second = setUp('1.0.0');
    await second.updater.begin();
    expect(second.updater.state()).toMatchObject({ step: 'ready', found: { version: '1.1.0' } });
    // Nobody can swap the record while the app is closed.
    writeFileSync(path.join(folder, '1.1.0', 'release.json'), made('1.1.0', 'evil').record);
    const third = setUp('1.0.0');
    await third.updater.begin();
    expect(third.updater.state()).toMatchObject({ step: 'idle', found: null });
  });
});

describe('from a file', () => {
  const stick = (): string => path.join(place, 'stick');

  it('needs no network, also when updates are off', async () => {
    write(stick(), made('1.1.0'));
    const { updater, server } = setUp('1.0.0', { mode: 'off' });
    await updater.begin();
    // The record names the folder of each system, and a stick may have the files side by side.
    writeFileSync(path.join(stick(), 'app.test-installer'), 'the program 1.1.0');
    expect(await updater.fromFile(path.join(stick(), 'app.test-installer'))).toMatchObject({
      step: 'ready',
      agreed: true,
      problem: null,
    });
    await updater.install();
    await updater.exit();
    expect(content()).toBe('the program 1.1.0');
    expect(server.asked).toEqual([]);
  });

  it.each([
    ['the installer was changed', 'update.file_changed', (at: string) => writeFileSync(at, 'evil')],
    [
      'the record is missing',
      'update.record_missing',
      (at: string) => rmSync(path.join(path.dirname(at), 'release.json')),
    ],
    [
      'the signature is of somebody else',
      'update.not_trusted',
      (at: string) =>
        writeFileSync(
          path.join(path.dirname(at), 'release.json.sig'),
          new Publisher().sign(made('1.1.0').record),
        ),
    ],
  ])('is refused when %s', async (_, code, spoil) => {
    const chosen = path.join(stick(), 'app.test-installer');
    write(stick(), publisher.make('1.1.0', { 'app.test-installer': 'the program' }));
    spoil(chosen);
    const { updater } = setUp('1.0.0');
    await updater.begin();
    expect(await updater.fromFile(chosen)).toMatchObject({ step: 'idle', problem: { code } });
    await updater.exit();
    expect(content()).toBeNull();
  });

  it.each([
    ['1.0.0', 'app.test-installer', 'update.not_newer'],
    ['0.9.0', 'app.test-installer', 'update.not_newer'],
    ['1.1.0', 'holiday.jpg', 'update.wrong_file'],
  ])('refuses version %s with “%s”', async (version, name, code) => {
    write(stick(), publisher.make(version, { 'app.test-installer': 'the program' }));
    const { updater } = setUp('1.0.0');
    await updater.begin();
    expect(await updater.fromFile(path.join(stick(), name))).toMatchObject({ problem: { code } });
  });
});

/** One computer that goes from 1.0.0 to 1.1.0. Returns the first start of the new version. */
async function updated() {
  const old = setUp('1.0.0', { mode: 'automatic' });
  old.server.release = made('1.1.0');
  await old.updater.begin();
  await tick(old.updater);
  await old.updater.exit();
  const next = setUp('1.1.0', { mode: 'automatic' });
  await next.updater.begin();
  return next;
}

describe('the first start of another version', () => {
  it('tells what happened, and tries the workspaces once', async () => {
    const { updater } = await updated();
    expect(updater.toCheck).toBe(true);
    expect(updater.state()).toMatchObject({
      news: { kind: 'updated', from: '1.0.0', to: '1.1.0' },
      previous: { version: '1.0.0' },
      found: null,
      step: 'idle',
    });
    updater.accept();
    updater.seen();
    const again = setUp('1.1.0');
    await again.updater.begin();
    expect(again.updater.toCheck).toBe(false);
    expect(again.updater.state()).toMatchObject({ news: null, previous: { version: '1.0.0' } });
  });

  it('checks again when the power failed during the check', async () => {
    await updated();
    const again = setUp('1.1.0');
    await again.updater.begin();
    expect(again.updater.toCheck).toBe(true);
  });

  it('says nothing at the very first start', async () => {
    const { updater } = setUp('1.0.0');
    await updater.begin();
    expect(updater.toCheck).toBe(false);
    expect(updater.state()).toMatchObject({ news: null, previous: null });
  });

  it('returns by itself when the new version does not work, and stays away from it', async () => {
    const next = await updated();
    expect(await next.updater.returnByItself('core.upgrade_failed')).toBe(true);
    expect(next.quit).toHaveBeenCalled();
    await next.updater.exit();
    expect(content('1.0.0.test-installer')).toBe('1.0.0');

    const back = setUp('1.0.0', { mode: 'automatic' });
    back.server.release = made('1.1.0');
    await back.updater.begin();
    expect(back.updater.toCheck).toBe(false);
    expect(back.updater.cameBackFrom).toMatchObject({ from: '1.1.0', asked: false });
    back.updater.settled([{ name: 'Claims', copyFrom: '2026-12-25T07:59:00Z' }], []);
    expect(back.updater.state().news).toEqual({
      kind: 'went_back',
      from: '1.1.0',
      to: '1.0.0',
      asked: false,
      reason: 'core.upgrade_failed',
      restored: [{ name: 'Claims', copyFrom: '2026-12-25T07:59:00Z' }],
      failed: [],
    });
    await back.updater.look();
    await tick(back.updater);
    expect(back.updater.state()).toMatchObject({ step: 'idle', found: { held: 'did_not_work' } });
    // The fixed version has a new number, and is taken.
    back.server.release = made('1.1.1');
    await back.updater.look();
    await tick(back.updater);
    expect(back.updater.state()).toMatchObject({ step: 'ready', found: { version: '1.1.1' } });
  });

  it('stays when there is no way back', async () => {
    const next = await updated();
    rmSync(path.join(folder, '1.0.0'), { recursive: true });
    expect(await next.updater.returnByItself('core.upgrade_failed')).toBe(false);
    expect(await next.updater.goBack()).toMatchObject({ problem: { code: 'update.no_way_back' } });
    expect(next.quit).not.toHaveBeenCalled();
  });

  it('goes back when the user wants it', async () => {
    const next = await updated();
    next.updater.accept();
    await next.updater.goBack();
    expect(next.mayQuit).toHaveBeenCalledWith(undefined);
    await next.updater.exit();
    expect(content('1.0.0.test-installer')).toBe('1.0.0');
    const back = setUp('1.0.0');
    await back.updater.begin();
    expect(back.updater.cameBackFrom).toMatchObject({ from: '1.1.0', asked: true });
  });

  it('does not touch the workspaces when somebody installed an older version by hand', async () => {
    await updated();
    const older = setUp('0.9.0');
    await older.updater.begin();
    expect(older.updater.toCheck).toBe(false);
    expect(older.updater.cameBackFrom).toBeNull();
  });

  it('says when the installer did not do its work, and does not try it again by itself', async () => {
    const old = setUp('1.0.0', { mode: 'automatic' });
    old.server.release = made('1.1.0');
    await old.updater.begin();
    await tick(old.updater);
    await old.updater.exit();
    rmSync(installed, { recursive: true }); // Somebody stopped it.
    mkdirSync(installed);

    const same = setUp('1.0.0', { mode: 'automatic' });
    await same.updater.begin();
    expect(same.updater.state()).toMatchObject({
      news: { kind: 'not_installed', from: '1.0.0', to: '1.1.0' },
      problem: { code: 'update.not_installed' },
      step: 'ready',
      found: { held: 'did_not_work' },
    });
    await same.updater.exit();
    expect(content()).toBeNull();
    await same.updater.install();
    await same.updater.exit();
    expect(content()).toBe('the program 1.1.0');
  });

  it('keeps only this version, the one before and the one that waits', async () => {
    const next = await updated();
    next.server.release = made('1.2.0');
    await next.updater.look();
    await tick(next.updater);
    await next.updater.exit();
    const third = setUp('1.2.0');
    await third.updater.begin();
    expect(readdirSync(folder).sort()).toEqual(['1.1.0', '1.2.0', 'updates.json']);
  });

  it('starts fresh when its memory is damaged', async () => {
    mkdirSync(folder);
    writeFileSync(path.join(folder, 'updates.json'), '{"version": 7, "bad": "all"}');
    const { updater } = setUp('1.0.0');
    await updater.begin();
    expect(updater.state()).toMatchObject({ news: null, previous: null });
  });
});
