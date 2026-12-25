/**
 * Settings of the desktop app itself, which it needs before the engine runs.
 * Settings of a workspace belong to the engine.
 */
import { readFileSync, renameSync, writeFileSync } from 'node:fs';

import type { Theme } from '../preload/contract';

export interface DesktopSettings {
  theme: Theme;
}

const DEFAULTS: DesktopSettings = { theme: 'system' };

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
      return { theme: isTheme(value?.['theme']) ? value['theme'] : DEFAULTS.theme };
    } catch {
      return { ...DEFAULTS };
    }
  }
}
