/**
 * Serves the app's own files to the window at `nx-app://app/`.
 *
 * A page on `file://` could read every file of the user. This protocol gives out only
 * the files of the screens, and the pages in `shell/` that work without the engine.
 */
import { readFile } from 'node:fs/promises';
import path from 'node:path';

import { APP_HOST, APP_SCHEME } from '../preload/contract';
import { shellFiles } from './shell/pages';

const TYPES: Record<string, string> = {
  '.css': 'text/css; charset=utf-8',
  '.html': 'text/html; charset=utf-8',
  '.ico': 'image/x-icon',
  '.jpg': 'image/jpeg',
  '.js': 'text/javascript; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.png': 'image/png',
  '.svg': 'image/svg+xml',
  '.txt': 'text/plain; charset=utf-8',
  '.wasm': 'application/wasm',
  '.webp': 'image/webp',
  '.woff2': 'font/woff2',
};

/** `connect-src 'self'` is `nx-app://app` only, so a script has nowhere to send anything. */
export const CONTENT_SECURITY_POLICY = policy({
  'default-src': ["'none'"],
  'script-src': ["'self'"],
  'style-src': ["'self'"],
  'img-src': ["'self'", 'data:', 'blob:'],
  'font-src': ["'self'"],
  'connect-src': ["'self'"],
  'worker-src': ["'self'"],
  'frame-src': ["'none'"],
  'object-src': ["'none'"],
  'base-uri': ["'none'"],
  'form-action': ["'none'"],
  'frame-ancestors': ["'none'"],
});

/**
 * Vite's development server puts scripts and styles inside the page and reloads over a
 * WebSocket. This policy is used only with that server, never in a packaged app.
 */
export function developmentPolicy(server: URL): string {
  return policy({
    'default-src': ["'none'"],
    'script-src': ["'self'", "'unsafe-inline'"],
    'style-src': ["'self'", "'unsafe-inline'"],
    'img-src': ["'self'", 'data:', 'blob:'],
    'font-src': ["'self'", 'data:'],
    'connect-src': ["'self'", `ws://${server.host}`],
    'worker-src': ["'self'", 'blob:'],
    'frame-src': ["'none'"],
    'object-src': ["'none'"],
    'base-uri': ["'none'"],
    'form-action': ["'none'"],
    'frame-ancestors': ["'none'"],
  });
}

function policy(rules: Record<string, string[]>): string {
  return Object.entries(rules)
    .map(([name, sources]) => `${name} ${sources.join(' ')}`)
    .join('; ');
}

function securityHeaders(contentPolicy: string): Record<string, string> {
  return {
    'Content-Security-Policy': contentPolicy,
    'Cross-Origin-Opener-Policy': 'same-origin',
    'Cross-Origin-Resource-Policy': 'same-origin',
    'Referrer-Policy': 'no-referrer',
    'X-Content-Type-Options': 'nosniff',
    'X-DNS-Prefetch-Control': 'off',
  };
}

/**
 * Turns an address into a file inside `root`, or null when it points anywhere else.
 * An address without a file ending is a route of the single-page app.
 */
export function resolveAppFile(root: string, address: string): string | null {
  let pathname: string;
  try {
    const url = new URL(address);
    if (url.protocol !== `${APP_SCHEME}:` || url.host !== APP_HOST) return null;
    pathname = decodeURIComponent(url.pathname);
  } catch {
    return null;
  }
  // A backslash or a colon has a meaning in Windows paths, and none in ours.
  if (/[\\:\p{Cc}]/u.test(pathname)) return null;
  const relative = path.extname(pathname) === '' ? 'index.html' : pathname.replace(/^\/+/, '');
  const file = path.resolve(root, relative);
  const inside = path.relative(root, file);
  if (inside === '' || inside.startsWith('..') || path.isAbsolute(inside)) return null;
  return file;
}

export interface AppProtocolOptions {
  /** The folder with the built screens. */
  root: string;
  /** The address of the Vite server, in development only. */
  developmentServer: URL | null;
  /** Used only to reach the development server. */
  fetch: typeof fetch;
}

export function createAppProtocol(
  options: AppProtocolOptions,
): (request: Request) => Promise<Response> {
  const headers = securityHeaders(CONTENT_SECURITY_POLICY);

  const answer = (status: number, text: string): Response =>
    new Response(text, {
      status,
      headers: { ...headers, 'Content-Type': 'text/plain; charset=utf-8' },
    });

  return async (request) => {
    if (request.method !== 'GET' && request.method !== 'HEAD') return answer(405, 'Not allowed');
    const url = new URL(request.url);

    const shellFile = url.host === APP_HOST ? shellFiles[url.pathname] : undefined;
    if (shellFile) {
      return new Response(shellFile.content, {
        headers: { ...headers, 'Content-Type': shellFile.type },
      });
    }

    if (options.developmentServer) {
      const target = new URL(url.pathname + url.search, options.developmentServer);
      const response = await options.fetch(target, {
        headers: { Accept: request.headers.get('accept') ?? '*/*' },
      });
      const passedOn = new Headers(securityHeaders(developmentPolicy(options.developmentServer)));
      passedOn.set(
        'Content-Type',
        response.headers.get('content-type') ?? 'application/octet-stream',
      );
      return new Response(response.body, { status: response.status, headers: passedOn });
    }

    const file = resolveAppFile(options.root, request.url);
    if (!file) return answer(404, 'Not found');
    try {
      const content = await readFile(file);
      const type = TYPES[path.extname(file).toLowerCase()] ?? 'application/octet-stream';
      return new Response(new Uint8Array(content), {
        headers: { ...headers, 'Content-Type': type },
      });
    } catch {
      return answer(404, 'Not found');
    }
  };
}
