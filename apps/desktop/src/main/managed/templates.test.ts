// @vitest-environment node
/** The templates for administrators name the same settings, places and values as the app. */
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { describe, expect, it } from 'vitest';

import { checkPolicy } from './policy';

const folder = path.resolve(import.meta.dirname, '../../../build/organisation');
const read = (...parts: string[]): string => readFileSync(path.join(folder, ...parts), 'utf8');
/** What the app gives when nobody can read the policy has every name. */
const names = checkPolicy({ kind: 'unreadable', reason: '' }, 'linux')
  .settings.map(({ name }) => name)
  .sort();
const all = (text: string, pattern: RegExp): string[] =>
  [...text.matchAll(pattern)].map(([, found = '']) => found);

describe('The template for Windows', () => {
  const template = read('windows', 'NxFineTuningApp.admx');
  const words = read('windows', 'en-US', 'NxFineTuningApp.adml');

  it('has each setting, in the key that the app reads', () => {
    expect(all(template, /<policy name="(\w+)" class="Machine"/g).sort()).toEqual(names);
    const values = all(template, /valueName="(\w+)"/g);
    expect([...values, 'AllowedHosts'].sort()).toEqual(names);
    const reader = readFileSync(
      path.resolve(folder, '../../../../engine/nx_engine/modules/desktop/policy.py'),
      'utf8',
    );
    const key = /REGISTRY = r"([^"]+)"/.exec(reader)?.[1] ?? 'none';
    expect(new Set(all(template, / key="([^"]+)"/g))).toEqual(
      new Set([key, `${key}\\AllowedHosts`]),
    );
  });

  it('offers only what the app takes', () => {
    const modes = all(template, /<string>(\w+)<\/string>/g);
    expect(modes).toHaveLength(3);
    for (const mode of modes) {
      const { settings } = checkPolicy({ kind: 'values', values: { UpdateMode: mode } }, 'win32');
      expect(settings).toEqual([{ name: 'UpdateMode', value: mode, isValid: true }]);
    }
  });

  it('has a text for each name, and no combo box, which Intune does not take', () => {
    const wanted = all(template, /\$\(string\.(\w+)\)/g);
    expect(new Set(all(words, /<string id="(\w+)"/g))).toEqual(new Set(wanted));
    expect(all(words, /<presentation id="(\w+)"/g).sort()).toEqual(names);
    expect(all(words, /refId="(\w+)"/g).sort()).toEqual(
      all(template, /<(?:enum|text|decimal|list) id="(\w+)"/g).sort(),
    );
    expect(words).not.toContain('comboBox');
  });
});

describe('The examples', () => {
  it('for Linux has each setting with a valid value', () => {
    const values = JSON.parse(read('linux', 'policy.json')) as Record<string, unknown>;
    expect(Object.keys(values).sort()).toEqual(names);
    expect(checkPolicy({ kind: 'values', values }, 'linux').notes).toEqual([]);
  });

  it('for macOS has the same ones', () => {
    const profile = read('macos', 'nx-finetuningapp.mobileconfig');
    const [, inside = ''] = profile.split('mcx_preference_settings');
    const [settings = ''] = inside.split('<key>PayloadIdentifier</key>');
    expect(all(settings, /<key>(\w+)<\/key>/g).sort()).toEqual(names);
    expect(profile).toContain('<key>com.nexgile.nxfinetuning</key>');
  });

  it.each(names)('and the guide explains %s', (name) => {
    expect(read('README.md')).toContain(`\`${name}\``);
  });
});
