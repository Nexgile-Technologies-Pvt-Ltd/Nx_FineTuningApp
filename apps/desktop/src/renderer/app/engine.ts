/** The engine, as every screen sees it: `engine.GET("/api/v1/...")`. */
import { createClient } from '@nexgile/api-client';
import type { NxBridge } from '../../preload/contract';
import { bridgeFetch } from '../../preload/fetch';
import type { Bridge } from '../../shared/bridge';

declare global {
  interface Window {
    /**
     * Set by the preload script. Missing when the screens run in a browser
     * (`nx dev --web`). In the app every part is there. A test may bring only
     * `request`, so ask for the others with `window.nx?.files?.choose(...)`.
     */
    nx?: Bridge & Partial<NxBridge>;
  }
}

/** Over the bridge in the app, because the window itself has no network access. */
async function send(request: Request): Promise<Response> {
  const { nx } = window;
  if (!nx) return fetch(request);
  if (nx.api?.request) return bridgeFetch(nx as NxBridge)(request);
  const url = new URL(request.url);
  const answer = await nx.request({
    method: request.method,
    path: url.pathname + url.search,
    body: request.method === 'GET' ? null : await request.text(),
  });
  return new Response(answer.status === 204 ? null : answer.body, {
    status: answer.status,
    headers: { 'Content-Type': answer.contentType },
  });
}

export const engine = createClient(
  send,
  window.location.origin.startsWith('http') ? window.location.origin : 'http://engine.invalid',
);
