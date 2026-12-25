/**
 * Finds, loads, checks and installs a new version, and brings back the one before.
 *
 * Whatever goes wrong here, the version that runs stays as it is: a new one is loaded
 * beside it, checked, and only takes its place when the app has quit. The choices are in
 * docs/decisions/E03.6.md.
 */
import {
  mkdir,
  open,
  readdir,
  readFile,
  rename,
  rm,
  stat,
  statfs,
  writeFile,
} from 'node:fs/promises';
import path from 'node:path';

import type { UpdateSettings, UpdateState } from '../../preload/contract';
import { diskProblem } from '../save-file';
import { copyWhole, type Installation, installerIn } from './installation';
import { MemoryFile } from './memory';
import {
  brokenOff,
  changedFile,
  noInstaller,
  notNewer,
  notTrusted,
  noWayBack,
  recordMissing,
  UpdateFailed,
  wouldNotInstall,
  wrongFile,
} from './problems';
import {
  compareVersions,
  hasDigest,
  isVersion,
  MAX_RECORD,
  NotTrusted,
  readRelease,
  RECORD,
  type Release,
  type ReleaseFile,
  SIGNATURE,
  type TrustedKeys,
} from './release';

const HOUR = 3_600_000;
const DAY = 24 * HOUR;
/** The start of the app comes first. */
const FIRST_LOOK = 30_000;
/** What an installed app and its workspaces need beside the new file. */
const SPARE = 200_000_000;

export interface Loading {
  /** False when the server starts from the beginning although the app asked for the rest. */
  resumed: boolean;
  chunks: AsyncIterable<Uint8Array>;
}

export interface UpdaterParts {
  version: string;
  /** Holds a folder for each version: its record and its installer. */
  folder: string;
  keys: TrustedKeys;
  blocked: UpdateState['blocked'];
  installation: Installation;
  settings: { get(): UpdateSettings; set(settings: UpdateSettings): void };
  /** Loads a file from the update address, from this byte on. Throws `UpdateFailed`. */
  fetch(address: string, name: string, from: number, signal: AbortSignal): Promise<Loading>;
  /** Asks when jobs are working, also about this new version. Returns whether the app may quit now. */
  mayQuit(newVersion?: string): Promise<boolean>;
  /** The app quits and calls `exit` when the engine has stopped. */
  quit(): void;
  /** Starts this version again after it has quit. */
  startAgain(): void;
  changed(state: UpdateState): void;
  notify(title: string, body: string): void;
  note(text: string): void;
  now?(): Date;
}

interface Plan {
  to: string;
  back: boolean;
  restart: boolean;
}

export class Updater {
  private readonly memory: MemoryFile;
  private release: Release | null = null;
  private step: UpdateState['step'] = 'idle';
  private progress: UpdateState['progress'] = null;
  private problem: UpdateState['problem'] = null;
  private plan: Plan | null = null;
  private timers: NodeJS.Timeout[] = [];
  private stopping = new AbortController();

  constructor(private readonly parts: UpdaterParts) {
    this.memory = new MemoryFile(path.join(parts.folder, 'updates.json'));
  }

  // --- What the screens see ---

  state(): UpdateState {
    const { now } = this.memory;
    const file = this.release && this.fileOf(this.release);
    return {
      version: this.parts.version,
      settings: this.parts.settings.get(),
      blocked: this.parts.blocked,
      step: this.step === 'idle' && now.ready ? 'ready' : this.step,
      progress: this.progress,
      lastLook: now.lastLook || null,
      found: this.release && {
        version: this.release.version,
        builtAt: this.release.builtAt.toISOString(),
        file: file ? { name: path.posix.basename(file.name), size: file.size } : null,
        held: this.heldBecause(this.release),
      },
      agreed: now.agreed,
      problem: this.problem,
      previous: now.previous,
      news: now.news,
    };
  }

  // --- The first moments of a version ---

