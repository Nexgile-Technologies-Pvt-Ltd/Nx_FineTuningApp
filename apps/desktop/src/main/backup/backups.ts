/**
 * Backups of the open workspace: on request, by a schedule, and the reminder. The state goes to
 * the screens each time that it changes.
 */
import { mkdir, readdir, rm, stat } from 'node:fs/promises';
import path from 'node:path';

import type {
  BackupChoice,
  BackupContent,
  BackupSchedule,
  BackupState,
  Problem,
  ScheduleChoice,
} from '../../preload/contract';
import { folderName } from '../handle-paths';
import type { BackupPlace } from '../managed/organisation';
import { Engine, type EngineRequests, type Workspace } from './engine';
import { ENDING, type Made, makeBackup } from './make';
import { type KeptModel, modelsOf } from './models';
import {
  BackupFailed,
  isBusy,
  noPlace,
  noSafePlace,
  noWorkspace,
  nothingChosen,
  placeIsAway,
  placeIsGone,
  problemFrom,
} from './problems';
import { checkBackup, type CheckedBackup, newId, refuseNewer, restoreBackup } from './restore';
import { keyFromPassword, type PasswordKey } from './seal';

const DAY = 24 * 3600 * 1000;
/** Proposed in the issue, like the other numbers here. */
const OLD_AFTER = 7 * DAY;
const LOOK_EVERY = 3600 * 1000;
const FIRST_LOOK = 5 * 60 * 1000;
const KEEP = 3;
const TELL_EVERY = 250;

/** What the app remembers about the backups of one workspace. The file has no password. */
export interface BackupNotes {
  last: { at: string; name: string; bytes: number; leftOut: BackupContent['leftOut'] } | null;
  /** The user wants no reminder before this time. */
  quietUntil: string;
  schedule: {
    every: 'day' | 'week';
    folder: string;
    withModels: boolean;
    /** What the password became, locked by the password store of the system. */
    key: string;
    /** The files that the schedule made, the oldest first. It removes no others. */
    files: string[];
    /** When it made the last one, or empty. */
    lastAt: string;
    problem: Problem | null;
  } | null;
}
const NOTHING: BackupNotes = { last: null, quietUntil: '', schedule: null };

/** Keeps a text so that only this user on this computer can read it. */
export interface SafePlace {
  works(): boolean;
  lock(text: string): string;
  unlock(locked: string): string;
}

export interface BackupParts {
  client: EngineRequests;
  version: string;
  dataFolder: string;
  notes: { get(): Record<string, BackupNotes>; set(value: Record<string, BackupNotes>): void };
  safe: SafePlace;
  /** Where the organisation wants every backup: null when it has set none that works, and missing when the user decides. */
  place?: BackupPlace | null | undefined;
  changed(state: BackupState): void;
  notify(title: string, body: string): void;
  note(text: string): void;
}

type Work = NonNullable<BackupState['work']>;

export class Backups {
  private readonly engine: Engine;
  private available = false;
  private workspace: Workspace | null = null;
  private models: KeptModel[] = [];
  private work: Work | null = null;
  private stop: AbortController | null = null;
  private running: Promise<unknown> = Promise.resolve();
  private problem: Problem | null = null;
  private checked: CheckedBackup | null = null;
  private restored: BackupState['restored'] = null;
  private toldAt = 0;
  private timers: NodeJS.Timeout[] = [];

  constructor(private readonly parts: BackupParts) {
    this.engine = new Engine(parts.client);
  }

  start(): void {
    const look = (): void => void this.lookAtSchedule();
    this.timers = [setTimeout(look, FIRST_LOOK), setInterval(look, LOOK_EVERY)];
    for (const timer of this.timers) timer.unref();
  }

  /** Stops what is going on, and waits until the unfinished file is gone. */
  async close(): Promise<void> {
    for (const timer of this.timers) clearTimeout(timer);
    this.cancel();
    await this.running;
  }

  /** The state for the workspace that is open now. */
  async state(): Promise<BackupState> {
    await this.look();
    return this.now();
  }

