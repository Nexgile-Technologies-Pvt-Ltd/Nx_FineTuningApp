/** The icon beside the clock, or in the menu bar of macOS, while the app works without a window. */
import { Menu, type MenuItemConstructorOptions, nativeImage, Tray } from 'electron';

import color16 from '../../../build/icons/tray/color-16.png?inline';
import color32 from '../../../build/icons/tray/color-32.png?inline';
import template16 from '../../../build/icons/tray/template-16.png?inline';
import template32 from '../../../build/icons/tray/template-32.png?inline';
import { APP_NAME } from '../folders';
import type { Job } from './watcher';
import { line, percent, summary } from './words';

const MOST_JOBS = 5;

export interface TrayActions {
  open(): void;
  openJob(job: Job): void;
  quit(): void;
}

export class AppTray {
  private tray: Tray | null = null;
  private shown = '';

  constructor(private readonly actions: TrayActions) {}

  get isShown(): boolean {
    return this.tray !== null;
  }

  show(jobs: readonly Job[]): void {
    if (!this.tray) {
      this.tray = new Tray(icon());
      this.tray.on('click', () => this.actions.open());
      this.shown = '';
    }
    const items = trayMenu(jobs, this.actions);
    const text = summary(jobs);
    // Linux shows nothing until the menu is set again, and an open menu closes when it is.
    const next = JSON.stringify([text, items]);
    if (next === this.shown) return;
    this.shown = next;
    this.tray.setToolTip(`${APP_NAME}\n${text}`);
    if (process.platform === 'darwin') this.tray.setTitle(title(jobs));
    this.tray.setContextMenu(Menu.buildFromTemplate(items));
  }

  hide(): void {
    this.tray?.destroy();
    this.tray = null;
  }
}

export function trayMenu(jobs: readonly Job[], actions: TrayActions): MenuItemConstructorOptions[] {
  const rest = jobs.length - MOST_JOBS;
  return [
    ...(jobs.length === 0 ? [{ label: summary(jobs), enabled: false }] : []),
    ...jobs.slice(0, MOST_JOBS).map((job) => ({
      // "&" marks a shortcut in a menu.
      label: line(job).replaceAll('&', '&&'),
      click: () => actions.openJob(job),
    })),
    ...(rest > 0 ? [{ label: `${rest} more`, click: () => actions.open() }] : []),
    { type: 'separator' },
    { label: `Open ${APP_NAME}`, click: () => actions.open() },
    { label: 'Quit', click: () => actions.quit() },
  ];
}

/** Beside the icon in the menu bar of macOS: the progress of the only job, or nothing. */
function title(jobs: readonly Job[]): string {
  const [job, ...more] = jobs.filter((one) => one.state === 'running');
  return job && more.length === 0 ? (percent(job) ?? '') : '';
}

function icon(): Electron.NativeImage {
  const mac = process.platform === 'darwin';
  const image = nativeImage.createFromDataURL(mac ? template16 : color16);
  image.addRepresentation({ scaleFactor: 2, dataURL: mac ? template32 : color32 });
  // macOS colours it for a light or a dark menu bar.
  image.setTemplateImage(mac);
  return image;
}
