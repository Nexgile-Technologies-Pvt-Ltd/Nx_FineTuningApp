/**
 * The window that stands in for the big one while jobs work in the background.
 *
 * It is visible only on a Linux desktop without a tray. Elsewhere it stays hidden, and has
 * two uses: Windows tells only windows that the user logs off, and only a page can read how
 * full the battery is.
 */
import { BrowserWindow, screen } from 'electron';

import { APP_ORIGIN } from '../../preload/contract';
import { APP_NAME } from '../folders';
import { isAppPage } from '../session-lock';
import { JOBS_PAGE, SHELL_PATH } from '../shell/pages';

const SIZE = { width: 380, height: 210 };
const MARGIN = 24;

export interface SmallWindowParts {
  preload: string;
  onCreated(window: BrowserWindow): void;
  /** The user wants the big window, on this screen. */
  onOpen(route: string): void;
  /** The user closed it, which means "quit". */
  onQuit(): void;
}

export class SmallWindow {
  private window: BrowserWindow | null = null;

  constructor(private readonly parts: SmallWindowParts) {}

  get current(): BrowserWindow | null {
    return this.window;
  }

  open(visible: boolean): void {
    if (this.window) {
      if (visible && !this.window.isVisible()) this.window.show();
      return;
    }
    const area = screen.getPrimaryDisplay().workArea;
    const window = new BrowserWindow({
      ...SIZE,
      x: area.x + area.width - SIZE.width - MARGIN,
      y: area.y + area.height - SIZE.height - MARGIN,
      title: APP_NAME,
      show: false,
      resizable: false,
      maximizable: false,
      fullscreenable: false,
      autoHideMenuBar: true,
      skipTaskbar: !visible,
      webPreferences: {
        preload: this.parts.preload,
        contextIsolation: true,
        sandbox: true,
        nodeIntegration: false,
        webviewTag: false,
        spellcheck: false,
        navigateOnDragDrop: false,
      },
    });
    this.window = window;
    window.setMenu(null);
    this.parts.onCreated(window);
    // Its links lead to the screens of the app, which belong in the big window.
    window.webContents.on('will-navigate', (event) => {
      if (!isAppPage(event.url)) return;
      const { pathname, search, hash } = new URL(event.url);
      if (pathname.startsWith(SHELL_PATH)) return;
      event.preventDefault();
      this.parts.onOpen(pathname + search + hash);
    });
    window.on('close', (event) => {
      event.preventDefault();
      this.parts.onQuit();
    });
    window.on('closed', () => {
      this.window = null;
    });
    if (visible) window.once('ready-to-show', () => window.showInactive());
    window.webContents.loadURL(APP_ORIGIN + JOBS_PAGE).catch(() => {});
  }

  close(): void {
    // `destroy` skips the question of `close`.
    this.window?.destroy();
    this.window = null;
  }
}
