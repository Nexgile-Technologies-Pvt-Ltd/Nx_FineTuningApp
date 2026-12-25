/** What the app has to remember from one version to the next. The file has no secrets. */
import { mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
import path from 'node:path';

import type { UpdateNews } from '../../preload/contract';

export interface UpdateMemory {
  /** The version that ran last. */
  version: string;
  lastLook: string;
  /** The version whose signed record is in its folder. */
  found: string;
  /** Its installer is there too, and was checked. */
  ready: boolean;
  agreed: boolean;
  /** An installer was started, so the next start should be this version. */
  installing: { to: string; back: boolean } | null;
  /** Versions that did not work on this computer. They are not taken again by themselves. */
  bad: string[];
  /** The version to go back to, and when this one took its place. */
  previous: { version: string; updatedAt: string } | null;
  /** The workspaces still have to be tried with this version. */
  toCheck: boolean;
  /** Why the app went back. Set until the older version has looked after the workspaces. */
  wentBack: { from: string; asked: boolean; reason: string } | null;
  news: UpdateNews | null;
}

const EMPTY: UpdateMemory = {
  version: '',
  lastLook: '',
  found: '',
  ready: false,
  agreed: false,
  installing: null,
  bad: [],
  previous: null,
  toCheck: false,
  wentBack: null,
  news: null,
};

export class MemoryFile {
  private value: UpdateMemory;

  constructor(private readonly file: string) {
    this.value = read(file);
  }

  get now(): Readonly<UpdateMemory> {
    return this.value;
  }

  set(change: Partial<UpdateMemory>): void {
    this.value = { ...this.value, ...change };
    mkdirSync(path.dirname(this.file), { recursive: true });
    // Beside the old file first, so that a power cut leaves one of the two whole.
    writeFileSync(`${this.file}.new`, `${JSON.stringify(this.value, null, 2)}\n`, { flush: true });
    renameSync(`${this.file}.new`, this.file);
  }
}

/** The app wrote this file itself. Whoever changes it by hand gets a fresh start at worst. */
function read(file: string): UpdateMemory {
  try {
    const value = JSON.parse(readFileSync(file, 'utf8')) as Partial<UpdateMemory>;
    const fits = Object.entries(EMPTY).every(([name, empty]) => {
      const given = value[name as keyof UpdateMemory];
      if (given === undefined || given === null) return empty === null || given === undefined;
      return empty === null ? typeof given === 'object' : typeof given === typeof empty;
    });
    return fits && Array.isArray(value.bad ?? []) ? { ...EMPTY, ...value } : EMPTY;
  } catch {
    return EMPTY;
  }
}