  /** Finds out what happened since the last start. Call it once, before the engine starts. */
  async begin(): Promise<void> {
    const { version } = this.parts;
    const before = this.memory.now;
    const { installing } = before;
    if (before.version !== version && before.version !== '') {
      const newer = compareVersions(version, before.version) > 0;
      this.parts.note(`This is version ${version}, and the last one was ${before.version}.`);
      this.memory.set(
        newer
          ? {
              previous: { version: before.version, updatedAt: this.now().toISOString() },
              toCheck: true,
              wentBack: null,
              news: { kind: 'updated', from: before.version, to: version },
              bad: before.bad.filter((bad) => bad !== version),
            }
          : {
              previous: null,
              toCheck: false,
              // Who installs an older version by hand decides about the workspaces too.
              wentBack: installing?.back ? before.wentBack : null,
            },
      );
    } else if (installing) {
      this.parts.note(`Version ${installing.to} was not installed.`);
      this.memory.set({
        agreed: false,
        wentBack: null,
        news: { kind: 'not_installed', from: version, to: installing.to },
        ...(installing.back ? {} : { bad: [...new Set([...before.bad, installing.to])] }),
      });
      this.problem = wouldNotInstall(installing.to);
    }
    this.memory.set({ version, installing: null });
    if (installing) await this.parts.installation.tidy?.().catch(() => {});

    this.release = await this.recordOf(this.memory.now.found);
    if (!this.release || compareVersions(this.release.version, version) <= 0) {
      this.release = null;
      this.memory.set({ found: '', ready: false, agreed: false });
    }
    await this.tidy();
  }

  /** The workspaces still have to be tried with this version. */
  get toCheck(): boolean {
    return this.memory.now.toCheck;
  }

  /** The app came back from this newer version. */
  get cameBackFrom(): { from: string; asked: boolean; reason: string } | null {
    return this.memory.now.wentBack;
  }

  /** Every workspace opens, so this version stays. */
  accept(): void {
    this.memory.set({ toCheck: false });
    this.tell();
  }

  /** The new version does not work here. Returns false when there is no way back. */
  async returnByItself(reason: string): Promise<boolean> {
    this.parts.note(`Version ${this.parts.version} does not work here (${reason}).`);
    const back = this.memory.now.previous?.version;
    if (!back || this.parts.blocked || !(await this.installerOf(back))) return false;
    this.memory.set({ wentBack: { from: this.parts.version, asked: false, reason } });
    this.plan = { to: back, back: true, restart: true };
    this.parts.quit();
    return true;
  }

  /** The older version has looked after the workspaces. */
  settled(restored: { name: string; copyFrom: string }[], failed: string[]): void {
    const { wentBack } = this.memory.now;
    if (!wentBack) return;
    this.memory.set({
      wentBack: null,
      news: { kind: 'went_back', to: this.parts.version, ...wentBack, restored, failed },
    });
    this.tell();
  }

  /** The user has read the news. */
  seen(): UpdateState {
    this.memory.set({ news: null });
    this.problem = null;
    return this.state();
  }

  // --- Looking ---

  start(): void {
    this.timers = [
      setTimeout(() => void this.lookIfDue(), FIRST_LOOK),
      setInterval(() => void this.lookIfDue(), HOUR),
    ];
  }

  close(): void {
    for (const timer of this.timers) clearTimeout(timer);
    // What was loaded so far stays, and goes on at the next start.
    this.stopping.abort();
  }

  change(settings: Partial<UpdateSettings>): UpdateState {
    const before = this.parts.settings.get();
    this.parts.settings.set({ ...before, ...settings });
    // Not what was asked for, because the organisation may have set some of it.
    const next = this.parts.settings.get();
    if (next.address !== before.address) this.problem = null;
    // A step in progress asks the update address, and the user has just forbidden that.
    if (next.mode === 'off' && this.step !== 'installing') {
      this.stopping.abort();
      this.stopping = new AbortController();
    }
    this.tell();
    return this.state();
  }

  private async lookIfDue(): Promise<void> {
    const { mode } = this.parts.settings.get();
    const known = this.memory.now.found;
    const last = Date.parse(this.memory.now.lastLook) || 0;
    if (this.now().getTime() - last >= DAY || this.problem) await this.look();
    const found = this.release;
    if (!found || this.heldBecause(found) || this.parts.blocked) return;
    if (mode === 'automatic' && !this.memory.now.ready) await this.load();
    if (mode === 'ask' && found.version !== known) {
      this.parts.notify(
        `Version ${found.version} is available`,
        'Open the settings to install it. The app does nothing before you say so.',
      );
    }
  }

