// @vitest-environment node
import { describe, expect, it, vi } from 'vitest';

import type { ApiRequest, ApiResponse, NxBridge } from './contract';
import { bridgeFetch } from './fetch';

const answer = (status: number, text = ''): ApiResponse => ({
  status,
  ok: status < 300,
  headers: { 'content-type': 'application/json' },
  body: new TextEncoder().encode(text),
});

function setup(respond: (request: ApiRequest) => Promise<ApiResponse> | ApiResponse) {
  const request = vi.fn(async (value: ApiRequest) => respond(value));
  const cancel = vi.fn();
  return {
    request,
    cancel,
    fetch: bridgeFetch({ api: { request, cancel } } as unknown as NxBridge),
  };
}

describe('fetch over the bridge', () => {
  it('sends the parts of a request', async () => {
    const { fetch, request } = setup(() => answer(200, '{"a":1}'));
    const response = await fetch('/api/v1/projects?limit=5&tag=a&tag=b', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Other': '1' },
      body: '{"name":"ü"}',
    });
    expect(await response.json()).toEqual({ a: 1 });
    expect(request).toHaveBeenCalledExactlyOnceWith({
      id: expect.any(String),
      method: 'POST',
      path: '/api/v1/projects',
      query: { limit: ['5'], tag: ['a', 'b'] },
      headers: { 'content-type': 'application/json' },
      // As text, because the main process looks for handles of files in it.
      body: '{"name":"ü"}',
    });
  });

  it('sends anything else than JSON as bytes', async () => {
    const { fetch, request } = setup(() => answer(200));
    const body = new Uint8Array([0, 255, 34]);
    await fetch('/api/v1/files', { method: 'POST', body });
    expect(request.mock.calls[0]?.[0].body).toEqual(body);
  });

  it('takes a Request object, as generated clients send', async () => {
    const { fetch, request } = setup(() => answer(200, '[]'));
    await fetch(new Request('http://any.example/api/v1/projects/1', { method: 'DELETE' }));
    expect(request.mock.calls[0]?.[0]).toMatchObject({
      method: 'DELETE',
      path: '/api/v1/projects/1',
    });
  });

  it.each([204, 304])('gives an empty answer for status %i', async (status) => {
    const response = await setup(() => answer(status)).fetch('/api/v1/x');
    expect(response.status).toBe(status);
    expect(await response.text()).toBe('');
  });

  it('stops the request in the main process when it is cancelled', async () => {
    const { fetch, request, cancel } = setup(() => new Promise(() => {}));
    const controller = new AbortController();
    const running = fetch('/api/v1/x', { signal: controller.signal });
    await vi.waitFor(() => expect(request).toHaveBeenCalled());
    controller.abort();
    await expect(running).rejects.toMatchObject({ name: 'AbortError' });
    expect(cancel).toHaveBeenCalledExactlyOnceWith(request.mock.calls[0]?.[0].id);
  });

  it('refuses a method that the API does not use', async () => {
    await expect(
      setup(() => answer(200)).fetch('/api/v1/x', { method: 'OPTIONS' }),
    ).rejects.toThrow('OPTIONS');
  });
});
