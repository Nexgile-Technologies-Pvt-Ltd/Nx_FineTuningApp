/**
 * Settings of the desktop app itself, which it needs before the engine runs.
 * Settings of a workspace belong to the engine.
 */
import { readFileSync, renameSync, writeFileSync } from 'node:fs';

import type { KeepAwake, Theme, UpdateSettings } from '../preload/contract';
import { areBackupNotes, type BackupNotes } from './backup/backups';
import { isVersion } from './updates/release';
import { checkUpdateAddress } from './updates/source';

export interface DesktopSettings {
  theme: Theme;
  /** The engine whose files were found to be complete. */
  checkedEngine: string;
  /** Whether the computer may sleep while a job works. */
  keepAwake: KeepAwake;
  /** The user lets the app start when they log in, so that jobs go on after a restart. */
  startAtLogin: boolean;
  /** Jobs that the app paused when it quit. They go on at the next start. */
  goOn: readonly string[];
  /** When the last window was closed while jobs worked, or empty. The next window tells what happened since. */
  awaySince: string;
  /** Null until somebody changes them, so that a later version may bring other defaults. */
  updates: UpdateSettings | null;
  /** By the ID of the workspace. */
  backups: Record<string, BackupNotes>;
  /** An organisation had set something at the last start. */
  managed: boolean;
  /** The ID of the team server on which the screens work, or empty for this computer. */
  teamServer: string;
}

const DEFAULTS: DesktopSettings = {
  theme: 'system',
  checkedEngine: '',
  keepAwake: 'plugged_in',
  startAtLogin: false,
  goOn: [],
  awaySince: '',
  updates: null,
  backups: {},
  managed: false,
  teamServer: '',
};

const text = (value: unknown): value is string => typeof value === 'string';
/** What a file that somebody edited must look like. Anything else becomes the default. */
const CHECKS: { [K in keyof DesktopSettings]: (value: unknown) => boolean } = {
  theme: (value) => value === 'system' || value === 'light' || value === 'dark',
  checkedEngine: text,
  keepAwake: (value) => value === 'always' || value === 'plugged_in' || value === 'never',
  startAtLogin: (value) => typeof value === 'boolean',
  goOn: (value) => Array.isArray(value) && value.length <= 1000 && value.every(text),
  awaySince: text,
  updates: (value) => {
    const { mode, address, delayDays, stayOn } = (value ?? {}) as Record<string, unknown>;
    return (
      (mode === 'automatic' || mode === 'ask' || mode === 'off') &&
      text(address) &&
      checkUpdateAddress(address) === address &&
      Number.isInteger(delayDays) &&
      (delayDays as number) >= 0 &&
      text(stayOn) &&
      (stayOn === '' || isVersion(stayOn))
    );
  },
  backups: (value) =>
    typeof value === 'object' && value !== null && Object.values(value).every(areBackupNotes),
  managed: (value) => typeof value === 'boolean',
  teamServer: text,
};

export class SettingsFile {
  private settings: DesktopSettings;

  constructor(private readonly file: string) {
    this.settings = this.read();
  }

  get<K extends keyof DesktopSettings>(name: K): DesktopSettings[K] {
    return this.settings[name];
  }

  set<K extends keyof DesktopSettings>(name: K, value: DesktopSettings[K]): void {
    this.settings = { ...this.settings, [name]: value };
    // Written beside the old file first, so that a crash leaves one of the two whole.
    writeFileSync(`${this.file}.new`, `${JSON.stringify(this.settings, null, 2)}\n`);
    renameSync(`${this.file}.new`, this.file);
  }

  private read(): DesktopSettings {
    try {
      const value = (JSON.parse(readFileSync(this.file, 'utf8')) ?? {}) as Record<string, unknown>;
      const known = Object.entries(CHECKS).filter(([name, check]) => check(value[name]));
      return { ...DEFAULTS, ...Object.fromEntries(known.map(([name]) => [name, value[name]])) };
    } catch {
      return { ...DEFAULTS };
    }
  }
}