  /** Asks the update address which version is the newest. */
  async look(): Promise<UpdateState> {
    const { address, mode } = this.parts.settings.get();
    if (mode === 'off' || address === '' || this.parts.blocked === 'no_keys') return this.state();
    return this.during('looking', async (signal) => {
      const record = await this.small(address, RECORD, signal);
      const signature = await this.small(address, SIGNATURE, signal);
      const release = this.trusted(record, signature);
      this.memory.set({ lastLook: this.now().toISOString() });
      if (compareVersions(release.version, this.parts.version) <= 0) {
        // Also when an earlier offer was taken back.
        if (!this.memory.now.agreed) await this.forget();
        return;
      }
      if (release.version === this.memory.now.found) return;
      await this.keepRecord(release.version, record, signature);
      this.release = release;
      this.memory.set({ found: release.version, ready: false, agreed: false });
      await this.tidy();
      if (!this.fileOf(release)) throw new UpdateFailed(noInstaller(release.version));
    });
  }

  // --- Loading ---

  async load(): Promise<UpdateState> {
    const { release } = this;
    const { address, mode } = this.parts.settings.get();
    if (!release || this.memory.now.ready || this.parts.blocked || mode === 'off') {
      return this.state();
    }
    return this.during('loading', async (signal) => {
      const file = this.fileOf(release);
      if (!file) throw new UpdateFailed(noInstaller(release.version));
      const target = this.placeOf(release.version, file);
      await this.fill(address, file, `${target}.part`, signal);
      await this.accepted(file, `${target}.part`, target);
      this.memory.set({ ready: true });
      this.parts.note(`Version ${release.version} is loaded and checked.`);
    });
  }

  private async fill(
    address: string,
    file: ReleaseFile,
    partial: string,
    signal: AbortSignal,
  ): Promise<void> {
    let size = await sizeOf(partial);
    if (size > file.size) {
      await rm(partial);
      size = 0;
    }
    const { bavail, bsize } = await statfs(this.parts.folder);
    if (bavail * bsize < file.size - size + SPARE) {
      throw Object.assign(new Error('no space'), { code: 'ENOSPC' });
    }
    if (size === file.size) return;
    const { resumed, chunks } = await this.parts.fetch(address, file.name, size, signal);
    if (!resumed) size = 0;
    let told = 0;
    // Each piece is written before the next one comes, so that nothing is lost when the line breaks.
    const target = await open(partial, resumed ? 'a' : 'w');
    try {
      for await (const chunk of chunks) {
        signal.throwIfAborted();
        size += chunk.length;
        if (size > file.size) break;
        await target.writeFile(chunk);
        if (Date.now() - told > 500) {
          told = Date.now();
          this.progress = { done: size, total: file.size };
          this.tell();
        }
      }
    } finally {
      await target.close();
    }
    if (size > file.size) {
      await rm(partial);
      throw new UpdateFailed(changedFile(path.basename(file.name)));
    }
    if (size < file.size) throw new UpdateFailed(brokenOff());
  }

  /** Gives the file its name when it is the one that was signed, and deletes it otherwise. */
  private async accepted(file: ReleaseFile, partial: string, target: string): Promise<void> {
    if (!(await hasDigest(partial, file))) {
      await rm(partial, { force: true });
      throw new UpdateFailed(changedFile(path.basename(target)));
    }
    const handle = await open(partial, 'r+');
    await handle.sync().finally(() => handle.close());
    await rename(partial, target);
  }

