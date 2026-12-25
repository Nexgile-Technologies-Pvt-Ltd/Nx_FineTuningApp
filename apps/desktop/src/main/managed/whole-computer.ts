/**
 * One computer can have two copies of the app: one that a user installed, and one for all users, which the
 * organisation installed. The second one takes the place of the first. Both work with the same workspaces,
 * because these are never in the folder of the app.
 *
 * An older version never replaces a newer one, because it may be unable to open the workspaces.
 */
import { existsSync } from 'node:fs';
import path from 'node:path';

import { readEngineBuild } from '../engine/command';
import { APP_NAME } from '../folders';
import { type Computer, start, withoutAppImage } from '../updates/installation';
import { compareVersions, isVersion } from '../updates/release';

export interface Copy {
  folder: string;
  program: string;
  resources: string;
}

type Here = Pick<Computer, 'platform' | 'env' | 'program'>;

const macCopy = (folder: string): Copy => ({
  folder,
  program: path.posix.join(folder, 'Contents', 'MacOS', APP_NAME),
  resources: path.posix.join(folder, 'Contents', 'Resources'),
});
const windowsCopy = (folder: string): Copy => ({
  folder,
  program: path.win32.join(folder, `${APP_NAME}.exe`),
  resources: path.win32.join(folder, 'resources'),
});

/** Where the package for all users puts the app. */
export function sharedCopy({ platform, env }: Here): Copy {
  if (platform === 'win32') {
    return windowsCopy(path.win32.join(env['ProgramFiles'] ?? 'C:\\Program Files', APP_NAME));
  }
  if (platform === 'darwin') return macCopy(`/Applications/${APP_NAME}.app`);
  const folder = `/opt/${APP_NAME}`;
  return { folder, program: `${folder}/nx-finetuningapp`, resources: `${folder}/resources` };
}

/** Where a user has it. An AppImage can be anywhere, so nobody looks for it. */
export function ownCopy({ platform, env }: Here, home: string): Copy | null {
  if (platform === 'win32') {
    const local = env['LOCALAPPDATA'] ?? path.win32.join(home, 'AppData', 'Local');
    return windowsCopy(path.win32.join(local, 'Programs', 'nx-finetuningapp'));
  }
  if (platform === 'darwin')
    return macCopy(path.posix.join(home, 'Applications', `${APP_NAME}.app`));
  return null;
}

const isIn = (program: string, { folder }: Copy): boolean =>
  program.startsWith(folder) && /[\\/]/.test(program.charAt(folder.length));

/** Null when there is none, or only parts of one. */
function versionOf(copy: Copy): string | null {
  const version = readEngineBuild(copy.resources)?.app_version;
  return version && isVersion(version) && existsSync(copy.program) ? version : null;
}

/** The copy for all users that has to run instead of this one, or null. */
export function copyInstead(here: Here, version: string, shared = sharedCopy(here)): Copy | null {
  if (isIn(here.program, shared)) return null;
  const other = versionOf(shared);
  return other !== null && compareVersions(other, version) >= 0 ? shared : null;
}

export function startInstead(copy: Copy, args: readonly string[], here: Here): void {
  const env = withoutAppImage(here.env);
  // macOS starts an app with its own rights only this way. `-n`, because this one has the same name and runs.
  if (here.platform === 'darwin') {
    start('/usr/bin/open', ['-n', '-a', copy.folder, '--args', ...args], env);
  } else start(copy.program, args, env);
}

/**
 * Takes away the copy of this user, once the one for all users runs. Returns what is worth a line in the log, and
 * null when there is nothing to do.
 */
export async function replaceOwnCopy(
  here: Here & { home: string; version: string },
  trash: (folder: string) => Promise<void>,
  copies = { shared: sharedCopy(here), own: ownCopy(here, here.home) },
): Promise<'removed' | 'newer' | 'failed' | null> {
  const { shared, own } = copies;
  if (!own || !isIn(here.program, shared)) return null;
  const other = versionOf(own);
  if (other === null) return null;
  if (compareVersions(other, here.version) > 0) return 'newer';
  if (here.platform === 'darwin')
    return trash(own.folder).then(
      () => 'removed',
      () => 'failed',
    );
  // It asks nothing, and leaves the workspaces alone.
  const uninstaller = path.join(own.folder, `Uninstall ${APP_NAME}.exe`);
  if (!existsSync(uninstaller)) return 'failed';
  start(uninstaller, ['/S', '/currentuser'], here.env);
  return 'removed';
}
