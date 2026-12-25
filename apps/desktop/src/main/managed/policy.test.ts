// @vitest-environment node
import { describe, expect, it } from 'vitest';

import { checkPolicy } from './policy';

const check = (values: Record<string, unknown>, platform: NodeJS.Platform = 'linux') =>
  checkPolicy({ kind: 'values', values }, platform);

describe('A policy', () => {
  it('leaves everything to the user when it says nothing', () => {
    expect(check({})).toEqual({ values: {}, settings: [], notes: [] });
  });

  it('takes each setting', () => {
    const { values, settings, notes } = check({
      UpdateMode: 'automatic',
      UpdateAddress: 'https://it.example.com/nx/',
      UpdateDelayDays: 14,
      AllowedHosts: ['NX.example.com', 'models.example.com:08443', '*.example.org', '10.0.0.7'],
      ModelStore: 'https://models.example.com/hub',
      TeamServer: 'https://AI.example.com:8443/some/page',
      BackupFolder: '/srv/backups/{user}',
    });
    expect(values).toEqual({
      UpdateMode: 'automatic',
      UpdateAddress: 'https://it.example.com/nx',
      UpdateDelayDays: 14,
      AllowedHosts: ['nx.example.com', 'models.example.com:8443', '*.example.org', '10.0.0.7'],
      ModelStore: 'https://models.example.com/hub',
      TeamServer: 'https://ai.example.com:8443',
      BackupFolder: '/srv/backups/{user}',
    });
    expect(settings.every(({ isValid }) => isValid)).toBe(true);
    expect(notes).toEqual([]);
  });

  it.each([
    ['UpdateMode', 'sometimes', 'off'],
    ['UpdateMode', null, 'off'],
    ['UpdateAddress', 'http://it.example.com', ''],
    ['UpdateAddress', 'https://me:secret@it.example.com', ''],
    ['UpdateAddress', 7, ''],
    ['UpdateDelayDays', -1, 30],
    ['UpdateDelayDays', 366, 30],
    ['UpdateDelayDays', '14', 30],
    ['AllowedHosts', 'nx.example.com', []],
    ['AllowedHosts', ['a'.repeat(20_000)], []],
    ['ModelStore', 'models.example.com', ''],
    ['ModelStore', `https://${'a'.repeat(2000)}.example`, ''],
    ['TeamServer', {}, ''],
    ['BackupFolder', 'backups/{user}', ''],
    ['BackupFolder', '/srv/{name}', ''],
    ['BackupFolder', '/srv/{user', ''],
  ])('gives %s the safe value when it says %j', (name, said, safe) => {
    const { values, settings, notes } = check({ [name]: said });
    expect(values).toEqual({ [name]: safe });
    expect(settings).toEqual([{ name, value: safe, isValid: false }]);
    expect(notes).toHaveLength(1);
    expect(notes[0]).toContain(name);
    // The log may go to support, and a wrong value may be a password in the wrong place.
    if (typeof said === 'string') expect(notes[0]).not.toContain(said);
  });

  it('takes an empty text as “none”, which is valid', () => {
    const none = { UpdateAddress: '', ModelStore: '', TeamServer: '', BackupFolder: '' };
    const { values, notes } = check({ ...none, AllowedHosts: [] });
    expect(values).toEqual({ ...none, AllowedHosts: [] });
    expect(notes).toEqual([]);
  });

  it('leaves out only the hosts that are wrong', () => {
    const { values, settings, notes } = check({
      AllowedHosts: [
        'https://nx.example.com',
        'nx.example.com/path',
        'nx.example.com:0',
        'nx.example.com:70000',
        '*',
        'a.*.example.com',
        '[::1]:443',
        'me@example.com',
        '',
        5,
        'münchen.example',
        'good.example.',
      ],
    });
    expect(values.AllowedHosts).toEqual(['xn--mnchen-3ya.example', 'good.example']);
    expect(settings[0]?.isValid).toBe(false);
    expect(notes).toHaveLength(10);
    expect(notes[2]).toBe(
      'The organisation has set AllowedHosts, but entry 3 is no host. It is left out.',
    );
  });

  it('knows whole paths of Windows', () => {
    const folder = (text: string) => check({ BackupFolder: text }, 'win32').values.BackupFolder;
    expect(folder(String.raw`\\files\backups\{user}`)).toBe(String.raw`\\files\backups\{user}`);
    expect(folder(String.raw`D:\Backups\{computer}`)).toBe(String.raw`D:\Backups\{computer}`);
    expect(folder('D:/Backups')).toBe('D:/Backups');
    for (const wrong of [
      String.raw`\Backups`,
      'D:Backups',
      String.raw`\\files`,
      String.raw`D:\%USERNAME%`,
      '/srv/backups',
    ]) {
      expect(folder(wrong)).toBe('');
    }
  });

  it('says what it does not know, and starts', () => {
    const { values, notes } = check({
      Updatemode: 'off',
      'A\nB': 1,
      PayloadUUID: 'x',
      UpdateMode: 'ask',
    });
    expect(values).toEqual({ UpdateMode: 'ask' });
    expect(notes).toEqual([
      'The organisation has set Updatemode, which this version does not know.',
      'The organisation has set A?B, which this version does not know.',
    ]);
  });

  it('gives every setting its safe value when nobody can read the policy', () => {
    const { values, settings } = checkPolicy({ kind: 'unreadable', reason: 'EACCES' }, 'linux');
    expect(values).toEqual({
      UpdateMode: 'off',
      UpdateAddress: '',
      UpdateDelayDays: 30,
      AllowedHosts: [],
      ModelStore: '',
      TeamServer: '',
      BackupFolder: '',
    });
    expect(settings.some(({ isValid }) => isValid)).toBe(false);
  });
});
