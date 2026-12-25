// @vitest-environment node
import http from 'node:http';

import { afterEach, beforeEach, expect, test, vi } from 'vitest';

import { BrowserAnswer } from './browser-answer';

const STATE = 'made-up-state-0123456789';
let answer: BrowserAnswer;
const finish = vi.fn(async (_code: string) => true);

beforeEach(async () => {
  finish.mockReset().mockResolvedValue(true);
  answer = await BrowserAnswer.open();
  answer.waitFor(STATE, finish);
});
afterEach(() => answer.close());

function ask(
  path: string,
  options: { method?: string; host?: string } = {},
): Promise<{ status: number; text: string; headers: http.IncomingHttpHeaders }> {
  const { method = 'GET', host = `127.0.0.1:${answer.port}` } = options;
  return new Promise((resolve, reject) => {
    http
      .request({ port: answer.port, host: '127.0.0.1', path, method, headers: { host } }, (got) => {
        let text = '';
        got.on('data', (part) => (text += part));
        got.on('end', () => resolve({ status: got.statusCode ?? 0, text, headers: got.headers }));
      })
      .on('error', reject)
      .end();
  });
}

test('takes the code once', async () => {
  const good = await ask(`/signed-in?code=abc&state=${STATE}`);
  expect(good.status).toBe(200);
  expect(good.text).toContain('You are signed in');
  expect(good.headers['content-security-policy']).toContain("default-src 'none'");
  expect(good.headers['cache-control']).toBe('no-store');
  expect((await ask(`/signed-in?code=abc&state=${STATE}`)).status).toBe(404);
  expect(finish.mock.calls).toEqual([['abc']]);
});

test.each([
  ['another state', '/signed-in?code=abc&state=made-up-state-0123456780', {}],
  ['no state', '/signed-in?code=abc', {}],
  ['no code', `/signed-in?state=${STATE}`, {}],
  ['another page', `/?code=abc&state=${STATE}`, {}],
  ['another method', `/signed-in?code=abc&state=${STATE}`, { method: 'POST' }],
  ['a name that leads to this computer', `/signed-in?code=a&state=${STATE}`, { host: 'evil.test' }],
])('%s changes nothing', async (_what, path, options) => {
  expect((await ask(path, options)).status).toBe(404);
  expect(finish).not.toHaveBeenCalled();
  expect((await ask(`/signed-in?code=abc&state=${STATE}`)).status).toBe(200);
});

test('the browser learns that it did not work', async () => {
  finish.mockResolvedValue(false);
  const failed = await ask(`/signed-in?code=abc&state=${STATE}`);
  expect(failed.status).toBe(400);
  expect(failed.text).toContain('The sign-in did not work');
});

test('nobody can reach it once it is closed', async () => {
  answer.close();
  await expect(ask(`/signed-in?code=abc&state=${STATE}`)).rejects.toThrow();
});
