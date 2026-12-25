// @vitest-environment node
import { mkdtempSync, readdirSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { setTimeout as wait } from 'node:timers/promises';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';

import type { ApiResponse } from '../../preload/contract';
import { buildQuery, checkApiPath, EngineClient } from './client';
import { fakeEngine } from './fake-link';

const fake = fakeEngine();
const client = new EngineClient(fake.engine);
const folder = mkdtempSync(path.join(tmpdir(), 'nx clïent '));
const json = (response: ApiResponse): Record<string, unknown> =>
  JSON.parse(new TextDecoder().decode(response.body)) as Record<string, unknown>;

beforeAll(async () => {
  // A company proxy in the environment. Nothing listens there, so using it would fail.
  process.env['HTTP_PROXY'] = process.env['http_proxy'] = 'http://127.0.0.1:1';
  process.env['NODE_USE_ENV_PROXY'] = '1';
  fake.engine.start();
  await fake.reached('ready');
});
afterAll(() => fake.engine.stop());

describe('addresses', () => {
  it.each(['/api/v1/projects', '/api/v1/sources/a%20b/pages/3', '/api/v1/a:b'])(
    'allows %s',
    (value) => {
      expect(checkApiPath(value)).toBe(value);
    },
  );

  it.each([
    '/docs',
    '/api/v2/projects',
    'http://evil.example/api/v1/',
    '//evil.example/api/v1/',
    '/api/v1/../../docs',
    '/api/v1/%2e%2e/docs',
    '/api/v1/..%2fdocs',
    '/api/v1/a?b=1',
    '/api/v1/a#b',
    '/api/v1/a b',
    '/api/v1/a\r\nHost: evil',
    '/api/v1/%zz',
    '',
  ])('refuses %j', (value) => expect(checkApiPath(value)).toBeNull());

  it('writes a query with lists, and leaves out what is not set', () => {
    expect(buildQuery({ a: [1, 2], b: 'x y&z', c: undefined, d: null, e: false })).toBe(
      '?a=1&a=2&b=x+y%26z&e=false',
    );
    expect(buildQuery(undefined)).toBe('');
  });
});

describe('requests', () => {
  it('reach the engine without the proxy', async () => {
    const response = await client.request({
      method: 'POST',
      path: '/api/v1/fake/echo',
      json: { a: 'ü' },
    });
    expect(response.ok).toBe(true);
    expect(json(response)).toMatchObject({ method: 'POST', body: '{"a":"ü"}', length: 10 });
  });

  it('carry only the headers that a screen may set', async () => {
    const headers = {
      'Idempotency-Key': '1',
      Authorization: 'Bearer x',
      Host: 'evil',
      Cookie: 'a=b',
    };
    const sent = json(await client.request({ path: '/api/v1/fake/echo', headers }))['headers'];
    expect(sent).toMatchObject({
      'idempotency-key': '1',
      host: expect.stringMatching(/^127\.0\.0\.1:/),
    });
    expect(sent).not.toHaveProperty('cookie');
  });

  it('pass on an error of the engine as it is', async () => {
    const response = await client.request({ path: '/api/v1/fake/error' });
    expect(response).toMatchObject({ status: 409, ok: false });
    expect(json(response)).toMatchObject({ code: 'example', next_step: 'Do nothing.' });
  });

  it('keep a very long text whole', async () => {
    const text = 'ä€😀 '.repeat(500_000);
    const response = await client.request({
      method: 'POST',
      path: '/api/v1/fake/text',
      body: text,
    });
    expect(json(response)['text']).toBe(text);
  });

  it('are refused outside the API', async () => {
    expect(json(await client.request({ path: '/openapi.json' }))['code']).toBe('invalid_path');
  });

  it('can be cancelled, and the engine notices', async () => {
    const controller = new AbortController();
    const running = client.request({ path: '/api/v1/fake/slow' }, controller.signal);
    await wait(100);
    controller.abort();
    expect(json(await running)['code']).toBe('request_cancelled');
    await wait(100);
    expect(readFileSync(path.join(fake.dataFolder, 'cancelled.txt'), 'utf8')).toBe('cancelled\n');
  });
});

describe('files', () => {
  it('are sent from disk', async () => {
    const file = path.join(
      folder,
      'a "b"ü.txt'.replaceAll('"', process.platform === 'win32' ? '' : '"'),
    );
    writeFileSync(file, 'content');
    const response = await client.upload(
      '/api/v1/fake/echo',
      [{ field: 'file', file }],
      { kind: 'x' },
      undefined,
    );
    const { headers, body } = json(response) as { headers: Record<string, string>; body: string };
    expect(headers['content-type']).toMatch(/^multipart\/form-data; boundary=/);
    const form = await new Response(body, {
      headers: { 'content-type': headers['content-type']! },
    }).formData();
    expect(form.get('kind')).toBe('x');
    expect(await (form.get('file') as File).text()).toBe('content');
  });

  it('that disappeared are explained', async () => {
    const file = path.join(folder, 'gone.pdf');
    const response = await client.upload(
      '/api/v1/fake/echo',
      [{ field: 'file', file }],
      {},
      undefined,
    );
    expect(json(response)['code']).toBe('file_missing');
  });

  it('are saved whole', async () => {
    const target = path.join(folder, 'saved.bin');
    expect((await client.download('/api/v1/fake/file', {}, target)).ok).toBe(true);
    expect(readFileSync(target)).toHaveLength(4 * 1024 * 1024);
  });

  it('that were cut off leave the old file as it was, and no half one', async () => {
    const target = path.join(folder, 'old.bin');
    writeFileSync(target, 'old');
    expect((await client.download('/api/v1/fake/cut-file', {}, target)).ok).toBe(false);
    expect(readFileSync(target, 'utf8')).toBe('old');
    expect(readdirSync(folder).filter((name) => name.endsWith('.part'))).toEqual([]);
  });

  it('cannot be saved in a folder that is gone', async () => {
    const response = await client.download(
      '/api/v1/fake/file',
      {},
      path.join(folder, 'no', 'x.bin'),
    );
    expect(json(response)).toMatchObject({ code: 'file_missing', next_step: expect.any(String) });
  });
});

it('answers with a clear problem while the engine is not running', async () => {
  const stopped = new EngineClient(fakeEngine().engine);
  const response = await stopped.request({ path: '/api/v1/fake/echo' });
  expect(response.status).toBe(503);
  expect(json(response)).toMatchObject({ code: 'engine_not_ready', next_step: expect.any(String) });
});
