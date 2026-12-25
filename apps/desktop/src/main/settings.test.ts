// @vitest-environment node
import { mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { expect, it } from 'vitest';

import { SettingsFile } from './settings';

const file = path.join(mkdtempSync(path.join(tmpdir(), 'nx-settings-')), 'settings.json');

it('keeps a setting after a restart', () => {
  expect(new SettingsFile(file).get('theme')).toBe('system');
  new SettingsFile(file).set('theme', 'dark');
  expect(new SettingsFile(file).get('theme')).toBe('dark');
});

it.each(['', 'null', '{"theme":"pink"}', '[1]'])(
  'starts with the defaults when the file holds %j',
  (content) => {
    writeFileSync(file, content);
    expect(new SettingsFile(file).get('theme')).toBe('system');
  },
);
