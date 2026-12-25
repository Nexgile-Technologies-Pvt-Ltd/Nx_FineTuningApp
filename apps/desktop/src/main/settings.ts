/**
 * Settings of the desktop app itself, which it needs before the engine runs.
 * Settings of a workspace belong to the engine.
 */
import { readFileSync, renameSync, writeFileSync } from 'node:fs';

import type { Theme } from '../preload/contract';

export interface DesktopSettings {
  theme: Theme;
  /** The engine whose files were found to be complete. */
  checkedEngine: string;
}

const DEFAULTS: DesktopSettings = { theme: 'system', checkedEngine: '' };

const isTheme = (value: unknown): value is Theme =>
  value === 'system' || value === 'light' || value === 'dark';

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
      const value = JSON.parse(readFileSync(this.file, 'utf8')) as Record<string, unknown> | null;
      const { theme, checkedEngine } = value ?? {};
      return {
        theme: isTheme(theme) ? theme : DEFAULTS.theme,
        checkedEngine: typeof checkedEngine === 'string' ? checkedEngine : DEFAULTS.checkedEngine,
      };
    } catch {
      return { ...DEFAULTS };
    }
  }
}