  /** Takes an installer from a disk. It needs no network, and the same checks apply. */
  async fromFile(chosen: string): Promise<UpdateState> {
    if (this.parts.blocked) return this.state();
    return this.during('loading', async () => {
      const from = path.dirname(chosen);
      const read = (name: string): Promise<Buffer> =>
        readFile(path.join(from, name)).catch(() => {
          throw new UpdateFailed(recordMissing());
        });
      const [record, signature] = [await read(RECORD), await read(SIGNATURE)];
      const release = this.trusted(record, signature);
      const file = this.fileOf(release);
      const name = path.basename(chosen);
      if (!file || (name !== RECORD && name !== path.posix.basename(file.name))) {
        throw new UpdateFailed(wrongFile());
      }
      if (compareVersions(release.version, this.parts.version) <= 0) {
        throw new UpdateFailed(notNewer(release.version, this.parts.version));
      }
      await this.keepRecord(release.version, record, signature);
      const target = this.placeOf(release.version, file);
      await copyWhole(path.join(from, path.posix.basename(file.name)), `${target}.part`);
      await this.accepted(file, `${target}.part`, target);
      this.release = release;
      // Who fetches the file has decided already.
      this.memory.set({ found: release.version, ready: true, agreed: true });
      this.parts.note(`Version ${release.version} was taken from a file and checked.`);
      await this.tidy();
    });
  }

  // --- Installing ---

  /** The user wants the new version now. When jobs go on instead, it comes as soon as the app quits. */
  async install(): Promise<UpdateState> {
    const { release } = this;
    if (!release || !this.memory.now.ready || this.parts.blocked) return this.state();
    this.memory.set({ agreed: true });
    return this.quitWith({ to: release.version, back: false, restart: true });
  }

  async goBack(): Promise<UpdateState> {
    const back = this.memory.now.previous?.version;
    if (!back || this.parts.blocked) return this.state();
    if (!(await this.installerOf(back))) {
      this.problem = noWayBack();
      this.tell();
      return this.state();
    }
    return this.quitWith({ to: back, back: true, restart: true });
  }

  private async quitWith(plan: Plan): Promise<UpdateState> {
    if (await this.parts.mayQuit(plan.back ? undefined : plan.to)) {
      if (plan.back) {
        this.memory.set({ wentBack: { from: this.parts.version, asked: true, reason: '' } });
      }
      this.plan = plan;
      this.step = 'installing';
      this.parts.quit();
    }
    this.tell();
    return this.state();
  }

  /** The app is about to end, and the engine has stopped. Whatever happens here, one whole version stays. */
  async exit(): Promise<void> {
    const plan = this.plan ?? this.planAtQuit();
    if (!plan) return;
    const { installation, note, version } = this.parts;
    try {
      const file = plan.back ? await this.installerOf(plan.to) : await this.checked(plan.to);
      if (!file) throw new Error('the installer is gone');
      if (!plan.back && !(await this.installerOf(version))) {
        await mkdir(this.folderOf(version), { recursive: true });
        // Without it there is no way back, which is no reason to stay on an old version.
        await installation
          .keep(this.folderOf(version), version)
          .catch(() => note('This version could not be kept.'));
      }
      this.memory.set({
        installing: { to: plan.to, back: plan.back },
        ...(plan.back ? { bad: [...new Set([...this.memory.now.bad, version])] } : {}),
      });
      note(`Installing version ${plan.to}.`);
      await installation.install(file, plan.restart);
    } catch (error) {
      note(`Version ${plan.to} was not installed: ${(error as Error).name}.`);
      this.memory.set({ installing: { to: plan.to, back: plan.back } });
      if (plan.restart) this.parts.startAgain();
    }
  }

  /** `automatic` installs in the moment when nobody uses the app. */
  private planAtQuit(): Plan | null {
    const { release } = this;
    const { ready, agreed } = this.memory.now;
    if (!release || !ready || this.parts.blocked) return null;
    const { mode } = this.parts.settings.get();
    const wanted = agreed || (mode === 'automatic' && !this.heldBecause(release));
    return wanted ? { to: release.version, back: false, restart: false } : null;
  }

  // --- Files ---

  /** The installer of the version that was found, once more compared with its signed record. */
  private async checked(version: string): Promise<string | null> {
    const release = await this.recordOf(version);
    const file = release && this.fileOf(release);
    if (!file) return null;
    const place = this.placeOf(version, file);
    return (await hasDigest(place, file)) ? place : null;
  }

