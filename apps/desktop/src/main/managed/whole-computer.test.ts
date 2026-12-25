// @vitest-environment node
import {
  chmodSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import {
  type Copy,
  copyInstead,
  ownCopy,
  replaceOwnCopy,
  sharedCopy,
  startInstead,
} from './whole-computer';

let root: string;
beforeEach(() => {
  root = mkdtempSync(path.join(tmpdir(), 'nx copies '));
});

/** As much of an installed app as the code looks at. */
function install(name: string, version: string): Copy {
  const folder = path.join(root, name);
  const copy = {
    folder,
    program: path.join(folder, 'app'),
    resources: path.join(folder, 'resources'),
  };
  mkdirSync(path.join(copy.resources, 'engine'), { recursive: true });
  const build = { app_version: version, python: '3.12.16', lock: 'a' };
  writeFileSync(path.join(copy.resources, 'engine', 'build.json'), JSON.stringify(build));
  script(copy.program);
  return copy;
}
/** Writes down what it was started with. */
function script(file: string): void {
  writeFileSync(file, `#!/bin/sh\necho "$APPIMAGE|$KEPT|$*" > "$0.started"\n`);
  chmodSync(file, 0o755);
}
const started = (file: string): Promise<string> =>
  vi.waitFor(() => {
    const text = readFileSync(`${file}.started`, 'utf8').trim();
    expect(text).not.toBe('');
    return text;
  });
const here = (program: string, platform: NodeJS.Platform = 'linux') => ({
  platform,
  env: { PATH: process.env['PATH'], APPIMAGE: '/home/ana/app.AppImage', KEPT: 'yes' },
  program,
});

describe('The places', () => {
  it('are those of the installers', () => {
    const windows = {
      platform: 'win32' as const,
      env: { ProgramFiles: 'D:\\Programs', LOCALAPPDATA: 'C:\\Users\\Zoë\\AppData\\Local' },
      program: '',
    };
    expect(sharedCopy(windows)).toEqual({
      folder: 'D:\\Programs\\Nx FineTuningApp',
      program: 'D:\\Programs\\Nx FineTuningApp\\Nx FineTuningApp.exe',
      resources: 'D:\\Programs\\Nx FineTuningApp\\resources',
    });
    expect(ownCopy(windows, 'C:\\Users\\Zoë')?.program).toBe(
      'C:\\Users\\Zoë\\AppData\\Local\\Programs\\nx-finetuningapp\\Nx FineTuningApp.exe',
    );
    const mac = { platform: 'darwin' as const, env: {}, program: '' };
    expect(sharedCopy(mac).program).toBe(
      '/Applications/Nx FineTuningApp.app/Contents/MacOS/Nx FineTuningApp',
    );
    expect(ownCopy(mac, '/Users/zoe')?.folder).toBe('/Users/zoe/Applications/Nx FineTuningApp.app');
    const linux = { platform: 'linux' as const, env: {}, program: '' };
    expect(sharedCopy(linux).program).toBe('/opt/Nx FineTuningApp/nx-finetuningapp');
    expect(ownCopy(linux, '/home/zoe')).toBeNull();
  });
});

describe('The copy of a user', () => {
  it('starts the one for all users instead, unless that one is older', () => {
    const own = install('own', '1.2.0');
    const at = (version: string): Copy | null =>
      copyInstead(here(own.program), '1.2.0', install('shared', version));
    expect(at('1.2.0')).not.toBeNull();
    expect(at('1.10.0')).not.toBeNull();
    expect(at('1.1.9')).toBeNull();
    expect(at('no version')).toBeNull();
  });

  it('runs as before when there is none, or only a part of one', () => {
    const own = install('own', '1.2.0');
    const missing = { folder: root, program: path.join(root, 'no'), resources: root };
    expect(copyInstead(here(own.program), '1.2.0', missing)).toBeNull();
    const cut = { ...install('shared', '1.2.0'), program: path.join(root, 'shared', 'gone') };
    expect(copyInstead(here(own.program), '1.2.0', cut)).toBeNull();
  });

  it('never sends the one for all users in a circle', () => {
    const shared = install('shared', '1.2.0');
    expect(copyInstead(here(shared.program), '1.2.0', shared)).toBeNull();
    const similar = `${shared.folder} 2${path.sep}app`;
    expect(copyInstead(here(similar), '1.2.0', shared)).toBe(shared);
  });

  it.skipIf(process.platform === 'win32')(
    'hands over its switches, and not its AppImage',
    async () => {
      const shared = install('shared', '1.2.0');
      startInstead(shared, ['--data-dir=/a b', '--background'], here('/tmp/app'));
      expect(await started(shared.program)).toBe('|yes|--data-dir=/a b --background');
    },
  );
});

describe('The copy for all users', () => {
  const replace = (own: Copy | null, platform: NodeJS.Platform = 'win32') => {
    const shared = install('shared', '1.2.0');
    const trash = vi.fn(async (_folder: string) => {});
    const computer = { ...here(shared.program, platform), home: root, version: '1.2.0' };
    return { trash, done: () => replaceOwnCopy(computer, trash, { shared, own }) };
  };

  it.skipIf(process.platform === 'win32')(
    'removes the one of the user without a question',
    async () => {
      const own = install('own', '1.1.0');
      const uninstaller = path.join(own.folder, 'Uninstall Nx FineTuningApp.exe');
      script(uninstaller);
      expect(await replace(own).done()).toBe('removed');
      expect(await started(uninstaller)).toBe('/home/ana/app.AppImage|yes|/S /currentuser');
    },
  );

  it('puts it into the bin on macOS', async () => {
    const own = install('own', '1.2.0');
    const { done, trash } = replace(own, 'darwin');
    expect(await done()).toBe('removed');
    expect(trash).toHaveBeenCalledWith(own.folder);
    trash.mockRejectedValueOnce(new Error('no'));
    expect(await done()).toBe('failed');
  });

  it('leaves a newer one, and has nothing to do without one', async () => {
    const own = install('own', '1.3.0');
    expect(await replace(own).done()).toBe('newer');
    expect(existsSync(own.program)).toBe(true);
    expect(await replace(null).done()).toBeNull();
    expect(await replace({ ...own, program: path.join(root, 'gone') }).done()).toBeNull();
  });

  it('is the only one that does this', async () => {
    const [own, shared] = [install('own', '1.1.0'), install('shared', '1.2.0')];
    const computer = { ...here(own.program, 'win32'), home: root, version: '1.1.0' };
    expect(await replaceOwnCopy(computer, vi.fn(), { shared, own })).toBeNull();
  });
});
