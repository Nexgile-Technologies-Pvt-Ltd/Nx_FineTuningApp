// @vitest-environment node
import path from 'node:path';
import { describe, expect, it } from 'vitest';

import { dataFolderFromArguments, defaultDataFolder } from './folders';

describe('the data folder', () => {
  it('is the local folder on Windows, never the roaming one', () => {
    const env = {
      APPDATA: 'C:\\Users\\Zoë K\\AppData\\Roaming',
      LOCALAPPDATA: 'C:\\Users\\Zoë K\\AppData\\Local',
    };
    expect(defaultDataFolder('win32', env, 'C:\\Users\\Zoë K')).toBe(
      'C:\\Users\\Zoë K\\AppData\\Local\\Nx FineTuningApp',
    );
    expect(defaultDataFolder('win32', {}, 'C:\\Users\\Zoë K')).toBe(
      'C:\\Users\\Zoë K\\AppData\\Local\\Nx FineTuningApp',
    );
  });

  it('is Application Support on macOS', () => {
    expect(defaultDataFolder('darwin', {}, '/Users/zoë')).toBe(
      '/Users/zoë/Library/Application Support/Nx FineTuningApp',
    );
  });

  it('follows the XDG rule on Linux', () => {
    expect(defaultDataFolder('linux', {}, '/home/zoë')).toBe(
      '/home/zoë/.local/share/Nx FineTuningApp',
    );
    expect(defaultDataFolder('linux', { XDG_DATA_HOME: '/data' }, '/home/z')).toBe(
      '/data/Nx FineTuningApp',
    );
    expect(defaultDataFolder('linux', { XDG_DATA_HOME: 'data' }, '/home/z')).toBe(
      '/home/z/.local/share/Nx FineTuningApp',
    );
  });

  it('can be named on the command line', () => {
    expect(dataFolderFromArguments(['app', '--data-dir=some folder'])).toBe(
      path.resolve('some folder'),
    );
    expect(dataFolderFromArguments(['app', '--data-dir='])).toBeNull();
    expect(dataFolderFromArguments(['app'])).toBeNull();
  });
});