  cancel(): void {
    this.stop?.abort();
  }

  async make(target: string | null, choice: BackupChoice): Promise<BackupState> {
    return this.do('saving', async (signal) => {
      const file = await this.fileFor(target);
      const password = await keyFromPassword(choice.password);
      await this.makeInto(file, password, choice.withModels, signal);
    });
  }

  /** Null turns the schedule off. Its files stay. */
  async schedule(folder: string | null, choice: ScheduleChoice | null): Promise<BackupState> {
    await this.look();
    const { workspace } = this;
    if (!workspace) return this.now();
    if (choice === null) {
      this.remember(workspace.id, { schedule: null });
      return this.tell();
    }
    this.problem = null;
    const { place } = this.parts;
    const before = this.notes(workspace.id).schedule;
    if (!this.parts.safe.works()) this.problem = noSafePlace();
    else if (place === null) this.problem = noPlace();
    else if (place === undefined && folder === null) this.problem = nothingChosen();
    else {
      const { key, salt } = await keyFromPassword(choice.password);
      const text = JSON.stringify({ key: key.toString('base64'), salt: salt.toString('base64') });
      this.remember(workspace.id, {
        schedule: {
          every: choice.every,
          withModels: choice.withModels,
          // The one of the user comes back when the organisation no longer sets a place.
          folder: (place ? null : folder) ?? before?.folder ?? '',
          key: this.parts.safe.lock(text),
          files: before?.files ?? [],
          lastAt: '',
          problem: null,
        },
      });
      void this.lookAtSchedule(true);
    }
    return this.tell();
  }

  async remindLater(): Promise<BackupState> {
    await this.look();
    const quietUntil = new Date(Date.now() + OLD_AFTER).toISOString();
    if (this.workspace) this.remember(this.workspace.id, { quietUntil });
    return this.tell();
  }

  /** Looks into the file, and says what a restore would bring. */
  async check(file: string | null, password: string): Promise<BackupState> {
    this.checked = null;
    this.restored = null;
    return this.do('checking', async (signal, progress) => {
      if (file === null) throw new BackupFailed(nothingChosen());
      await refuseNewer(file, this.parts.version);
      this.checked = await checkBackup(file, password, signal, progress);
    });
  }

  /** Restores the backup that was checked. `folder` is null for the usual place. */
  async restore(chosen: { folder: string | null } | null): Promise<BackupState> {
    return this.do('restoring', async (signal, progress) => {
      const { checked } = this;
      if (!checked || !chosen) throw new BackupFailed(nothingChosen());
      const id = newId();
      const place = {
        folder: chosen.folder ?? path.join(this.parts.dataFolder, 'workspaces', id),
        models: this.modelsFolder,
        id,
      };
      const done = await restoreBackup(this.engine, checked, place, signal, {
        progress,
        opening: () => this.setWork({ step: 'opening', progress: null, waitingFor: null }),
        waitingFor: (what) => this.setWork({ step: 'opening', progress: null, waitingFor: what }),
      });
      const { workspaceId, secrets, needsRecoveryKey } = done;
      this.parts.note('A backup was restored as a new workspace.');
      this.restored = { workspaceId, secrets, needsRecoveryKey, leftOut: checked.about.leftOut };
      this.checked = null;
    });
  }

  /** The user is done with what was checked or restored. */
  forget(): BackupState {
    this.checked = null;
    this.restored = null;
    this.problem = null;
    return this.tell();
  }

  // --- Making -----------------------------------------------------------------------------

  /** What the organisation has set counts, whatever a screen asks for. */
  private async folderFor(chosen: string): Promise<string> {
    const { place } = this.parts;
    if (place === undefined) {
      await stat(chosen).catch(() => {
        throw new BackupFailed(placeIsGone());
      });
      return chosen;
    }
    if (place === null) throw new BackupFailed(noPlace());
    // A server that is not there must not become a folder on this disk.
    await stat(place.base).catch(() => {
      throw new BackupFailed(placeIsAway(place.base));
    });
    await mkdir(place.folder, { recursive: true, mode: 0o700 });
    return place.folder;
  }

