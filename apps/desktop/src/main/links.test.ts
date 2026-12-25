// @vitest-environment node
import { describe, expect, it, vi } from 'vitest';

import { checkLink, createLinkHandler } from './links';

describe('the check of outside links', () => {
  it.each([
    'javascript:alert(1)',
    'file:///etc/passwd',
    'data:text/html,<script>alert(1)</script>',
    'smb://server/share',
    'ms-msdt:/id PCWDiagnostic',
    'vbscript:x',
    'nx-app://app/',
    '\\\\server\\share',
    '/etc/passwd',
    'example.com',
    '',
    'https://user:password@example.com/',
    'https://bank.example@evil.example/',
    'https://example.com/\u202Efdp.exe',
    'https://exam\u200Bple.com/',
    'java\nscript:alert(1)',
    `https://example.com/${'a'.repeat(3000)}`,
    'mailto:',
    'mailto:a@example.com,b@example.com',
  ])('refuses %j', (address) => {
    expect(checkLink(address)).toMatchObject({ allowed: false, detail: expect.any(String) });
  });

  it('allows web addresses and shows the real host', () => {
    expect(checkLink('https://Example.com/a?b=1#c')).toEqual({
      allowed: true,
      url: 'https://example.com/a?b=1#c',
      host: 'example.com',
      warnings: [],
    });
  });

  it('warns about an open connection, letters that look alike, and text in the address', () => {
    const warnings = (address: string): string[] => {
      const link = checkLink(address);
      return link.allowed ? link.warnings : [];
    };
    expect(warnings('http://example.com/')).toHaveLength(1);
    expect(warnings('https://аpple.com/')[0]).toContain('look like other letters');
    expect(warnings(`https://example.com/?q=${'a'.repeat(300)}`)[0]).toContain('your documents');
  });

  it('keeps only the recipient of an email address', () => {
    expect(checkLink('mailto:help@example.com?attach=/etc/passwd&subject=x')).toMatchObject({
      allowed: true,
      url: 'mailto:help@example.com',
    });
  });
});

describe('opening a link', () => {
  it('opens only after the user agrees', async () => {
    const openExternal = vi.fn(async () => {});
    const confirm = vi.fn(async () => false);
    const open = createLinkHandler({ confirm, openExternal });
    expect(await open('https://example.com/')).toMatchObject({
      opened: false,
      reason: 'user_declined',
    });
    expect(openExternal).not.toHaveBeenCalled();
    confirm.mockResolvedValue(true);
    expect(await open('https://example.com/')).toEqual({ opened: true });
    expect(openExternal).toHaveBeenCalledExactlyOnceWith('https://example.com/');
  });

  it('never asks about an address that it refuses', async () => {
    const confirm = vi.fn(async () => true);
    const open = createLinkHandler({ confirm, openExternal: async () => {} });
    expect(await open('file:///etc/passwd')).toMatchObject({
      opened: false,
      reason: 'not_allowed',
    });
    expect(confirm).not.toHaveBeenCalled();
  });

  it('asks one question at a time', async () => {
    let answer: (value: boolean) => void = () => {};
    const confirm = vi.fn(() => new Promise<boolean>((resolve) => (answer = resolve)));
    const open = createLinkHandler({ confirm, openExternal: async () => {} });
    const first = open('https://one.example/');
    expect(await open('https://two.example/')).toMatchObject({ opened: false, reason: 'busy' });
    answer(true);
    expect(await first).toEqual({ opened: true });
    expect(confirm).toHaveBeenCalledTimes(1);
  });

  it('reports that no program opens the link', async () => {
    const open = createLinkHandler({
      confirm: async () => true,
      openExternal: () => Promise.reject(new Error('no handler')),
    });
    expect(await open('https://example.com/')).toMatchObject({ opened: false, reason: 'failed' });
    expect(await open('https://example.com/')).toMatchObject({ reason: 'failed' });
  });
});
