/** The one window of the app. */
import path from 'node:path';

import { BrowserWindow, dialog, nativeTheme, screen, type Rectangle } from 'electron';

import { APP_ORIGIN } from '../preload/contract';
import { APP_NAME } from './folders';
import { PAGE_RIGHTS } from './session-lock';
import {
  CLOSING_PAGE,
  CRASHED_PAGE,
  INSTALLING_PAGE,
  SHELL_PATH,
  safeRoute,
  startPageFor,
} from './shell/pages';
import { loadWindowState, MIN_SIZE, placeWindow, saveWindowState } from './window-state';

/** After this many crashes within this time, the same screen is not opened again. */
const MAX_CRASHES = 3;
const CRASH_WINDOW = 60_000;

export interface MainWindowOptions {
  preload: string;
  stateFile: string;
  /** Added to every title: the team server on which the user works, and a build that is no release. */
  titleSuffix(): string;
  engineReady(): boolean;
  onCreated(window: BrowserWindow): void;
  onClosed(): void;
  onCrash(reason: string): void;
}

export class MainWindow {
  private window: BrowserWindow | null = null;
  private crashes: number[] = [];

  constructor(private readonly options: MainWindowOptions) {
    screen.on('display-removed', () => this.keepOnScreen());
    screen.on('display-metrics-changed', () => this.keepOnScreen());
    nativeTheme.on('updated', () => this.window?.setBackgroundColor(backgroundColor()));
  }

  get current(): BrowserWindow | null {
    return this.window;
  }

  /** Opens the window on this screen, or brings it to the front when it is open. */
  show(route = '/'): BrowserWindow {
    if (this.window) {
      if (this.window.isMinimized()) this.window.restore();
      this.window.show();
      this.window.focus();
      return this.window;
    }
    const saved = loadWindowState(this.options.stateFile);
    const window = new BrowserWindow({
      ...placeWindow(saved?.bounds ?? null, workAreas()),
      minWidth: MIN_SIZE.width,
      minHeight: MIN_SIZE.height,
      title: APP_NAME + this.options.titleSuffix(),
      show: false,
      backgroundColor: backgroundColor(),
      webPreferences: { ...PAGE_RIGHTS, preload: this.options.preload },
    });
    this.window = window;
    window.on('page-title-updated', (event, title) => {
      event.preventDefault();
      window.setTitle(title + this.options.titleSuffix());
    });
    if (saved?.maximized) window.maximize();
    this.options.onCreated(window);
    window.once('ready-to-show', () => window.show());
    window.on('close', () => this.remember());
    window.on('closed', () => {
      this.window = null;
      this.options.onClosed();
    });
    window.webContents.on('render-process-gone', (_event, details) => {
      if (details.reason !== 'clean-exit') this.recover(details.reason);
    });
    window.webContents.on('did-navigate', () => this.forgetShellPages());
    window.on('unresponsive', () => void this.askToReload());
    this.open(route);
    return window;
  }

  /** Shows a screen. While the engine is not ready, the start screen comes first. */
  open(route: string): void {
    const target = this.options.engineReady() ? safeRoute(route) : startPageFor(route);
    // A page that is replaced while it loads rejects this promise, which is not an error.
    this.window?.webContents.loadURL(APP_ORIGIN + target).catch(() => {});
  }

  /** Opens a screen with everything loaded again, also when only the part behind the “#” is new. */
  startAgain(route: string): void {
    const contents = this.window?.webContents;
    if (!contents) return;
    const [now, wanted] = [contents.getURL(), APP_ORIGIN + safeRoute(route)];
    if (now === wanted) {
      contents.reload();
      return;
    }
    // Chromium only moves within the page then, and the old data would stay. Without a "#" it loads by itself.
    if (wanted.includes('#') && withoutHash(now) === withoutHash(wanted)) {
      contents.once('did-navigate-in-page', () => contents.reload());
    }
    this.open(route);
  }

