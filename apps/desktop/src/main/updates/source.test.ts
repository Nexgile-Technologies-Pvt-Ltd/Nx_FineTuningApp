// @vitest-environment node
import http from 'node:http';
import type { AddressInfo } from 'node:net';
import { afterAll, beforeAll, expect, it } from 'vitest';

import { EngineClient } from '../engine/client';
import type { EngineLink } from '../engine/link';
import { UpdateFailed } from './problems';
import { checkUpdateAddress, fetchThroughEngine } from './source';

/** Stands in for the route of the engine. */
let answer: (request: http.IncomingMessage, response: http.ServerResponse) => void;
const server = http.createServer((request, response) => answer(request, response));
let ready = true;
const client = new EngineClient({
  address: () => (ready ? { port: (server.address() as AddressInfo).port, token: 'one' } : null),
} as EngineLink);

beforeAll(() => new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve)));
afterAll(() => server.close());

const load = async (from = 0): Promise<{ resumed: boolean; text: string }> => {
  const signal = new AbortController().signal;
  const loading = await fetchThroughEngine(client, 'https://a.example', 'app 1', from, signal);
  const parts: Uint8Array[] = [];
  for await (const chunk of loading.chunks) parts.push(chunk);
  return { resumed: loading.resumed, text: Buffer.concat(parts).toString() };
};
const codeOf = (work: Promise<unknown>): Promise<string> =>
  work.then(
    () => 'nothing',
    (error: unknown) => (error instanceof UpdateFailed ? error.problem.code : String(error)),
  );

it('asks the engine for the address, the name and the first byte', async () => {
  answer = (request, response) => response.writeHead(206).end(request.url);
  const { resumed, text } = await load(7);
  expect(resumed).toBe(true);
  expect(text).toBe(
    '/api/v1/desktop/updates/file?address=https%3A%2F%2Fa.example&name=app+1&start=7',
  );
});

it('starts again when the server cannot go on in the middle', async () => {
  answer = (_, response) => response.writeHead(200).end('all');
  expect(await load(7)).toEqual({ resumed: false, text: 'all' });
});

it('does not take a broken connection for the end of the file', async () => {
  answer = (_, response) => {
    response.writeHead(200, { 'content-length': '100' });
    response.write('half', () => response.destroy());
  };
  expect(await codeOf(load())).toBe('update.broken_off');
});

it('passes on what the engine says', async () => {
  const problem = { status: 403, code: 'desktop.any', detail: 'No.', next_step: 'Ask.' };
  answer = (_, response) => response.writeHead(403).end(JSON.stringify(problem));
  expect(await codeOf(load())).toBe('desktop.any');
});

it('says that an engine without this route takes updates only from a file', async () => {
  const problem = { status: 404, code: 'core.not_found', detail: 'No.', next_step: 'Look.' };
  answer = (_, response) => response.writeHead(404).end(JSON.stringify(problem));
  expect(await codeOf(load())).toBe('update.only_from_file');
});

it('says when the engine is not there', async () => {
  answer = (_, response) => response.writeHead(500).end('oh');
  expect(await codeOf(load())).toBe('update.engine_away');
  ready = false;
  expect(await codeOf(load())).toBe('update.engine_away');
  ready = true;
});

it.each([
  ['https://updates.example.com/app/', 'https://updates.example.com/app'],
  ['', ''],
  ['http://updates.example.com', null],
  ['file:///srv/updates', null],
  ['https://name:secret@updates.example.com', null],
  ['https://updates.example.com/app?key=1', null],
  ['https://updates.example.com/app#1', null],
  ['updates.example.com', null],
])('reads the update address %j as %j', (text, address) => {
  expect(checkUpdateAddress(text)).toBe(address);
});
