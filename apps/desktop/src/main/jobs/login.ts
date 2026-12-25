/** Starts the app when the user logs in, without a window, so that jobs go on after a restart. */
import { mkdirSync, rmSync, writeFileSync } from 'node:fs';
import path from 'node:path';

import { app } from 'electron';

import { APP_NAME } from '../folders';

/** With this switch the app opens no window. It stays only when there is work to do. */
export const BACKGROUND = '--background';

export function startedAtLogin(args: readonly string[]): boolean {
  if (args.includes(BACKGROUND)) return true;
  // macOS starts a login item without any switch.
  return process.platform === 'darwin' && app.getLoginItemSettings().wasOpenedAtLogin;
}

export function setStartAtLogin(on: boolean): void {
  if (process.platform !== 'linux') {
    app.setLoginItemSettings({ openAtLogin: on, args: [BACKGROUND] });
    return;
  }
  const file = autostartFile(process.env, app.getPath('home'));
  if (on) {
    mkdirSync(path.dirname(file), { recursive: true });
    // An AppImage runs from a folder that is gone after it ends, so its own file is started.
    writeFileSync(file, autostartEntry(process.env['APPIMAGE'] ?? process.execPath));
  } else {
    rmSync(file, { force: true });
  }
}

/** https://specifications.freedesktop.org/autostart-spec/latest/ */
export function autostartFile(env: NodeJS.ProcessEnv, home: string): string {
  const folder = env['XDG_CONFIG_HOME'] || path.join(home, '.config');
  return path.join(folder, 'autostart', 'nx-finetuningapp.desktop');
}

export function autostartEntry(program: string): string {
  // In quotes, these four need a backslash. The backslash itself needs one more for the file,
  // and "%" starts a field code.
  // https://specifications.freedesktop.org/desktop-entry-spec/latest/exec-variables.html
  const quoted = program
    .replace(/["`$\\]/g, '\\$&')
    .replaceAll('\\', '\\\\')
    .replaceAll('%', '%%');
  return [
    '[Desktop Entry]',
    'Type=Application',
    `Name=${APP_NAME}`,
    'Comment=Lets paused jobs go on after a restart',
    `Exec="${quoted}" ${BACKGROUND}`,
    'Terminal=false',
    'X-GNOME-Autostart-enabled=true',
    '',
  ].join('\n');
}
