/**
 * `fetch` over the bridge, for the generated API client and any other code that
 * expects the standard function:
 *
 *   const client = createClient({ baseUrl: '', fetch: bridgeFetch(window.nx) })
 *
 * It runs in the window, so it holds no Electron and no Node code.
 */
import {
  ALLOWED_REQUEST_HEADERS,
  type ApiRequest,
  type HttpMethod,
  type NxBridge,
  ON_THIS_COMPUTER,
} from './contract';

const METHODS: readonly string[] = ['GET', 'POST', 'PUT', 'PATCH', 'DELETE'];

/** Statuses for which the `Response` constructor refuses a body. */
const WITHOUT_BODY = new Set([204, 205, 304]);

let nextId = 0;

function isAllowedHeader(name: string): boolean {
  return name === ON_THIS_COMPUTER || (ALLOWED_REQUEST_HEADERS as readonly string[]).includes(name);
}

export function bridgeFetch(bridge: NxBridge): typeof fetch {
  return async (input, init) => {
    // `Request` needs a full address. The host is a placeholder and never used.
    const base = 'http://engine.invalid';
    const address = input instanceof Request ? input.url : new URL(String(input), base).href;
    const source = input instanceof Request ? input : address;
    const request = new Request(source, init);
    const url = new URL(request.url);

    if (!METHODS.includes(request.method)) {
      throw new TypeError(`The engine's API does not use ${request.method}.`);
    }
    request.signal.throwIfAborted();

    const query: Record<string, string[]> = {};
    for (const name of url.searchParams.keys()) query[name] = url.searchParams.getAll(name);

    const headers: Record<string, string> = {};
    request.headers.forEach((value, name) => {
      if (isAllowedHeader(name)) headers[name] = value;
    });

    nextId += 1;
    const id = `fetch-${nextId}`;
    const message: ApiRequest = {
      id,
      method: request.method as HttpMethod,
      path: url.pathname,
      query,
      headers,
    };
    if (/\bjson\b/.test(headers['content-type'] ?? '')) {
      // As text, so that the main process finds each `{ $handle }` in it (contract.ts).
      const text = await request.text();
      if (text !== '') message.body = text;
    } else {
      const body = new Uint8Array(await request.arrayBuffer());
      if (body.byteLength > 0) message.body = body;
    }

    const cancelled = new Promise<never>((_resolve, reject) => {
      request.signal.addEventListener(
        'abort',
        () => {
          bridge.api.cancel(id);
          reject(request.signal.reason as Error);
        },
        { once: true },
      );
    });
    const response = await Promise.race([bridge.api.request(message), cancelled]);

    return new Response(WITHOUT_BODY.has(response.status) ? null : (response.body as BodyInit), {
      status: response.status,
      headers: response.headers,
    });
  };
}