  private async fileFor(target: string | null): Promise<string> {
    if (this.parts.place !== undefined) {
      await this.look();
      if (!this.workspace) throw new BackupFailed(noWorkspace());
      return path.join(await this.folderFor(''), fileName(this.workspace.name, new Date()));
    }
    if (target === null) throw new BackupFailed(nothingChosen());
    return target.endsWith(ENDING) ? target : `${target}${ENDING}`;
  }

  private async makeInto(
    file: string,
    password: PasswordKey,
    withModels: boolean,
    signal: AbortSignal,
  ): Promise<Made> {
    await this.look();
    const { workspace } = this;
    if (!workspace) throw new BackupFailed(noWorkspace());
    const { version } = this.parts;
    const order = { target: file, password, withModels, models: this.models, app: version };
    const made = await makeBackup(this.engine, order, signal, this.progress);
    const { at, bytes, leftOut } = made;
    this.remember(workspace.id, {
      last: { at, bytes, leftOut, name: path.basename(file) },
      quietUntil: '',
    });
    this.parts.note(`A backup was made (${bytes} bytes).`);
    return made;
  }

  /** Makes a backup when it is time. A disk that is not there is tried again in an hour. */
  private async lookAtSchedule(now = false): Promise<void> {
    await this.look();
    if (this.work) return;
    const { workspace } = this;
    const schedule = workspace && this.notes(workspace.id).schedule;
    if (!workspace || !schedule) return;
    const every = schedule.every === 'day' ? DAY : OLD_AFTER;
    // An hour less, so that a daily backup does not move by an hour each day.
    if (!now && Date.now() - Date.parse(schedule.lastAt) < every - LOOK_EVERY) return;
    const startedAt = new Date();
    let made = '';
    await this.do('saving', async (signal) => {
      const folder = await this.folderFor(schedule.folder);
      await removeLeftovers(folder);
      const { key, salt } = JSON.parse(this.parts.safe.unlock(schedule.key)) as Record<
        'key' | 'salt',
        string
      >;
      const password = { key: Buffer.from(key, 'base64'), salt: Buffer.from(salt, 'base64') };
      made = path.join(folder, fileName(workspace.name, startedAt));
      await this.makeInto(made, password, schedule.withModels, signal);
    });
    const { problem } = this;
    // A mistake of the schedule belongs to the schedule, not to what the user does now.
    this.problem = null;
    const files = [...schedule.files];
    let { lastAt } = schedule;
    if (!problem) {
      lastAt = startedAt.toISOString();
      files.push(made);
      for (const old of files.splice(0, files.length - KEEP)) {
        await rm(old, { force: true }).catch(() => files.unshift(old));
      }
    } else if (!schedule.problem) {
      this.parts.notify('The backup was not made', `${problem.detail} ${problem.next_step}`);
    }
    // The user may have turned it off or changed it meanwhile.
    const current = this.notes(workspace.id).schedule;
    if (current) this.remember(workspace.id, { schedule: { ...current, files, lastAt, problem } });
    this.tell();
  }

  // --- State ------------------------------------------------------------------------------

  private get modelsFolder(): string {
    return path.join(this.parts.dataFolder, 'models');
  }

  private async look(): Promise<void> {
    this.available ||= await this.engine.isReady().catch(() => false);
    this.workspace = this.available ? await this.engine.open().catch(() => null) : null;
    this.models = this.workspace ? await modelsOf(this.modelsFolder, this.workspace.id) : [];
  }

  private notes(id: string): BackupNotes {
    return this.parts.notes.get()[id] ?? NOTHING;
  }

  private remember(id: string, change: Partial<BackupNotes>): void {
    this.parts.notes.set({ ...this.parts.notes.get(), [id]: { ...this.notes(id), ...change } });
  }

