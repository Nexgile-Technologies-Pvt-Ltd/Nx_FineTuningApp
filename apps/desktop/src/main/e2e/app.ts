/// <reference lib="dom" />
/**
 * Starts the built app for a test, with a data folder of its own and the made-up engine.
 *
 * Playwright calls its Electron support experimental, so its version is pinned:
 * https://playwright.dev/docs/api/class-electron
 */
import { mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  _electron,
  expect,
  test as base,
  type ElectronApplication,
  type Page,
} from '@playwright/test';

import type { NxBridge } from '../../preload/contract';

declare global {
  interface Window {
    readonly nx: NxBridge;
  }
}

const here = path.dirname(fileURLToPath(import.meta.url));
/** The folder with `package.json` and `out/`. */
export const appFolder = process.env['NX_APP_DIR'] ?? path.resolve(here, '../../..');
export const fakeEngine = path.join(here, 'fake-engine.mjs');
/** The Python of this repository, which can run the real engine. */
export const python = path.resolve(
  appFolder,
  '../../.venv',
  process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python',
);

export interface LaunchOptions {
  behaviour?: string;
  dataFolder?: string;
  env?: Record<string, string>;
  /** More switches for Chromium. */
  switches?: string[];
  /** The one that somebody clicked to start the app. Electron refuses anything that comes after it. */
  link?: string;
  /** Wait for the first screen. Turn it off when the start is meant to fail. */
  waitForScreen?: boolean;
}

export interface RunningApp {
  app: ElectronApplication;
  page: Page;
  dataFolder: string;
}

/** Chromium refuses to run its sandbox as root, which is what many containers use. */
export const withSandbox = process.getuid?.() !== 0;

export function launchArguments(dataFolder: string): string[] {
  return [...(withSandbox ? [] : ['--no-sandbox']), appFolder, `--data-dir=${dataFolder}`];
}

export function launchEnvironment(options: LaunchOptions = {}): Record<string, string> {
  const env = Object.fromEntries(
    Object.entries(process.env).filter(
      (entry): entry is [string, string] => entry[1] !== undefined,
    ),
  );
  return {
    ...env,
    NX_RENDERER_DIR: path.join(here, 'screens'),
    NX_ENGINE_COMMAND: JSON.stringify([
      process.execPath,
      fakeEngine,
      `--behaviour=${options.behaviour ?? 'normal'}`,
    ]),
    ...options.env,
  };
}

const afterwards: string[] = [];

/** Removes this folder when the apps of the test are closed. Windows deletes no file that a program still uses. */
export function removeAfterwards(folder: string): string {
  afterwards.push(folder);
  return folder;
}

export const test = base.extend<{ launch: (options?: LaunchOptions) => Promise<RunningApp> }>({
  // biome-ignore lint/correctness/noEmptyPattern: Playwright reads the names of the fixtures from this pattern.
  launch: async ({}, use) => {
    const running: ElectronApplication[] = [];
    const folders: string[] = [];
    await use(async (options = {}) => {
      const dataFolder = options.dataFolder ?? mkdtempSync(path.join(tmpdir(), 'nx dätà '));
      folders.push(dataFolder);
      const app = await _electron.launch({
        args: [
          ...(options.switches ?? []),
          ...launchArguments(dataFolder),
          ...(options.link ? [options.link] : []),
        ],
        cwd: appFolder,
        env: launchEnvironment(options),
        chromiumSandbox: withSandbox,
      });
      running.push(app);
      const page = await app.firstWindow();
      if (options.waitForScreen !== false) await page.waitForURL('nx-app://app/');
      return { app, page, dataFolder };
    });
    for (const app of running) {
      // A job that still works would make the app ask.
      await answerQuestions(app, 2).catch(() => {});
      await app.close().catch(() => {});
    }
    for (const folder of [...folders, ...afterwards.splice(0)])
      rmSync(folder, { recursive: true, force: true, maxRetries: 10 });
  },
});

export { expect };

export function readLines(file: string): string[] {
  return readFileSync(file, 'utf8').trim().split('\n');
}

export function isRunning(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

/** The first steps of a new user, with the real screens and the real engine. */
export async function createFirst(page: Page, name: string): Promise<void> {
  await expect(page.getByRole('heading', { name: 'Welcome to Nx FineTuningApp' })).toBeVisible();
  await page.getByLabel('Name', { exact: true }).fill(name);
  await page.getByRole('button', { name: 'Create workspace' }).click();
  await page.getByRole('button', { name: 'Start working' }).click();
  await expect(page.getByRole('link', { name: `This computer: ${name}` })).toBeVisible();
}

/** Stands in for the file choosers of the system. */
export const chooseNext = (app: ElectronApplication, file: string): Promise<void> =>
  app.evaluate(({ dialog }, chosen) => {
    dialog.showOpenDialog = () => Promise.resolve({ canceled: false, filePaths: [chosen] });
    dialog.showSaveDialog = () => Promise.resolve({ canceled: false, filePath: chosen });
  }, file);

/** Replaces the message boxes of the system. Returns what the app would have asked. */
export async function answerQuestions(
  app: ElectronApplication,
  button: number,
): Promise<() => Promise<string[]>> {
  await app.evaluate(({ dialog, shell }, response) => {
    const seen: string[] = [];
    Object.assign(globalThis, { seen });
    dialog.showMessageBox = ((...args: unknown[]) => {
      const options = args.at(-1) as Electron.MessageBoxOptions;
      seen.push(`asked: ${options.message}`);
      return Promise.resolve({ response, checkboxChecked: false });
    }) as typeof dialog.showMessageBox;
    shell.openExternal = (url) => {
      seen.push(`opened: ${url}`);
      return Promise.resolve();
    };
  }, button);
  return () => app.evaluate(() => (globalThis as unknown as { seen: string[] }).seen);
}
