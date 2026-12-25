import {
  chmodSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  rmSync,
  statSync,
  writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { appImageOf, findInstallation, installerIn } from './installation';

vi.mock('electron', () => ({ autoUpdater: {} }));

let place: string;
beforeEach(() => {
  place = mkdtempSync(path.join(tmpdir(), 'nx-install-'));
});
afterEach(() => rmSync(place, { recursive: true, force: true }));

describe('an AppImage', () => {
  const env = { APPIMAGE: '/home/zoe/app.AppImage', APPDIR: '/tmp/.mount_app' };

  it('is found by the place that the program runs from', () => {
    expect(appImageOf({ env, program: '/tmp/.mount_app/nx-finetuningapp.bin' })).toBe(env.APPIMAGE);
  });

  it('is never the one of another program that started this one', () => {
    expect(appImageOf({ env, program: '/opt/Nx FineTuningApp/nx-finetuningapp.bin' })).toBeNull();
    expect(appImageOf({ env, program: '/tmp/.mount_apple/nx' })).toBeNull();
    expect(appImageOf({ env: {}, program: '/tmp/.mount_app/nx' })).toBeNull();
  });

  const installation = (file: string, releaseLock = vi.fn()) =>
    findInstallation({
      platform: 'linux',
      env: { APPIMAGE: file, APPDIR: '/mnt/app' },
      program: '/mnt/app/nx',
      args: [],
      releaseLock,
    });

  it('is replaced under its own name, and the old one is kept', async () => {
    const file = path.join(place, 'My app.AppImage');
    const next = path.join(place, 'new', 'Nx-1.1.0.AppImage');
    const kept = path.join(place, 'kept');
    mkdirSync(path.dirname(next));
    mkdirSync(kept);
    writeFileSync(file, 'old');
    writeFileSync(next, 'new');
    const releaseLock = vi.fn();
    const app = installation(file, releaseLock);
    expect(app.mayReplace()).toBe(true);
    await app.keep(kept, '1.0.0');
    await app.install(next, false);
    expect(readFileSync(file, 'utf8')).toBe('new');
    expect(statSync(file).mode & 0o111).toBe(0o111);
    expect(readdirSync(place).sort()).toEqual(['My app.AppImage', 'kept', 'new']);
    const old = await installerIn(kept, app);
    expect(old && readFileSync(old, 'utf8')).toBe('old');
    // It only starts the new version when the user waits for it.
    expect(releaseLock).not.toHaveBeenCalled();
  });

  it('takes away what a power cut has left beside it', async () => {
    const file = path.join(place, 'app.AppImage');
    writeFileSync(file, 'old');
    writeFileSync(`${file}.new`, 'new');
    writeFileSync(`${file}.new.part`, 'ne');
    await installation(file).tidy?.();
    expect(readdirSync(place)).toEqual(['app.AppImage']);
    expect(readFileSync(file, 'utf8')).toBe('old');
  });

  it('stays whole when the disk is full in the middle', async () => {
    const file = path.join(place, 'app.AppImage');
    writeFileSync(file, 'old');
    // A folder in the place of the copy stands for a write that fails.
    mkdirSync(`${file}.new.part`);
    writeFileSync(path.join(place, 'next.AppImage'), 'new');
    await expect(
      installation(file).install(path.join(place, 'next.AppImage'), false),
    ).rejects.toThrow();
    expect(readFileSync(file, 'utf8')).toBe('old');
  });

  it.skipIf(process.getuid?.() === 0 || process.platform === 'win32')(
    'needs an administrator in a folder that the user cannot write to',
    () => {
      chmodSync(place, 0o555);
      expect(installation(path.join(place, 'app.AppImage')).mayReplace()).toBe(false);
      chmodSync(place, 0o755);
    },
  );
});

it('needs an administrator for a DEB or RPM', () => {
  const installation = findInstallation({
    platform: 'linux',
    env: {},
    program: '/opt/Nx FineTuningApp/nx-finetuningapp.bin',
    args: [],
    releaseLock: () => {},
  });
  expect(installation.mayReplace()).toBe(false);
  expect(installation.fits('Nx.AppImage')).toBe(false);
});

it.each([
  ['win32', 'C:\\Nx\\app.exe', 'Nx-1.1.0-win-x64.exe'],
  ['win32', 'C:\\Program Files\\Nx\\app.exe', 'Nx-1.1.0-win-x64-all-users.exe'],
  ['darwin', '/Applications/Nx.app/Contents/MacOS/Nx', 'Nx-1.1.0-mac-arm64.zip'],
] as const)('takes its own installer on %s', (platform, program, wanted) => {
  const installation = findInstallation({
    platform,
    env: { ProgramFiles: 'C:\\Program Files' },
    program,
    args: [],
    releaseLock: () => {},
  });
  const names = [
    'Nx-1.1.0-win-x64-all-users.exe',
    'Nx-1.1.0-win-x64.exe',
    'Nx-1.1.0-mac-arm64.dmg',
    'Nx-1.1.0-mac-arm64.pkg',
    'Nx-1.1.0-mac-arm64.zip',
    'Nx-1.1.0-linux-x86_64.AppImage',
    'Nx-1.1.0-linux-amd64.deb',
    'Nx-packs-and-models.cdx.json',
  ];
  expect(names.filter((name) => installation.fits(name))).toEqual([wanted]);
});