  private async installerOf(version: string): Promise<string | null> {
    return installerIn(this.folderOf(version), this.parts.installation);
  }

  private async recordOf(version: string): Promise<Release | null> {
    if (!isVersion(version)) return null;
    try {
      const folder = this.folderOf(version);
      const release = readRelease(
        await readFile(path.join(folder, RECORD)),
        await readFile(path.join(folder, SIGNATURE)),
        this.parts.keys,
      );
      return release.version === version ? release : null;
    } catch {
      return null;
    }
  }

  private async keepRecord(version: string, record: Buffer, signature: Buffer): Promise<void> {
    const folder = this.folderOf(version);
    await mkdir(folder, { recursive: true });
    await writeFile(path.join(folder, RECORD), record);
    await writeFile(path.join(folder, SIGNATURE), signature);
  }

  private async forget(): Promise<void> {
    this.release = null;
    this.memory.set({ found: '', ready: false, agreed: false });
    await this.tidy();
  }

  /** Keeps this version, the one before and the one that waits. */
  private async tidy(): Promise<void> {
    const { found, previous } = this.memory.now;
    const wanted = new Set([this.parts.version, previous?.version, found]);
    for (const name of await readdir(this.parts.folder).catch(() => [])) {
      if (isVersion(name) && !wanted.has(name)) {
        // Windows may still hold the installer that has just started this version.
        await rm(this.folderOf(name), { recursive: true, force: true }).catch(() => {});
      }
    }
  }

  private folderOf(version: string): string {
    return path.join(this.parts.folder, version);
  }

  private placeOf(version: string, file: ReleaseFile): string {
    return path.join(this.folderOf(version), path.posix.basename(file.name));
  }

  private fileOf(release: Release): ReleaseFile | null {
    return release.files.find((file) => this.parts.installation.fits(file.name)) ?? null;
  }

  // --- Small helpers ---

  private heldBecause(release: Release): NonNullable<UpdateState['found']>['held'] {
    const { delayDays, stayOn } = this.parts.settings.get();
    if (this.memory.now.bad.includes(release.version)) return 'did_not_work';
    if (stayOn && compareVersions(release.version, stayOn) > 0) return 'stay_on';
    return this.now().getTime() < release.builtAt.getTime() + delayDays * DAY ? 'delay' : null;
  }

  private trusted(record: Uint8Array, signature: Uint8Array): Release {
    try {
      return readRelease(record, signature, this.parts.keys);
    } catch (error) {
      if (error instanceof NotTrusted) throw new UpdateFailed(notTrusted());
      throw error;
    }
  }

  private async small(address: string, name: string, signal: AbortSignal): Promise<Buffer> {
    const { chunks } = await this.parts.fetch(address, name, 0, signal);
    const parts: Uint8Array[] = [];
    let size = 0;
    for await (const chunk of chunks) {
      signal.throwIfAborted();
      size += chunk.length;
      if (size > MAX_RECORD) throw new UpdateFailed(notTrusted());
      parts.push(chunk);
    }
    return Buffer.concat(parts);
  }

  /** One step at a time. What goes wrong becomes a quiet note on the settings screen. */
  private async during(
    step: UpdateState['step'],
    work: (signal: AbortSignal) => Promise<void>,
  ): Promise<UpdateState> {
    if (this.step !== 'idle') return this.state();
    this.step = step;
    this.problem = null;
    this.tell();
    const { signal } = this.stopping;
    try {
      await work(signal);
    } catch (error) {
      if (!signal.aborted) {
        this.problem = error instanceof UpdateFailed ? error.problem : diskProblem(error);
        this.parts.note(`No update: ${this.problem.code}.`);
      }
    } finally {
      this.step = 'idle';
      this.progress = null;
      this.tell();
    }
    return this.state();
  }

  private tell(): void {
    this.parts.changed(this.state());
  }

  private now(): Date {
    return this.parts.now?.() ?? new Date();
  }
}

const sizeOf = async (file: string): Promise<number> =>
  (await stat(file).catch(() => null))?.size ?? 0;
