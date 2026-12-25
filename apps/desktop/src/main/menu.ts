/** The normal menus and shortcuts of each system. */
import type { MenuItemConstructorOptions } from 'electron';

export interface MenuActions {
  about(): void;
  openSettings(): void;
  reload(): void;
  /** To the screen before (-1), or after (1). */
  step(by: -1 | 1): void;
  diagnostics(): void;
}

export function buildMenu(
  platform: NodeJS.Platform,
  appName: string,
  development: boolean,
  actions: MenuActions,
): MenuItemConstructorOptions[] {
  const mac = platform === 'darwin';
  const settings: MenuItemConstructorOptions = {
    id: 'settings',
    label: mac ? 'Settings…' : 'Settings',
    accelerator: 'CmdOrCtrl+,',
    click: () => actions.openSettings(),
  };

  const menu: MenuItemConstructorOptions[] = [];
  if (mac) {
    menu.push({
      label: appName,
      submenu: [
        { role: 'about' },
        { type: 'separator' },
        settings,
        { type: 'separator' },
        { role: 'services' },
        { type: 'separator' },
        { role: 'hide' },
        { role: 'hideOthers' },
        { role: 'unhide' },
        { type: 'separator' },
        { role: 'quit' },
      ],
    });
  }
  menu.push(
    {
      label: '&File',
      submenu: mac ? [{ role: 'close' }] : [settings, { type: 'separator' }, { role: 'quit' }],
    },
    {
      label: '&Edit',
      submenu: [
        { role: 'undo' },
        { role: 'redo' },
        { type: 'separator' },
        { role: 'cut' },
        { role: 'copy' },
        { role: 'paste' },
        { role: 'selectAll' },
      ],
    },
    {
      label: '&View',
      submenu: [
        {
          id: 'back',
          label: 'Back',
          accelerator: mac ? 'Cmd+[' : 'Alt+Left',
          click: () => actions.step(-1),
        },
        {
          id: 'forward',
          label: 'Forward',
          accelerator: mac ? 'Cmd+]' : 'Alt+Right',
          click: () => actions.step(1),
        },
        {
          id: 'reload',
          label: 'Reload',
          accelerator: 'CmdOrCtrl+R',
          click: () => actions.reload(),
        },
        ...(development ? [{ role: 'toggleDevTools' } as const] : []),
        { type: 'separator' },
        { role: 'resetZoom' },
        { role: 'zoomIn' },
        { role: 'zoomOut' },
        { type: 'separator' },
        { role: 'togglefullscreen' },
      ],
    },
    {
      label: '&Window',
      role: 'window',
      submenu: mac
        ? [{ role: 'minimize' }, { role: 'zoom' }, { type: 'separator' }, { role: 'front' }]
        : [{ role: 'minimize' }, { role: 'close' }],
    },
  );
  menu.push({
    label: '&Help',
    role: 'help',
    submenu: [
      {
        id: 'diagnostics',
        label: mac ? 'Create a Diagnostics File…' : 'Create a diagnostics file',
        click: () => actions.diagnostics(),
      },
      ...(mac ? [] : [{ id: 'about', label: `About ${appName}`, click: () => actions.about() }]),
    ],
  });
  return menu;
}