  /** One thing at a time. */
  private async do(
    step: Work['step'],
    act: (signal: AbortSignal, progress: (done: number, total: number) => void) => Promise<void>,
  ): Promise<BackupState> {
    if (this.work) {
      this.problem = isBusy();
      return this.tell();
    }
    this.problem = null;
    this.stop = new AbortController();
    this.setWork({ step, progress: null, waitingFor: null });
    const { signal } = this.stop;
    const running = act(signal, this.progress).catch((error: unknown) => {
      if (!signal.aborted) this.problem = problemFrom(error);
      this.parts.note(`Backup: ${this.problem?.code ?? 'stopped by the user'}.`);
    });
    this.running = running;
    await running;
    this.work = null;
    await this.look();
    return this.tell();
  }

  private readonly progress = (done: number, total: number): void => {
    if (!this.work) return;
    this.work = { ...this.work, progress: { done, total } };
    if (Date.now() - this.toldAt >= TELL_EVERY) this.tell();
  };

  private setWork(work: Work): void {
    this.work = work;
    this.tell();
  }

  private tell(): BackupState {
    this.toldAt = Date.now();
    const state = this.now();
    this.parts.changed(state);
    return state;
  }

  private now(): BackupState {
    const { workspace } = this;
    const { last, quietUntil, schedule } = workspace ? this.notes(workspace.id) : NOTHING;
    const since = Date.parse(last?.at ?? workspace?.created_at ?? '');
    const isOld = Date.now() - since > OLD_AFTER;
    return {
      available: this.available,
      workspace: workspace && { id: workspace.id, name: workspace.name },
      models: this.models.map(({ name, bytes, canLoadAgain }) => ({ name, bytes, canLoadAgain })),
      last,
      remind: isOld && !(Date.now() < Date.parse(quietUntil)),
      canSchedule: this.parts.safe.works(),
      schedule: schedule && shown(schedule, this.parts.place?.folder ?? schedule.folder),
      work: this.work,
      problem: this.problem,
      checked: this.checked && {
        app: this.checked.about.app,
        madeAt: this.checked.about.madeAt,
        name: this.checked.about.workspace.name,
        bytes: this.checked.bytes,
        leftOut: this.checked.about.leftOut,
      },
      restored: this.restored,
    };
  }
}

const shown = (
  { every, withModels, problem }: NonNullable<BackupNotes['schedule']>,
  folder: string,
): BackupSchedule => ({
  every,
  withModels,
  problem,
  folder: path.basename(folder) || folder,
});

/** For example `Contracts 2026-03-01 1405.nxbackup`. The name of the workspace is no secret there. */
export function fileName(workspace: string, now: Date): string {
  const two = (value: number): string => String(value).padStart(2, '0');
  const day = [now.getFullYear(), two(now.getMonth() + 1), two(now.getDate())].join('-');
  return `${folderName(workspace)} ${day} ${two(now.getHours())}${two(now.getMinutes())}${ENDING}`;
}

/** What a power cut or an unplugged disk left behind. The app gives these names to no other file. */
async function removeLeftovers(folder: string): Promise<void> {
  for (const name of await readdir(folder)) {
    if (!/\.nxbackup\.[0-9a-f]{8}\.part$/.test(name)) continue;
    const file = path.join(folder, name);
    const { mtimeMs } = await stat(file);
    if (Date.now() - mtimeMs > DAY) await rm(file, { force: true });
  }
}

/** For the settings file, which somebody may have changed by hand. */
export function areBackupNotes(value: unknown): value is BackupNotes {
  const { last, quietUntil, schedule } = (value ?? {}) as Record<string, unknown>;
  const texts = (from: unknown, ...names: string[]): boolean =>
    names.every((name) => typeof (from as Record<string, unknown>)[name] === 'string');
  if (typeof quietUntil !== 'string' || typeof last !== 'object') return false;
  if (last !== null && !texts(last, 'at', 'name')) return false;
  if (schedule === null) return true;
  if (typeof schedule !== 'object' || !texts(schedule, 'every', 'folder', 'key', 'lastAt'))
    return false;
  const { files } = schedule as Record<string, unknown>;
  return Array.isArray(files) && files.every((file) => typeof file === 'string');
}
