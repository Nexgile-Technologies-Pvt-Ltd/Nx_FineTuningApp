/**
 * The window that shows the diagnostics file.
 *
 * It is a window of its own, so that nobody loses what they were typing in the big one.
 */
import { BrowserWindow } from 'electron';

import { APP_ORIGIN } from '../../preload/contract';
import { APP_NAME } from '../folders';
import { isAppPage, PAGE_RIGHTS } from '../session-lock';
import { DIAGNOSTICS_PAGE } from '../shell/pages';

export interface DiagnosticsWindowParts {
  preload: string;
  onCreated(window: BrowserWindow): void;
  onClosed(): void;
}

export class DiagnosticsWindow {
  private window: BrowserWindow | null = null;

  constructor(private readonly parts: DiagnosticsWindowParts) {}

  get current(): BrowserWindow | null {
    return this.window;
  }

  open(): void {
    if (this.window) {
      if (this.window.isMinimized()) this.window.restore();
      this.window.focus();
      return;
    }
    const window = new BrowserWindow({
      width: 960,
      height: 760,
      minWidth: 480,
      minHeight: 360,
      title: `Diagnostics file - ${APP_NAME}`,
      show: false,
      // The shortcuts of the menu work, for example to make the text bigger.
      autoHideMenuBar: true,
      webPreferences: { ...PAGE_RIGHTS, preload: this.parts.preload },
    });
    this.window = window;
    this.parts.onCreated(window);
    window.on('page-title-updated', (event) => event.preventDefault());
    // No other page belongs here.
    window.webContents.on('will-navigate', (event) => {
      if (isAppPage(event.url)) event.preventDefault();
    });
    window.once('ready-to-show', () => window.show());
    window.on('closed', () => {
      this.window = null;
      this.parts.onClosed();
    });
    window.webContents.loadURL(APP_ORIGIN + DIAGNOSTICS_PAGE).catch(() => {});
  }

  close(): void {
    this.window?.destroy();
  }
}
