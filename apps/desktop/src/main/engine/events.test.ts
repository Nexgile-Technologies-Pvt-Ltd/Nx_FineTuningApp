// @vitest-environment node
import http from 'node:http';
import type { AddressInfo } from 'node:net';

import { setTimeout as wait } from 'node:timers/promises';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';

import type { EngineEvent, EventFilter, EventStreamState } from '../../preload/contract';
import { EngineClient } from './client';
import { createEventParser, EventStream, matchesTopic, type ServerSentEvent } from './events';
import { fakeEngine } from './fake-link';
import type { EngineLink } from './link';

describe('the format', () => {
  const parse = (text: string, size: number): ServerSentEvent[] => {
    const events: ServerSentEvent[] = [];
    const read = createEventParser((event) => events.push(event));
    const bytes = Buffer.from(text);
    for (let at = 0; at < bytes.length; at += size) read(bytes.subarray(at, at + size));
    return events;
  };
  const text =
    ': comment\r\n\r\nid: 1\r\nevent: jobs.progress\r\ndata: {"a":\r\ndata: "ü"}\r\n\r\n' +
    'id:2\ndata:x\n\nevent: no data\n\nid: 3\rdata: y\r\r\ndata: not finished';

  it.each([1, 2, 3, 1000])('is read in pieces of %i bytes', (size) => {
    expect(parse(text, size)).toEqual([
      { id: '1', event: 'jobs.progress', data: '{"a":\n"ü"}' },
      { id: '2', event: 'message', data: 'x' },
      { id: '3', event: 'message', data: 'y' },
    ]);
  });

  it('matches a topic and everything below it', () => {
    expect(matchesTopic('jobs.progress', ['jobs'])).toBe(true);
    expect(matchesTopic('jobsother', ['jobs'])).toBe(false);
    expect(matchesTopic('anything', [])).toBe(true);
  });
});

describe('a stream', () => {
  const fake = fakeEngine();
  const client = new EngineClient(fake.engine);
  const publish = (topic: string, data: unknown): Promise<unknown> =>
    client.request({ method: 'POST', path: '/api/v1/fake/publish', json: { topic, data } });

  beforeAll(async () => {
    fake.engine.start();
    await fake.reached('ready');
  });
  afterAll(() => fake.engine.stop());

  const listen = (filter: EventFilter = {}) => {
    const events: EngineEvent[] = [];
    const states: EventStreamState[] = [];
    const batches: number[] = [];
    const stream = new EventStream(fake.engine, filter, {
      onEvents: (batch) => {
        batches.push(batch.length);
        events.push(...batch);
      },
      onState: (state) => states.push(state),
    });
    const until = async (done: () => boolean): Promise<void> => {
      for (let tries = 0; tries < 200 && !done(); tries += 1) await wait(20);
      expect(done()).toBe(true);
    };
    return { stream, events, states, batches, until };
  };

  it('misses nothing and repeats nothing when the connection breaks', async () => {
    const { stream, events, states, until } = listen({ topics: ['jobs'] });
    await until(() => states.includes('open'));
    await publish('jobs.progress', 1);
    await publish('other', 'not for us');
    await until(() => events.length === 1);
    await client.request({ path: '/api/v1/fake/drop-streams' });
    await publish('jobs.progress', 2);
    await publish('jobs.progress', 3);
    await until(() => events.length === 3);
    expect(events.map((event) => event.data)).toEqual([1, 2, 3]);
    expect(states).toEqual(['open', 'reconnecting', 'open']);
    stream.close();
    await publish('jobs.progress', 4);
    await wait(100);
    expect(events).toHaveLength(3);
  });

  it('replays from an event that the screen names', async () => {
    const all = listen({ lastEventId: '0' });
    await all.until(() => all.events.length >= 4);
    const id = all.events[1]!.id;
    const later = listen({ lastEventId: id });
    await later.until(() => later.events.length === all.events.length - 2);
    expect(later.events).toEqual(all.events.slice(2));
    all.stream.close();
    later.stream.close();
  });

  it('groups many events into few messages', async () => {
    const { stream, events, states, batches, until } = listen({ topics: ['many'] });
    await until(() => states.includes('open'));
    await Promise.all(Array.from({ length: 300 }, (_, index) => publish('many', index)));
    await until(() => events.length === 300);
    expect(batches.length).toBeLessThan(60);
    stream.close();
  });

  it('connects again when the engine was started again', async () => {
    const { stream, states, until } = listen();
    await until(() => states.includes('open'));
    process.kill(fake.engine.pid()!, 'SIGKILL');
    await until(() => states.join().includes('open,reconnecting,open'));
    stream.close();
  });
});

it('asks another place when the user works on a team server', async () => {
  const asked: http.IncomingMessage[] = [];
  const server = http.createServer((request, response) => {
    asked.push(request);
    response.writeHead(200, { 'content-type': 'text/event-stream' }).write(': hello\n\n');
  });
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  const { port } = server.address() as AddressInfo;
  const link = { address: () => ({ port, token: 'made-up' }), onState: () => () => {} };
  const place = { path: '/there/events', headers: { 'x-nx-background': '1' } };
  let stream: EventStream | undefined;
  await new Promise<void>((resolve) => {
    const to = { onEvents: () => {}, onState: () => resolve() };
    stream = new EventStream(link as unknown as EngineLink, { topics: ['jobs'] }, to, place);
  });
  expect(asked[0]?.url).toBe('/there/events?topics=jobs');
  expect(asked[0]?.headers).toMatchObject({
    'x-nx-background': '1',
    authorization: 'Bearer made-up',
  });
  stream?.close();
  server.close();
});
