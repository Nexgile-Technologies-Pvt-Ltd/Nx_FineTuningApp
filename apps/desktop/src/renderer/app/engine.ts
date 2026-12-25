/** The engine, as every screen sees it: `engine.GET("/api/v1/...")`. */
import { createClient } from '@nexgile/api-client';
import type { Bridge } from '../../shared/bridge';

declare global {
  interface Window {
    /** Set by the preload script. Missing when the screens run in a browser (`nx dev --web`). */
    nx?: Bridge;
  }
}

/** Carry a request over the desktop bridge. The screens themselves have no network access. */
async function sendOverBridge(bridge: Bridge, request: Request): Promise<Response> {
  const url = new URL(request.url);
  const answer = await bridge.request({
    method: request.method,
    path: url.pathname + url.search,
    body: request.method === 'GET' ? null : await request.text(),
  });
  const body = answer.status === 204 ? null : answer.body;
  return new Response(body, {
    status: answer.status,
    headers: { 'Content-Type': answer.contentType },
  });
}

export const engine = createClient(
  (request) => (window.nx ? sendOverBridge(window.nx, request) : fetch(request)),
  window.location.origin.startsWith('http') ? window.location.origin : 'http://engine.invalid',
);
