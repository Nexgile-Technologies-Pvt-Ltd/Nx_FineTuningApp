// @vitest-environment node
import { mkdirSync, mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { describe, expect, it, vi } from 'vitest';

import {
  CONTENT_SECURITY_POLICY,
  createAppProtocol,
  developmentPolicy,
  resolveAppFile,
} from './app-protocol';
import { safeRoute, shellFiles, START_PAGE, startPageFor } from './shell/pages';

const parent = mkdtempSync(path.join(tmpdir(), 'nx äpp '));
const root = path.join(parent, 'renderer');
mkdirSync(path.join(root, 'assets'), { recursive: true });
writeFileSync(path.join(parent, 'secret.txt'), 'secret');
writeFileSync(path.join(root, 'index.html'), '<h1>Home</h1>');
writeFileSync(path.join(root, 'assets', 'app.js'), 'run()');
writeFileSync(path.join(root, 'assets', 'data.bin'), '??');

const serve = createAppProtocol({ root, developmentServer: null, fetch });
const get = (address: string, init?: RequestInit): Promise<Response> =>
  serve(new Request(address, init));

describe('the files of the app', () => {
  it('serves files with their type and the security headers', async () => {
    const response = await get('nx-app://app/assets/app.js');
    expect(await response.text()).toBe('run()');
    expect(response.headers.get('content-type')).toBe('text/javascript; charset=utf-8');
    expect(response.headers.get('x-content-type-options')).toBe('nosniff');
    expect(response.headers.get('content-security-policy')).toBe(CONTENT_SECURITY_POLICY);
  });

  it.each(['nx-app://app/', 'nx-app://app/projects/12?tab=runs'])(
    'opens the app for %s',
    async (address) => {
      expect(await (await get(address)).text()).toBe('<h1>Home</h1>');
    },
  );

  it.each([
    'nx-app://app/../secret.txt',
    'nx-app://app/%2e%2e/secret.txt',
    'nx-app://app/..%2fsecret.txt',
    'nx-app://app/assets/..%2f..%2fsecret.txt',
    'nx-app://app/..%5csecret.txt',
    'nx-app://app/C:%5csecret.txt',
    'nx-app://app/C:/secret.txt',
    'nx-app://app/%00.txt',
    'nx-app://app/%zz.txt',
    `nx-app://app/${encodeURIComponent(path.join(parent, 'secret.txt'))}`,
    'nx-app://other/index.html',
    'nx-app://app/missing.js',
  ])('gives out nothing for %s', async (address) => {
    const response = await get(address);
    expect(response.status).toBe(404);
    expect(await response.text()).not.toContain('secret');
  });

  it('refuses to be written to', async () => {
    expect((await get('nx-app://app/', { method: 'POST', body: 'x' })).status).toBe(405);
  });

  it('does not guess the type of an unknown file', async () => {
    expect((await get('nx-app://app/assets/data.bin')).headers.get('content-type')).toBe(
      'application/octet-stream',
    );
  });

  it('resolves only inside the folder', () => {
    expect(resolveAppFile(root, 'nx-app://app/a/b.js')).toBe(path.join(root, 'a', 'b.js'));
    expect(resolveAppFile(root, 'https://app/a.js')).toBeNull();
  });
});

describe('the content security policy', () => {
  it('allows no outside source, no inline code and no code from text', () => {
    expect(CONTENT_SECURITY_POLICY).toContain("default-src 'none'");
    expect(CONTENT_SECURITY_POLICY).toContain("connect-src 'self'");
    expect(CONTENT_SECURITY_POLICY).not.toMatch(/unsafe|https?:|wss?:|\*/);
  });

  it('opens only the development server in development', async () => {
    const server = new URL('http://localhost:5173');
    expect(developmentPolicy(server)).toContain("connect-src 'self' ws://localhost:5173");
    const fetcher = vi.fn(
      async () => new Response('dev', { headers: { 'content-type': 'text/html', 'x-other': '1' } }),
    );
    const development = createAppProtocol({ root, developmentServer: server, fetch: fetcher });
    const response = await development(new Request('nx-app://app/src/main.tsx?v=1'));
    expect(await response.text()).toBe('dev');
    expect(fetcher).toHaveBeenCalledWith(
      new URL('http://localhost:5173/src/main.tsx?v=1'),
      expect.anything(),
    );
    expect(response.headers.get('x-other')).toBeNull();
  });
});

describe('the pages that work without the engine', () => {
  it('are served without the renderer', async () => {
    const response = await get(`nx-app://app${START_PAGE}?then=%2F`);
    expect(await response.text()).toContain('Something is wrong');
  });

  it('need no inline script or style, because the policy forbids both', () => {
    for (const file of Object.values(shellFiles)) {
      if (!file.type.startsWith('text/html')) continue;
      expect(file.content).not.toMatch(/<style|<script(?![^>]* src=)|\son\w+=|\sstyle=/);
    }
  });

  it('continue only inside the app', () => {
    expect(safeRoute('/projects/1?a=b#c')).toBe('/projects/1?a=b#c');
    for (const route of [
      '//evil.example',
      'https://evil.example',
      '/\\evil.example',
      '',
      START_PAGE,
      'x',
    ]) {
      expect(safeRoute(route)).toBe('/');
    }
    expect(startPageFor('/a?b=1&c=2')).toBe(`${START_PAGE}?then=%2Fa%3Fb%3D1%26c%3D2`);
  });
});
