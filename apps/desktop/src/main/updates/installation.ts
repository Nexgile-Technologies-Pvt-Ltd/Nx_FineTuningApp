/**
 * How this copy of the app was installed, and how another version takes its place.
 *
 * `install` is the last thing that the app does: the engine has stopped, and the file was
 * checked a moment ago.
 */
import { spawn } from 'node:child_process';
import { constants, existsSync, rmSync, writeFileSync } from 'node:fs';
import { chmod, copyFile, link, open, readdir, rename, rm, writeFile } from 'node:fs/promises';
import path from 'node:path';

import { installOnMac, zipMacApp } from './mac';

export interface Installation {
  /** False when the folder of the app belongs to an administrator. */
  mayReplace(): boolean;
  /** Whether a file of a release is made for this copy, by its name. */
  fits(name: string): boolean;
  /** Puts into the folder what brings back this version later. */
  keep(folder: string, version: string): Promise<void>;
  install(file: string, restart: boolean): Promise<void>;
  /** Removes what an update that was cut off has left beside the app. */
  tidy?(): Promise<void>;
}

export interface Computer {
  platform: NodeJS.Platform;
  env: NodeJS.ProcessEnv;
  /** The program that runs now. */
  program: string;
  /** What the app was started with, for the next start. */
  args: readonly string[];
  /** Lets the next version start while this one is on its way out. */
  releaseLock(): void;
}

export function findInstallation(computer: Computer): Installation {
  if (computer.platform === 'win32') return new WindowsInstallation(computer);
  if (computer.platform === 'darwin') return new MacInstallation(computer.program);
  const image = appImageOf(computer);
  return image ? new AppImage(image, computer) : new LinuxPackage();
}

/**
 * The file of the AppImage that this program runs from. A program that is started from
 * another AppImage, such as a terminal, inherits the variables of that one, so the place of
 * the program has to fit: https://docs.appimage.org/packaging-guide/environment-variables.html
 */
export function appImageOf({ env, program }: Pick<Computer, 'env' | 'program'>): string | null {
  const { APPIMAGE: file, APPDIR: mounted } = env;
  if (!file || !mounted || !path.posix.isAbsolute(file)) return null;
  return program.startsWith(`${mounted.replace(/\/$/, '')}/`) ? file : null;
}

/** Whether the user may write there. On Windows only a real try can tell. */
export function mayWrite(folder: string): boolean {
  const file = path.join(folder, `.nx-write-test-${process.pid}`);
  try {
    writeFileSync(file, '', { flag: 'wx' });
    return true;
  } catch {
    return false;
  } finally {
    rmSync(file, { force: true });
  }
}

/** One file that the user keeps wherever they like. */
class AppImage implements Installation {
  constructor(
    private readonly file: string,
    private readonly computer: Computer,
  ) {}

  mayReplace(): boolean {
    return mayWrite(path.dirname(this.file));
  }

  fits(name: string): boolean {
    return name.endsWith('.AppImage');
  }

  async keep(folder: string, version: string): Promise<void> {
    const target = path.join(folder, `Nx-FineTuningApp-${version}.AppImage`);
    // A second name for the same file takes no space. Another disk needs a copy.
    await link(this.file, target).catch(() => copyWhole(this.file, target));
  }

  async tidy(): Promise<void> {
    await rm(`${this.file}.new`, { force: true });
    await rm(`${this.file}.new.part`, { force: true });
  }

  /** The file keeps its name, so that starters which the user made still work. */
  async install(file: string, restart: boolean): Promise<void> {
    const next = `${this.file}.new`;
    await this.tidy();
    await copyWhole(file, next);
    await chmod(next, 0o755);
    // Until this moment the old version is complete, and after it the new one is.
    await rename(next, this.file);
    await syncFolder(path.dirname(this.file));
    if (!restart) return;
    this.computer.releaseLock();
    start(this.file, this.computer.args, withoutAppImage(this.computer.env));
  }
}

/** Written by `dpkg` when it installed the app: https://man7.org/linux/man-pages/man1/dpkg.1.html */
const DEB_LIST = '/var/lib/dpkg/info/nx-finetuningapp.list';

