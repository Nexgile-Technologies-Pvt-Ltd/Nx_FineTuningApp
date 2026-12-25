import { describe, expect, it } from 'vitest';

import { appLinkIn, readAppLink } from './app-links';

const link = (values: Record<string, string>): string =>
  `nx-finetuningapp://open?${new URLSearchParams(values)}`;

describe('A link that opens a screen of the app', () => {
  it('names a screen', () => {
    // The first one is written as the messages write it.
    expect(
      readAppLink('nx-finetuningapp://open?path=%2Fregistry%2Fgates%2F0199%3Fproject%3D0200'),
    ).toEqual({ route: '/registry/gates/0199?project=0200', server: null });
    // Some systems put a slash behind the name.
    expect(readAppLink('nx-finetuningapp://open/?path=%2Fsettings')?.route).toBe('/settings');
  });

  it('can name the team server', () => {
    const path = '/training/1';
    expect(readAppLink(link({ path, server: 'https://NX.example.com/' }))).toEqual({
      route: path,
      server: 'https://nx.example.com',
    });
    expect(readAppLink(link({ path, server: 'https://nx.example.com:8443' }))?.server).toBe(
      'https://nx.example.com:8443',
    );
    for (const server of ['', 'nx.example.com', 'http://nx.example.com', 'file:///etc/passwd']) {
      expect(readAppLink(link({ path, server })), server).toBeNull();
    }
  });

  it.each([
    'nx-finetuningapp://open',
    'nx-finetuningapp://open?path=',
    'nx-finetuningapp://delete?path=%2F',
    'nx-finetuningapp:open?path=%2F',
    'https://open/?path=%2F',
    'not an address',
    link({ path: 'https://example.com' }),
    link({ path: '//example.com' }),
    link({ path: '/\\example.com' }),
    link({ path: '/_shell/start.html' }),
    link({ path: '/a\nb' }),
    link({ path: `/${'a'.repeat(5000)}` }),
  ])('refuses %j', (address) => {
    expect(readAppLink(address)).toBeNull();
  });

  it('is found among the switches', () => {
    const address = link({ path: '/' });
    expect(appLinkIn(['app', '--data-dir=/tmp/nx-finetuningapp:', address])).toBe(address);
    expect(appLinkIn(['app', '--background'])).toBeUndefined();
  });
});
