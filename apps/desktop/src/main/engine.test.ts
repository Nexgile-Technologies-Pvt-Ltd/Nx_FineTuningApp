import { describe, expect, it, vi } from 'vitest';
import { forward } from './engine';

const engine = { url: 'http://127.0.0.1:4000', token: 'secret' };

describe('forward', () => {
  it.each([
    'http://example.com/api/v1/hello',
    '//example.com/api/v1/hello',
    '/other',
    '/api/v1/../../secret',
  ])('refuses %s', async (path) => {
    const fetch = vi.spyOn(globalThis, 'fetch');
    await expect(forward(engine, { method: 'GET', path, body: null })).rejects.toThrow(
      'outside the engine',
    );
    expect(fetch).not.toHaveBeenCalled();
  });

  it('adds the token', async () => {
    const fetch = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response('{}'));
    await forward(engine, { method: 'GET', path: '/api/v1/hello/greetings?limit=1', body: null });
    const [target, options] = fetch.mock.calls[0] ?? [];
    expect(String(target)).toBe('http://127.0.0.1:4000/api/v1/hello/greetings?limit=1');
    expect(options?.headers).toMatchObject({ Authorization: 'Bearer secret' });
  });
});
