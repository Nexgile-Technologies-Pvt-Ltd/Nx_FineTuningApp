// @vitest-environment node
import { describe, expect, it } from 'vitest';

import { buildMenu } from './menu';

const actions = {
  about: () => {},
  openSettings: () => {},
  reload: () => {},
  step: () => {},
  diagnostics: () => {},
};
const text = (platform: NodeJS.Platform, development = false): string =>
  JSON.stringify(buildMenu(platform, 'App', development, actions));

describe('the menus', () => {
  it('put the settings, services and quit entries where macOS has them', () => {
    const [first] = buildMenu('darwin', 'App', false, actions);
    expect(first?.label).toBe('App');
    expect(JSON.stringify(first)).toMatch(/Settings….*services.*hide.*quit/);
  });

  it.each(['win32', 'linux'] as const)('have quit and about on %s', (platform) => {
    expect(text(platform)).toContain('"quit"');
    expect(text(platform)).toContain('About App');
    expect(text(platform)).not.toContain('services');
  });

  it.each(['win32', 'darwin', 'linux'] as const)('have the diagnostics file on %s', (platform) => {
    expect(JSON.stringify(buildMenu(platform, 'App', false, actions).at(-1))).toMatch(
      /&Help.*diagnostics file/i,
    );
  });

  it.each(['win32', 'darwin', 'linux'] as const)(
    'have copy and paste on %s, or the shortcuts do nothing',
    (p) => {
      for (const role of ['undo', 'cut', 'copy', 'paste', 'selectAll'])
        expect(text(p)).toContain(`"${role}"`);
    },
  );

  it.each([
    ['win32', 'Alt+Left'],
    ['linux', 'Alt+Left'],
    // There, Alt+Left moves the cursor by a word.
    ['darwin', 'Cmd+['],
  ] as const)('go back on %s with %s', (platform, keys) => {
    expect(text(platform)).toContain(`"label":"Back","accelerator":"${keys}"`);
  });

  it('offer the developer tools only in development', () => {
    expect(text('linux', true)).toContain('toggleDevTools');
    expect(text('linux')).not.toContain('toggleDevTools');
  });
});
