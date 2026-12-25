/** Where the app keeps its data on each system. */
import path from 'node:path';

export const APP_NAME = 'Nx FineTuningApp';

/**
 * Workspaces can hold many gigabytes, so on Windows they go to the local folder and not
 * to the roaming one, which companies copy between computers at each login.
 */
export function defaultDataFolder(
  platform: NodeJS.Platform,
  env: NodeJS.ProcessEnv,
  home: string,
): string {
  if (platform === 'win32') {
    return path.win32.join(
      env['LOCALAPPDATA'] ?? path.win32.join(home, 'AppData', 'Local'),
      APP_NAME,
    );
  }
  if (platform === 'darwin') {
    return path.posix.join(home, 'Library', 'Application Support', APP_NAME);
  }
  const configured = env['XDG_DATA_HOME'];
  // The specification says that a relative path is invalid and has to be ignored.
  const base = configured?.startsWith('/') ? configured : path.posix.join(home, '.local', 'share');
  return path.posix.join(base, APP_NAME);
}

/** Reads `--data-dir=<folder>` from the command line. It keeps a test away from real workspaces. */
export function dataFolderFromArguments(args: readonly string[]): string | null {
  const prefix = '--data-dir=';
  const value = args.find((argument) => argument.startsWith(prefix))?.slice(prefix.length);
  return value ? path.resolve(value) : null;
}