/** The DEB and the RPM belong to the package manager, and so to an administrator. */
class LinuxPackage implements Installation {
  mayReplace(): boolean {
    return false;
  }

  fits(name: string): boolean {
    // Only for the question which file an administrator needs.
    return name.endsWith(existsSync(DEB_LIST) ? '.deb' : '.rpm');
  }

  async keep(): Promise<void> {}

  async install(): Promise<void> {
    throw new Error('An administrator installs this package.');
  }
}

/**
 * One of the two NSIS installers: for the user, or for all users, which needs an administrator.
 * `build/windows/installer.nsh` does its part.
 */
class WindowsInstallation implements Installation {
  private readonly forAll: boolean;

  constructor(private readonly computer: Computer) {
    const shared = computer.env['ProgramFiles'];
    this.forAll = shared !== undefined && computer.program.startsWith(`${shared}\\`);
  }

  mayReplace(): boolean {
    return mayWrite(path.dirname(this.computer.program));
  }

  fits(name: string): boolean {
    return name.endsWith('.exe') && name.endsWith('-all-users.exe') === this.forAll;
  }

  /** The installer leaves a copy of itself there, because nothing can be made out of the files. */
  async keep(): Promise<void> {}

  async install(file: string, restart: boolean): Promise<void> {
    this.computer.releaseLock();
    start(file, ['/S', '--updated', ...(restart ? ['--force-run'] : [])], this.computer.env);
  }
}

class MacInstallation implements Installation {
  private readonly app: string;

  constructor(program: string) {
    // …/Nx FineTuningApp.app/Contents/MacOS/Nx FineTuningApp
    this.app = path.dirname(path.dirname(path.dirname(program)));
  }

  mayReplace(): boolean {
    return mayWrite(path.dirname(this.app));
  }

  fits(name: string): boolean {
    return name.endsWith('.zip') && name.includes('mac');
  }

  async keep(folder: string, version: string): Promise<void> {
    await zipMacApp(this.app, path.join(folder, `Nx-FineTuningApp-${version}-mac.zip`));
  }

  async install(file: string, restart: boolean): Promise<void> {
    await installOnMac(file, restart);
  }
}

/** For the tests of the app: it puts the file into a folder and starts nothing. */
export const installInto = (folder: string): Installation => ({
  mayReplace: () => true,
  fits: (name) => name.endsWith('.test-installer'),
  keep: async (kept, version) => {
    await writeFile(path.join(kept, `${version}.test-installer`), version);
  },
  install: (file) => copyWhole(file, path.join(folder, path.basename(file))),
});

/** What an AppImage has told this program about itself is not true for the next one. */
export function withoutAppImage(env: NodeJS.ProcessEnv): NodeJS.ProcessEnv {
  const { APPIMAGE: _file, APPDIR: _mounted, ARGV0: _name, OWD: _folder, ...rest } = env;
  return rest;
}

/** Starts a program that goes on when this one ends. */
export function start(file: string, args: readonly string[], env: NodeJS.ProcessEnv): void {
  const child = spawn(file, args, { detached: true, stdio: 'ignore', env });
  // Without this line, a file that cannot be started would end the app with an error window.
  child.on('error', () => {});
  child.unref();
}

/** The copy has its name only when all of it is on the disk. */
export async function copyWhole(from: string, to: string): Promise<void> {
  const partial = `${to}.part`;
  await copyFile(from, partial, constants.COPYFILE_FICLONE);
  const file = await open(partial, 'r+');
  await file.sync().finally(() => file.close());
  await rename(partial, to);
}

async function syncFolder(folder: string): Promise<void> {
  const handle = await open(folder, 'r');
  await handle.sync().finally(() => handle.close());
}

/** The installer in this folder that fits, or null. */
export async function installerIn(
  folder: string,
  installation: Installation,
): Promise<string | null> {
  const names = await readdir(folder).catch(() => []);
  const name = names.find((each) => installation.fits(each));
  return name === undefined ? null : path.join(folder, name);
}