  /** The screen that is open now, without the pages of the shell itself. */
  route(): string {
    const address = this.window?.webContents.getURL();
    if (!address) return '/';
    const url = new URL(address);
    if (url.pathname.startsWith(SHELL_PATH)) return safeRoute(url.searchParams.get('then') ?? '/');
    return safeRoute(url.pathname + url.search + url.hash);
  }

  reload(): void {
    this.open(this.route());
  }

  /** To the screen before, or after. */
  step(by: -1 | 1): void {
    const history = this.window?.webContents.navigationHistory;
    if (!history) return;
    const entries = history.getAllEntries();
    const now = history.getActiveIndex();
    // A screen that was loaded again can stand there twice.
    for (let at = now + by; at >= 0 && at < entries.length; at += by) {
      if (entries[at]?.url !== entries[now]?.url) {
        history.goToIndex(at);
        return;
      }
    }
  }

  /** The pages of the shell are no place to return to, also not with the buttons of a mouse. */
  private forgetShellPages(): void {
    const history = this.window?.webContents.navigationHistory;
    if (!history) return;
    for (let at = history.length() - 1; at >= 0; at -= 1) {
      if (at === history.getActiveIndex()) continue;
      const { pathname } = new URL(history.getEntryAtIndex(at).url);
      if (pathname.startsWith(SHELL_PATH)) history.removeEntryAtIndex(at);
    }
  }

  /** Says that the app saves the work and quits. Call the returned function when it stays open after all. */
  showClosing(): () => void {
    const route = this.route();
    this.window?.webContents.loadURL(APP_ORIGIN + CLOSING_PAGE).catch(() => {});
    return () => this.open(route);
  }

  /** Says that the app closes and starts again as another version. */
  showInstalling(): void {
    this.window?.webContents.loadURL(APP_ORIGIN + INSTALLING_PAGE).catch(() => {});
  }

  private recover(reason: string): void {
    this.options.onCrash(reason);
    const now = Date.now();
    this.crashes = [...this.crashes.filter((time) => now - time < CRASH_WINDOW), now];
    if (this.crashes.length > MAX_CRASHES) {
      this.crashes = [];
      this.window?.webContents.loadURL(APP_ORIGIN + CRASHED_PAGE).catch(() => {});
    } else {
      this.reload();
    }
  }

  private async askToReload(): Promise<void> {
    const window = this.window;
    if (!window) return;
    const answer = await dialog.showMessageBox(window, {
      type: 'question',
      message: 'This screen does not answer.',
      detail: 'You can wait, or load the screen again. Running jobs are not affected.',
      buttons: ['Wait', 'Load again'],
      defaultId: 0,
      cancelId: 0,
    });
    // It is stuck, so it has to be stopped first. `recover` then loads it again.
    if (answer.response === 1) window.webContents.forcefullyCrashRenderer();
  }

  private remember(): void {
    if (!this.window) return;
    saveWindowState(this.options.stateFile, {
      bounds: this.window.getNormalBounds(),
      maximized: this.window.isMaximized(),
    });
  }

  /** Moves the window back when its screen was unplugged or changed its size. */
  private keepOnScreen(): void {
    const window = this.window;
    if (!window || window.isMaximized() || window.isFullScreen() || window.isMinimized()) return;
    const now = window.getBounds();
    const wanted = placeWindow(now, workAreas());
    if (!sameBounds(now, wanted)) window.setBounds(wanted);
  }
}

const withoutHash = (address: string): string => address.split('#')[0] ?? '';

function sameBounds(a: Rectangle, b: Rectangle): boolean {
  return a.x === b.x && a.y === b.y && a.width === b.width && a.height === b.height;
}

function workAreas(): Rectangle[] {
  const main = screen.getPrimaryDisplay();
  const others = screen.getAllDisplays().filter((display) => display.id !== main.id);
  return [main, ...others].map((display) => display.workArea);
}

function backgroundColor(): string {
  return nativeTheme.shouldUseDarkColors ? '#1c1b19' : '#fbfaf8';
}

export const preloadPath = (mainFolder: string): string =>
  path.join(mainFolder, '..', 'preload', 'index.cjs');
